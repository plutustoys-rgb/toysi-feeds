#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Тест generate_hotline_priceua_feeds.py: формат Hotline/Price.ua, відсіювання (18+, без вендора, без категорії Hotline), екранування, id, відповідність рубрикатору."""
import json
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate_hotline_priceua_feeds as g

FAILS = []


def chk(name, cond):
    print(("[ok]   " if cond else "[FAIL] ") + name)
    if not cond:
        FAILS.append(name)


def item(pid, cat="Пазли Trefl", brand="Trefl", price="199.00 UAH", sale=None, gtin=None, title="Пазл Тест", desc="<b>Опис</b> з <br/> HTML & символами", **kw):
    d = {"pid": str(pid), "id": str(pid), "title": title, "description": desc, "category_name": cat, "link": f"https://plutustoys.com.ua/product-{pid}.html",
         "image_link": f"https://images.plutustoys.com.ua/{pid}.jpg", "price": price, "sale_price": sale, "availability": "in_stock", "condition": "new",
         "brand": brand, "gtin": gtin}
    d.update(kw)
    return d


now = datetime(2026, 12, 9, 20, 0, 0)
adult = ({"302282"}, {"ігри 16+ та 18+"})

# ── відсіювання
st = {}
items = [item(1), item(302282), item(3, cat="Ігри 16+ та 18+"), item(4, brand="PlutusToys"), item(5, brand=""), item(6, price="0.00 UAH"),
         item(7, image_link="http://x/1.jpg"), item("bad id!"), item(9, brand="LEGO", gtin="5702016911022")]
ok = g.eligible(items, adult, st)
chk("відсіяно 18+ за id, 18+ за категорією, без вендора, без ціни, не-https, зіпсований id", [i["pid"] for i in ok] == ["1", "9"])
chk("лічильники відсіву", st == {"adult_18": 2, "no_vendor": 2, "no_price": 1, "no_https": 1, "bad_id": 1})

# ── Price.ua
root = g.build_price_ua(ok, now)
x = ET.tostring(root, encoding="unicode")
chk("Price.ua: корінь <price date>", root.tag == "price" and root.get("date") == "2026-12-09 20:00:00")
chk("Price.ua: <name>, <catalog>, <items>", root.find("name").text == "PlutusToys" and root.find("catalog") is not None and len(root.find("items")) == 2)
it0 = root.find("items")[0]
for tag in ("categoryId", "vendor", "name", "description", "price", "url", "image"):
    chk(f"Price.ua: item має <{tag}>", it0.find(tag) is not None and (it0.find(tag).text or "").strip() != "")
chk("Price.ua: categoryId існує в <catalog>", it0.find("categoryId").text in [c.get("id") for c in root.find("catalog")])
chk("Price.ua: HTML вирізано з опису", "<b>" not in (it0.find("description").text or "") and "&" in (it0.find("description").text or ""))
chk("Price.ua: ціна без валюти, число", it0.find("price").text == "199")
chk("Price.ua: нема <code>/<oldprice> без акції", it0.find("code") is None and it0.find("oldprice") is None)
rs = g.build_price_ua([item(11, price="300.00 UAH", sale="250.00 UAH")], now)
chk("Price.ua: під акцією price=поточна, oldprice=стара", rs.find("items")[0].find("price").text == "250" and rs.find("items")[0].find("oldprice").text == "300")

ad = g.build_price_ua([item(41, desc="Безкоштовна доставка і знижка 10%"), item(42, desc="Звичайний опис іграшки"), item(43, desc="Дивіться на www.example.com")], now)
chk("Price.ua: опис із рекламою/посиланням не пишемо (елемента нема), звичайний — пишемо",
    [i.find("description") is None for i in ad.find("items")] == [True, False, True])
adh = g.build_hotline([item(44, desc="Акція тільки сьогодні")], g.load_category_map(), now)
chk("Hotline: рекламний опис теж не пишемо", adh.find("items")[0].find("description") is None)

