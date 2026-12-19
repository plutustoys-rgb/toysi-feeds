# -*- coding: utf-8 -*-
"""test_social_demand_rank.py — відбір товарів соц-постера за попитом (запит SMM 19.12.2026) і відсів за категорією/18+. Офлайн, синтетичні дані."""
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, ".")
import social_auto_poster as sp

fails = 0
os.environ["SOCIAL_DEMAND_FILE"] = os.path.join(tempfile.gettempdir(), "no_such_social_demand_auto.json")   # тести не читають справжній файл у корені репо


def chk(name, ok):
    global fails
    print(("[OK ] " if ok else "[FAIL] ") + name)
    if not ok:
        fails += 1


def P(sku, name, price="200.00 UAH"):
    return {"sku": str(sku), "name": name, "url": "https://x/%s" % sku, "image": "https://i/%s.jpg" % sku, "price": price}


TODAY = date(2026, 12, 19)
items = [P(1, "Лялька Барбі А"), P(2, "Лялька Барбі Б"), P(3, "Конструктор А"), P(4, "Конструктор Б"), P(5, "Пазл А"), P(6, "Пазл Б"),
         P(7, "Настільна гра А"), P(8, "Настільна гра Б"), P(9, "Набір для творчості А"), P(10, "М'яка іграшка А"), P(11, "М'яка іграшка Б"),
         P(12, "Нічник із проектором"), P(13, "Пожежна машина"), P(14, "Бластер Nerf"), P(15, "Лялька Дорога", "2500.00 UAH"), P(16, "Настільна гра Казино"),
         P(17, "Касовий апарат"), P(18, "Гра для дорослих")]

base = [p["sku"] for p in sp._safe_and_rotated(items, today=TODAY, card_meta={})]
chk("без попиту і без метаданих — як раніше (нічого не відсіяно зайвого)", set(base) == {str(i) for i in range(1, 14)} | {"16", "17", "18"} and "14" not in base and "15" not in base)
chk("demand_ids=None і [] дають той самий порядок", base == [p["sku"] for p in sp._safe_and_rotated(items, today=TODAY, demand_ids=[], card_meta={})])

meta = {"16": ("азартні", False), "17": ("уцінка", False), "18": ("ігри 16+ та 18+", True), "1": ("ляльки", False)}
m = [p["sku"] for p in sp._safe_and_rotated(items, today=TODAY, card_meta=meta)]
chk("категорії «Азартні», «Уцінка» і картка 18+ не беруться", not ({"16", "17", "18"} & set(m)) and "1" in m)
chk("відсів за метаданими не чіпає решту порядку", [x for x in base if x not in ("16", "17", "18")] == m)

dem = ["13", "10", "5", "14", "15", "16", "7", "2", "10"]      # 14 зброя, 15 ціна, 16 азартні (за meta) — мають лишитись відсіяними
r = [p["sku"] for p in sp._safe_and_rotated(items, today=TODAY, demand_ids=dem, card_meta=meta)]
head = r[:5]
chk("попит: перші — лише дозволені товари з файла (13,10,5,7,2)", set(head) == {"13", "10", "5", "7", "2"})
chk("відсіяне (зброя, ціна поза межами, азартні) не повертається попитом", not ({"14", "15", "16"} & set(r)))
chk("усі дозволені товари на місці, без дублів", len(r) == len(set(r)) and set(r) == set(m))
chk("після блока попиту решта — як без попиту", r[5:] == [p["sku"] for p in sp._safe_and_rotated(
    [p for p in items if p["sku"] not in ("13", "10", "5", "7", "2")], today=TODAY, card_meta=meta)])

dem2 = ["6", "5", "4", "3"]       # дві пари з однієї теми — ранг усередині теми за порядком у файлі
r2 = [p["sku"] for p in sp._safe_and_rotated(items, today=TODAY, demand_ids=dem2, card_meta={})]
chk("усередині теми: вищий ранг попиту раніше (6 перед 5, 4 перед 3)", r2.index("6") < r2.index("5") and r2.index("4") < r2.index("3"))
chk("між темами по черзі: перші два з різних тем", {r2[0], r2[1]} <= {"6", "5", "4", "3"} and ({r2[0], r2[1]} not in ({"6", "5"}, {"4", "3"})))

