"""Генератор XML-фіду для імпорту товарів у кабінет Епіцентру (маркетплейс).

РІШЕННЯ ВЛАСНИКА 14.12.2026: «для Епіцентру повністю все своє, жодного порівняння з іншими майданчиками; ціна = мінімальна
ціна конкурента НА ЕПІЦЕНТРІ − 3 ₴; кількість товарів не обмежена; тарифи шукай сам»; «роби повний фід, пробні не треба,
роби одразу правильно». Усе ціноутворення — epicentr_pricing.py (окрема логіка, Prom/Rozetka/сайт НЕ читаються).

ФОРМАТ — довідка Епіцентру «Як імпортувати товари з характеристиками за допомогою XML-файлу» (xmlfayl, збережена в
технічні_вимоги_маркетплейсів/_першоджерела_2026-12-07/epicentr_supportm): <yml_catalog date><offers><offer id available>
price, availability, category[@code], picture (через «, »), name/description lang=ua|ru (опис у CDATA, теги p/br/b/ul/li),
attribute_set[@code], param[@paramcode,@valuecode] (select/multiselect — коди значень з API; числові — у CDATA: розміри в ММ,
вага в ГРАМАХ). Код листової категорії PIM == код набору атрибутів (перевірено 14.12 на 119 зіставлених листках).

ЩО РОБИТЬ: беремо каталог Toysi (укр. і рос. фіди — рос. назви/описи окремі, 92 %/95 % відмінні), відсікаємо несумісне
(заборонені/стоп-бренди Епіцентру, заборонені країни, без фото, категорія не зіставлена), будуємо обов'язкові поля
(бренд і країна — коди зі словників PIM; габарити/вага — з параметрів і блоку характеристик опису Toysi), рахуємо ціну.
Товар, якому бракує ОБОВ'ЯЗКОВОГО поля, у фід НЕ йде (не смітимо чернетками): причина лишається у звіті для дозбору.

ДАНІ СЛОВНИКІВ (не в git, оновлюються з API Епіцентру): EPICENTR_DICT_DIR (за замовч. epicentr_market/):
pim_options.json {country, measure, brand: [[code, ua, ru]]}, attr_sets.json, epicentr_market_price.json.
Тариф комісій і зіставлення категорій — у git (epicentr_commissions.json, epicentr_category_map.json).

Запуск:  python generate_epicentr_feed.py [--out feeds/epicentr_feed.xml] [--report epicentr_feed_report.json] [--limit N]
Нічого нікуди не публікує й не імпортує (імпорт у кабінеті робить власник).
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

import epicentr_attrs as ea
import epicentr_desc_parse as dp
import epicentr_estimate as ee
import epicentr_invent as ei
import epicentr_pricing as ep
import epicentr_text as et

HERE = Path(__file__).resolve().parent
# Словники PIM (бренди/країни/набори атрибутів/шляхи категорій) лежать у git стиснутими (epicentr_dict/*.gz — потрібні VPS);
# на ноутбуці ті самі файли без стиснення — в epicentr_market/ (там же ціни ринку). EPICENTR_DICT_DIR — перший у пошуку.
DICT_DIRS = [Path(p) for p in (os.environ.get("EPICENTR_DICT_DIR"),) if p] + [HERE / "epicentr_dict", HERE / "epicentr_market"]
DICT_DIR = DICT_DIRS[0] if os.environ.get("EPICENTR_DICT_DIR") else HERE / "epicentr_dict"
CATEGORY_MAP_FILE = HERE / "epicentr_category_map.json"
ATTR_FILL_FILE = HERE / "epicentr_attr_fill.json"      # експертні значення обов'язкових атрибутів {pid: {код_атрибута: valuecode, "src": "expert"}}
CAT_FILL_FILE = HERE / "epicentr_cat_fill.json"        # експертний листок Епіцентру для товару з низьковпевненої категорії Toysi {pid: код_листка}
VERIFIED_FILE = HERE / "epicentr_verified_matches.json"   # вручну верифіковані збіги з картками Епіцентру {_meta:{updated}, matches:{pid:{card,competitor_price}}} -> рівень confirmed
# Ціни конкурентів на Епіцентрі збирає ноутбук (краулер потребує node; щонеділі) і публікує БЕЗ собівартості у приватну-для-людей, але
# публічну гілку `epicentr-market-data` (лише {наш_id: {min_price,...}} — це публічні ціни чужих карток). VPS тягне звідти й тримає
# останню вдалу копію поруч із кодом (рядок «Ціни Епіцентру» у SYSTEM_MAP).
MARKET_URL = os.environ.get("EPICENTR_MARKET_URL",
                            "https://raw.githubusercontent.com/plutustoys-rgb/toysi-feeds/epicentr-market-data/epicentr_market_price.json")
MARKET_CACHE = HERE / "epicentr_market_price.cache.json"
DEFAULT_OUT = HERE / "feeds" / "epicentr_feed.xml"

NAME_MAX = 150                      # довідка: назва ≤ 150 символів
DESC_MAX = 12160                    # довідка: опис ≤ 12160 символів
OFFER_ID_MAX = 64
MIN_SUPPLIER_PRICE = 20             # як у Prom/Rozetka/EVA (competitor_pricing.MIN_SUPPLIER_PRICE)
MIN_CONFIDENCE = os.environ.get("EPICENTR_MIN_CATEGORY_CONF", "medium")   # high|medium|low
_CONF_RANK = {"high": 3, "medium": 2, "low": 1}
_OPTS_CAP = 1500                    # ліміт опцій на (листок, атрибут) у дампі довідника (epicentr_dict_build): список такої довжини може бути обрізаний

# Стоп-бренди Епіцентру (їхній файл stop_brands.csv, збережений 07.12.2026): маркетплейс з ними НЕ співпрацює.
# Звідти ж видно, що LEGO/LOL/Lepin заборонені — не потрапляють у фід за назвою бренду.
EPICENTR_STOP_BRANDS = frozenset(b.lower() for b in (
    "Aaurora", "BaByliss", "Cablexpert", "Defender", "EcoTeplo", "GAMEMAX", "Hansa", "Indesit", "JBL", "Kaiser", "Laretti",
    "Magio", "Nexans", "Perfelli", "REAL-EL", "Samsung", "Tefal", "Valera", "WAHL", "Xiaomi", "Zanussi", "Аквасторож",
    "Белвар", "Новый Стиль", "Термія", "Харьков", "Экотепло", "Adidas", "Beko", "Candy", "DeLonghi", "Gefest",
    "Hewlett Packard", "Ilife", "JVTOY", "KARCHER", "Lari", "Maxwell", "New Balance", "Philips", "Redmond", "SATORI",
    "TENDA", "Vegas", "Wärme", "Zowie", "Трио", "ЭЛНА", "Apple", "Bela", "Canyon", "Diadora", "Electrolux", "Gorenje",
    "Hilton", "Joma", "Keybord Wreless", "LEGO", "Maxxter", "Nike", "Plantronics", "Remington", "Saturn", "Teploceramic",
    "Whirlpool", "Zuver", "Ariete", "Bosch", "Clatronic", "Graef", "Hotpoint-Ariston", "Jordan", "Lele", "Polaris",
    "Romsat", "Scarlet", "Trio", "Vinis", "Braun", "Cooper&Hunter", "Dream Machines", "Enders", "Grunhelm", "HP",
    "Lenovo", "Moser", "PowerPlant", "Rowenta", "Scarlett", "Vitek", "Converse", "Dyson", "Ergo", "Huawei", "Lepin",
    "Motul", "PRIME Technics", "Russell Hobbs", "Sharp", "Cuisinart", "ESDY", "LG", "Moulinex", "PRITECH", "Shine",
    "Asics", "Espanza", "Logitech", "MPM", "Pro Gaming", "Siemens", "Astor", "Esperanza", "LOL", "Mystery",
    "PROFI systems", "Atlantic", "LZ", "M4 Mi", "PROFI therm", "Sony", "Aula", "PROFI therm/Eko", "AURORA",
    "PROFI therm Slims", "Puma", "PYRAMIDA",
    # живий список 25.12.2026 (zvirka): нові стоп-бренди Епіцентру
    "Krups", "La Pavoni", "Smeg", "Ventolux",
))

# Заборонена країна походження (правила публікації Епіцентру: РФ, Білорусь, Іран, окуповані території). Перевірка лише
# за структурованим значенням країни (не за вільним текстом) — той самий підхід, що в EVA-фіді.
BANNED_COUNTRY_PATTERNS = ("рф", "росі", "россия", "russia", "білорус", "білорос", "беларус", "belarus", "іран", "iran",
                           "кндр", "північна корея", "north korea")


def _norm_brand(s: str) -> str:
    return re.sub(r"[-_.\s]+", " ", (s or "").strip().lower()).strip()


def _compact_brand(s: str) -> str:
    return _norm_brand(s).replace(" ", "")


_STOP_COMPACT = frozenset(_compact_brand(b) for b in EPICENTR_STOP_BRANDS)


# Бренди Toysi, чия назва відрізняється від рядка довідника Епіцентру ЛИШЕ регістром/мовою/транслітерацією/службовим словом
# (Toys, studios, Plastics) і для яких у довіднику рівно один однозначний рядок (звірено з pim_options.json 27.12.2026).
# Ключ — vendor Toysi, значення — код рядка довідника (не назва: назва в довіднику може змінитися, код ні). Прямий збіг
# за назвою має пріоритет; аліас діє лише коли прямого збігу нема й код є в довіднику.
# НЕ додавати без доказу, що це той самий виробник: Бамсик/Bamsik (довідник «Bamsic», c/k), Play Toys («Play-toy», «s»),
# Додо («DoDo» і «DoDo Toys»), Руди («Руді» і «RUDY»), Piñata Smashlings (в довіднику «Pi?ata Smashlings» e68227d6… зі знаком «?» і «Pinata Smashlings» e45ecbdb… без діакритики — два рядки), Unika (три рядки: «Уніка», «ЮНІКА»,
# «Юника»; Епіцентр подає товари цього виробника як «ЮНІКА»), Eco Дерево, Kinder Toys, Big Kids,
# Dream Group, Mila Baby, Lucky Baby, Union Group тощо — тест `test_brand_alias_excluded_stay_unmatched`.
EPICENTR_BRAND_ALIASES = {
    "MOJANG studios": "e260ab5ecdcd42daac3794b4c105aa0e",              # Mojang
    "Osboo Toys": "05302331db354b8b92b6f59817368335",                  # Osboo (ЛАТИНИЦЯ — свідомий вибір; є ще дублікат 5e75ef09… «Оsboo» з кирилічною О, тест test_osboo_alias_is_latin_row)
    "SHENG DA HONG TOYS": "bbe932a0eeed419ba24813b9420ca7f3",          # Sheng da hong
    "Ідейка": "cz1445500250k5a9",                                      # Ideyka
    "Идейка": "cz1445500250k5a9",                                      # Ideyka
    "Торсинг": "d3093208fb3f49088272e8f93139c04c",                     # ТОРСІНГ
    "\u041c.\u0422oys": "a38685ab6a1640aa88108576f5cb1869",            # «М.Тoys» (кирилічні М і Т, латинські oys) -> MToys
    "Shantou Jinxing Plastics": "9824f8b7687646a3ad7855174fdfcd26",    # Shantou Jinxing
    "Ранок Creative": "rcpipietcjfqzacj",                              # Ranok Creative
    "Technok Toys": "9otxnhe5mcgo6tjl",                                # ТехноК
    "Levenya": "zpukuzjgj55mv6vy",                                     # Левеня
    "Linera": "4da6fc133c7241929138c0549d6b2553",                      # Лінера
    "BO HUI TOYS": "e24ea4bf50d64fafbe9888fe591d750f",                 # Bohui
    "HTI Toys": "xmlid551",                                            # HTI
    # Два рядки довідника з однаковою нормалізованою назвою («Сувенір Декор» 6df5d01d… і «Сувенір-декор» f3d52ec9…);
    # беремо ближчий до написання в Toysi (з дефісом).
    "Сувенир-Декор": "f3d52ec913404d838446e4a4e272c4ad",               # Сувенір-декор
}
_BRAND_ALIAS_BY_COMPACT = {_compact_brand(k): v for k, v in EPICENTR_BRAND_ALIASES.items()}


# Бренди, названі власником (LEGO, LOL, JVTOY, Lepin): стоп і тоді, коли вони — ПЕРШЕ слово вендора/назви («L.O.L. Surprise!», «LEGO® Duplo»,
# «Lego Duplo») — повного збігу назви недостатньо (знахідка аудиту PR 3003).
_OWNER_STOP_FIRST = frozenset({"lol", "lego", "lepin", "jvtoy"})
_OWNER_STOP_IN_NAME = re.compile(r"(?<![0-9a-z])(?:lego|lepin|jvtoy|l\.?o\.?l\.?)(?![0-9a-z])", re.I)


def _first_token(s: str) -> str:
    t = re.sub(r"[^\w\s-]", "", (s or "").lower().replace(".", ""))
    parts = re.split(r"[\s_-]+", t.strip())
    return parts[0] if parts and parts[0] else ""


def lookup_brand(d, vendor: str):
    """Рядок довідника брендів Епіцентру (код, назва) для vendor Toysi або None: спершу прямий збіг за нормалізованою назвою,
    потім явний аліас EPICENTR_BRAND_ALIASES (за кодом рядка довідника, лише якщо він є)."""
    c = _compact_brand(vendor)
    hit = d.brand.get(c)
    if hit:
        return hit
    code = _BRAND_ALIAS_BY_COMPACT.get(c)
    return getattr(d, "brand_by_code", {}).get(code) if code else None


def is_stop_brand(vendor: str) -> bool:
    """Стоп-бренд Епіцентру; регістр і розділювачі (-/_/пробіл) не важливі («Dankotoys» ≡ «danko toys»);
    LEGO/LOL/JVTOY/Lepin — також за першим словом вендора."""
    c = _compact_brand(vendor)
    return bool(c) and (c in _STOP_COMPACT or _first_token(vendor) in _OWNER_STOP_FIRST)


def has_stop_brand_in_name(name: str) -> bool:
    return bool(_OWNER_STOP_IN_NAME.search(name or ""))


# Піротехніка (пістони/хлопавки/петарди/салюти/феєрверки/бенгальські вогні) на Епіцентр не йде (рішення власника).
_PYRO_RE = re.compile(r"пістон|пистон|хлопавк|петард|салют|феєрверк|фейерверк|бенгальськ|бенгальск|піротехн|пиротехн", re.I)


def is_pyrotechnics(item: dict) -> bool:
    return bool(_PYRO_RE.search(f"{item.get('name') or ''} {item.get('category_name') or ''}"))


def is_banned_country(country: str | None) -> bool:
    c = (country or "").strip().lower()
    return bool(c) and any(p in c for p in BANNED_COUNTRY_PATTERNS)


# Категорії Toysi змішані (у «Тварини і птахи» — м'які іграшки, у «Соски і прорізувачі» — пустушки), тому зіставлення «категорія Toysi ->
# лист PIM» уточнюємо за НАЗВОЮ. Код None = у фід не йде (для цього виду товару ще нема словника набору атрибутів Епіцентру:
# не кладемо в хибну категорію). Правила пишемо лише для однозначних слів; список поповнюється за звітом імпорту.
CATEGORY_NAME_RULES = (
    (re.compile(r"^(м'яка іграшка|іграшка м'яка|іграшка м'яконабивна|плюшев\w*)"), "775", "М'які іграшки"),
    (re.compile(r"пустушк|ніблер|\bсоск[аиу]\b"), None, ""),
)


# Дитяча зброя (код 766): до ПИСЬМОВОГО підтвердження менеджера з асортименту НЕ подаємо холодну зброю (в т.ч. сувенірну — у стопі Епіцентру):
# «Мечі/ножі/шаблі», «Набори зі зброєю», «Арбалети і луки», «Зброя» (категорії Toysi з прапором weapon=true у epicentr_category_map.json) +
# за назвою всередині 766. «Автомати і пістолети», «Водна зброя» (бластери, водяні) лишаються; репліки вогнепальної відсікає is_weapon_replica.
WEAPON_HOLD_TOYSI_IDS = frozenset({"99147", "99149", "99146", "98961"})
_COLD_WEAPON_RE = re.compile(r"(?<![0-9A-Za-zА-Яа-яІіЇїЄєҐґ'])(?:меч(?:і|ів|а|ем|у)?|ніж(?:ки|ків|ик|ика)?|нож(?:а|і|ів|ем|ам)|шабл(?:я|і|ь|ю|ею)|кинджал\w*|арбалет\w*|"
                             r"лук(?:и|ів|а|ом|у)?|сокир\w*|алебард\w*|булав\w*|кастет\w*|нунчак\w*|катан\w*|спис(?:и|ів|а|ом)?|мачете|тесак\w*)"
                             r"(?![0-9A-Za-zА-Яа-яІіЇїЄєҐґ'])", re.I)


def is_weapon_hold(item: dict, cat: dict) -> bool:
    if cat.get("weapon") and str(item.get("category_id")) in WEAPON_HOLD_TOYSI_IDS:
        return True
    name = re.sub(r"\w+ше\s+ніж\b", " ", item.get("name") or "", flags=re.I)         # «більше ніж 20 м» — сполучник, не ніж
    return str(cat.get("code")) == "766" and bool(_COLD_WEAPON_RE.search(name))


def category_for(item: dict, d: "Dicts"):
    """(запис_категорії | None, причина_відсіву | None). Спершу правила за назвою, потім мапа категорії Toysi."""
    name = re.sub(r"\s+", " ", (item.get("name") or "").replace("’", "'").replace("ʼ", "'").replace("`", "'")).strip().lower()
    for rx, code, title in CATEGORY_NAME_RULES:
        if rx.search(name):
            if code is None:
                return None, "category_no_dictionary"
            if code not in d.attr_sets:
                return None, "category_no_dictionary"
            return {"code": code, "name": title, "conf": "high", "weapon": False}, None
    cat = d.category_map.get(str(item.get("category_id")))
    if not cat:
        return None, "category_unmapped"
    if _CONF_RANK.get(cat.get("conf"), 0) < _CONF_RANK.get(MIN_CONFIDENCE, 2):
        # Категорія Toysi змішана/сумнівна для всього розділу, але конкретний товар може точно відповідати листку: експертна перевірка ЗА ТОВАРОМ
        # (епітет «за назвою й описом»; epicentr_cat_fill.json). Лише листок зі словником атрибутів, інакше товар не йде.
        code = str((getattr(d, "cat_fill", None) or {}).get(str(item.get("id") or "")) or "")
        if code and code in d.attr_sets:
            return {"code": code, "name": d.attr_sets[code].get("title") or "", "conf": "high", "weapon": bool(cat.get("weapon"))}, None
        return None, "category_low_confidence"
    return cat, None


# ───────────────────────────── словники ─────────────────────────────

def find_dict_file(name: str, dirs=None) -> Path | None:
    """Перший існуючий `name` або `name.gz` у каталогах словників."""
    for d in (dirs if dirs is not None else DICT_DIRS):
        for cand in (Path(d) / name, Path(d) / (name + ".gz")):
            if cand.is_file():
                return cand
    return None


def read_dict_text(name: str, dirs=None) -> str | None:
    p = find_dict_file(name, dirs)
    if p is None:
        return None
    try:
        if p.suffix == ".gz":
            return gzip.decompress(p.read_bytes()).decode("utf-8")
        return p.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def load_json(path, default=None):
    """JSON з файлу (звичайного або .gz); нема/биттий -> default."""
    try:
        p = Path(path)
        if p.suffix == ".gz":
            return json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def load_dict_json(name: str, default=None, dirs=None):
    txt = read_dict_text(name, dirs)
    if txt is None:
        return default
    try:
        return json.loads(txt)
    except ValueError:
        return default


def load_market(dirs=None, url: str | None = None, cache: Path | None = None) -> dict:
    """Ціни ринку: локальний epicentr_market_price.json (ноутбук) -> інакше завантаження з MARKET_URL (VPS) з кешем останньої вдалої
    копії. Нічого не знайдено -> {} (усі товари підуть шляхом «без конкурента»; генератор це показує в звіті)."""
    local = load_dict_json("epicentr_market_price.json", None, dirs)
    if isinstance(local, dict) and local:
        return local
    url = MARKET_URL if url is None else url
    cache = MARKET_CACHE if cache is None else cache
    if url:
        try:
            import requests
            r = requests.get(url, timeout=60)
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict) and data:
                _write_atomic(cache, json.dumps(data, ensure_ascii=False))
                return data
        except Exception as e:                                       # мережа/формат: падаємо на кеш, не валимо фід
            print(f"[epicentr] ціни ринку з {url}: {e}", file=sys.stderr)
    cached = load_json(cache, {})
    return cached if isinstance(cached, dict) else {}


def load_verified_matches(path=None, market: dict | None = None) -> dict:
    """Вручну верифіковані збіги наших товарів із картками Епіцентру (epicentr_verified_matches.json: id -> card, competitor_price;
    знімок ринку `_meta.updated`). Дописує у `market` запис рівня confirmed лише там, де map.json НЕ дав придатного рівня
    (confirmed/likely) — наявні записи ринку не перезаписуються. Далі діє звичайна політика epicentr_pricing: «конкурент −3», підлога
    cost·1,03 + комісія, FLOOR_BELOW_COMPETITOR; віковий ліміт MARKET_MAX_AGE_DAYS рахується від `_meta.updated`. Повертає market."""
    market = {} if market is None else market
    data = load_json(VERIFIED_FILE if path is None else path, {}) or {}
    upd = str((data.get("_meta") or {}).get("updated") or "")
    for pid, rec in (data.get("matches") or {}).items():
        try:
            price = float((rec or {}).get("competitor_price"))
        except (TypeError, ValueError):
            continue
        if not (price > 0) or not upd:
            continue
        cur = market.get(str(pid))
        if cur and cur.get("confidence") in ("confirmed", "likely"):
            continue
        market[str(pid)] = {"min_price": price, "confidence": "confirmed", "updated": upd, "verified_card": rec.get("card"),
                            "own_epicentr_price": None, "cards": 1, "sellers": []}
    return market


class Dicts:
    """Словники PIM Епіцентру: коди брендів, країн, міри; обов'язкові атрибути наборів; ціни ринку."""

    def __init__(self, dict_dirs=None):
        dirs = [Path(x) for x in dict_dirs] if dict_dirs else DICT_DIRS
        opts = load_dict_json("pim_options.json", {}, dirs) or {}
        self.brand: dict[str, tuple[str, str]] = {}       # компактна нормалізована назва -> (код, показана назва)
        self.brand_by_code: dict[str, tuple[str, str]] = {}   # код рядка довідника -> (код, показана назва); для EPICENTR_BRAND_ALIASES
        for code, ua, ru in opts.get("brand", []):
            self.brand_by_code.setdefault(code, (code, ua or ru))
            for nm in (ua, ru):
                if nm:
                    self.brand.setdefault(_compact_brand(nm), (code, ua or ru))
        self.invent_table = ei.load_table()                 # найчастіші значення/медіани за фактами (epicentr_attr_modes.json), див. epicentr_invent
        self.vendor_countries: dict | None = None                    # {vendor_norm: [країни за фактами каталогу]} — ставить build_feed_ex (охорона «Китай за замовч.»)
        self.country: dict[str, tuple[str, str]] = {}      # нижній регістр (ua/ru) -> (код, назва ua)
        for code, ua, ru in opts.get("country", []):
            for nm in (ua, ru):
                if nm:
                    self.country.setdefault(nm.strip().lower(), (code, ua or ru))
        self.measure_pcs = ("measure_pcs", "шт.")
        self.attr_sets: dict = {}                          # код набору -> {"title", "attrs":[{code,title,type,sys,req}]}
        self.attr_opts: dict = {}                          # (код набору, код атрибута) -> [[код, ua, ru], ...]
        try:
            for line in (read_dict_text("attr_sets.jsonl", dirs) or "").splitlines():
                rec = json.loads(line)
                if rec.get("kind") == "sets":
                    self.attr_sets = rec["data"]
                elif rec.get("kind") == "opts":
                    self.attr_opts[(rec["set"], rec["attr"])] = rec["opts"]
        except ValueError:
            pass
        self.market: dict = load_verified_matches(None, load_market(dirs))
        cm = load_json(CATEGORY_MAP_FILE, {}) or {}
        self.category_map: dict = cm.get("map", {})
        fl = load_json(ATTR_FILL_FILE, {}) or {}
        self.fills: dict = fl if isinstance(fl, dict) else {}
        cf = load_json(CAT_FILL_FILE, {}) or {}
        self.cat_fill: dict = cf if isinstance(cf, dict) else {}
        self._merged_opts: dict = {}
        self.estimates: dict = ee.load_table()                  # оцінки габаритів/ваги/країни (epicentr_estimates.json), лише там, де фактів нема
        leaf = load_dict_json("leaf_paths.json", [], dirs) or []
        self.leaf_title = {str(code): path.split(" > ")[-1] for path, code, deleted in leaf}

    def merged_opts(self, ac: str, base: list) -> list:
        """Опції атрибута `ac`: власний (обрізаний) список листка + опції цього ж атрибута з усіх листків (код значення один на текст:
        перевірено на дампі — 0 кодів з >1 текстом). Кеш по `ac`; базовий порядок зберігається першим."""
        got = self._merged_opts.get(ac)
        if got is None:
            seen = {o[0] for o in base}
            extra = []
            for (_leaf, a), lst in self.attr_opts.items():
                if a != ac:
                    continue
                for o in lst:
                    if o[0] not in seen:
                        seen.add(o[0])
                        extra.append(o)
            got = list(base) + extra
            self._merged_opts[ac] = got
        return got

    def ready(self) -> list[str]:
        miss = []
        if not self.brand:
            miss.append("pim_options.json (brand)")
        if not self.country:
            miss.append("pim_options.json (country)")
        if not self.category_map:
            miss.append("epicentr_category_map.json")
        if not self.attr_sets:
            miss.append("attr_sets.jsonl (обов'язкові атрибути категорій)")
        return miss