# ── Hotline
cmap = g.load_category_map()
chk("відповідність категорій завантажена (>50 записів)", len(cmap) > 50)
tree = g.parse_hotline_tree()
chk("УСІ шляхи відповідності існують у рубрикаторі Hotline", all(v in tree for v in json.loads(Path(g.CATEGORY_MAP_FILE).read_text(encoding="utf-8"))["map"].values()))
hst = {}
hr = g.build_hotline(ok + [item(21, cat="Невідома категорія")], cmap, now, "1234", hst)
chk("Hotline: корінь <price>, date/firmName/firmId", hr.tag == "price" and hr.find("date").text == "2026-12-09 20:00" and hr.find("firmName").text == "PlutusToys" and hr.find("firmId").text == "1234")
chk("Hotline: товар без відповідної категорії не потрапив і пораховано", len(hr.find("items")) == 2 and hst == {"no_hotline_category": 1})
h0 = hr.find("items")[0]
for tag in ("id", "categoryId", "vendor", "name", "url", "image", "priceRUAH", "stock"):
    chk(f"Hotline: item має <{tag}>", h0.find(tag) is not None and (h0.find(tag).text or "").strip() != "")
chk("Hotline: stock = «В наявності»", h0.find("stock").text == "В наявності")
chk("Hotline: id ≤20 знаків і дозволені символи", all(re.fullmatch(r"[A-Za-z0-9_-]{1,20}", i.find("id").text) for i in hr.find("items")))
chk("Hotline: barcode лише коли є gtin", hr.find("items")[0].find("barcode") is None and hr.find("items")[1].find("barcode").text == "5702016911022")
chk("Hotline: нема <code> (артикула виробника не вигадуємо)", all(i.find("code") is None for i in hr.find("items")))
cat_ids = {c.find("id").text: c for c in hr.find("categories")}
chk("Hotline: categoryId товару є в <categories>", all(i.find("categoryId").text in cat_ids for i in hr.find("items")))
chk("Hotline: parentId кожної категорії теж є в <categories>", all((c.find("parentId") is None) or c.find("parentId").text in cat_ids for c in cat_ids.values()))
chk("Hotline: id категорій унікальні й ≤18 знаків", len(cat_ids) == len(hr.find("categories")) and all(len(k) <= 18 for k in cat_ids))
chk("Hotline: id категорії стабільний між запусками", g.cat_id("hotline/Дитячі товари") == g.cat_id("hotline/Дитячі товари"))
chk("Hotline: без firmId, коли не заданий", g.build_hotline(ok, cmap, now, None).find("firmId") is None)
chk("Hotline: нечисловий firmId відкидається", g.build_hotline(ok, cmap, now, "ab<c").find("firmId") is None)

