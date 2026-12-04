#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_retained_products.py — картки без залишку заради відгуків (власник 04.12.2026): site/retained_products.json + _load_retained_products() у build_site.py.
Повний build() на синтетичному каталозі; дані — лише у тимчасових файлах. Перевіряє:
  а) без файлу збірка така сама, як була (позиція не з'являється);
  б) валідна позиція, якої нема у фіді: сторінка product-<id>.html ЖИВА, «Немає в наявності», schema.org/OutOfStock, кнопка вимкнена; блок «Відгуки покупців» і aggregateRating/review з reviews.json;
  в) така позиція НЕ потрапляє в index.json (каталог/пошук/фіди), але Є в sitemap-products (виняток SEO 04.12; звичайні OOS лишаються поза sitemap), без noindex;
  г) якщо id є у фіді — фід головніший (картка в наявності, не retained);
  д) невалідні записи (нема name/category/images/ціни, ціна 0/рядок/bool, нецифровий id) — пропуск з одним зведеним попередженням, збірка не падає;
  е) поламаний JSON / не той корінь — гучне попередження, збірка не падає, жодної retained-картки."""
import contextlib
import io
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ.setdefault("AUDIT_NO_TELEGRAM", "1")
for k in ("SITE_LIQPAY_LIVE", "SITE_SELLER_TAXID", "SITE_BUILD_LIMIT"):
    os.environ.pop(k, None)
sys.path.insert(0, str(HERE / "site"))
sys.path.insert(0, str(HERE))
import build_site as bs  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


def item(pid, name, category, price, stock=5):
    return {"id": str(pid), "name": name, "vendor": "T", "price": price, "stock": stock, "category_name": category, "category_id": "10",
            "pictures": [f"https://toysi.ua/p/enl_{pid}.jpg"], "barcode": "",
            "description": "Опис товару достатньої довжини для картки сайту, понад сорок символів.<br><b>Бренд:</b> Тест"}


CAT = "Сквіші"
catalog = {}
for i in range(8):
    catalog[str(101 + i)] = item(101 + i, f"Сквіш {i}", CAT, 100 + i)
catalog["888"] = item(888, "Звичайний сквіш без залишку", CAT, 160, stock=0)   # звичайний OOS: сторінка жива, але НЕ в sitemap
catalog["777"] = item(777, "Сквіш у фіді", CAT, 150)           # id є і у фіді, і в retained → фід головніший

bs.tp.fetch_toysi_catalog = lambda: catalog
bs.tp.assert_catalog_size_sane = lambda c, *a, **k: None
bs.price_of = lambda it: int(it.get("site_price") or it["price"])
bs.LIMIT = 0
import site_photo_probe  # noqa: E402
site_photo_probe.run = lambda idx: None

TMP = Path(tempfile.mkdtemp())
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
PT = TMP / "pt.json"
PT.write_text("{}", encoding="utf-8")
bs._PRODUCT_TEXTS_FILE = str(PT)
RV = TMP / "reviews.json"
RV.write_text(json.dumps({"_meta": {"exported_at": NOW, "count": 3},
                          "9001": [{"rating": 5, "text": "Швидко і добре, дякую!", "author": "Покупець", "date": "2026-11-24"}],
                          "9002": [{"rating": 4, "text": "Все добре.", "author": "Олена", "date": "2026-11-15"}],
                          "777": [{"rating": 5, "text": "Відгук на товар у фіді", "author": "Іван", "date": "2026-11-20"}]}, ensure_ascii=False), encoding="utf-8")
bs._REVIEWS_FILE = str(RV)

GOOD = {"name": "Сквіш антистрес «Кубик сира»", "site_price": 249, "category": CAT, "images": ["https://toysi.ua/p/1/enl_9001.jpg"], "description": ""}


def build_with(retained):
    """retained: None — файлу нема; dict/str — вміст файлу. Повертає (тека, stderr)."""
    out = Path(tempfile.mkdtemp())
    bs.OUT = str(out)
    fp = out / "retained_fixture.json"
    if isinstance(retained, str):
        fp.write_text(retained, encoding="utf-8")
    elif retained is not None:
        fp.write_text(json.dumps(retained, ensure_ascii=False), encoding="utf-8")
    bs.RETAINED_PRODUCTS_FILE = str(fp)
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        bs.build()
    return out, err.getvalue()


def rd(out, name):
    return (out / name).read_text(encoding="utf-8")


# ═══ а) без файлу ═══
base, base_err = build_with(None)
chk("а: без файлу — картки 9001 нема (410/відсутня)", not (base / "product-9001.html").exists())
chk("а: без файлу — жодного рядка retained_products.json у stderr", "retained_products" not in base_err)

# ═══ б/в/г) валідні позиції ═══
good2 = dict(GOOD, name="Сквіш «Масло»", images=["https://toysi.ua/p/2/enl_9002.jpg"], site_price=199)
dup = dict(GOOD, name="Інша назва з retained", images=["https://toysi.ua/p/enl_777.jpg"])
out, err = build_with({"items": {"9001": GOOD, "9002": good2, "777": dup}})
f1 = out / "product-9001.html"
chk("б: product-9001.html існує (живий, 200)", f1.exists())
h = rd(out, "product-9001.html") if f1.exists() else ""
chk("б: «Немає в наявності» на сторінці", "Немає в наявності" in h)
chk("б: schema.org/OutOfStock", "schema.org/OutOfStock" in h and "schema.org/InStock" not in h)
chk("б: кнопка кошика вимкнена (disabled)", '<button class="btn" disabled>Немає в наявності</button>' in h)
chk("б: блок «Відгуки покупців» і текст відгуку", 'id="reviews"' in h and "Швидко і добре, дякую!" in h)
chk("б: JSON-LD aggregateRating (1 відгук, ★5) і review", '"aggregateRating"' in h and '"reviewCount": "1"' in h and '"Review"' in h)
chk("б: назва в <h1>", "Сквіш антистрес «Кубик сира»" in h)
h2 = rd(out, "product-9002.html") if (out / "product-9002.html").exists() else ""
chk("б: 9002 — теж жива, відгук ★4", "Все добре." in h2 and '"ratingValue": "4' in h2)
idx = json.loads(rd(out, "index.json"))
ids = {str(x["id"]) for x in idx}
chk("в: 9001 і 9002 НЕ в index.json (каталог/пошук/фіди)", "9001" not in ids and "9002" not in ids)
sm_products = (out / "sitemap-products.xml").read_text(encoding="utf-8") if (out / "sitemap-products.xml").exists() else ""
sm_all = "".join(p.read_text(encoding="utf-8") for p in out.glob("sitemap*.xml"))
chk("в: 9001 і 9002 — у sitemap-products (виняток SEO 04.12)", "product-9001.html" in sm_products and "product-9002.html" in sm_products)
chk("в: кожна retained-адреса лише один раз у всіх sitemap", sm_all.count("product-9001.html") == 1 and sm_all.count("product-9002.html") == 1)
chk("в: звичайний OOS (888) жива сторінка, але НЕ в sitemap", (out / "product-888.html").exists() and "product-888.html" not in sm_all)
chk("в: retained-сторінка без noindex (index/follow)", 'content="noindex' not in h)
chk("в: сторінки категорії «Сквіші» не містять 9001", "product-9001.html" not in rd(out, "category-skvishi.html") if (out / "category-skvishi.html").exists() else True)
h777 = rd(out, "product-777.html")
chk("г: id є у фіді — фід головніший (у наявності, назва з фіду)", "Сквіш у фіді" in h777 and "schema.org/InStock" in h777 and "Інша назва з retained" not in h777)
chk("а/б: валідні позиції — без попередження про невалідні", "не опубліковано" not in err)

# ═══ д) невалідні ═══
bad = {"items": {"9001": GOOD,
                 "9003": dict(GOOD, name=""), "9004": dict(GOOD, category=""), "9005": dict(GOOD, images=[]), "9006": dict(GOOD, images=["http://x/1.jpg"]),
                 "9007": dict(GOOD, site_price=0), "9008": dict(GOOD, site_price="249"), "9009": dict(GOOD, site_price=True), "9010": dict(GOOD, site_price=12.5),
                 "abc": GOOD, "0123": GOOD, "9011": "не об'єкт"}}
out, err = build_with(bad)
chk("д: валідна 9001 лишається", (out / "product-9001.html").exists())
chk("д: жоден невалідний id не став сторінкою", not any((out / f"product-{k}.html").exists() for k in ("9003", "9004", "9005", "9006", "9007", "9008", "9009", "9010", "abc", "0123", "9011")))
chk("д: одне зведене попередження з кількістю 11", err.count("retained_products.json: не опубліковано 11") == 1)

# ═══ е) поламаний файл ═══
for label, content in (("битий JSON", "{ не json"), ("корінь — список", "[]"), ("items не об'єкт", '{"items": []}')):
    out, err = build_with(content)
    chk(f"е: {label} — збірка не впала, жодної retained-картки, є гучне попередження", not (out / "product-9001.html").exists() and "retained_products.json" in err)

# ═══ ж) відсів фільтрами збірки, валідація images, шиплений файл ═══
ru = dict(GOOD, name="Игрушка детская набор")                  # російська назва — фільтр циклу збірки відсіює; збірка має ГОЛОСНО це назвати
out, err = build_with({"items": {"9001": GOOD, "9020": ru}})
chk("ж: російськомовна retained-позиція відсіяна фільтром (сторінки нема)", not (out / "product-9020.html").exists())
chk("ж: відсіяну називає stderr (9020), звіт «опубліковано 1 із 2»", "9020" in err and "НЕ опубліковано" in err)
out, err = build_with({"items": {"9001": GOOD}})
chk("ж: усі опубліковано — без рядка «НЕ опубліковано»", "НЕ опубліковано" not in err and (out / "product-9001.html").exists())
out, err = build_with({"items": {"9021": dict(GOOD, images=["https://"]), "9022": dict(GOOD, images=["https://x"]), "9023": dict(GOOD, images=["https://host.ua/a b.jpg"]),
                                  "9024": dict(GOOD, images=['https://host.ua/a"><script>.jpg'])}})
chk("ж: images лише https://хост/шлях без пробілів/лапок/тегів — усі чотири відкинуті", not any((out / f"product-902{i}.html").exists() for i in (1, 2, 3, 4)))
chk("ж: у шиплений site/retained_products.json нема імен постачальників і службових приміток",
    not any(w in (HERE / "site" / "retained_products.json").read_text(encoding="utf-8-sig").lower() for w in ("toysi", "royaltoys", "kiddisvit", "vps", "код,")))
shipped = HERE / "site" / "retained_products.json"
if shipped.exists():
    bs.RETAINED_PRODUCTS_FILE = str(shipped)
    e2 = io.StringIO()
    with contextlib.redirect_stderr(e2), contextlib.redirect_stdout(io.StringIO()):
        got = bs._load_retained_products()
    chk("ж: шиплений файл проходить без попереджень і дає записи з валідною ціною/фото/категорією",
        not e2.getvalue() and got and all(v["site_price"] > 0 and v["pictures"] and v["category_name"] and v["stock"] == "0" for v in got.values()))
    own = [u for v in got.values() for u in v["pictures"]]
    chk("ж: фото шипленого файлу — наші власні (https://plutustoys.com.ua/retained_img/<id>.jpg) і файл є в репо (JPEG)",
        own and all(u.startswith("https://plutustoys.com.ua/retained_img/") and (HERE / "site" / "retained_img" / u.rsplit("/", 1)[1]).read_bytes()[:2] == bytes([0xFF, 0xD8]) for u in own))

print()
print("ALL OK" if not F else f"FAIL: {len(F)}")
sys.exit(1 if F else 0)
