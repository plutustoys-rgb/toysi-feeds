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
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

import epicentr_desc_parse as dp
import epicentr_pricing as ep

HERE = Path(__file__).resolve().parent
DICT_DIR = Path(os.environ.get("EPICENTR_DICT_DIR") or (HERE / "epicentr_market"))
CATEGORY_MAP_FILE = HERE / "epicentr_category_map.json"
DEFAULT_OUT = HERE / "feeds" / "epicentr_feed.xml"

NAME_MAX = 150                      # довідка: назва ≤ 150 символів
DESC_MAX = 12160                    # довідка: опис ≤ 12160 символів
OFFER_ID_MAX = 64
MIN_PICTURE_SIDE_NOTE = "фото ≥ 600×500 px: https://toysi.ua/p/<id>.jpg віддає ~1200 px (enl_<id>.jpg — лише 500 px)"
MIN_SUPPLIER_PRICE = 20             # як у Prom/Rozetka/EVA (competitor_pricing.MIN_SUPPLIER_PRICE)
MIN_CONFIDENCE = os.environ.get("EPICENTR_MIN_CATEGORY_CONF", "medium")   # high|medium|low
_CONF_RANK = {"high": 3, "medium": 2, "low": 1}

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


def is_stop_brand(vendor: str) -> bool:
    """Стоп-бренд Епіцентру; регістр і розділювачі (-/_/пробіл) не важливі («Dankotoys» ≡ «danko toys»)."""
    return _compact_brand(vendor) in _STOP_COMPACT and bool(_compact_brand(vendor))


def is_banned_country(country: str | None) -> bool:
    c = (country or "").strip().lower()
    return bool(c) and any(p in c for p in BANNED_COUNTRY_PATTERNS)


# ───────────────────────────── словники ─────────────────────────────

def load_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class Dicts:
    """Словники PIM Епіцентру: коди брендів, країн, міри; обов'язкові атрибути наборів; ціни ринку."""

    def __init__(self, dict_dir: Path = DICT_DIR):
        opts = load_json(dict_dir / "pim_options.json", {}) or {}
        self.brand: dict[str, tuple[str, str]] = {}       # компактна нормалізована назва -> (код, показана назва)
        for code, ua, ru in opts.get("brand", []):
            for nm in (ua, ru):
                if nm:
                    self.brand.setdefault(_compact_brand(nm), (code, ua or ru))
        self.country: dict[str, tuple[str, str]] = {}      # нижній регістр (ua/ru) -> (код, назва ua)
        for code, ua, ru in opts.get("country", []):
            for nm in (ua, ru):
                if nm:
                    self.country.setdefault(nm.strip().lower(), (code, ua or ru))
        self.measure_pcs = ("measure_pcs", "шт.")
        self.attr_sets: dict = {}                          # код набору -> {"title", "attrs":[{code,title,type,sys,req}]}
        self.attr_opts: dict = {}                          # (код набору, код атрибута) -> [[код, ua, ru], ...]
        try:
            for line in (dict_dir / "attr_sets.jsonl").read_text(encoding="utf-8").splitlines():
                rec = json.loads(line)
                if rec.get("kind") == "sets":
                    self.attr_sets = rec["data"]
                elif rec.get("kind") == "opts":
                    self.attr_opts[(rec["set"], rec["attr"])] = rec["opts"]
        except (OSError, ValueError):
            pass
        self.market: dict = load_json(dict_dir / "epicentr_market_price.json", {}) or {}
        cm = load_json(CATEGORY_MAP_FILE, {}) or {}
        self.category_map: dict = cm.get("map", {})
        leaf = load_json(dict_dir / "leaf_paths.json", []) or []
        self.leaf_title = {str(code): path.split(" > ")[-1] for path, code, deleted in leaf}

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


def _cdata(s: str) -> str:
    return "<![CDATA[" + (s or "").replace("]]>", "]]]]><![CDATA[>") + "]]>"


def picture_urls(item: dict) -> list[str]:
    """Фото для Епіцентру: мін. 600×500, без вотермарок. Toysi віддає `enl_<id>.jpg` (500 px, нижче мінімуму) і `<id>.jpg`
    (~1200 px) — для `enl_` беремо повнорозмірний. Лише https."""
    out = []
    for p in item.get("pictures") or []:
        p = (p or "").strip()
        if not p.startswith("https://"):
            continue
        p = re.sub(r"/enl_(\d+\.\w+)$", r"/\1", p)
        if p not in out:
            out.append(p)
    return out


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


def build_description(name: str, desc_html: str, specs: dict, lang: str) -> str:
    """HTML опису для <description>: основний текст (<p>) + короткий перелік характеристик (<ul><li>)."""
    txt = dp.free_text(desc_html)
    paras = [p.strip() for p in txt.split("\n") if p.strip()]
    html = "".join(f"<p>{escape(p)}</p>" for p in paras) or f"<p>{escape(name)}</p>"
    labels = {"ua": {"material": "Матеріал", "color": "Колір", "equipment": "Комплектація", "pack": "Упаковка"},
              "ru": {"material": "Материал", "color": "Цвет", "equipment": "Комплектация", "pack": "Упаковка"}}[lang]
    lis = "".join(f"<li><b>{escape(lab)}:</b> {escape(specs[k])}</li>" for k, lab in labels.items() if specs.get(k))
    if lis:
        html += f"<ul>{lis}</ul>"
    return html[:DESC_MAX]