# ── екранування і керівні символи
dirty = item(31, title="Ляльок «A&B» <i>x</i>\x01\x0b\u0007", desc="a\x00b <p>c</p>")
hx = ET.tostring(g.build_hotline([dirty], cmap, now), encoding="unicode")
chk("керівні символи ASCII 0–31 вирізано", not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", hx))
chk("HTML-теги вирізано, & екрановано", "<i>" not in hx and "<p>" not in hx and "&amp;" in hx)
ET.fromstring(hx)                         # парситься
chk("результат — well-formed XML", True)

# ── запис файлу (атомарно, UTF-8, шапка)
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "f", "hotline_feed.xml")
    g.write_xml(hr, p)
    raw = Path(p).read_bytes().decode("utf-8")
    chk("файл: перший рядок — XML-декларація UTF-8", raw.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<price>'))
    chk("файл: .tmp не лишився", not os.path.exists(p + ".tmp"))
    ET.parse(p)

# ── 18+: зіпсований adult_18.json → виняток (fail-closed)
with tempfile.TemporaryDirectory() as d:
    bad = Path(d) / "adult.json"
    bad.write_text("{не json", encoding="utf-8")
    try:
        g.load_adult(bad)
        raised = False
    except Exception:
        raised = True
    chk("зіпсований adult_18.json → виняток, а не порожній набір", raised)
real = g.load_adult()
chk("справжній site/adult_18.json: id і категорія розділу 18+ прочитані", len(real[0]) >= 10 and len(real[1]) >= 1)
ov = json.loads(Path(g.OVERRIDES_FILE).read_text(encoding="utf-8"))
ov18 = {k for k, v in ov.items() if not k.startswith("_") and v.strip().casefold() in real[1]}
chk("усі товари, перекриті в категорію 18+ (category_overrides.json), потрапили у заборонені id", len(ov18) >= 19 and ov18 <= real[0])
chk("конкретні id з аудиту (16+ через перекриття) відсіюються", {"218738", "257677", "257682"} <= real[0])
with tempfile.TemporaryDirectory() as d:
    for body, label in (("{}", "порожній {}"), ('{"ids": [], "categories": []}', "порожні списки"), ('["x"]', "корінь-список"), ('{"ids": null, "categories": ["a"]}', "ids=null")):
        pp = Path(d) / "a.json"
        pp.write_text(body, encoding="utf-8")
        try:
            g.load_adult(pp)
            r = False
        except Exception:
            r = True
        chk(f"adult_18.json {label} → виняток (fail-closed)", r)
chk("літеральні &amp;/&gt; з джерела розекрановуються і екрануються один раз", "Art & Clay" in g.clean_text("Art &amp; Clay") and "&amp;amp;" not in ET.tostring(g.build_price_ua([item(51, title="Art &amp; Clay")], now), encoding="unicode"))
chk("«реакція/інтеракція» не вважається рекламою, «акція» — так", g._desc(item(52, desc="Набір для дослідів: хімічна реакція")) != "" and g._desc(item(53, desc="Акція! тільки сьогодні")) == "")

# ── KIDDISVIT / RoyalToys (add_supplier_items)
import types
calls = []
fake = types.ModuleType("google_rt_feed")
def _bi(gf, kind="rt"):
    calls.append(kind)
    if kind == "rt" and os.environ.get("_FAKE_RT_FAIL"):
        raise RuntimeError("boom")
    return [dict(item(f"{kind}-1", brand="Funko", cat="Фігурки"), id=f"{kind[0]}1")], {"ok": 1}
fake.build_items = _bi
fake.describe = lambda st: "ok"
sys.modules["google_rt_feed"] = fake
base = [item(1)]
r = g.add_supplier_items(base, object(), env={})
chk("KV додається за замовчуванням, RT — ні", [i["pid"] for i in r] == ["1", "kv-1"] and calls == ["kv"])
calls.clear()
r = g.add_supplier_items(base, object(), env={"HOTLINE_KV_IN_FEED": "0"})
chk("HOTLINE_KV_IN_FEED=0 вимикає KV", len(r) == 1 and calls == [])
r = g.add_supplier_items(base, object(), env={"HOTLINE_RT_IN_FEED": "1"})
chk("HOTLINE_RT_IN_FEED=1 додає і RT", [i["pid"] for i in r] == ["1", "kv-1", "rt-1"])
os.environ["_FAKE_RT_FAIL"] = "1"
r = g.add_supplier_items(base, object(), env={"HOTLINE_RT_IN_FEED": "1"})
chk("збій RT не валить фід і не губить KV", [i["pid"] for i in r] == ["1", "kv-1"])
del os.environ["_FAKE_RT_FAIL"]
okk = g.eligible([dict(item("kv-765867"), id="k765867"), dict(item("kv-1", brand="Funko"), id="k1")], adult=real, stats={})
chk("kv-765867 (18+) відсіюється за pid, kv-1 з вендором проходить", [i["pid"] for i in okk] == ["kv-1"])

# ── аудит #2723: у публічних XML немає внутрішнього id постачальника (kv-/rt-), лише slug; 18+ за pid І за slug
kvi = item("kv-111", brand="Funko", cat="Фігурки", id="k111", link="https://plutustoys.com.ua/product-k111.html", image_link="https://plutustoys.com.ua/img/p/k111-K.jpg")
tv = item(777, brand="Hasbro")
tv["id"] = "INTERNAL-VENDOR-CODE"           # Toysi: id може бути vendor_code — НЕ публікуємо, лишається pid
okx = g.eligible([kvi, tv], adult=real, stats={})
hx2 = ET.tostring(g.build_hotline(okx, {"Фігурки": next(iter(g.parse_hotline_tree()))}, now), encoding="unicode")
px2 = ET.tostring(g.build_price_ua(okx, now), encoding="unicode")
chk("KV: у Hotline <id> = slug k111, без «kv-»", "<id>k111</id>" in hx2 and "kv-111" not in hx2)
chk("KV: у Price.ua item id = slug k111, без «kv-»", 'item id="k111"' in px2 and "kv-111" not in px2)
chk("Toysi: id = pid (vendor_code не публікуємо)", 'item id="777"' in px2 and "INTERNAL-VENDOR-CODE" not in px2 + hx2)
bad = item("kv-5", brand="Funko")
chk("supplier-pid без публічного id → відсіюється (bad_id)", g.eligible([bad], adult=real, stats={}) == [])
kv18 = item("kv-765867", brand="Funko")
kv18["id"] = "k765867"
chk("18+: kv-765867 відсіюється за pid", g.eligible([kv18], adult=real, stats={}) == [])
kv18b = item("kv-999999", brand="Funko")
kv18b["id"] = "k765867"
adult2 = ({"k765867"}, real[1])
chk("18+: відсів і за публічним slug", g.eligible([kv18b], adult=adult2, stats={}) == [])
import builtins
_oi = builtins.__import__
def _noimp(name, *a, **k):
    if name == "google_rt_feed":
        raise ImportError("x")
    return _oi(name, *a, **k)
sys.modules.pop("google_rt_feed", None)
builtins.__import__ = _noimp
try:
    r = g.add_supplier_items([item(1)], object(), env={})
finally:
    builtins.__import__ = _oi
chk("ImportError google_rt_feed не валить: items без змін", [i["pid"] for i in r] == ["1"])

# ── Hotline: заборонені слова в описі (п.1.5г/1.9, SEO 10.12.2026) — лише для Hotline
H = lambda d: g.hotline_desc(item(1, desc=d))
chk("Hotline: подарункове речення в кінці прибрано, решта лишається",
    H("Конструктор на 120 деталей. Деталі з якісного пластику. Чудовий подарунок на Новий рік, день Святого Миколая або Різдво!") == "Конструктор на 120 деталей. Деталі з якісного пластику.")
chk("Hotline: «під ялинкою» і «подарунковий» (прикметник) — речення прибрано", H("Набір для ліплення. Лежатиме під ялинкою. Подарунковий набір з трьох барв.") == "Набір для ліплення.")
chk("Hotline: новинка / замовлення / аналоги / New / приз / безкоштовно / розпродаж / дешево / спеціальна ціна — речення прибрано",
    H("Іграшка з пластику. Яскрава новинка сезону. Додайте до будь-якого замовлення. Вигідно вирізняється серед аналогів. NEW модель. Головний приз у лотереї. "
      "Отримайте безкоштовно. Це розпродаж. Дешево і красиво. Спеціальна ціна сьогодні. Є батарейки.") == "Іграшка з пластику. Є батарейки.")
chk("Hotline: «знижка»/«акція»/«доставка» — опис відкидається повністю наявним рекламним фільтром (_AD_RX)", H("Опис. Діє знижка.") == "" and H("Опис. Акція триває.") == "")
chk("Hotline: слова-близнюки не зачеплені: «призначений», «аналоговий», «Newton», «приземлився»",
    H("Призначений для дітей від 3 років. Аналоговий годинник. Newton Toys. Приземлився м'яко.") == "Призначений для дітей від 3 років. Аналоговий годинник. Newton Toys. Приземлився м'яко.")
chk("Hotline: характеристики підряд без крапок — прибирається лише поле із забороненим словом, решта полів лишається",
    H("Іграшка з гуми. Тип: універсальний Подарункова упаковка: так Упаковка: Коробка Колір: Різнобарв'я Вага з упаковкою: 900 г") == "Іграшка з гуми. Тип: універсальний Упаковка: Коробка Колір: Різнобарв'я Вага з упаковкою: 900 г")
# SEO 10.12 (друге рішення): дієслова «подарує/подарувати/подаруйте» теж; «new» — лише окреме рекламне слово, марки (New Holland, NEW CANNA) не чіпаємо
chk("Hotline: дієслівні форми кореня «подар» прибрано (подарує, подарувати, подаруйте, подарують, рос. подарок/подарочки)",
    H("Опис. Подарує радість. Можна подарувати другу. Подаруйте свято! Вони подарують усмішку. Хороший подарок. Милі подарочки. Кінець.") == "Опис. Кінець.")
chk("Hotline: «new» як окреме слово (new, NEW, «New!», у кінці) — речення прибрано", H("Опис. Це new! Ще речення. Нова NEW модель. Кінець new. Ок.") == "Опис. Ще речення. Ок.")
chk("Hotline: «New» перед словом з великої літери — марка/назва, НЕ чіпаємо (New Holland, New Bright, NEW CANNA, Fallout: New Vegas)",
    H("Трактор New Holland T7. Іграшка New Bright. Бренд: NEW CANNA ANIMAL KINGDOM Колір: Червоний. Гра Fallout: New Vegas.") == "Трактор New Holland T7. Іграшка New Bright. Бренд: NEW CANNA ANIMAL KINGDOM Колір: Червоний. Гра Fallout: New Vegas.")
# п.1.5б: кириличні слова з ≥4 великих літер → звичайний регістр (з великої — на початку речення); винятки: vendor, АВЕС; латиницю не чіпаємо
HB = lambda d, b="": g.hotline_desc(item(1, desc=d, brand=b))
chk("Hotline: КИРИЛИЧНІ слова ВЕЛИКИМИ → звичайний регістр, з великої лише на початку речення",
    HB("ЛІПАКА Острів ДРАКОНІВ. ГАРРІ поттер. Колір СИНІЙ.") == "Ліпака Острів драконів. Гаррі поттер. Колір синій.")
chk("Hotline: латиниця ВЕЛИКИМИ (BITTY, TOYOTA, MERCEDES-AMG) і АВЕС не чіпаються; слово з <vendor> лишається", HB("BITTY TOYOTA MERCEDES-AMG АВЕС 5. Інший СТІЧ.", "Стіч") == "BITTY TOYOTA MERCEDES-AMG АВЕС 5. Інший СТІЧ.")
chk("Hotline: слова ≥4 великих літер у назві теж (<name>)", g.hotline_name(item(1, title="ВЕДМЕДИК Свит МІНІ MOSAIC", brand="X")) == "Ведмедик Свит міні MOSAIC")
chk("Hotline: слово <4 великих літер (ПВХ, ТЦ) не чіпаємо", HB("Виріб з ПВХ для ТЦ.") == "Виріб з ПВХ для ТЦ.")
chk("Price.ua: регістр і «подарує» НЕ чіпаємо", "ВЕДМЕДИК" in g.build_price_ua([item(35, title="ВЕДМЕДИК тест", desc="Опис ЛІПАКА. Подарує радість.")], now).find(".//item/name").text)
chk("Hotline: опис без заборонених слів — без змін", H("Звичайний опис. Без реклами.") == "Звичайний опис. Без реклами.")
chk("Hotline: опис лише з забороненого → порожньо, а <description> у фіді не пишеться",
    H("Ідеальний подарунок для дітей!") == "" and g.build_hotline([item(31, desc="Ідеальний подарунок для дітей!")], g.load_category_map(), now).find("items/item/description") is None)
hx = g.build_hotline([item(32, desc="Опис товару. Чудовий подарунок!")], g.load_category_map(), now)
chk("Hotline: у <description> фіду немає забороненого слова", hx.find("items/item/description").text == "Опис товару." and not g.HOTLINE_FORBIDDEN_RX.search(hx.find("items/item/description").text))
px = g.build_price_ua([item(33, desc="Опис товару. Чудовий подарунок!")], now)
chk("Price.ua НЕ чіпаємо: подарункове речення лишається", "подарунок" in px.find(".//item/description").text)
chk("Hotline: назва товару не змінюється (лише опис)", g.build_hotline([item(34, title="Подарунковий набір тест", desc="Опис.")], g.load_category_map(), now).find("items/item/name").text == "Подарунковий набір тест")

if FAILS:
    print("FAILED:", FAILS)
    sys.exit(1)
print("FAILED: none")