# --- файли попиту
with tempfile.TemporaryDirectory() as td:
    os.environ["SITE_DIR"] = td
    chk("нема файлів → []", sp.load_demand_ids(today=TODAY) == [])
    Path(td, "demand_featured_auto.json").write_text(json.dumps({"date": "2026-12-19", "ids": [3, "4", 5]}), encoding="utf-8")
    chk("свіжий авто-файл → ids рядками у порядку файла", sp.load_demand_ids(today=TODAY) == ["3", "4", "5"])
    Path(td, "demand_featured.json").write_text(json.dumps({"date": "2026-12-18", "ids": ["9"]}), encoding="utf-8")
    chk("з двох береться файл зі свіжішою date", sp.load_demand_ids(today=TODAY) == ["3", "4", "5"])
    Path(td, "demand_featured.json").write_text(json.dumps({"date": "2026-12-19", "ids": ["9"]}), encoding="utf-8")
    chk("однакова date — береться перший зі списку (авто)", sp.load_demand_ids(today=TODAY) == ["3", "4", "5"])
    Path(td, "demand_featured_auto.json").write_text(json.dumps({"date": "2026-12-10", "ids": [3]}), encoding="utf-8")
    chk("авто-файл застарів (>3 діб), ручний свіжий → ручний", sp.load_demand_ids(today=TODAY) == ["9"])
    Path(td, "demand_featured.json").write_text("{биті", encoding="utf-8")
    chk("застарілий + битий → []", sp.load_demand_ids(today=TODAY) == [])
    Path(td, "demand_featured_auto.json").write_text(json.dumps({"date": "2026-12-19", "ids": []}), encoding="utf-8")
    chk("порожній список id → []", sp.load_demand_ids(today=TODAY) == [])
    Path(td, "demand_featured_auto.json").write_text(json.dumps({"date": "2026-12-19", "ids": [1], "x": 1}), encoding="utf-8")
    Path(td, "demand_featured.json").write_text(json.dumps([1, 2]), encoding="utf-8")
    chk("не-об'єкт у файлі не валить", sp.load_demand_ids(today=TODAY) == ["1"])

    big = [{"id": str(i), "c": "Ляльки"} for i in range(1200)] + [{"id": "99999", "c": "Азартні"}, {"id": "88888", "c": "Ігри 16+ та 18+", "ad": 1, "u": "slug-x"}]
    Path(td, "index.json").write_text(json.dumps(big, ensure_ascii=False), encoding="utf-8")
    cm = sp.load_card_meta()
    chk("load_card_meta: категорія, 18+ і slug", cm["99999"] == ("азартні", False) and cm["88888"][1] is True and cm["slug-x"][1] is True)
    Path(td, "index.json").write_text(json.dumps(big[:50]), encoding="utf-8")
    chk("малий індекс (<1000) → {} (fail-open)", sp.load_card_meta() == {})
    Path(td, "index.json").write_text("не json", encoding="utf-8")
    chk("битий індекс → {}", sp.load_card_meta() == {})

# --- правки SMM 19.12: Хелловін, уцінка за назвою, тема «новорічне», дублікати в попиті, проводка load_products
H = [P(41, "Мʼяка іграшка Гарбуз"), P(42, "Підвісний вінок на Хеллоуїн"), P(44, "Машинка проста")]   # «привид» уже відсіює reel_weekly.BAD_NAME_RE цілий рік
hs = lambda d: {p["sku"] for p in sp._safe_and_rotated(H, today=d, card_meta={})}
chk("Хелловін/гарбуз/привид не беруться з листопада по лютий (11, 12, 1, 2)", all(hs(date(2026, m, 15)) == {"44"} for m in (11, 12)) and hs(date(2027, 1, 15)) == {"44"} and hs(date(2027, 2, 15)) == {"44"})
chk("у жовтні і влітку Хелловін-товари лишаються (відсів лише 11–2)", hs(date(2026, 10, 15)) >= {"41", "42"} and hs(date(2026, 7, 15)) >= {"41", "42"})
chk("уцінка за назвою відсіюється навіть без метаданих", {p["sku"] for p in sp._safe_and_rotated([P(51, "Уцінка. Касовий апарат"), P(52, "Касовий апарат")], today=TODAY, card_meta={})} == {"52"})

NYI = [P(60, "Новорічний пазл"), P(61, "Лялька Барбі"), P(62, "Конструктор А"), P(63, "Пазл А"), P(64, "Настільна гра А"), P(65, "Набір для творчості А"), P(66, "М'яка іграшка А"),
       P(67, "Ялинкові прикраси"), P(68, "Сніговик великий"), P(69, "Подарунковий набір")]
