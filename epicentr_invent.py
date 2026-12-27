"""epicentr_invent.py — запасні значення обов'язкових характеристик і країни для фіду Епіцентру там, де в картці Toysi їх НЕМАЄ.

Рішення власника 27.12.2026 (прямі слова, передані сесією Код): «усі обов'язкові атрибути мають бути заповнені: або логічно, або вигадані»;
країна без даних = Китай. Це знімає заборону на запасні значення — але лише в межах нижче. Усе, що тут поставлено, рахується окремо
(`rec["invented"]`, звіт генератора `invented_*`) і вимикається ОДНИМ прапорцем: env `EPICENTR_INVENT=0` (або `ENABLED_DEFAULT = False`) —
тоді поведінка генератора ідентична до цього модуля (тест).

Порядок спроб для обов'язкових select/multiselect (тут — лише крок «запасне значення»; факти, експертні fills і «логічний» вибір за
назвою/описом/класом лишаються в `fill_required_attrs` і мають пріоритет):
  1. нейтральне значення довідника листка («інше», «універсальний», «різнокольоровий», «без тематики»…) — лише якщо воно не суперечить тексту;
  2. найчастіше значення серед УЖЕ заповнених фактами/експертом карток того ж листка (`epicentr_attr_modes.json`, будується з каталогу);
  3. вік дитини — «від 3 років» (за дрібних деталей/магнітів — вище), ніколи нижче за явний у картці.
Float/int (висота, ширина, довжина…): медіана фактичних значень листка. Text («Розмір»): розмір із назви.

Запобіжники (тести на кожен): (а) вік не нижчий за 3 роки й не нижчий за явний у картці, при дрібних деталях/небезпечних типах — вищий;
(б) НЕ вигадуємо сертифікати, безпеку, «екологічно чисте», медичні/харчові властивості, конкретні перевірні характеристики товару
(рік видання, кількість деталей/отворів, обʼєм, джерело живлення, ефекти «так/ні» тощо) і матеріал усупереч тексту картки;
(в) ціна, бренд, назва, категорія цим модулем не змінюються. Країна: явна в картці/описі НЕ перезаписується; одностайна країна бренду
лишається; інакше «Китай», але НЕ коли відомі факти бренду не містять Китаю (тоді товар лишається без країни — не вигадуємо проти фактів)."""
from __future__ import annotations

import argparse
import html
import json
import os
import pickle
import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
TABLE_FILE = HERE / "epicentr_attr_modes.json"
ENV_FLAG = "EPICENTR_INVENT"
ENABLED_DEFAULT = True              # власник 27.12.2026; False/«EPICENTR_INVENT=0» — відкат без змін коду
COUNTRY_DEFAULT = "Китай"
MIN_MODE = 9                        # мін. заповнених фактами карток листка, щоб «найчастіше значення» вважалось опорою (як MIN_GROUP в epicentr_estimate)
MIN_AGE_YEARS = 3                   # вік дитини ніколи не нижчий (рішення власника/Коду 27.12.2026)
HAZARD_MIN_AGE_YEARS = 6            # дрібні деталі/магніти/гострі краї: вік вищий (консервативно)


def enabled() -> bool:
    v = os.environ.get(ENV_FLAG)
    if v is None:
        return ENABLED_DEFAULT
    return v.strip().lower() not in ("0", "false", "no", "off", "")


def _n(s) -> str:
    return " ".join(html.unescape(str(s or "")).lower().replace("ʼ", "'").replace("’", "'").split())


# ───────────────────── що НЕ вигадуємо ─────────────────────
# Назви характеристик, які ніколи не отримують запасного значення: безпека/сертифікати/екологія/медицина/харчові властивості та перевірні
# конкретні факти товару (рік видання, кількість деталей/отворів, обʼєм, живлення, ефекти, автор…). Такі лишаються відсіяними (missing_attr).
_NEVER_TITLE = re.compile(
    r"сертиф|безпек|екологіч|гіпоалерг|медичн|харчов|натурал|органіч|токсич|шкідлив|відповідн|стандарт|гаранті|ліценз|дозвол|термін|"
    r"рік видання|видавн|автор|isbn|палітурк|жанр|сторін|"
    r"кількість|к-сть|обʼєм|об.єм|ємн|потужн|напруг|живлення|батарей|ефект|додаткова гра|вага|"
    r"персонаж|серія|колекція|модель|артикул|штрих|код")