# ───────────────────────────── допоміжне ─────────────────────────────

def _cut(s: str, limit: int) -> str:
    s = re.sub(r"\s+", " ", (s or "")).strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > limit * 0.6 else cut).rstrip(" ,.;:-")


_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _cdata(s: str) -> str:
    return "<![CDATA[" + (s or "").replace("]]>", "]]]]><![CDATA[>") + "]]>"


# Мін. розширення фото Епіцентру: xmlfayl — 600×500, сторінка «вимоги до візуального контенту» — 500×500 (рекомендовано 1280×1280). Беремо
# суворіше: 600×500. Фото Toysi БЕЗ префікса enl_ (повний розмір) у виміряній вибірці (25.12.2026, 240 товарів) — 96 % ≥600×500 (переважно 1060–1200 px).
# EPICENTR_PHOTO_MIN=500x500 послаблює. Орієнтація не важлива (довша сторона / коротша).
def _parse_min(v: str):
    m = re.fullmatch(r"\s*(\d+)\s*[xх×]\s*(\d+)\s*", v or "")
    a, b = (int(m.group(1)), int(m.group(2))) if m else (500, 500)
    return max(a, b), min(a, b)


MIN_PHOTO_LONG, MIN_PHOTO_SHORT = _parse_min(os.environ.get("EPICENTR_PHOTO_MIN", "600x500"))