for d in (date(2026, 12, 19), date(2026, 12, 20), date(2027, 1, 5)):
    o = [p["sku"] for p in sp._safe_and_rotated(NYI, today=d, card_meta={})]
    chk("%s: кожне коло починається з «новорічного»: 60 — перший, 67 — на початку другого кола, далі 68" % d, o[0] == "60" and o[7] == "67" and o[8] == "68")
    chk("%s: усі на місці, без дублів" % d, sorted(o) == sorted(p["sku"] for p in NYI))
NYJ = [P(60, "Новорічний пазл"), P(63, "Пазл А"), P(61, "Лялька А")]
n = [p["sku"] for p in sp._safe_and_rotated(NYJ, today=date(2026, 12, 19), card_meta={})]
chk("у грудні «Новорічний пазл» іде першим у колі, хоч за темою це пазл", n[0] == "60")
chk("поза груднем-січнем окремої теми нема: «Новорічний пазл» — тема «пазл», у колі після ляльок", [p["sku"] for p in sp._safe_and_rotated(NYJ, today=date(2026, 7, 15), card_meta={})] in (["61", "60", "63"],))

# ротація решти тем у новорічні місяці: за 6 послідовних днів на другому місці проходять усі 6 звичайних тем (мутація `% len(themes)` замість `% len(rot)` падає)
chk("грудень: на другому місці тема за зсувом ordinal % 6 (як без NY: ляльки, конструктори, пазли, настільні, творчість, м'які)",
    all(sp._safe_and_rotated(NYI, today=date(2026, 12, 14 + d), card_meta={})[1]["sku"] == str(61 + date(2026, 12, 14 + d).toordinal() % 6) for d in range(14)))
chk("«Геловін» теж Хелловін-відсів", {p["sku"] for p in sp._safe_and_rotated([P(71, "Клікер Геловін"), P(72, "Машинка")], today=date(2026, 11, 20), card_meta={})} == {"72"})

dd = [p["sku"] for p in sp._safe_and_rotated(items, today=TODAY, demand_ids=["6", "5", "6", "4"], card_meta={})]
chk("дублікат у demand_ids: лишається перша позиція (6 раніше за 5)", dd.index("6") < dd.index("5"))

# проводка load_products → load_demand_ids (мутація «demand_ids=None» мала б упасти)
with tempfile.TemporaryDirectory() as td:
    os.environ["SITE_DIR"] = td
    ns = 'xmlns:g="http://base.google.com/ns/1.0"'
    def it(i, name):
        return ("<item><g:id>%s</g:id><title>%s</title><g:link>https://x/%s</g:link><g:image_link>https://i/%s.jpg</g:image_link>"
                "<g:price>200.00 UAH</g:price><g:availability>in stock</g:availability></item>" % (i, name, i, i))
    feed = '<?xml version="1.0"?><rss %s version="2.0"><channel>%s</channel></rss>' % (ns, "".join(it(i, "Лялька %d" % i) for i in range(1, 6)) + it(9, "Пазл дефіцитний"))
    fp = Path(td, "meta.xml"); fp.write_text(feed, encoding="utf-8")
    old_feed = sp.META_FEED; sp.META_FEED = fp
    try:
        base_first = sp.load_products()[0]["sku"]
        Path(td, "demand_featured_auto.json").write_text(json.dumps({"date": date.today().isoformat(), "ids": ["5"]}), encoding="utf-8")
        chk("load_products ставить товар із попиту першим (проводка)", base_first != "5" and sp.load_products()[0]["sku"] == "5")
    finally:
        sp.META_FEED = old_feed