# Характеристики, для яких допустиме лише нейтральне значення («інше»…), без «найчастішого» (не вигадуємо специфіку конкретного товару).
# «Найчастіше значення листка» дозволене ЛИШЕ для цих характеристик (білий список, виміряно на вибірці запасних значень 27.12.2026: для розміру/зросту/
# статі/мови/орієнтації/рівня складності/форми/типу установки мода суперечила назві чи вигадувала специфіку товару — 40x50 для картини 20x20,
# «для хлопчиків» для приколу, зріст 104 для маски). Решта характеристик — лише нейтральне значення («інше»…) або лишаються відсіяними.
_MODE_OK_TITLE = re.compile(r"^(?:матеріал(?: виробу)?|призначення|для кого|полотно|тип|розвиває навички)$")
MIN_MODE_SHARE = 0.5                # частка значення серед фактичних карток листка; нижче — «найчастіше» не опора (виміряно: Тип у м'яких іграшках 0.25—0.55)

_NEUTRAL_OPT = re.compile(
    r"^(?:інш(?:е|ий|а|і|их)|універсальн\w*|різнокольоров\w*|без тематики|змішан\w*|асорті|мікс|різні|не вказан\w*)$")
_YES_NO = {"так", "ні", "є", "немає", "наявний", "наявна", "наявне", "відсутній", "відсутня", "відсутнє", "присутній", "присутня", "yes", "no"}

_ADULT = re.compile(r"доросл|18\+|16\+|14\+|12\+|для двох|для пар|подарунок для (?:нього|неї)|еротич|жартівлив\w* для дорослих")
_COLOUR_WORD = re.compile(
    r"(?<![а-яіїєґ'])(?:червон|син[іьєяю]|синій|зелен|жовт|біл[иоаі]|чорн|рожев|фіолет|помаранч|оранж|сір[иоаі]|сірий|коричн|беж|золот|срібн|срібл|блакит|голуб|бірюз|"
    r"бузков|лілов|лаванд|малинов|бордов|вишнев|коралов|графіт|хакі|м'ятн|мятн|салатов|персиков|лимонн|жовтогар|теракот|кремов|молочн|пудров|фуксі|гірчич|оливков|"
    r"смарагд|рубін|аквамарин|мідн|бронзов|платинов|прозор|нержавіюч)", re.I)
_MATERIAL_NOT_MODE = re.compile(r"малюк|прорізувач|брязкальц|немовл|новонарод|м'як|мʼяк|текстильн|плюш|м'ягк|для малюків", re.I)
_SIZE_NUM = re.compile(r"\d+(?:[.,]\d+)?\s*(?:см|мм|cm|mm)\b", re.I)
MODE_SHARE_STRICT = {"тип": 0.8}      # для окремих характеристик мода потребує вищої частки (аудит #3039, С2: «Тип» у м'яких іграшках 0.25—0.55)


def has_colour_word(text: str) -> bool:
    return bool(_COLOUR_WORD.search(_n(text)))


_HAZARD = re.compile(r"дрібн\w*\s+(?:дета\w*|елемент\w*|частин\w*|предмет\w*)|магніт|гостр\w+|небезпечн\w+|проковт\w+")
_MATERIAL_FAMILIES = {
    "plastic": ("пластик", "поліетилен", "пвх", "полістирол", "акрил", "абс"),
    "wood": ("дерев", "фанер", "мдф", "бамбук", "береза", "деревин"),
    "metal": ("метал", "залізн", "сталь", "алюмін", "чавун", "мідь"),
    "textile": ("текстил", "тканин", "плюш", "фетр", "поліестер", "бавовн", "нейлон", "фліс", "оксамит", "пряж", "синтепон"),
    "paper": ("папір", "картон"),
    "rubber": ("гум", "силікон", "резин", "латекс", "ева"),
    "glass": ("скло", "склян"),
    "ceramic": ("кераміч", "порцелян", "глин"),
}


def material_families(text: str) -> set:
    t = _n(text)
    return {fam for fam, keys in _MATERIAL_FAMILIES.items() if any(k in t for k in keys)}