MAX_PHOTOS = 5          # Епіцентр приймає 1–10; більше за 5 не додаємо (кожне фото = ще запит перевірки розміру)
_ENL_RE = re.compile(r"/enl_(?=[^/]+$)")


def picture_urls(item: dict) -> list[str]:
    """Фото для Епіцентру: https-фото Toysi ПОВНОГО розміру — префікс `enl_` (500×500) знімаємо: без нього Toysi віддає 600–1200 px, і це те саме
    зображення (виміряно 25.12.2026: 60 пар «Prom-чисте» vs Toysi повне — різниця ≤3 рівнів сірого, без накладених написів/вотермарок; у ≈150 фото вибірки
    вотермарок не видно). Порядок Toysi зберігається (головне — перше), дублі й не-https відкинуто."""
    out: list[str] = []
    for x in item.get("pictures") or []:
        u = _ENL_RE.sub("/", str(x or "").strip(), count=1)
        if u.startswith("https://") and u not in out:
            out.append(u)
    return out[:MAX_PHOTOS]


def _image_size(data: bytes):
    """(w, h) з початку JPEG/PNG/WEBP/GIF; None, якщо не розпізнано."""
    import struct
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        return struct.unpack("<HH", data[6:10])
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        if data[12:16] == b"VP8X":
            return (int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1)
        if data[12:16] == b"VP8 " and len(data) >= 30:
            return struct.unpack("<HH", data[26:30])[0] & 0x3FFF, struct.unpack("<HH", data[26:30])[1] & 0x3FFF
        return None
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            m = data[i + 1]
            if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                i += 2
                continue
            if m == 0xFF:
                i += 1
                continue
            seg = struct.unpack(">H", data[i + 2:i + 4])[0]
            if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            i += 2 + seg
    return None