# --- ШИРОКИЙ файл попиту постера (20.12): load_demand, свіжість, фолбек, ваги тем за показами
chk("_interleave без ваг = по колу (порядок order)", sp._interleave({0: ["a", "b"], 1: ["c", "d"]}, [1, 0], None) == ["c", "a", "d", "b"])
wseq = sp._interleave({0: list("aaaaaaaa"), 1: list("bbbbbbbb")}, [0, 1], {0: 3, 1: 1})
chk("_interleave з вагами 3:1 — у перших 8 рівно 6 з теми 0 і 2 з теми 1; детерміновано", wseq[:8].count("a") == 6 and wseq[:8].count("b") == 2 and wseq == sp._interleave({0: list("aaaaaaaa"), 1: list("bbbbbbbb")}, [0, 1], {0: 3, 1: 1}))
chk("_interleave: вичерпаний бакет випадає, решта доїдається", sp._interleave({0: ["a"], 1: list("bbbb")}, [0, 1], {0: 5, 1: 1}) == ["a", "b", "b", "b", "b"])
with tempfile.TemporaryDirectory() as td:
    wide = Path(td, "wide.json")
    os.environ["SOCIAL_DEMAND_FILE"] = str(wide)
    os.environ["SITE_DIR"] = td
    chk("нема жодного файла → ([], {})", sp.load_demand(today=TODAY) == ([], {}))
    wide.write_text(json.dumps({"date": "2026-12-19", "ids": ["7", "8", "9"], "impressions": {"7": 30, "8": 5, "9": 2}}), encoding="utf-8")
    chk("свіжий широкий файл → (ids, {id: покази})", sp.load_demand(today=TODAY) == (["7", "8", "9"], {"7": 30, "8": 5, "9": 2}))
    chk("широкий файл 3 доби — ще свіжий", sp.load_demand(today=date(2026, 12, 22))[0] == ["7", "8", "9"])
    Path(td, "demand_featured_auto.json").write_text(json.dumps({"date": "2026-12-23", "ids": ["1", "2"]}), encoding="utf-8")
    chk("широкий файл 4 доби (застарів) → фолбек на короткий «Популярне зараз», без мапи показів", sp.load_demand(today=date(2026, 12, 23)) == (["1", "2"], {}))
    chk("усе застаріло → ([], {}): порядок фіду як раніше", sp.load_demand(today=date(2026, 12, 30)) == ([], {}))
    wide.write_text("{биті", encoding="utf-8")
    chk("битий широкий файл → фолбек на короткий (не падає)", sp.load_demand(today=date(2026, 12, 20)) == ([], {}) or sp.load_demand(today=date(2026, 12, 20))[1] == {})
    wide.write_text(json.dumps({"date": "2026-12-19", "ids": [], "impressions": {}}), encoding="utf-8")
    chk("широкий файл без ids → фолбек", sp.load_demand(today=TODAY)[1] == {})
    Path(td, "demand_featured_auto.json").unlink()
    wide.write_text(json.dumps({"date": "2026-12-31", "ids": ["7"], "impressions": {"7": 1}}), encoding="utf-8")
    chk("date з майбутнього → не довіряємо, фолбек", sp.load_demand(today=TODAY)[1] == {} and sp.load_demand(today=TODAY)[0] == [])

# ваги тем: лялька 1 показ vs пазл 100 показів; товари БЕЗ власних даних теж чергуються за вагою теми
W = [P(100 + i, "Лялька Т%d" % i) for i in range(1, 25)] + [P(200 + i, "Пазл Т%d" % i) for i in range(1, 25)]
imps = {"101": 1, "201": 90, "202": 9}               # тема «пазли» ≈ 99 показів, «ляльки» 1; решта — без власних даних
ow = [p["sku"] for p in sp._safe_and_rotated(W, today=date(2026, 6, 10), demand_ids=["201", "202", "101"], card_meta={}, demand_imps=imps)]
chk("ваги: блок з даних — 201, 202 (пазли, вищий ранг) і 101 присутні першими", set(ow[:3]) == {"201", "202", "101"} and ow.index("201") < ow.index("202"))
rest = ow[3:15]
chk("ваги: серед 12 перших БЕЗ власних даних пазли помітно переважають лялькову тему (вага 99+1 vs 1+1)", sum(1 for x in rest if x.startswith("2")) >= 10)
flat = [p["sku"] for p in sp._safe_and_rotated(W, today=date(2026, 6, 10), demand_ids=["201", "202", "101"], card_meta={}, demand_imps={})]
chk("без мапи показів (фолбек) теми рівні: серед 12 перших без даних порівну (±1)", abs(sum(1 for x in flat[3:15] if x.startswith("2")) - 6) <= 1)
chk("ваги не гублять і не дублюють товари (мультимножина = вхід)", sorted(ow) == sorted(p["sku"] for p in W) and len(set(ow)) == len(ow))

# сезонна підлога: у грудні «новорічне» (мало показів за 90 діб) не нижче середньої ваги решти тем; у червні (не НР-місяць) — теми за показами без підлоги
NYW = [P(300 + i, "Новорічна ялинкова іграшка %d" % i) for i in range(1, 30)] + [P(400 + i, "Пазл Н%d" % i) for i in range(1, 30)]
nyimps = {"401": 100, "402": 100, "301": 1}
od = [p["sku"] for p in sp._safe_and_rotated(NYW, today=date(2026, 12, 19), demand_ids=["401", "402", "301"], card_meta={}, demand_imps=nyimps)]
oj = [p["sku"] for p in sp._safe_and_rotated([dict(p, name=p["name"].replace("Новорічна ялинкова", "Дитяча")) for p in NYW], today=date(2026, 12, 19), demand_ids=["401", "402", "301"], card_meta={}, demand_imps=nyimps)]
chk("сезонна підлога: у грудні серед 12 після блока «новорічних» ≥ 4 (рівна частка), а не ~0 за вагою показів", sum(1 for x in od[3:15] if x.startswith("3")) >= 4)