# ───────────────── обов'язкові характеристики категорії (не системні) ─────────────────
# Епіцентр вимагає в кожній категорії власні обов'язкові характеристики (вік, стать, колір, матеріал, тематика…). Заповнюємо ЛИШЕ те,
# що прямо сказано в даних постачальника (блок характеристик опису / назва) і що ТОЧНО збігається зі значенням довідника категорії.
# Не вгадуємо вік/стать за назвою чи фото. Не заповнили обов'язкову — товар у фід не йде (причина missing_attr:<код>).
_COLOR_BASE = {"різнобарв'я": "різнокольоровий", "різнобарвний": "різнокольоровий", "різнокольоровий": "різнокольоровий",
               "срібний": "срібло", "золотий": "золото", "сріблястий": "срібло", "золотистий": "золото"}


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


def _age_years(item: dict, specs: dict):
    """Мінімальний вік у роках ТІЛЬКИ з прямого вказання: «Вік: 3 роки» у блоці характеристик або «від N років»/«N+» у назві."""
    cands = []
    m = re.search(r"(?<!\d)(\d{1,2})\s*(?:рок|рік|р\b)", (specs.get("age") or "").lower())
    if m:
        cands.append(m.group(1))
    name = (item.get("name") or "").lower()
    m = re.search(r"від\s+(\d{1,2})\s*(?:\+|рок|рік|р\.|р\b)", name) or re.search(r"(?<![\d.,])(\d{1,2})\+(?!\d)", name)
    if m:
        cands.append(m.group(1))
    for c in cands:
        n = int(c)
        if 1 <= n <= 17:
            return n
    return None


def fill_required_attrs(code: str, item: dict, specs: dict, d: "Dicts"):
    """Повертає (список (paramcode, назва_атрибута, код_значення, текст_значення), None) або (None, 'missing_attr:<код>')."""
    out = []
    for a in (d.attr_sets.get(code) or {}).get("attrs") or []:
        if not a.get("req") or a.get("sys"):
            continue
        ac, title, typ = a["code"], a.get("title") or "", a.get("type")
        opts = d.attr_opts.get((code, ac))
        found = None
        if ac == "2289" and opts:                                   # Вік дитини
            n = _age_years(item, specs)
            if n is not None:
                for oc, ua, ru in opts:
                    m = re.match(r"від\s+(\d+)\s", _norm_opt(ua) + " ")
                    if m and int(m.group(1)) == n:
                        found = (oc, ua)
                        break
        elif ac in ("78", "12097") and opts:                          # колір виробника / базовий колір
            col = _norm_opt(specs.get("color") or "")
            if col:
                found = _find_option(opts, col) or (_find_option(opts, _COLOR_BASE[col]) if col in _COLOR_BASE else None)
        elif ac in ("2481", "52", "4328", "4905") and opts:           # матеріал
            found = _find_option(opts, specs.get("material") or "")
        if not found:
            return None, "missing_attr:" + ac
        out.append((ac, title, found[0], found[1]))
    return out, None


# ───────────────────────────── головний цикл ─────────────────────────────

def classify(item: dict, ru_item: dict | None, d: Dicts, cost_fn, today=None) -> tuple[str, dict | None]:
    """Повертає (причина_відсіву або 'ok', дані_для_фіду). Єдина точка рішень «чи йде товар у фід»."""
    from forbidden_products import is_forbidden          # відкладений імпорт: тут політика «що не продаємо»
    from stock_policy import sellable

    pid = str(item.get("id") or "")
    if not pid or len(pid) > OFFER_ID_MAX or not re.fullmatch(r"[A-Za-z0-9_\-]+", pid):
        return "bad_offer_id", None
    if is_forbidden(item):
        return "forbidden_product", None
    if not sellable(item.get("stock")):
        return "not_sellable_stock", None
    if (item.get("name") or "").strip().lower().startswith(("уцінка", "уценка")) or \
            (item.get("category_name") or "").strip().lower() in ("уцінка", "уценка"):
        return "clearance", None                                         # уцінені одиничні позиції на Епіцентр не викладаємо (рішення 14.12)
    vendor = (item.get("vendor") or "").strip()
    if not vendor:
        return "no_vendor", None
    if is_stop_brand(vendor):
        return "stop_brand", None
    cat = d.category_map.get(str(item.get("category_id")))
    if not cat:
        return "category_unmapped", None
    if _CONF_RANK.get(cat.get("conf"), 0) < _CONF_RANK.get(MIN_CONFIDENCE, 2):
        return "category_low_confidence", None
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
    brand = d.brand.get(_compact_brand(vendor))
    if not brand:
        return "brand_not_in_epicentr", None
    c_ent = d.country.get(country.lower()) if country else None
    if not c_ent:
        return ("no_country" if not country else "country_not_in_epicentr"), None
    dims = _dim_params(item) or ua_specs.get("dims_mm") or ru_specs.get("dims_mm")
    if not dims:
        return "no_dimensions", None
    weight = ua_specs.get("weight_g") if ua_specs.get("weight_kind") != "nopack" else None
    if weight is None:
        weight = ru_specs.get("weight_g") if ru_specs.get("weight_kind") != "nopack" else None
    if weight is None:
        weight = ua_specs.get("weight_g") or ru_specs.get("weight_g")     # «без упаковки» — лише якщо іншої нема
    if weight is None:
        return "no_weight", None

    attrs, miss = fill_required_attrs(cat["code"], item, ua_specs, d)
    if miss:
        return miss, None
    comp = ep.competitor_usable(d.market.get(pid), today)
    pr = ep.decide_price(cost, cat["code"], comp)
    return "ok", {"item": item, "ru_item": ru_item, "cat": cat, "pics": pics, "cost": cost, "brand": brand, "country": c_ent,
                  "dims": dims, "weight": weight, "price": pr, "attrs": attrs, "ua_specs": ua_specs, "ru_specs": ru_specs}


