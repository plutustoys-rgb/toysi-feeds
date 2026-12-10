#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""generate_hotline_priceua_feeds.py — товарні фіди для Hotline.ua і Price.ua (рішення власника 09.12.2026 «робіть»; завдання SEO).

ПОКИ ЛИШЕ ФАЙЛИ: feeds/hotline_feed.xml і feeds/price_ua_feed.xml. Реєстрація в кабінетах, оплата кліків, firmId — окремо (бюджет через власника).

ПРАВИЛА (ті самі, що в Google-фіді) — їх дає build_feed_items() generate_google_feed.py БЕЗ ЗМІН: ТМ-фільтр, заборонені товари, ліцензійний
чорний список (MIC/Bambi), «Уцінка», лише товари з залишком (s=1: stock>0), лише товари з карткою на сайті, ціни як на сайті (retail з index.json),
доросла тематика за назвою. ДОДАТКОВО тут: (а) розділ 18+ сайту — id і категорії з site/adult_18.json (Google-фід його не читає); (б) без вендора
(brand = запасне «PlutusToys») — НЕ публікуємо: vendor обов'язковий в обох площадках, вигадувати виробника не можна; (в) RoyalToys не додаємо (лише за HOTLINE_RT_IN_FEED=1), KIDDISVIT додаємо (HOTLINE_KV_IN_FEED=0 вимикає).