# +1 до ваги: тема БЕЗ показів не зникає (з'являється серед товарів без даних, а не лише після вичерпання решти)
Z = [P(500 + i, "Лялька Z%d" % i) for i in range(1, 25)] + [P(600 + i, "Пазл Z%d" % i) for i in range(1, 25)]
oz = [p["sku"] for p in sp._safe_and_rotated(Z, today=date(2026, 6, 10), demand_ids=["601", "602"], card_meta={}, demand_imps={"601": 3, "602": 3})]
chk("тема без показів (ляльки) з'являється серед перших 12 без даних, хоча пазли ще не скінчились", any(x.startswith("5") for x in oz[2:14]) and any(x.startswith("6") for x in oz[14:]))
Path(tempfile.gettempdir(), "inf_social_demand.json").write_text('{"date": "%s", "ids": ["1"], "impressions": {"1": Infinity}}' % date.today().isoformat(), encoding="utf-8")
os.environ["SOCIAL_DEMAND_FILE"] = str(Path(tempfile.gettempdir(), "inf_social_demand.json"))
chk("Infinity у показах не валить load_demand (фолбек)", sp.load_demand()[1] == {})
os.environ["SOCIAL_DEMAND_FILE"] = os.path.join(tempfile.gettempdir(), "no_such_social_demand_auto.json")

# SMM 19.12: Таро/ворожіння і «Кошики для іграшок» не постимо; цілі слова не чіпають «стародавні»/«загадане»
ES = [P(701, 'Карти для ворожіння "Таро" 78 шт'), P(702, 'Набір гадальних карт "Таро"'), P(703, "Карти Таро Райдера-Вейта"), P(704, "Книга: Динозаври та інші стародавні тварини"),
      P(705, "Гра Загадане число"), P(706, "Астрологічний набір"), P(707, "Кошик для іграшок тканинний"), P(708, "Конструктор Ракета")]
oes = {p["sku"] for p in sp._safe_and_rotated(ES, today=date(2026, 6, 10), card_meta={"707": ("кошики для іграшок", False)})}
chk("Таро/гадальні/астрологія відсіяні, кошик за категорією відсіяно", not (oes & {"701", "702", "703", "706", "707"}))
chk("«стародавні», «Загадане», ракета лишаються (цілі слова)", {"704", "705", "708"} <= oes)

# проводка load_products → load_demand з широким файлом (мутація «demand_imps не передається» має впасти)
with tempfile.TemporaryDirectory() as td:
    os.environ["SITE_DIR"] = td
    os.environ["SOCIAL_DEMAND_FILE"] = str(Path(td, "wide.json"))
    ns2 = 'xmlns:g="http://base.google.com/ns/1.0"'
    def it2(i, name):
        return ("<item><g:id>%s</g:id><title>%s</title><g:link>https://x/%s</g:link><g:image_link>https://i/%s.jpg</g:image_link>"
                "<g:price>200.00 UAH</g:price><g:availability>in stock</g:availability></item>" % (i, name, i, i))
    feed2 = '<?xml version="1.0"?><rss %s version="2.0"><channel>%s</channel></rss>' % (ns2, "".join(it2(100 + i, "Лялька Т%d" % i) for i in range(1, 25)) + "".join(it2(200 + i, "Пазл Т%d" % i) for i in range(1, 25)))
    fp2 = Path(td, "meta.xml"); fp2.write_text(feed2, encoding="utf-8")
    old_feed = sp.META_FEED; sp.META_FEED = fp2
    try:
        Path(td, "wide.json").write_text(json.dumps({"date": date.today().isoformat(), "ids": ["201", "202", "101"], "impressions": {"101": 1, "201": 90, "202": 9}}), encoding="utf-8")
        lp = [p["sku"] for p in sp.load_products()]
        chk("load_products: широкий файл керує (201 першим) і ваги тем діють (пазли переважають у 12 після блоку)", lp[0] == "201" and sum(1 for x in lp[3:15] if x.startswith("2")) >= 10)
    finally:
        sp.META_FEED = old_feed


print("\nALL OK" if not fails else "\nFAILED: %d" % fails)
sys.exit(1 if fails else 0)