def photo_size_ok_dims(w: int, h: int) -> bool:
    return max(w, h) >= MIN_PHOTO_LONG and min(w, h) >= MIN_PHOTO_SHORT


PHOTO_CACHE_FILE = HERE / "epicentr_photo_size_cache.json"


def make_photo_checker(cache_file: Path = PHOTO_CACHE_FILE, workers: int = 12, timeout: float = 15.0):
    """checker(urls) -> {url: True|False|None}: True = розмір ≥ 600×500, False = менший, None = не вдалося перевірити (мережа/формат) — такі НЕ відсіюємо
    (збій перевірки ≠ погане фото), але лічимо у звіті. Результат кешується у файл (розмір фото за URL стабільний)."""
    import concurrent.futures as cf
    import requests
    try:
        cache = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}

    def one(url):
        try:
            r = requests.get(url, headers={"Range": "bytes=0-262143", "User-Agent": "Mozilla/5.0"}, timeout=timeout, stream=True)
            if r.status_code not in (200, 206):
                return None
            data = r.raw.read(262144, decode_content=True)
            r.close()
        except Exception:
            return None
        finally:
            try:
                r.close()
            except Exception:
                pass
        sz = _image_size(data)
        return None if not sz else [int(sz[0]), int(sz[1])]

    def check(urls):
        todo = [u for u in dict.fromkeys(urls) if u not in cache]
        if todo:
            with cf.ThreadPoolExecutor(max_workers=workers) as ex:
                for u, sz in zip(todo, ex.map(one, todo)):
                    if sz:
                        cache[u] = sz
            try:
                _write_atomic(cache_file, json.dumps(cache, ensure_ascii=False))
            except OSError:
                pass
        return {u: (photo_size_ok_dims(*cache[u]) if u in cache else None) for u in urls}
    return check


def _dim_params(item: dict) -> tuple[float, float, float] | None:
    """(довжина, ширина, висота) упаковки в ММ із структурованих параметрів Toysi («… в упаковці (см)»)."""
    vals = {}
    for k, v in item.get("params") or []:
        kl = (k or "").lower()
        if "в упаковці" not in kl:
            continue
        try:
            x = float(str(v).replace(",", ".")) * 10.0
        except ValueError:
            continue
        for key, name in (("l", "довжина"), ("w", "ширина"), ("h", "висота")):
            if kl.startswith(name):
                vals[key] = round(x, 1)
    if len(vals) == 3 and all(1.0 <= v <= 3000.0 for v in vals.values()):
        return vals["l"], vals["w"], vals["h"]
    return None


_NUM = r"(\d+(?:[.,]\d+)?)"
_NAME_BOX_RE = re.compile(r"(?i)(?<![\w])(?:кор(?![а-яіїєґa-z])\.?|короб(?:\.|(?![а-яіїєґa-z]))|коробц[іи]|коробк[аиуіое])[^\d\n]{0,8}" + _NUM + r"\s*[xх×*]\s*" + _NUM
                          + r"\s*[xх×*]\s*" + _NUM + r"(?:\s*([мm]{2}|[сc][мm])(?![а-яіїєґa-z]))?")


def dims_from_name(name: str) -> tuple[float, float, float] | None:
    """(Д, Ш, В) упаковки в ММ, коли в НАЗВІ Toysi явно вказано габарит КОРОБКИ: мітка «кор./короб./коробка/в коробці» + три числа через х/x/×/*
    («…в коробці 54х25.5х7 см», «кор.64*5*24»). Без мітки — не беремо (напр. «дошка 18х12.5 см» — розмір виробу, не коробки). Одиниця: мм/mm якщо
    вказано, інакше см; без одиниці й з числом >120 — неоднозначно, пропускаємо. Це ФАКТ із картки: пріоритет над груповою оцінкою."""
    m = _NAME_BOX_RE.search(name or "")
    if not m:
        return None
    try:
        v = [float(m.group(i).replace(",", ".")) for i in (1, 2, 3)]
    except ValueError:
        return None
    unit = (m.group(4) or "").lower()
    if len(unit) == 2 and unit[0] in "мm":                               # «мм»/«mm»/«mм» (латиниця+кирилиця) — міліметри; «см»/«cm»/«cм» — сантиметри
        mm = v
    else:
        if not unit and max(v) > 120:
            return None
        mm = [x * 10.0 for x in v]
    if not all(1.0 <= x <= 3000.0 for x in mm):
        return None
    return round(mm[0], 1), round(mm[1], 1), round(mm[2], 1)


def build_description(name: str, desc_html: str, specs: dict, lang: str, fallback_name: str = "") -> str:
    """HTML опису для <description>: лише текстові абзаци <p> (правила Епіцентру 25.12.2026: ≤1000 символів тексту, без «!»/контактів/оплати/доставки,
    назва ≤1 раз, БЕЗ переліку характеристик — він дублював би атрибути). Порожній після очистки -> одна назва. specs/lang лишені для сумісності."""
    paras = et.clean_description_text(dp.free_text(desc_html), name)
    html = "".join(f"<p>{escape(p)}</p>" for p in paras) or f"<p>{escape(fallback_name or name)}</p>"
    return html[:DESC_MAX]


# ───────────────── обов'язкові характеристики категорії (не системні) ─────────────────
# Епіцентр вимагає в кожній категорії власні обов'язкові характеристики (вік, стать, колір, матеріал, тематика…). Заповнюємо ЛИШЕ те,
# що прямо сказано в даних постачальника (блок характеристик опису / назва) і що ТОЧНО збігається зі значенням довідника категорії.
# Не вгадуємо вік/стать за назвою чи фото. Не заповнили обов'язкову — товар у фід не йде (причина missing_attr:<код>).
_COLOR_BASE = {"різнобарв'я": "різнокольоровий", "різнобарвний": "різнокольоровий", "різнокольоровий": "різнокольоровий",
               "срібний": "срібло", "золотий": "золото", "сріблястий": "срібло", "золотистий": "золото"}


_GENERIC_COLORS = frozenset({"різнобарв'я", "різнобарвний", "різнокольоровий"})


def _norm_opt(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("&#039;", "'").replace("’", "'").replace("ʼ", "'")).strip().lower()


def _find_option(opts: list, wanted: str):
    w = _norm_opt(wanted)
    if not w:
        return None
    for code, ua, ru in opts:
        if _norm_opt(ua) == w or _norm_opt(ru) == w:
            return code, ua
    return None


def _age_years(item: dict, specs: dict, free: str = ""):
    """Мінімальний вік у роках ТІЛЬКИ з прямого вказання: «Вік: 3 роки» у блоці характеристик, «від N років»/«N+» у назві або
    «для дітей від N років» у вільному описі. Вік за видом товару не вгадуємо."""
    cands = []
    m = re.search(r"(?<!\d)(\d{1,2})\s*(?:рок|рік|р\b)", (specs.get("age") or "").lower())
    if m:
        cands.append(m.group(1))
    name = (item.get("name") or "").lower()
    m = re.search(r"від\s+(\d{1,2})\s*(?:\+|рок|рік|р\.|р\b)", name) or re.search(r"(?<![\d.,])(\d{1,2})\+(?!\d)", name)
    if m:
        cands.append(m.group(1))
    low = (free or "").lower()
    for m in re.finditer(r"(?:від|старш\w*(?:\s+за)?|віком\s+від)\s+(\d{1,2})(?:\s*-?\s*(?:х|ти))?\s*(?:рок|рік|р\b)", low):
        if re.search(r"діт|малюк|вік|рекоменд|користувач|гравц|юних", low[max(0, m.start() - 60):m.start() + 12]):
            cands.append(m.group(1))
            break
    for c in cands:
        n = int(c)
        if 1 <= n <= 17:
            return n
    return None


# Вік за КЛАСОМ товару (лише коли прямого факту нема): дрібні деталі/пластилін/мозаїка/пазли/конструктори/творчі набори — не молодше «від 3 років»
# (за звичним маркуванням іграшок з дрібними деталями). Консервативно: нижче 3 не ставимо ніколи. Клас змішаний (м'які іграшки, ляльки, малюки,
# ігрові набори, фігурки, машинки, електронні) — не ставимо: товар лишається missing_attr.
_CLASS_MIN_AGE = {"772": 3, "776": 3, "860": 3, "858": 3, "862": 3, "859": 3, "8717": 3}
_BABY_HINT = re.compile(r"\bперш\w*|\bmaxi\b|\bjumbo\b|велик\w*\s+(?:деталей|деталі|блок\w*|елемент\w*|цегл\w*|кубик\w*)|\bдо\s+\d+\s*(?:р\b|рок|років)|\b[2-4]\s*[-–]\s*[2-4]\s*(?:ел|шт|дет)\w*|для\s+маленьких|місяц|\bмісяц|народжен|немовл|малюк|найменш|\b0\s*\+|\b[0-2]\s*[-–]\s*[0-3]\s*(?:р|рок|років)|\b[01]\s*\+|від\s+[01]\s*(?:р|рок|рік|років)|1[,.]5\s*(?:р|рок|років)|toddler|baby\b|дошкільн\w*\s+вік\w*\s+до", re.I)
_NEUTRAL_GENDER_LEAVES = {"231", "4879", "8717"}                            # дитячі книги, шкільні зошити, розмальовки: стать не ознака товару