def title_is_never(title: str) -> bool:
    return bool(_NEVER_TITLE.search(_n(title)))


def hazard_in(text: str) -> bool:
    return bool(_HAZARD.search(_n(text)))


# ───────────────────── таблиця «найчастіше значення» / медіани ─────────────────────

def load_table(path: Path = TABLE_FILE) -> dict:
    try:
        t = json.loads(Path(path).read_text(encoding="utf-8"))
        return t if isinstance(t, dict) else {}
    except (OSError, ValueError):
        return {}


def build_table(recs: list) -> dict:
    """recs: [{"leaf": код, "attrs": [(код_атрибута, назва, valuecode|None, текст)], "opts": {код_атрибута: bool}}] — ЛИШЕ ok-товари, зібрані БЕЗ запасних значень."""
    cnt = defaultdict(lambda: defaultdict(Counter))
    nums = defaultdict(lambda: defaultdict(list))
    ncards = defaultdict(lambda: defaultdict(int))
    for r in recs:
        for ac, _title, vcode, text in r["attrs"]:
            ncards[r["leaf"]][ac] += 1
            if vcode:
                for v in str(vcode).split(","):
                    cnt[r["leaf"]][ac][v] += 1
            else:
                try:
                    nums[r["leaf"]][ac].append(float(str(text).replace(",", ".")))
                except ValueError:
                    pass
    mode, num = {}, {}
    for leaf, per in cnt.items():
        for ac, c in per.items():
            n = ncards[leaf][ac]
            if n >= MIN_MODE:
                v, k = c.most_common(1)[0]
                mode.setdefault(leaf, {})[ac] = {"v": v, "n": n, "k": k}
    for leaf, per in nums.items():
        for ac, xs in per.items():
            if len(xs) >= MIN_MODE:
                num.setdefault(leaf, {})[ac] = {"med": round(median(xs), 2), "n": len(xs)}
    return {"_about": "Найчастіші значення й медіани за ФАКТАМИ каталогу Toysi (ok-товари без запасних значень). Будує epicentr_invent.py build; не редагувати вручну.",
            "params": {"MIN_MODE": MIN_MODE}, "mode": mode, "num": num}


# ───────────────────── вибір запасного значення ─────────────────────

def _opt_years(text: str):
    """Мін. вік, зашитий в опції: «від 3 років» -> 3; «3+» -> 3; «4-7 років» -> 4; «від 6 місяців» -> 0 (місяці — нижче за 1 рік)."""
    t = _n(text)
    m = re.match(r"від\s+(\d+(?:[.,]\d+)?)\s+(?:рок|рік|роки|років|року)", t)
    if m:
        return float(m.group(1).replace(",", "."))
    m = re.match(r"(\d+)\s*\+$", t)
    if m:
        return float(m.group(1))
    m = re.match(r"(\d+)\s*-\s*\d+(?:\s+рок\w*)?$", t)
    if m:
        return float(m.group(1))
    if re.match(r"від\s+\d+\s+місяц", t) or "від народження" in t:
        return 0.0
    return None


# Будь-який віковий маркер у тексті («8+», «від 8 років», «8-12 років», «до 3 років», «10 років і старше», «3-х років», «14+», «6 міс.»), а також ознаки малюків/підлітків:
# при ньому запасний вік НЕ вигадується (аудит #3039, К1): явний вік читає _age_years, а невпізнану форму ми не вгадуємо.
_AGE_MARK = re.compile(r"(?<![\d.,])\d{1,2}\s*(?:\+|-?\s*(?:х|ти)?\s*(?:рок|рік|р\.|р\b|років|роки)|міс)|(?:від|до|старш\w*|віком)\s+\d{1,2}\b", re.I)
_AGE_WORDS = re.compile(r"малюк|немовл|новонарод|від народження|прорізувач|брязкальц|підліт|школяр|дорослих|вік:", re.I)


def has_age_marker(text: str) -> bool:
    t = _n(text)
    return bool(_AGE_MARK.search(t) or _AGE_WORDS.search(t))


def plain(html_text) -> str:
    """Текст без тегів (опис картки як є, разом із блоком характеристик)."""
    return " ".join(re.sub(r"<[^>]+>", " ", html.unescape(str(html_text or ""))).split())


