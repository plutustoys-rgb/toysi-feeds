#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_adult_gate.py — 06.12.2026 (слово власника: «у нас не тільки іграшки продаються, тому в окремому розділі і з питанням клієнту, чи є йому 18»; SEO 19:05).
Інваріанти розділу 18+ (site/adult_18.json: ids + categories):
(1) page(age_gate=True): inline-скрипт у <head> (клас age-pending), оверлей #age-gate з «Вам є 18?», кнопка «Так», посилання «Ні» на головну; БЕЗ noindex, БЕЗ редиректу (<meta refresh>, location);
    без age_gate — розмітка як була (жодного #age-gate);
(2) сторінка товару зі списку (за id і за категорією) і сторінка категорії з categories мають оверлей, текст товару ЛИШАЄТЬСЯ в HTML, не noindex; звичайні картки/категорії — без оверлею;
(3) картка 18+ не потрапляє в подарункові/сезонні добірки (_gift_ok), головну/чипи (is_home_excluded), «Додайте до замовлення» (_addon_ok), «Схожі» (build_similar_index), «Добірки» на картці (_collection_links), добори (selection_plan);
(4) реальний adult_18.json: id-и 302282, rt-69903, kv-765867 і категорія «Ігри 16+ та 18+» є; ті самі id мають ціль «Ігри 16+ та 18+» у category_overrides.json.
`python test_site_adult_gate.py` → exit 0/1."""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["AUDIT_NO_TELEGRAM"] = "1"
HERE = Path(__file__).parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(HERE / "site"))
sys.path.insert(0, str(HERE))
import build_site as bs  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


IMG = "data:image/gif;base64,R0lGODlhAQABAAAAACw="
base = {"name": "Гра-квест «Тест»", "category": "Розважальні", "price": 900, "contribution": 300, "stock": 5, "photo": IMG, "desc": "Опис гри для дорослих."}

# ── (1) page()
saved = bs._ADULT
bs._ADULT = {"ids": frozenset({"900001", "rt-X9"}), "cats": frozenset({"ігри 16+ та 18+"})}
try:
    pg = bs.page("Тест", "<h1>Тест</h1><p>Видимий текст.</p>", age_gate=True, canonical="x.html")
    pn = bs.page("Тест", "<h1>Тест</h1><p>Видимий текст.</p>", canonical="x.html")
    chk("age_gate: оверлей #age-gate з питанням «Вам є 18?»", 'id="age-gate"' in pg and "Вам є 18?" in pg and 'role="dialog"' in pg)
    chk("age_gate: кнопка «Так» (#age-yes) і «Ні» → головна", 'id="age-yes"' in pg and 'class="age-no" href="index.html"' in pg)
    chk("age_gate: inline-скрипт у <head> (age-pending, localStorage age18, cookie)", pg.index('classList.add("age-pending")') < pg.index("</head>") and 'localStorage.getItem("age18")' in pg and "age18=1;max-age=31536000" in pg)
    chk("age_gate: без noindex, без редиректу (meta refresh / location)", "noindex" not in pg and 'http-equiv="refresh"' not in pg and "location.href" not in pg and "location.replace" not in pg)
    chk("age_gate: текст сторінки лишається в HTML (не ховаємо від Google)", "<p>Видимий текст.</p>" in pg)
    chk("без age_gate: жодного оверлею й скрипта", "age-gate" not in pn and "age-pending" not in pn)
    css = (HERE / "site" / "assets" / "styles.css").read_text(encoding="utf-8")
    chk("CSS: .age-gate схований за замовчуванням, показується лише при html.age-pending", ".age-gate{display:none}" in css and "html.age-pending .age-gate{display:flex" in css)

    # ── (2) сторінки
    out = Path(tempfile.mkdtemp())
    bs.OUT = str(out)
    a_id = dict(base, id="900001")                                           # за id
    a_cat = dict(base, id="900002", category="Ігри 16+ та 18+")             # за категорією
    plain = dict(base, id="900003")
    for x in (a_id, a_cat, plain):
        bs.write_product(x, related=None, cat_slug={}, similar=[])
    pa, pc, pp = ((out / f"product-{i}.html").read_text(encoding="utf-8") for i in ("900001", "900002", "900003"))
    chk("картка зі списку (id): оверлей є, опис у HTML, не noindex", 'id="age-gate"' in pa and "Опис гри для дорослих." in pa and "noindex" not in pa)
    chk("картка 16+ з розділу (лише за категорією): оверлею НЕМА (SEO: 16+ — рекомендація видавця), але не noindex", "age-gate" not in pc and "noindex" not in pc)
    chk("звичайна картка: оверлею нема", "age-gate" not in pp)
    prods = [dict(base, id=str(910000 + i), category="Ігри 16+ та 18+", price=500 + i) for i in range(5)]
    cat_prods = [dict(base, id=str(920000 + i), category="Розважальні", price=300 + i) for i in range(5)]
    cl = ["Ігри 16+ та 18+", "Розважальні"]
    cs = {"Ігри 16+ та 18+": "igry-16-18", "Розважальні": "rozvazhalni"}
    bs.write_catalog("Каталог • Ігри 16+ та 18+", prods, cl, cs, "category-igry-16-18.html", active="Ігри 16+ та 18+")
    bs.write_catalog("Каталог • Розважальні", cat_prods, cl, cs, "category-rozvazhalni.html", active="Розважальні")
    ca = (out / "category-igry-16-18.html").read_text(encoding="utf-8")
    cp_ = (out / "category-rozvazhalni.html").read_text(encoding="utf-8")
    chk("сторінка розділу 18+: оверлей є, сітка карток у HTML, не noindex", 'id="age-gate"' in ca and 'class="card"' in ca and "noindex" not in ca)
    chk("звичайна категорія: оверлею нема", "age-gate" not in cp_)

    # ── (3) виключення
    ok_p = dict(base, id="900010", category="Конструктори")
    chk("_gift_ok: звичайна картка проходить, 18+ (id) і 18+ (категорія) — ні", bs._gift_ok(ok_p) and not bs._gift_ok(dict(ok_p, id="900001")) and not bs._gift_ok(dict(ok_p, category="Ігри 16+ та 18+")))
    chk("is_home_excluded: 18+ виключено, звичайна — ні", bs.is_home_excluded(dict(ok_p, id="rt-X9")) and not bs.is_home_excluded(ok_p))
    chk("_addon_ok: 18+ не пропонуємо як доповнення", bs._addon_ok(ok_p) and not bs._addon_ok(dict(ok_p, id="900001")))
    chk("_collection_links: на картці 18+ нема посилань «Добірки»", bs._collection_links(dict(ok_p, id="900001")) == [])
    idx = bs.build_similar_index([dict(ok_p, id="900020"), dict(ok_p, id="900001"), dict(ok_p, id="900021")])
    sim = bs.similar_products(idx, dict(ok_p, id="900020"))
    chk("«Схожі»: картка 18+ у списку схожих не з'являється", [q["id"] for q in sim] == ["900021"])
    chk("selection_plan: пул без карток 18+ (джерело: pool_all відфільтровано is_adult)", "and not is_adult(p)]" in (HERE / "site" / "build_site.py").read_text(encoding="utf-8").split("def selection_plan")[1].split("plan = []")[0])
finally:
    bs._ADULT = saved

# ── (4) реальні файли
real = bs._load_adult()
chk("adult_18.json: 12 id 18+ (16+ не мають оверлею) і категорія «Ігри 16+ та 18+»", {"302282", "rt-69903", "kv-765867", "170706", "289264", "218736", "239718", "210028", "257673", "257684", "257674", "289261"} <= real["ids"] and not ({"257677", "218738", "257682", "185081"} & real["ids"]) and "ігри 16+ та 18+" in real["cats"])
chk("adult_18.json: «Картини за номерами» 18+ (SEO 20.12, Pinterest 11.12): 32 з першого списку + rt-62659 і 290839; 196639 знято (не 18+); +rt-69349 (мозаїка); усього 47", set(["240419", "240429", "290850", "183259", "184875", "240421", "311127", "268224", "240370", "240448", "244477", "182834", "240407", "290838", "rt-31799", "rt-54422", "rt-51153", "rt-36870", "rt-25158", "rt-24187", "rt-55475", "rt-30659", "rt-58928", "rt-63380", "rt-38892", "rt-64517", "rt-31831", "rt-34372", "rt-31811", "rt-36447", "rt-46650", "rt-41429"]) <= real["ids"] and "196639" not in real["ids"] and {"rt-62659", "290839", "rt-69349"} <= real["ids"] and "rt-33711" not in real["ids"] and len(real["ids"]) == 47)
co = json.loads((HERE / "site" / "category_overrides.json").read_text(encoding="utf-8-sig"))
chk("category_overrides.json: 302282, rt-69903, kv-765867 → «Ігри 16+ та 18+»", all(co.get(i) == "Ігри 16+ та 18+" for i in ("302282", "rt-69903", "kv-765867", "170706")))
chk("зіпсований/відсутній adult_18.json не валить збірку (порожній розділ)", bs._load_adult(str(HERE / "no_such_adult.json")) == {"ids": frozenset(), "cats": frozenset()})

# ── (5) аудит 06.12: «Акції», запасні добірки головної, «Набори», бренди; зіпсований файл — голосне падіння
import json as _j
_saved2, _amin, _swe, _sa = bs._ADULT, bs.AKTSII_MIN, bs.SALE_WEEK_ENABLED, bs.SALE_ACTIVE
bs._ADULT = {"ids": frozenset({"900001"}), "cats": frozenset({"ігри 16+ та 18+"})}
bs.AKTSII_MIN, bs.SALE_WEEK_ENABLED, bs.SALE_ACTIVE = 1, True, True
try:
    sale = [dict(base, id=i, old_price=1200, category=c) for i, c in (("900001", "Розважальні"), ("900002", "Ігри 16+ та 18+"), ("900003", "Розважальні"))]
    chk("aktsii_pick: 18+ (id і категорія) не в «Акціях»", [q["id"] for q in bs.aktsii_pick(sale)] == ["900003"])
    chk("_brand_ok: 18+ не на сторінках брендів, звичайна — так", bs._brand_ok(dict(base, id="900003")) and not bs._brand_ok(dict(base, id="900001")) and not bs._brand_ok(dict(base, id="900002", category="Ігри 16+ та 18+")))
    src = (HERE / "site" / "build_site.py").read_text(encoding="utf-8")
    chk("home_more_picks (запасна гілка) і nabory_pick мають is_adult", "not is_adult(p) and p.get(\"contribution\") is not None" in src and "cat in NABORY_EXCLUDED_CATS or is_adult(p)" in src)
finally:
    bs._ADULT, bs.AKTSII_MIN, bs.SALE_WEEK_ENABLED, bs.SALE_ACTIVE = _saved2, _amin, _swe, _sa
_d = Path(tempfile.mkdtemp())
for _name, _txt in (("bad1.json", "{ not json"), ("bad2.json", _j.dumps({"ids": 5})), ("bad3.json", _j.dumps(["302282"])), ("bad4.json", _j.dumps({"ids": "302282"}))):
    (_d / _name).write_text(_txt, encoding="utf-8")
    try:
        bs._load_adult(str(_d / _name)); _raised = False
    except (ValueError, TypeError):
        _raised = True
    chk(f"зіпсований adult_18.json ({_name}) → голосна помилка, а не тихий вихід без розділу", _raised)

if F:
    print(f"\n❌ FAIL: {len(F)}")
    sys.exit(1)
print("\n✅ Розділ 18+: усі перевірки коректні.")