ФОРМАТИ (довідки площадок, прочитано 09.12.2026):
 • Hotline (https://hotline.ua/ua/about/pricelists_specs/): корінь <price>, <date>, <firmName>, [<firmId> — лише коли відомий, env HOTLINE_FIRM_ID],
   <categories><category><id><name>[<parentId>], <items><item> з <id> (≤20 символів, цифри/латиниця/-/_), <categoryId>, <vendor>, <name>, <description>,
   <url> (HTTPS, українська сторінка), <image>, <priceRUAH>, <stock>В наявності, [<barcode> лише валідний GTIN]. Категорії МАЮТЬ відповідати
   рубрикатору Hotline (hotline_tree_uk.txt, відповідність — hotline_category_map.json); категорія без запису → товар у Hotline-фід не потрапляє.
   <code> (артикул виробника) НЕ пишемо: у Toysi його нема, внутрішній код вказувати заборонено.
 • Price.ua (https://price.ua/ua/business/stores/price_download.html): корінь <price date="…">, <name>, <catalog><category id [parentID]>, <items><item id>
   з <categoryId>, <vendor>, <name>, <description>, <price>, [<oldprice> під час акції], <url>, <image>; <code>/<vendorCode> не пишемо (артикулу виробника в Toysi нема).
   Категорії — дерево самого магазину (наші категорії Toysi), не довідник Price.ua.
HTML у будь-якому елементі заборонено в обох; керівні символи ASCII 0–31 (крім 9,10,13) вирізаються; спецсимволи екранує ElementTree.
"""
import html
import json
import os
import re
import sys
import zlib
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_HOTLINE = "feeds/hotline_feed.xml"
OUT_PRICEUA = "feeds/price_ua_feed.xml"
SHOP_NAME = "PlutusToys"
CATEGORY_MAP_FILE = HERE / "hotline_category_map.json"
HOTLINE_TREE_FILE = HERE / "hotline_tree_uk.txt"
ADULT_FILE = HERE / "site" / "adult_18.json"
OVERRIDES_FILE = HERE / "site" / "category_overrides.json"

_CTRL_RX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_TAG_RX = re.compile(r"<[^>]+>")
_ID_RX = re.compile(r"[A-Za-z0-9_-]{1,20}")
# Price.ua забороняє в описі рекламу (доставка, знижки, акції) і контакти/посилання (довідка, 09.12.2026): такий опис НЕ пишемо (він необов'язковий), нічого не вигадуємо замість
_AD_RX = re.compile(r"доставк|знижк|\bакці[яїйює]|https?://|www\.|₴|\bгрн\b|\+?380\d{9}", re.I)


_SUPPLIER_PID_PREFIXES = ("kv-", "kvu-", "rt-")


def public_id(it) -> str:
    """Публічний id позиції в XML. Для RT/KIDDISVIT внутрішній pid («kv-123») містить ім'я постачальника — у фіді лише публічний slug (it["id"], напр. «k123»; google_rt_feed.py:6,224).
    Для Toysi лишаємо pid: там it["id"] може бути vendor_code (внутрішній код), його не публікуємо."""
    pid = str(it.get("pid") or "")
    if pid.lower().startswith(_SUPPLIER_PID_PREFIXES):
        return str(it.get("id") or "")
    return pid


def clean_text(s) -> str:
    """Без HTML, керівних символів і зайвих пробілів (вимога обох площадок)."""
    s = _TAG_RX.sub(" ", html.unescape(str(s or "")))      # у вихідних описах трапляються літеральні &amp;/&gt; — без розекранування на площадці було б видно «&amp;»
    s = _CTRL_RX.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def _num(price_str) -> float | None:
    try:
        v = float(str(price_str).split()[0])
    except (ValueError, IndexError):
        return None
    return v if v > 0 else None


def _fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))


def cat_id(path: str) -> int:
    """Стабільний числовий id категорії (≤18 знаків): однаковий між завантаженнями (вимога Hotline)."""
    return zlib.crc32(path.encode("utf-8")) % 900_000_000 + 100_000_000


def parse_hotline_tree(path=HOTLINE_TREE_FILE) -> set:
    """Усі шляхи рубрикатора Hotline: 'Дитячі товари/Іграшки та розваги/Пазли' (глибина = кількість ведучих «;»)."""
    out, stack = set(), []
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        depth = len(ln) - len(ln.lstrip(";"))
        stack = stack[:depth] + [ln.lstrip(";").strip()]
        out.add("/".join(stack))
    return out


def load_category_map(path=CATEGORY_MAP_FILE, tree=None) -> dict:
    """{назва категорії Toysi → шлях Hotline}; запис із шляхом, якого нема в рубрикаторі, відкидається (голосно)."""
    try:
        m = json.loads(Path(path).read_text(encoding="utf-8")).get("map", {})
    except (OSError, ValueError) as e:
        print(f"[Hotline] відповідність категорій не прочитано ({type(e).__name__}) — Hotline-фід порожній", file=sys.stderr)
        return {}
    tree = tree if tree is not None else parse_hotline_tree()
    ok = {k: v for k, v in m.items() if v in tree}
    for k, v in m.items():
        if v not in tree:
            print(f"[Hotline] УВАГА: «{k}» → «{v}» немає в рубрикаторі — пропущено", file=sys.stderr)
    return ok


def load_adult(path=ADULT_FILE, overrides_path=OVERRIDES_FILE) -> tuple:
    """(id, категорії casefold) розділу 18+ сайту. Fail-CLOSED: відсутній/зіпсований файл, не-словник, порожній список id → виняток (фід не створюється).
    Категорія «Ігри 16+ та 18+» існує на сайті лише як перекриття (site/category_overrides.json: id → назва категорії), а в сирому category_name
    Toysi її нема, тож id усіх товарів, перекритих у категорію розділу 18+, додаємо до заборонених (аудит #2721, п.1)."""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(d, dict):
        raise ValueError("adult_18.json: очікується словник")
    ids = {str(x).strip() for x in (d.get("ids") or []) if str(x).strip()}
    cats = {str(x).strip().casefold() for x in (d.get("categories") or []) if str(x).strip()}
    if not ids or not cats:
        raise ValueError("adult_18.json: порожній список id або категорій — фід НЕ створюємо (fail-closed)")
    ov = json.loads(Path(overrides_path).read_text(encoding="utf-8"))
    if not isinstance(ov, dict):
        raise ValueError("category_overrides.json: очікується словник")
    for k, v in ov.items():
        if not str(k).startswith("_") and str(v).strip().casefold() in cats:
            ids.add(str(k).strip())
    return ids, cats


def eligible(items: list, adult: tuple, stats: dict | None = None) -> list:
    """Лише те, що проходить додаткові правила цього модуля (решту Google-правил уже застосував build_feed_items)."""
    stats = stats if stats is not None else {}
    adult_ids, adult_cats = adult
    out = []
    for it in items:
        pid = str(it.get("pid") or "")
        pub = public_id(it)
        if not _ID_RX.fullmatch(pub) or pub.lower().startswith(_SUPPLIER_PID_PREFIXES):
            stats["bad_id"] = stats.get("bad_id", 0) + 1
            continue
        if pid in adult_ids or pub in adult_ids or (it.get("category_name") or "").strip().casefold() in adult_cats:
            stats["adult_18"] = stats.get("adult_18", 0) + 1
            continue
        brand = clean_text(it.get("brand"))
        if not brand or brand == SHOP_NAME:
            stats["no_vendor"] = stats.get("no_vendor", 0) + 1
            continue
        if not (it.get("image_link") or "").startswith("https://") or not (it.get("link") or "").startswith("https://"):
            stats["no_https"] = stats.get("no_https", 0) + 1
            continue
        if _num(it.get("sale_price") or it.get("price")) is None:
            stats["no_price"] = stats.get("no_price", 0) + 1
            continue
        out.append(it)
    return out


def _current_price(it) -> float:
    """Ціна, яку покупець бачить на сайті зараз: під час акції — sale_price (price у Google-стилі = стара ціна)."""
    return _num(it.get("sale_price")) or _num(it.get("price"))


def _name(it) -> str:
    return clean_text(it.get("title"))[:200]


def _desc(it) -> str:
    d = clean_text(it.get("description"))[:3000]
    return "" if _AD_RX.search(d) else d


# Hotline, п.1.5г і п.1.9 правил (hotline.ua/ua/about/rules/, прочитано SEO 10.12.2026): у товарних фідах заборонені рекламні слова.
# ТІЛЬКИ для фіду Hotline (сайт, Google, Price.ua не чіпаємо). Збіг — за початком слова з будь-яким закінченням (подарунок/подарунковий…),
# але «приз» і «аналог» лише як ціле слово зі стандартними закінченнями, щоб не зачепити «призначений», «аналоговий».
_W = r"[а-яіїєґʼ’']*"
HOTLINE_FORBIDDEN_RX = re.compile(
    r"\bподар(?:ун|ув|уй|уєш|уєм|уєт|уют|ує|ую|ок|ку|ком|ки|кі|ків|оч|ков|ка)" + _W      # корінь «подар»: подарунок, подарує, подарувати, подаруйте, рос. подарок/подарочки (SEO 10.12: п.1.5г забороняє варіанти написання)
    + r"|\bпід\s+ялинк" + _W
    + r"|\bзнижк" + _W
    + r"|\bрозпродаж" + _W
    + r"|\bдешев" + _W
    + r"|\bбезкоштовн" + _W
    + r"|\bакці(?:я|ї|ю|єю|ям|ями|ях)(?![а-яіїєґ])"
    + r"|\bспеціальн" + _W + r"\s+цін" + _W
    + r"|\bновинк" + _W
    + r"|\bnew(?![a-z])(?!\s+(?-i:[A-ZА-ЯІЇЄҐ]))"      # лише окреме рекламне «new»; якщо далі слово з великої літери (New Holland, New Bright, NEW CANNA…) — марка/назва, не чіпаємо (SEO 10.12)
    + r"|\bзамовлен" + _W
    + r"|\bаналог(?:и|ів|ом|ами|ам|ах|у|а|і)?(?![а-яіїєґ\w])"
    + r"|\bприз(?:и|ів|ом|ами|ам|ах|у|а|і)?(?![а-яіїєґ\w])",
    re.I)
# Межі речень і «полів»: у описах Toysi характеристики йдуть підряд без крапок («Бренд: X Упаковка: Y …») — видаляємо лише ту частину, де є заборонене слово.
_SENT_SPLIT_RX = re.compile(r"(?<=[.!?…])\s+|\s+(?=[A-ZА-ЯІЇЄҐ][a-zа-яіїєґ][^\s.!?:]{0,24}(?:\s[a-zа-яіїєґ][^\s.!?:]{0,19}){0,3}:\s)")


# Hotline п.1.5б (SEO 10.12.2026): слова ВЕЛИКИМИ — лише абревіатури й марки. Кириличні слова з ≥4 великих літер у назві й описі → звичайний регістр
# (перша літера велика, решта малі — SEO 10.12, друге рішення); винятки — слова з <vendor> та абревіатури зі списку. Латиницю не чіпаємо (серії/моделі = марки; п.1.10).
_CAPS_RX = re.compile(r"(?<![\wʼ’'])[А-ЯІЇЄҐ][А-ЯІЇЄҐʼ’'\-]{3,}(?![\wʼ’'])")
_CAPS_KEEP = {"АВЕС"}


def decaps_cyr(text: str, vendor: str = "") -> str:
    keep = set(_CAPS_KEEP) | {w.upper() for w in re.findall(r"[\wʼ’'\-]+", vendor or "")}

    def fix(m):
        w = m.group(0)
        if w in keep or len(re.sub(r"[^А-ЯІЇЄҐ]", "", w)) < 4:
            return w
        low = w.lower()
        return low[0].upper() + low[1:]      # SEO 10.12 (виправлення): перша літера велика, решта малі — «Гаррі Поттер», «Стіч», «Ліпака»; повністю малі ламали власні назви
    return _CAPS_RX.sub(fix, text)


def hotline_name(it) -> str:
    return decaps_cyr(_name(it), clean_text(it.get("brand")))


def hotline_desc(it) -> str:
    """Опис для фіду Hotline без речень/полів із забороненими словами (HOTLINE_FORBIDDEN_RX) і без кириличних слів ВЕЛИКИМИ. Порожній результат → <description> не пишемо."""
    d = _desc(it)
    if d and HOTLINE_FORBIDDEN_RX.search(d):
        parts = [x for x in _SENT_SPLIT_RX.split(d) if x]
        d = " ".join(x for x in parts if not HOTLINE_FORBIDDEN_RX.search(x)).strip()
    return decaps_cyr(d, clean_text(it.get("brand"))) if d else d


def build_price_ua(items: list, now: datetime | None = None) -> ET.Element:
    now = now or datetime.now()
    root = ET.Element("price", date=now.strftime("%Y-%m-%d %H:%M:%S"))
    ET.SubElement(root, "name").text = SHOP_NAME
    cats = {}
    for it in items:
        c = clean_text(it.get("category_name")) or "Іграшки"
        cats.setdefault(c, cat_id("priceua/" + c))
    ids = list(cats.values())
    assert len(ids) == len(set(ids)), "колізія id категорій Price.ua"
    catalog = ET.SubElement(root, "catalog")
    for name, cid in sorted(cats.items(), key=lambda kv: kv[1]):
        ET.SubElement(catalog, "category", id=str(cid)).text = name
    el_items = ET.SubElement(root, "items")
    for it in items:
        c = clean_text(it.get("category_name")) or "Іграшки"
        e = ET.SubElement(el_items, "item", id=public_id(it))
        ET.SubElement(e, "categoryId").text = str(cats[c])
        ET.SubElement(e, "vendor").text = clean_text(it["brand"])
        ET.SubElement(e, "name").text = _name(it)
        if _desc(it):
            ET.SubElement(e, "description").text = _desc(it)
        ET.SubElement(e, "price").text = _fmt(_current_price(it))
        if it.get("sale_price") and _num(it.get("price")) and _num(it["price"]) > _current_price(it):
            ET.SubElement(e, "oldprice").text = _fmt(_num(it["price"]))
        ET.SubElement(e, "url").text = it["link"]
        ET.SubElement(e, "image").text = it["image_link"]
    return root


def build_hotline(items: list, cmap: dict, now: datetime | None = None, firm_id: str | None = None, stats: dict | None = None) -> ET.Element:
    stats = stats if stats is not None else {}
    now = now or datetime.now()
    mapped = []
    for it in items:
        path = cmap.get(clean_text(it.get("category_name")))
        if not path:
            stats["no_hotline_category"] = stats.get("no_hotline_category", 0) + 1
            continue
        mapped.append((it, path))
    root = ET.Element("price")
    ET.SubElement(root, "date").text = now.strftime("%Y-%m-%d %H:%M")
    ET.SubElement(root, "firmName").text = SHOP_NAME
    if firm_id and re.fullmatch(r"[0-9]{1,18}", firm_id):
        ET.SubElement(root, "firmId").text = firm_id
    used = set()
    for _it, path in mapped:
        parts = path.split("/")
        for i in range(1, len(parts) + 1):
            used.add("/".join(parts[:i]))
    cats = ET.SubElement(root, "categories")
    ids = {p: cat_id("hotline/" + p) for p in used}
    assert len(set(ids.values())) == len(ids), "колізія id категорій Hotline"
    for p in sorted(used, key=lambda x: (x.count("/"), x)):
        c = ET.SubElement(cats, "category")
        ET.SubElement(c, "id").text = str(ids[p])
        ET.SubElement(c, "name").text = p.split("/")[-1]
        if "/" in p:
            ET.SubElement(c, "parentId").text = str(ids["/".join(p.split("/")[:-1])])
    el_items = ET.SubElement(root, "items")
    for it, path in mapped:
        e = ET.SubElement(el_items, "item")
        ET.SubElement(e, "id").text = public_id(it)
        ET.SubElement(e, "categoryId").text = str(ids[path])
        if it.get("gtin"):
            ET.SubElement(e, "barcode").text = str(it["gtin"])
        ET.SubElement(e, "vendor").text = clean_text(it["brand"])
        ET.SubElement(e, "name").text = hotline_name(it)
        hd = hotline_desc(it)
        if hd:
            ET.SubElement(e, "description").text = hd
        ET.SubElement(e, "url").text = it["link"]
        ET.SubElement(e, "image").text = it["image_link"]
        ET.SubElement(e, "priceRUAH").text = _fmt(_current_price(it))
        ET.SubElement(e, "stock").text = "В наявності"
    return root


def write_xml(root: ET.Element, path: str) -> None:
    ET.indent(root, space="  ")
    s = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(s)
    os.replace(tmp, path)          # атомарно: збій посеред запису не лишає обірваного файлу


def add_supplier_items(items: list, gf, env=None) -> list:
    """KIDDISVIT (kv-) — додаємо за замовчуванням (рішення власника 17.11.2026 «додаєш їхні товари у всі фіди»; SEO 09.12: договори/ліцензії є), вимкнути: HOTLINE_KV_IN_FEED=0.
    RoyalToys (rt-) — лише за HOTLINE_RT_IN_FEED=1 (рішення власника про RT стосувалося Google/Meta/Bing, для Hotline/Price.ua його нема).
    Той самий конвеєр і ті самі фільтри, що в Google-фіді (google_rt_feed.build_items); збій → items без змін, основний фід не страждає."""
    env = os.environ if env is None else env
    try:
        import google_rt_feed
    except Exception as e:  # noqa: BLE001
        print(f"[Hotline/Price.ua] google_rt_feed не імпортовано ({type(e).__name__}) — фід без KIDDISVIT/RoyalToys.", file=sys.stderr)
        return items
    for kind, label, on in (("kv", "KIDDISVIT", env.get("HOTLINE_KV_IN_FEED") != "0"), ("rt", "RoyalToys", env.get("HOTLINE_RT_IN_FEED") == "1")):
        if not on:
            continue
        try:
            extra, st = google_rt_feed.build_items(gf, kind=kind)
            print(f"[Hotline/Price.ua] {label}: " + google_rt_feed.describe(st))
            items = items + extra
        except Exception as e:  # noqa: BLE001
            print(f"[Hotline/Price.ua] {label} пропущено ({type(e).__name__}: {str(e)[:120]}) — фід без цього постачальника.", file=sys.stderr)
    return items


def collect_items() -> list:
    """Той самий потік, що й generate_bing_feed (Toysi-каталог → select_feed_catalog → build_feed_items) + KIDDISVIT (add_supplier_items)."""
    import generate_bing_feed as gb
    from generate_google_feed import (build_feed_items, prefetch_feed_photo_sizes, select_feed_catalog, load_site_product_ids,
                                      load_prom_products_cache, fetch_prom_products_resilient)
    from parser import fetch_toysi_catalog
    from competitor_pricing import load_fresh_prom_price_overrides, load_fresh_prom_competitor_prices
    catalog = fetch_toysi_catalog()
    if not catalog:
        print("[Hotline/Price.ua] Каталог порожній — файли не створено.", file=sys.stderr)
        return []
    feed_catalog, _mode = select_feed_catalog(catalog)
    prom_products = load_prom_products_cache()
    if prom_products is None:
        prom_products = fetch_prom_products_resilient()
    by_ext = {str(p.get("external_id")): p for p in prom_products.values() if p.get("external_id")} if isinstance(prom_products, dict) else {}
    links = gb._load_own_product_links_cache()
    prefetch_feed_photo_sizes(feed_catalog, by_ext)
    items, _stats = build_feed_items(feed_catalog, by_ext, links, load_fresh_prom_price_overrides(),
                                     load_fresh_prom_competitor_prices(), load_site_product_ids())
    import generate_google_feed as gf
    return add_supplier_items(items, gf)


def main() -> int:
    items = collect_items()
    if not items:
        return 1
    adult = load_adult()                    # відсутній/зіпсований adult_18.json → виняток → фід НЕ створюється (fail-closed)
    st: dict = {}
    ok = eligible(items, adult, st)
    now = datetime.now()
    write_xml(build_price_ua(ok, now), OUT_PRICEUA)
    hst: dict = {}
    hl_root = build_hotline(ok, load_category_map(), now, os.environ.get("HOTLINE_FIRM_ID"), hst)
    write_xml(hl_root, OUT_HOTLINE)
    n_hl = len(hl_root.find("items"))
    print(f"[Hotline/Price.ua] з Google-набору {len(items)}: пройшло додаткові правила {len(ok)}; відсіяно {st}.")
    print(f"[Price.ua] {OUT_PRICEUA}: {len(ok)} товарів.")
    print(f"[Hotline] {OUT_HOTLINE}: {n_hl} товарів; без відповідної категорії Hotline: {hst.get('no_hotline_category', 0)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