def pick_age(opts, text: str, explicit_years):
    """[(код, ua)] опції «Вік дитини»/«Вікові рекомендації» -> [(код, ua)] або None. Ціль = max(3, явний вік у картці), при дрібних деталях — не нижче 6;
    береться опція з НАЙМЕНШИМ віком, що ≥ цілі; опції, нижчі за ціль, не беруться ніколи."""
    if explicit_years is None and has_age_marker(text):
        return None                                                  # в тексті є віковий маркер, який не розібрано як факт — не вигадуємо
    target = float(MIN_AGE_YEARS)
    if explicit_years is not None:
        target = max(target, float(explicit_years))
    if hazard_in(text):
        target = max(target, float(HAZARD_MIN_AGE_YEARS))
    cands = []
    for oc, ua, _ru in opts:
        y = _opt_years(ua)
        if y is not None and y >= target:
            cands.append((y, oc, ua))
    if not cands:
        return None
    y, oc, ua = min(cands, key=lambda x: x[0])
    return [(oc, ua)]


def pick_select(opts, title: str, ac: str, leaf: str, text: str, table: dict, multi: bool, specific_colour: bool):
    """Запасне значення для select/multiselect. Повертає ([(код, ua)], спосіб) або None. Для «вік» тут не викликається (див. pick_age)."""
    t = _n(title)
    if title_is_never(title):
        return None
    texts = {_n(ua) for _oc, ua, _ru in opts}
    if t.startswith("вікова категорія"):                           # «діти/дорослі»: іграшки — діти, якщо в тексті нема ознак дорослої аудиторії
        if "діти" in texts and not _ADULT.search(_n(text)):
            return [(oc, ua) for oc, ua, _ru in opts if _n(ua) == "діти"][:1], "logic"
        return None
    if texts & _YES_NO:
        return None                                              # хоч одна опція так/ні/є/немає — це твердження про властивість товару; не вигадуємо
    colour = t.startswith(("колір", "базовий колір"))
    fams = material_families(text) if t.startswith("матеріал") else set()
    # 1) нейтральне значення
    for oc, ua, _ru in opts:
        if _NEUTRAL_OPT.match(_n(ua)):
            if _n(ua).startswith("різнокольоров") and (not colour or specific_colour):
                continue                                        # «різнокольоровий» — лише для кольору й лише без конкретного кольору в тексті
            return [(oc, ua)], "neutral"
    # 2) найчастіше значення листка серед фактично заповнених карток (не для характеристик, де це вигадування специфіки товару)
    if colour or not _MODE_OK_TITLE.match(t):
        return None
    if t.startswith("матеріал") and _MATERIAL_NOT_MODE.search(_n(text)):
        return None                                                  # малюкові/прорізувачі/м'які/текстильні: матеріал за модою не вигадуємо (аудит #3039, С1)
    m = ((table.get("mode") or {}).get(str(leaf)) or {}).get(str(ac))
    if m and m["k"] / m["n"] >= max(MIN_MODE_SHARE, MODE_SHARE_STRICT.get(t, 0)):
        for oc, ua, _ru in opts:
            if oc == m["v"]:
                if fams:
                    of = material_families(ua)
                    if of and not (of & fams):
                        return None                             # матеріал усупереч тексту картки — ні
                return [(oc, ua)], "mode"
    return None


_NUM_TITLE = re.compile(r"^(?:висота|ширина|довжина|глибина|діаметр|товщина)\b")


def pick_number(title: str, ac: str, leaf: str, table: dict, text: str = ""):
    """Float/int без довідника: медіана фактичних значень листка — лише для лінійних розмірів. Повертає (число, спосіб) або None.
    Якщо в тексті (назва/опис) є число з «см/мм» — розмір не вигадуємо (аудит #3039, С3)."""
    if not _NUM_TITLE.match(_n(title)) or title_is_never(title) or _SIZE_NUM.search(_n(text)):
        return None
    m = ((table.get("num") or {}).get(str(leaf)) or {}).get(str(ac))
    if m and m.get("med") and m["med"] > 0:
        return float(m["med"]), "median"
    return None