def render_offer(rec: dict, d: Dicts) -> str:
    item, ru_item, cat = rec["item"], rec["ru_item"], rec["cat"]
    code = cat["code"]
    title = d.leaf_title.get(code) or cat.get("name") or code
    name_ua = _cut(item.get("name") or "", NAME_MAX)
    name_ru = _cut((ru_item or {}).get("name") or "", NAME_MAX)
    L, W, H = rec["dims"]
    lines = [f'<offer id={quoteattr(str(item["id"]))} available="true">',
             f'<price>{rec["price"]["price"]:.2f}</price>',
             "<availability>in_stock</availability>",
             f'<category code="{escape(code)}">{escape(title)}</category>',
             f'<picture>{escape(", ".join(rec["pics"]))}</picture>']
    if name_ru:
        lines.append(f'<name lang="ru">{escape(name_ru)}</name>')
    lines.append(f'<name lang="ua">{escape(name_ua)}</name>')
    if ru_item and (ru_item.get("description") or name_ru):
        lines.append(f'<description lang="ru">{_cdata(build_description(name_ru, ru_item.get("description") or "", rec["ru_specs"], "ru"))}</description>')
    lines.append(f'<description lang="ua">{_cdata(build_description(name_ua, item.get("description") or "", rec["ua_specs"], "ua"))}</description>')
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
        lines.append(f'<param paramcode="{escape(ac)}" name={quoteattr(atitle)} valuecode="{escape(vcode)}">{escape(vtext)}</param>')
    bar = re.sub(r"\D", "", str(item.get("barcode") or ""))
    if bar:
        lines.append(f'<param paramcode="barcodes" name="Штрих код"><![CDATA[{bar}]]></param>')
    lines.append("</offer>")
    return "\n".join(lines)


def build_feed(catalog_ua: dict, catalog_ru: dict, d: Dicts, cost_fn, limit: int | None = None, today=None):
    """Повертає (xml_str, report). catalog_*: {id: item}. Без побічних ефектів."""
    reasons: Counter = Counter()
    pcat: Counter = Counter()
    offers = []
    n_seen = 0
    for pid, item in catalog_ua.items():
        n_seen += 1
        why, rec = classify(item, catalog_ru.get(pid), d, cost_fn, today)
        reasons[why] += 1
        if why != "ok":
            continue
        offers.append(render_offer(rec, d))
        pcat[rec["price"]["category"]] += 1
        if limit and len(offers) >= limit:
            break
    head = f'<?xml version="1.0" encoding="UTF-8"?>\n<yml_catalog date="{datetime.now().strftime("%Y-%m-%d %H:%M")}">\n<offers>\n'
    xml = head + "\n".join(offers) + "\n</offers>\n</yml_catalog>\n"
    report = {"generated": datetime.now().isoformat(timespec="seconds"), "catalog_items": n_seen, "offers": len(offers),
              "price_paths": dict(pcat), "reasons": dict(reasons.most_common())}
    return xml, report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--report", default="")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args(argv)
    d = Dicts()
    miss = d.ready()
    if miss:
        print("Нема словників: " + ", ".join(miss) + f" (шукаю в {DICT_DIR})", file=sys.stderr)
        return 2
    from competitor_pricing import real_toysi_cost
    from parser import fetch_toysi_catalog
    ua = fetch_toysi_catalog()
    ru = fetch_toysi_catalog(lang="rus")
    if not ua:
        print("Каталог Toysi порожній — фід не оновлюю", file=sys.stderr)
        return 3
    xml, rep = build_feed(ua, ru, d, real_toysi_cost, limit=args.limit or None)
    if rep["offers"] == 0:
        print("0 товарів у фіді — файл не пишу; причини:", rep["reasons"], file=sys.stderr)
        return 4
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(xml, encoding="utf-8")
    os.replace(tmp, out)
    if args.report:
        Path(args.report).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