def _class_age_years(code: str, name: str, free: str):
    """Мінімальний вік за класом товару (див. _CLASS_MIN_AGE); None, коли клас змішаний або текст натякає на малюків/місяці."""
    n = _CLASS_MIN_AGE.get(code)
    if n is None or _BABY_HINT.search((name or "") + " " + (free or "")):
        return None
    return n


def _pack(found, multi):
    """[(код, назва), ...] -> (valuecode, текст) для <param>; multiselect — через кому."""
    if not found:
        return None
    return (",".join(c for c, _ in found), ", ".join(n for _, n in found)) if multi else found[0]


_B = r"(?<![а-яіїєґ'])"                                                  # початок слова (кирилиця)
_MUSIC_YES = re.compile(
    _B + r"(?:муз\.|музичн\w*\s+(?:іграшк|кнопк|скарбнич|шкатулк|модул|мобіл|карусел|піаніно|мелоді|супровід|ефект|функці)"
    r"|мелодії|мелодію|мелодіями|мелодій(?![нй])|пісеньк\w*|починає\s+співати|пісні,\s*вірші"
    r"|(?:грає|грають|відтворю\w*)\s+(?:\w+\s+){0,2}(?:мелоді\w*|пісн\w*|пісен\w*|музик\w*)"
    r"|співає|співають|заспіває|озвучен\w*|озвучк\w*|звуков\w*\s+ефект\w*|зі\s+звук\w*|із\s+звук\w*|зі\s+звуков\w*"
    r"|кнопк\w*\s+з\s+нотою|караоке|мікрофон)")
_MUSIC_NO = re.compile(r"без\s+(?:музик|звук|муз)")


def _pick_music(opts: list, text: str, name: str = ""):
    """Атрибут «Музичний супровід» (так/ні): «з музичним супроводом» — коли в назві/описі є ознаки звуку/музики (музичн, звук, мелод, пісн,
    співає, грає, озвучен…) і нема «без звуку/музики»; інакше «без музичного супроводу». Опції шукаємо за текстом («з музичним»/«без музичного»)."""
    t = _norm_opt(text)
    yes = (bool(_MUSIC_YES.search(t)) or bool(re.search(_B + r"музичн", _norm_opt(name)))) and not _MUSIC_NO.search(t)   # «музична/музичний» в НАЗВІ = іграшка грає
    for oc, ua, _ru in opts:
        u = _norm_opt(ua)
        if (yes and u.startswith("з музичн")) or (not yes and u.startswith("без музичн")):
            return [(oc, ua)]
    return None


_HEIGHT_LEAVES = {"775", "773", "779", "781"}      # М'які іграшки, Ляльки, Ігрові фігурки, Пупси: «Висота» = висота самої іграшки (см)
_H_CM = re.compile(r"(?<![\d.,])(\d{1,3}(?:[.,]\d)?)\s*(?:см|cm)\b", re.I)
_H_DESC = re.compile(r"висот\w*([^\d\n]{0,20})(\d{1,3}(?:[.,]\d)?)\s*(?:см|cm)\b", re.I)
_H_BAD_CTX = re.compile(r"довжин|короб|пакуван|упаков|будин|pods|блок|одяг|діаметр|ширин|підстав|шарф|хвіст|\d\s*(?:см|cm)?\s*[хx×*]\s*$|\d\s*[-–—]\s*$", re.I)


def _toy_height_cm(name: str, free: str) -> float | None:
    """Висота іграшки (см) лише з ЯВНОГО факту: єдине число «N см» у назві; інакше єдине «висота … N см» в описі. Число відкидається, коли
    воно частина ланцюжка розмірів («24*6*33 см», «25 х 30 см» — це габарит коробки/виробу), діапазону («7-8 см»), або поряд слова про
    довжину/коробку/упаковку/будинок/одяг/діаметр тощо (довжина шарфа, висота будиночка). Кілька різних чисел або нема — None
    (не вигадуємо). Межі 3–150 см."""
    for text, rx in ((name or "", _H_CM), (free or "", _H_DESC)):
        vals = set()
        for m in rx.finditer(text):
            num = m.group(m.lastindex)
            ctx = text[max(0, m.start(m.lastindex) - 28):m.start(m.lastindex)]
            if rx is _H_DESC:
                pre = re.split(r"[.!?;]\s", text[max(0, m.start() - 60):m.start()])[-1]            # лише поточне речення перед «висота»
                ctx = pre + " " + m.group(1)                                                       # + проміжок між «висота» і числом
                if re.search(r"висот\w*\s+(?:та|і|й|,)\s", m.group(0), re.I) or re.search(r"для\s+лял\w*[^.]{0,25}$", pre, re.I):
                    continue                                                  # «у висоту та 90 см у ширину»; «для ляльок (Baby born) висотою 43 см»
            if _H_BAD_CTX.search(ctx) or (rx is _H_CM and re.match(r"\s*(?:набір\s+)?(?:одяг|аксесуар)|.*\b(?:одяг|вбранн)\w*\s+для\s+лял", text, re.I)):
                continue                                                  # «Набір одягу для ляльки … (43 см)» — 43 це розмір ляльки
            if re.match(r"\s*(?:[хx×*]\s*\d|[-–—]\s*\d)", text[m.end(m.lastindex):m.end(m.lastindex) + 6]) \
                    or re.match(r"\s*(?:[хx×*]\s*\d)", text[m.end():m.end() + 6]):
                continue                                                  # число — початок ланцюжка/діапазону («15 см х 20 см»)
            vals.add(float(num.replace(",", ".")))
        if len(vals) == 1:
            h = vals.pop()
            return h if 3 <= h <= 150 else None
    return None


def _pick_size_class(opts: list, h: float):
    """Опція «Габарити» за висотою (ціла частина, см): «до N см», «від A до B см», «від N см і більше»."""
    hi = int(h)
    for oc, ua, _ru in opts:
        u = _norm_opt(ua)
        m = re.fullmatch(r"до (\d+) см", u)
        if m and hi <= int(m.group(1)):
            return [(oc, ua)]
        m = re.fullmatch(r"від (\d+) до (\d+) см", u)
        if m and int(m.group(1)) <= hi <= int(m.group(2)):
            return [(oc, ua)]
        m = re.fullmatch(r"від (\d+) см і більше", u)
        if m and hi >= int(m.group(1)):
            return [(oc, ua)]
    return None


# «Колір виробника» (78) = «різнокольоровий» для багатоколірних наборів листків 858 (ліплення) і 862 (рукоділля). Два рівні, обидва консервативні:
#  факт  — у назві/описі прямо сказано кольорів ≥2 («18 кол.», «6 кольорів», «кольорові», «різнокольорові», «мультиколор»);
#  клас  — набір пластиліну/«тіста» для ліплення (багатоколірний за природою), у назві й характеристиках НЕМАЄ жодного конкретного кольору
#          і нема слів аксесуар/інструмент/дошка/сортер/форма/брелок. Одноколірні класи (глина, кінетичний пісок, слайм) — не ставимо.
_MULTICOLOUR_LEAVES = {"858", "862"}
_MC_FACT = re.compile(r"\bр[іi]знокольор\w*|\bр[іi]знобарв\w*|\bмультиколор\w*|\bкольорові\b|\b(?:[2-9]|[1-9]\d)\s*(?:кольор\w*|кол\b)", re.I)
_MC_CLASS = re.compile(r"пластилін\w*|\bтісто\b|\bтісто[- ]пластилін|\bu?[ʼ']?do\s+clay\b|\bюдо\b", re.I)
_MC_NOT = re.compile(r"брелок|брелк\w*|аксесуар\w*|інструмент\w*|дошк\w*|сортер\w*|\bформ\w*|стек\w*|\bскалк\w*", re.I)
_MC_SINGLE = re.compile(r"\b1\s*(?:колір|кольор\w*|кол\b)|одноколір\w*|моноколір\w*|\bодин\s+колір", re.I)
_ONE_COLOUR = re.compile(r"\b(?:червон|син|зелен|жовт|біл|чорн|рожев|фіолет|оранж|помаранч|сір|коричнев|бежев|золот|срібн|блакитн|теракот|голуб|бірюз|лілов|малинов|салатов|персиков|м'ятн|лимонн|жовтогар)\w*", re.I)


def _multicolour_kind(code: str, name: str, free: str, specs: dict):
    """'fact' / 'class' / None. Конкретний колір у характеристиках (крім «різнокольоровий») або в назві — завжди None."""
    if code not in _MULTICOLOUR_LEAVES:
        return None
    col = _norm_opt(specs.get("color") or "")
    if col and col not in _GENERIC_COLORS:
        return None
    if _MC_FACT.search(name) or (col in _GENERIC_COLORS) or _MC_FACT.search(free or ""):
        return "fact"
    if _ONE_COLOUR.search(name) or _MC_NOT.search(name) or _MC_SINGLE.search(name):
        return None
    return "class" if _MC_CLASS.search(name) else None


def _multicolour_option(code: str, name: str, free: str, specs: dict, opts: list):
    return _find_option(opts, "різнокольоровий") if _multicolour_kind(code, name, free, specs) else None