_SIZE_IN_NAME = re.compile(r"(\d+(?:[.,]\d+)?\s*(?:x|х|×)\s*\d+(?:[.,]\d+)?(?:\s*(?:x|х|×)\s*\d+(?:[.,]\d+)?)?\s*(?:мм|см|м)\b|"
                           r"\d+(?:[.,]\d+)?\s*(?:мм|см)\b|діаметр\w*\s*\d+(?:[.,]\d+)?\s*(?:мм|см)?)", re.I)


def pick_text(title: str, name: str):
    """Text-характеристика «Розмір»: розмір із назви (як є). Інші text — не вигадуємо. Повертає (текст, спосіб) або None."""
    if not _n(title).startswith("розмір") or title_is_never(title):
        return None
    m = _SIZE_IN_NAME.search(name or "")
    return (m.group(1).strip(), "name") if m else None


# ───────────────────── країна ─────────────────────

def country_default(vendor_countries: dict | None, vendor: str):
    """Країна «за замовчуванням» для товару без явної країни й без одностайної країни бренду (рішення аудиту #3039, К2):
    є факти країни по бренду → НАЙЧАСТІША країна за фактами (мода; без порогу; нічия без Китаю → не вигадуємо); фактів нема зовсім → «Китай».
    Повертає (країна, джерело): ("…", "facts") | ("Китай", "no_facts") | (None, "")."""
    if not enabled() or vendor_countries is None:                # None = факти країн за брендами не пораховано (не build_feed_ex) — ніякого запасу
        return None, ""
    counts = vendor_countries.get(_n(vendor)) or {}
    if not counts:
        return COUNTRY_DEFAULT, "no_facts"
    top = max(counts.values())
    leaders = sorted(c for c, k in counts.items() if k == top)
    if len(leaders) == 1:
        return leaders[0], "facts"
    for c in leaders:
        if c.strip().lower() == COUNTRY_DEFAULT.lower():
            return c, "facts"
    return None, ""


def vendor_countries_of(catalog_ua: dict, catalog_ru: dict, parse_specs, norm=None) -> dict:
    """{vendor_norm: {країна: кількість товарів}} за фактами каталогу (поле country картки/опису).
    norm — необовʼязкова нормалізація назви країни (напр. «Украина»/«Україна», «Польша»/«Польща» -> одна назва за довідником Епіцентру), інакше рахується як є."""
    out = defaultdict(Counter)
    for pid, it in catalog_ua.items():
        s1 = parse_specs(it.get("description") or "")
        s2 = parse_specs((catalog_ru.get(pid) or {}).get("description") or "")
        c = (it.get("country") or s1.get("country") or s2.get("country") or "").strip()
        if c and norm:
            c = norm(c) or c
        v = _n(it.get("vendor"))
        if c and v:
            out[v][c] += 1
    return {k: dict(v) for k, v in out.items()}


# ───────────────────── побудова таблиці ─────────────────────

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("build",))
    ap.add_argument("--cat-pickle", required=True, help="pickle (ua, ru) — каталог Toysi")
    ap.add_argument("--out", default=str(TABLE_FILE))
    ap.add_argument("--today", default=None, help="YYYY-MM-DD для classify (за замовч. сьогодні)")
    a = ap.parse_args(argv)
    env_old = os.environ.get(ENV_FLAG)
    os.environ[ENV_FLAG] = "0"                      # таблиця — ЛИШЕ за фактами/експертом, без запасних значень (на час побудови; нижче відновлюється)
    try:
        import datetime as _dt
        import generate_epicentr_feed as g
        from competitor_pricing import real_toysi_cost
        ua, ru = pickle.load(open(a.cat_pickle, "rb"))
        d = g.Dicts()
        today = _dt.date.fromisoformat(a.today) if a.today else None
        recs = []
        for pid, it in ua.items():
            why, rec = g.classify(it, ru.get(pid), d, real_toysi_cost, today)
            if why == "ok":
                recs.append({"leaf": rec["cat"]["code"], "attrs": rec["attrs"]})
    finally:
        if env_old is None:
            os.environ.pop(ENV_FLAG, None)
        else:
            os.environ[ENV_FLAG] = env_old
    table = build_table(recs)
    Path(a.out).write_text(json.dumps(table, ensure_ascii=False, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    print({"ok_offers": len(recs), "leaves_mode": len(table["mode"]), "leaves_num": len(table["num"])})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