def _base_colour_option(d, code: str, opts: list, fills: dict):
    """Опція «Колір виробника» (78) з тим самим текстом, що й експертно обраний «Базовий колір» (12097) цього листка; інакше None."""
    w = fills.get("12097")
    w = str(w[0] if isinstance(w, list) and w else w)
    base = {oc: ua for oc, ua, _ru in (d.attr_opts.get((code, "12097")) or [])}.get(w)
    return _find_option(opts, base) if base else None


def _base_colour_for_78(d, code: str, opts: list, specs: dict, name: str):
    """«Колір виробника» (78) без експертного fills: колір спершу визначається по короткому довіднику «Базового кольору» (12097) цього листка
    (колір з характеристик, потім з назви), і лише його текст шукається серед опцій 78 — щоб не брати префіксні збіги-«синоніми»
    («корида», «чорнильний»). Нема 12097 у листку або колір не визначено — None (далі діє звичайна логіка)."""
    base_opts = d.attr_opts.get((code, "12097")) or []
    if not base_opts:
        return None
    col = _norm_opt(specs.get("color") or "")
    picked = []
    if col:
        one = _find_option(base_opts, col) or (_find_option(base_opts, _COLOR_BASE[col]) if col in _COLOR_BASE else None)
        picked = [one] if one else (ea.match_options(base_opts, col, False) or [])
    by_name = ea.match_options(base_opts, name, False)
    if by_name and (not picked or col in _GENERIC_COLORS):
        picked = by_name
    if len(picked) != 1:
        return None
    return _find_option(opts, picked[0][1])


def fill_required_attrs(code: str, item: dict, specs: dict, d: "Dicts", fills: dict | None = None, missing_out: list | None = None,
                        invented: list | None = None):
    """Повертає (список (paramcode, назва_атрибута, код_значення, текст_значення), None) або (None, 'missing_attr:<код>').
    Лише обов'язкові несистемні характеристики select/multiselect із довідника; значення — з даних постачальника, а коли явного значення нема —
    з експертного файлу `fills` ({код_атрибута: valuecode | [valuecode…]}, див. epicentr_attr_fill.json); кожен valuecode мусить бути в довіднику
    категорії (інакше ігнорується). missing_out (список) — режим збору: замість раннього виходу додає сюди кожен незаповнений атрибут.
    invented (список) — сюди додаються (код, текст, спосіб) для запасних значень (epicentr_invent: рішення власника 27.12.2026); None або EPICENTR_INVENT=0 — запасних значень нема."""
    out = []
    use_inv = invented is not None and ei.enabled()
    inv_table = (getattr(d, "invent_table", None) or {}) if use_inv else {}
    name = item.get("name") or ""
    free = dp.free_text(item.get("description") or "")
    raw_desc = ei.plain(item.get("description")) if use_inv else ""      # опис разом з блоком характеристик — для пошуку вікових/кольорових/розмірних маркерів перед запасним значенням
    for a in (d.attr_sets.get(code) or {}).get("attrs") or []:
        if not a.get("req") or a.get("sys"):
            continue
        ac, title, typ = a["code"], a.get("title") or "", a.get("type")
        opts = d.attr_opts.get((code, ac))
        if ac == "110" and typ == "float" and not opts and code in _HEIGHT_LEAVES:          # висота іграшки з назви/опису (явний факт)
            h = _toy_height_cm(name, free)
            if h is not None:
                out.append((ac, title, None, f"{int(h) if h == int(h) else h:.10g}"))
                continue
        if typ in ("float", "int") and not opts and fills and fills.get(ac) not in (None, "", []):     # число з експертного файлу (лише явно вказане в тексті)
            try:
                num = float(str(fills[ac]).replace(",", "."))
            except ValueError:
                num = None
            if num is not None and 0 < num < 1e7 and math.isfinite(num):
                out.append((ac, title, None, f"{int(num) if typ == 'int' or num == int(num) else num:.10g}"))
                continue
        if not opts or typ not in ("select", "multiselect"):
            if use_inv and not opts and typ in ("float", "int", "text"):
                if typ == "text":
                    got = ei.pick_text(title, name)
                    val = got and got[0]
                else:
                    got = ei.pick_number(title, ac, code, inv_table, name + " " + free)
                    val = got and (f"{int(got[0])}" if (typ == "int" or got[0] == int(got[0])) else f"{got[0]:.10g}")
                if got:
                    out.append((ac, title, None, val))
                    invented.append((ac, val, got[1]))
                    continue
            if missing_out is not None:
                missing_out.append(a)
                continue
            return None, "missing_attr:" + ac
        multi = typ == "multiselect"
        t = ea.norm(title)
        if len(opts) >= _OPTS_CAP and t.startswith(("колір", "базовий колір")):
            opts = d.merged_opts(ac, opts)     # довідник цього листка обрізано ліміту краулера (перші N опцій без звичайних кольорів) — додаємо опції того ж атрибута з інших листків
        found = None
        if ac == "2289" or t.startswith("вік дитини"):                          # Вік дитини («від N років»)
            n = _age_years(item, specs, free)
            if n is None and not (fills and fills.get(ac)):                    # порядок: факт → експертні fills → клас (клас НЕ затирає експерта)
                n = _class_age_years(code, name, free)                          # факту й експерта нема — консервативно за класом (≥3 років), див. _CLASS_MIN_AGE
            if n is not None:
                for oc, ua, ru in opts:
                    m = re.match(r"від\s+(\d+)\s+(?:рок|рік|роки|років|року)", _norm_opt(ua))    # лише РОКИ: «від 3 місяців» ≠ «від 3 років»
                    if m and int(m.group(1)) == n:
                        found = [(oc, ua)]
                        break
        elif t.startswith("вікові рекомендації"):                               # «3+»
            n = _age_years(item, specs, free)
            if n is not None:
                found = [(oc, ua) for oc, ua, ru in opts if _norm_opt(ua) == f"{n}+"][:1] or None
        elif t.startswith("стать"):
            found = ea.pick_gender(opts, name + " " + free)
            if not found and multi and code in _NEUTRAL_GENDER_LEAVES and not (fills and fills.get(ac)):   # клас без статі й без унісекс-опції: обидві опції; експертні fills мають пріоритет
                found = ea.pick_gender_neutral(opts, name + " " + free)
        elif t == "мова":
            found = ea.pick_language(opts, name + " " + free)
        elif ac == "78" and fills and fills.get("12097") and _base_colour_option(d, code, opts, fills):
            found = [_base_colour_option(d, code, opts, fills)]                    # «Колір виробника» = обраний «Базовий колір» (не збіг за префіксом із назви)
        elif ac == "78" and (bc := _base_colour_for_78(d, code, opts, specs, name)):
            found = [bc]               # без експерта: колір через довідник 12097, не префіксний збіг
        elif t.startswith(("колір", "базовий колір")):
            col = _norm_opt(specs.get("color") or "")
            if col:
                one = _find_option(opts, col) or (_find_option(opts, _COLOR_BASE[col]) if col in _COLOR_BASE else None)
                found = [one] if one else ea.match_options(opts, col, multi)
            by_name = ea.match_options(opts, name, multi)
            if by_name and (not found or col in _GENERIC_COLORS):      # конкретний колір у назві сильніший за «різнобарв'я» з опису
                found = by_name
            if not found and ac == "78" and not (fills and fills.get(ac)):     # без факту кольору й без експерта — багатоколірний набір (факт/клас), див. _multicolour_kind
                mc = _multicolour_option(code, name, free, specs, opts)
                found = [mc] if mc else None
        elif t.startswith("габарити") and code in _HEIGHT_LEAVES:                 # клас розміру за висотою іграшки (див. _toy_height_cm)
            h = _toy_height_cm(name, free)
            found = _pick_size_class(opts, h) if h is not None else None
        elif t.startswith("музичний супровід"):                                 # так/ні за ознаками звуку в назві/описі (рішення власника 26.12.2026)
            found = _pick_music(opts, name + " " + free, name)
        elif t.startswith("матеріал"):
            mat = specs.get("material") or ""
            found = ([_find_option(opts, mat)] if _find_option(opts, mat) else None) or ea.match_options(opts, mat, multi) \
                or ea.match_options(opts, name, multi)
        else:                                                                   # тип/вид/тематика… — збіг із назвою, потім з описом
            found = ea.match_options(opts, name, multi) or ea.match_options(opts, free, multi)
        packed = _pack(found, multi)
        if not packed and fills and fills.get(ac) not in (None, "", []):
            want = fills[ac] if isinstance(fills[ac], list) else [fills[ac]]
            by_code = {oc: ua for oc, ua, _ru in opts}
            exp = [(w, by_code[w]) for w in dict.fromkeys(str(x) for x in want) if w in by_code]
            if exp and (multi or len(exp) == 1):
                packed = _pack(exp, multi)
        if not packed and use_inv:
            fb = None
            if ac == "2289" or t.startswith(("вік дитини", "вікові рекомендації")):
                ag = ei.pick_age(opts, name + " " + free + " " + raw_desc + " " + (specs.get("age") or ""), _age_years(item, specs, free))
                fb = (ag, "age_min") if ag else None
            else:
                colour_text = name + " " + free + " " + raw_desc + " " + (specs.get("color") or "")
                fb = ei.pick_select(opts, title, ac, code, name + " " + free + " " + (d.attr_sets.get(code) or {}).get("title", ""), inv_table, multi,
                                    bool(_ONE_COLOUR.search(_norm_opt(colour_text))) or ei.has_colour_word(colour_text))
            if fb and fb[0]:
                packed = _pack(fb[0], multi)
                if packed:
                    invented.append((ac, packed[1], fb[1]))
        if not packed:
            if missing_out is not None:
                missing_out.append(a)
                continue
            return None, "missing_attr:" + ac
        out.append((ac, title, packed[0], packed[1]))
    return out, None


# ───────────────────────────── головний цикл ─────────────────────────────

def classify(item: dict, ru_item: dict | None, d: Dicts, cost_fn, today=None) -> tuple[str, dict | None]:
    """Повертає (причина_відсіву або 'ok', дані_для_фіду). Єдина точка рішень «чи йде товар у фід»."""
    from forbidden_products import is_forbidden          # відкладений імпорт: тут політика «що не продаємо»
    from stock_policy import sellable

    pid = str(item.get("id") or "")
    if not pid or len(pid) > OFFER_ID_MAX or not re.fullmatch(r"[A-Za-z0-9]+", pid):
        return "bad_offer_id", None
    if is_forbidden(item):
        return "forbidden_product", None
    if not sellable(item.get("stock")):
        return "not_sellable_stock", None
    from generate_prom_feed import is_clearance_item
    if is_clearance_item(item.get("name") or "", item.get("category_name") or "", str(item.get("category_id") or "")):
        return "clearance", None                                         # уцінені одиничні позиції на Епіцентр не викладаємо (рішення 14.12)
    from generate_google_feed import is_adult_product, is_weapon_replica
    from trademark_filter import is_uno_trademark_blocked
    if is_adult_product(item.get("name") or ""):
        return "adult_18plus", None                                      # 18+ — окремий порядок (рішення власника 06.12), на маркетплейс не йде
    if is_weapon_replica(pid, item.get("name") or ""):
        return "weapon_replica", None
    vendor = (item.get("vendor") or "").strip()
    if is_uno_trademark_blocked(item.get("name") or "", vendor):
        return "trademark_uno", None                                     # претензія Mattel: ті самі правила, що в Rozetka/Google
    if not vendor:
        return "no_vendor", None
    if is_stop_brand(vendor) or has_stop_brand_in_name(item.get("name") or ""):
        return "stop_brand", None
    if is_pyrotechnics(item):
        return "pyrotechnics", None
    cat, why_cat = category_for(item, d)
    if why_cat:
        return why_cat, None
    if is_weapon_hold(item, cat):
        return "weapon_category_pending", None
    pics = picture_urls(item)
    if not pics:
        return "no_picture", None
    try:
        cost = cost_fn(item)
    except (ValueError, TypeError):
        return "bad_cost", None
    if not cost or cost <= 0 or cost < MIN_SUPPLIER_PRICE:
        return "bad_cost", None

    ua_specs = dp.parse_specs(item.get("description") or "")
    ru_specs = dp.parse_specs((ru_item or {}).get("description") or "")
    country = (item.get("country") or ua_specs.get("country") or ru_specs.get("country") or "").strip()
    if is_banned_country(country):
        return "banned_country", None
    brand = lookup_brand(d, vendor)
    if not brand:
        return "brand_not_in_epicentr", None
    est_country = False
    if not country:                                                      # країни в картці нема -> країна бренду, лише якщо всі факти бренду одностайні
        country = ee.estimate_country(getattr(d, "estimates", None) or {}, vendor) or ""
        est_country = bool(country)
        if is_banned_country(country):
            return "banned_country", None
    country_dflt = ""
    if not country:                                                      # країни нема й одностайної за брендом нема: найчастіша за фактами бренду, а без фактів — Китай (рішення власника 27.12.2026 + аудит #3039)
        country, country_dflt = ei.country_default(getattr(d, "vendor_countries", None), vendor)
        country = country or ""
        if is_banned_country(country):                                   # лідер за фактами бренду — заборонена країна: товар не йде (як з явною країною картки)
            return "banned_country", None
    c_ent = d.country.get(country.lower()) if country else None
    if not c_ent:
        return ("no_country" if not country else "country_not_in_epicentr"), None
    dims = _dim_params(item) or ua_specs.get("dims_mm") or ru_specs.get("dims_mm")
    dims_name = False
    if not dims:                                                         # габарит коробки з назви (явна мітка) — факт, пріоритет над оцінкою групи
        dims = dims_from_name(item.get("name") or "") or dims_from_name((ru_item or {}).get("name") or "")
        dims_name = bool(dims)
    weight = ua_specs.get("weight_g") if ua_specs.get("weight_kind") != "nopack" else None
    if weight is None:
        weight = ru_specs.get("weight_g") if ru_specs.get("weight_kind") != "nopack" else None
    if weight is None:
        weight = ua_specs.get("weight_g") or ru_specs.get("weight_g")     # «без упаковки» — лише якщо іншої нема
    est = ee.estimate_pack(getattr(d, "estimates", None) or {}, item.get("category_id"), vendor, cat["code"], dims, weight)
    if est is None:                                                      # фактів нема, оцінити нема за чим (група замала)
        return ("no_dimensions" if not dims else "no_weight"), None
    dims, weight = est["dims"], est["weight"]                            # факти не перезаписуються (див. estimate_pack); лише добудова відсутнього

    invented: list = []                                                   # запасні значення (код, текст, спосіб) — окремо від фактів, див. epicentr_invent
    attrs, miss = fill_required_attrs(cat["code"], item, ua_specs, d, fills=((getattr(d, "fills", None) or {}).get(pid) or None), invented=invented)
    if miss:
        return miss, None
    free_txt = dp.free_text(item.get("description") or "")
    est_age = any(a[0] in ("2289", "2037") for a in attrs) and _age_years(item, ua_specs, free_txt) is None      # вік НЕ з прямого факту (клас або експертні fills)
    pid_fills = (getattr(d, "fills", None) or {}).get(pid) or {}
    est_age_class = any(a[0] == "2289" for a in attrs) and _age_years(item, ua_specs, free_txt) is None and not pid_fills.get("2289")   # саме за класом
    est_color = any(a[0] == "78" and _norm_opt(a[3]) == "різнокольоровий" for a in attrs) and _multicolour_kind(cat["code"], item.get("name") or "", free_txt, ua_specs) == "class" and not pid_fills.get("78")   # колір за КЛАСОМ набору, не з факту й не від експерта
    est_gender = any(a[0] == "2469" for a in attrs) and not ea.gender_explicit((item.get("name") or "") + " " + free_txt)   # стать — «унісекс»/за видом, а не за прямим словом
    comp = ep.competitor_usable(d.market.get(pid), today)
    pr = ep.decide_price(cost, cat["code"], comp)
    if pr["category"] == "floor" and ep.FLOOR_BELOW_COMPETITOR == "skip":
        return "below_floor", None                                       # «конкурент −3» нижче підлоги: не викладаємо (політика, див. epicentr_pricing)
    if pr["category"] == "no_competitor" and ep.NO_COMPETITOR == "skip":
        return "no_competitor", None
    if not et.normalize_name(item.get("name") or "", brand[1], pid, "ua"):
        return "no_name", None
    return "ok", {"item": item, "ru_item": ru_item, "cat": cat, "pics": pics, "cost": cost, "brand": brand, "country": c_ent,
                  "dims": dims, "weight": weight, "price": pr, "attrs": attrs, "ua_specs": ua_specs, "ru_specs": ru_specs,
                  "invented": invented, "country_default": country_dflt,
                  "estimated": {"dims": est["est_dims"], "weight": est["est_weight"], "country": est_country, "rule": est["rule"], "age": est_age, "age_class": est_age_class, "color": est_color, "gender": est_gender},
                  "dims_from_name": dims_name}


def render_offer(rec: dict, d: Dicts, hold: bool = False) -> str:
    """hold=True — «структурний» імпорт: картка створюється, але НЕ в наявності (ціни на вітрину йдуть окремим кроком)."""
    item, ru_item, cat = rec["item"], rec["ru_item"], rec["cat"]
    code = cat["code"]
    title = d.leaf_title.get(code) or cat.get("name") or code
    pid = str(item["id"])
    bname = rec["brand"][1]
    name_ua = et.normalize_name(item.get("name") or "", bname, pid, "ua")
    name_ru = et.normalize_name((ru_item or {}).get("name") or "", bname, pid, "ru") if ru_item else ""
    plain_ua = et.normalize_name(item.get("name") or "", bname, "", "ua")
    plain_ru = et.normalize_name((ru_item or {}).get("name") or "", bname, "", "ru") if ru_item else ""
    L, W, H = rec["dims"]
    lines = [f'<offer id={quoteattr(str(item["id"]))} available="{"false" if hold else "true"}">',
             f'<price>{rec["price"]["price"]:.2f}</price>',
             f"<availability>{'out_of_stock' if hold else 'in_stock'}</availability>",
             f'<category code="{escape(code)}">{escape(title)}</category>',
             f'<picture>{escape(", ".join(rec["pics"]))}</picture>']
    if name_ru:
        lines.append(f'<name lang="ru">{escape(name_ru)}</name>')
    lines.append(f'<name lang="ua">{escape(name_ua)}</name>')
    if ru_item and (ru_item.get("description") or name_ru):
        lines.append(f'<description lang="ru">{_cdata(build_description((ru_item or {}).get("name") or "", ru_item.get("description") or "", rec["ru_specs"], "ru", plain_ru))}</description>')
    lines.append(f'<description lang="ua">{_cdata(build_description(item.get("name") or "", item.get("description") or "", rec["ua_specs"], "ua", plain_ua))}</description>')
    lines.append(f'<attribute_set code="{escape(code)}">{escape(title)}</attribute_set>')
    lines.append(f'<param paramcode="measure" name="Міра виміру" valuecode="{d.measure_pcs[0]}">{escape(d.measure_pcs[1])}</param>')
    lines.append('<param paramcode="ratio" name="Мінімальна кратність товару"><![CDATA[1]]></param>')
    cc, cname = rec["country"]
    lines.append(f'<param paramcode="country_of_origin" name="Країна-виробник" valuecode="{escape(cc)}">{escape(cname)}</param>')
    bc, bname = rec["brand"]
    lines.append(f'<param paramcode="brand" name="Бренд" valuecode="{escape(bc)}">{escape(bname)}</param>')
    for pc, nm, val in (("width", "Ширина", W), ("height", "Висота", H), ("length", "Глибина", L), ("weight", "Вага", rec["weight"])):
        lines.append(f'<param paramcode="{pc}" name="{nm}"><![CDATA[{val:g}]]></param>')
    for ac, atitle, vcode, vtext in rec["attrs"]:
        if vcode is None:                                                  # числовий атрибут (float/int): без valuecode, значення в CDATA
            lines.append(f'<param paramcode="{escape(ac)}" name={quoteattr(atitle)}><![CDATA[{vtext}]]></param>')
        else:
            lines.append(f'<param paramcode="{escape(ac)}" name={quoteattr(atitle)} valuecode="{escape(vcode)}">{escape(vtext)}</param>')
    bar = re.sub(r"\D", "", str(item.get("barcode") or ""))
    if bar:
        lines.append(f'<param paramcode="barcodes" name="Штрих код"><![CDATA[{bar}]]></param>')
    lines.append("</offer>")
    return _CTRL_RE.sub("", "\n".join(lines))                           # керуючі символи роблять XML невалідним -> гейт заблокував би весь фід


def render_update_offer(rec: dict, hold: bool = False) -> str:
    """Скорочений запис для автооновлення (avtoonovlennya): offer id (= Артикул) + available + price + availability."""
    pid = quoteattr(str(rec["item"]["id"]))
    av = "false" if hold else "true"
    st = "out_of_stock" if hold else "in_stock"
    return f'<offer id={pid} available="{av}"><price>{rec["price"]["price"]:.2f}</price><availability>{st}</availability></offer>'


def kyiv_stamp() -> str:
    """Час генерації за Києвом (а не за поясом сервера: VPS у UTC) у форматі Епіцентру «рік-місяць-день години:хвилини»."""
    from datetime import timedelta, timezone
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo("Europe/Kyiv"))
    except Exception:                                                        # нема tzdata (Windows без пакета) -> UTC+2 (зима)
        now = datetime.now(timezone(timedelta(hours=2)))
    return now.strftime("%Y-%m-%d %H:%M")


def build_feed_ex(catalog_ua: dict, catalog_ru: dict, d: Dicts, cost_fn, limit: int | None = None, today=None,
                  hold: bool = False, photo_checker=None):
    """Повертає (повний_xml, xml_автооновлення, report). catalog_*: {id: item}. Без побічних ефектів."""
    reasons: Counter = Counter()
    pcat: Counter = Counter()
    if ei.enabled() and getattr(d, "vendor_countries", None) is None:         # факти країн за брендами з усього каталогу — охорона «Китай за замовч.» (epicentr_invent.country_default)
        d.vendor_countries = ei.vendor_countries_of(catalog_ua, catalog_ru, dp.parse_specs,
                                                    norm=lambda c: (d.country.get(c.strip().lower()) or (None, c))[1])      # «Украина»/«Україна» -> одна назва за довідником країн
    offers, upd = [], []
    n_seen = 0
    recs = []
    for pid, item in catalog_ua.items():
        n_seen += 1
        why, rec = classify(item, catalog_ru.get(pid), d, cost_fn, today)
        reasons[why] += 1
        if why != "ok":
            continue
        recs.append(rec)
        if limit and len(recs) >= limit:
            break
    unchecked = 0
    photo_promoted = 0
    if photo_checker and recs:                                               # мін. розмір фото (кеш за URL; збій перевірки не відсіює)
        verdict = photo_checker([u for r in recs for u in r["pics"]])
        keep = []
        for r in recs:
            if verdict.get(r["pics"][0]) is False:                           # головне фото замале: головним стає ПЕРШЕ придатне (≥ порога) інше фото товару
                alt = next((u for u in r["pics"][1:] if verdict.get(u) is True), None)
                if alt is None:                                              # придатного нема — товар не йде
                    reasons["ok"] -= 1
                    reasons["photo_too_small"] += 1
                    continue
                r["pics"] = [alt] + [u for u in r["pics"] if u != alt]
                photo_promoted += 1
            unchecked += verdict.get(r["pics"][0]) is None
            r["pics"] = [r["pics"][0]] + [u for u in r["pics"][1:] if verdict.get(u) is not False]   # зайві фото, відомо замалі, прибираємо
            keep.append(r)
        recs = keep
    est_n = Counter()
    inv_method, inv_attr, cdef_vendor = Counter(), Counter(), Counter()
    for rec in recs:
        for iac, _ival, imeth in (rec.get("invented") or []):
            inv_method[imeth] += 1
            inv_attr[iac] += 1
        est_n["invented_offers"] += bool(rec.get("invented"))
        est_n["invented_values"] += len(rec.get("invented") or [])
        if rec.get("country_default"):
            est_n["country_default_offers"] += 1
            est_n["country_default_" + rec["country_default"]] += 1
            cdef_vendor[(rec["country_default"], (rec["item"].get("vendor") or "").strip())] += 1
        e = rec.get("estimated") or {}
        est_n["estimated_dims"] += bool(e.get("dims"))
        est_n["estimated_weight"] += bool(e.get("weight"))
        est_n["estimated_country"] += bool(e.get("country"))
        est_n["dims_from_name"] += bool(rec.get("dims_from_name"))
        est_n["estimated_age"] += bool(e.get("age"))
        est_n["estimated_age_class"] += bool(e.get("age_class"))
        est_n["estimated_color"] += bool(e.get("color"))
        est_n["estimated_gender"] += bool(e.get("gender"))
        est_n["estimated_any"] += bool(e.get("dims") or e.get("weight") or e.get("country"))
        offers.append(render_offer(rec, d, hold))
        upd.append(render_update_offer(rec, hold))
        pcat[rec["price"]["category"]] += 1
    stamp = kyiv_stamp()
    head = f'<?xml version="1.0" encoding="UTF-8"?>\n<yml_catalog date="{stamp}">\n<offers>\n'
    tail = "\n</offers>\n</yml_catalog>\n"
    report = {"generated": datetime.now().isoformat(timespec="seconds"), "catalog_items": n_seen, "offers": len(offers),
              "hold": hold, "price_paths": dict(pcat), "reasons": dict(reasons.most_common()),
              "photo_unchecked": unchecked, "photo_promoted": photo_promoted, "estimated": {k: est_n[k] for k in ("estimated_any", "estimated_dims", "estimated_weight", "estimated_country", "estimated_age", "estimated_age_class", "estimated_color", "estimated_gender")},
              "dims_from_name": est_n["dims_from_name"],
              "invented": {"enabled": ei.enabled(), "offers": est_n["invented_offers"], "values": est_n["invented_values"], "by_method": dict(inv_method),
                           "by_attr": dict(inv_attr.most_common()), "country_default_offers": est_n["country_default_offers"],
                           "country_default_from_facts": est_n["country_default_facts"], "country_default_china_no_facts": est_n["country_default_no_facts"],
                           "country_default_top_vendors": {f"{s}:{v}": n for (s, v), n in cdef_vendor.most_common(20)}}}
    return head + "\n".join(offers) + tail, head + "\n".join(upd) + tail, report


def build_feed(catalog_ua: dict, catalog_ru: dict, d: Dicts, cost_fn, limit: int | None = None, today=None):
    xml, _upd, report = build_feed_ex(catalog_ua, catalog_ru, d, cost_fn, limit, today)
    return xml, report


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="повний фід для імпорту (Товари → Імпорт)")
    ap.add_argument("--update-out", default="", help="скорочений фід для автооновлення ціни/наявності (за замовч. поруч з --out, *_update.xml)")
    ap.add_argument("--report", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-photo-check", action="store_true", help="не перевіряти розмір фото (діагностика)")
    ap.add_argument("--live", action="store_true",
                    help="позиції «в наявності» з цінами. БЕЗ прапорця — усе «немає в наявності» (структурний імпорт: картки є, цін на вітрині нема; "
                         "рішення власника 25.12.2026: ціни на живу вітрину — лише після його слова)")
    args = ap.parse_args(argv)
    d = Dicts()
    miss = d.ready()
    if miss:
        print("Нема словників: " + ", ".join(miss) + f" (шукаю в {', '.join(map(str, DICT_DIRS))})", file=sys.stderr)
        return 2
    from competitor_pricing import real_toysi_cost
    from parser import fetch_toysi_catalog
    ua = fetch_toysi_catalog()
    ru = fetch_toysi_catalog(lang="rus")
    if not ua:
        print("Каталог Toysi порожній — фід не оновлюю", file=sys.stderr)
        return 3
    hold = (not args.live) or os.environ.get("EPICENTR_FEED_HOLD") == "1"     # аварійний hold: змінна в .env VPS (parser вище вже довантажив .env у середовище процесу)
    xml, upd, rep = build_feed_ex(ua, ru, d, real_toysi_cost, limit=args.limit or None, hold=hold,
                                  photo_checker=None if args.no_photo_check else make_photo_checker())
    if rep["offers"] == 0:
        print("0 товарів у фіді — файл не пишу; причини:", rep["reasons"], file=sys.stderr)
        return 4
    out = Path(args.out)
    _write_atomic(out, xml)
    upd_path = Path(args.update_out) if args.update_out else out.with_name(out.stem + "_update" + out.suffix)
    _write_atomic(upd_path, upd)
    if args.report:
        Path(args.report).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
