#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_retained_auto.py — П.3 (SEO 05.12.2026): автоматичні retained-картки знятих товарів із показами GSC
(reports/gmc/gsc_keep_ids.json від gsc_report.py + кеш каталогу Toysi → build_site._auto_retained_from_gsc).
Перевіряє:
  а) _load_gsc_keep: нема файлу → {}, без шуму; застарілий (>14 діб), поламаний, без generated/items → {} із попередженням; id/покази валідуються;
  б) «липкість»: id лишається 60 діб після останньої появи в keep, далі зникає; файл стану пишеться;
  в) відбір: id із фіду/ручних retained, gone_redirects.json (301 на живий аналог) і removed_pages.json (410) не беруться; немає в кеші / немає категорії на сайті / немає ціни / немає фото — пропуск зі зведеним попередженням;
  г) фото: качається один раз у свою теку, наступна збірка бере файл (мережі не чіпає); не-зображення відхилено; ліміт нових фото за збірку;
  д) повний build() на синтетичному каталозі: сторінка product-<id>.html жива «Немає в наявності», НЕ в index.json, Є в sitemap-products, фото — наше (/retained_img_auto/);
  е) без файлу keep збірка така сама (картки нема)."""
import contextlib
import io
import json
import os
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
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


TMP = Path(tempfile.mkdtemp())
TODAY = date(2026, 12, 5)
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 2000 + b"\xff\xd9"
CAT = "Сквіші"


def write(path, obj):
    Path(path).write_text(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def keepfile(items, gen="2026-12-05", name="keep.json"):
    p = TMP / name
    write(p, {"generated": gen, "window_days": 90, "source": "t.csv", "items": {k: {"prom_ids": ["1"], "impressions": v, "clicks": 0} for k, v in items.items()}})
    return str(p)


def run(fn, *a, **k):
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        r = fn(*a, **k)
    return r, err.getvalue()


# ═══ а) читання keep ═══
r, e = run(bs._load_gsc_keep, TODAY, str(TMP / "nope.json"))
chk("а: нема файлу → {} без попереджень", r == {} and e == "")
r, e = run(bs._load_gsc_keep, TODAY, keepfile({"9001": 5, "9002": 0, "0123": 3, "abc": 4, "9003": True}))
chk(f"а: лише валідні id з impressions>0 ({r})", r == {"9001": 5})
r, e = run(bs._load_gsc_keep, TODAY, keepfile({"9001": 5}, gen="2026-11-20"))
chk("а: застарілий (15 діб) → {} + попередження", r == {} and "застарів" in e)
r, e = run(bs._load_gsc_keep, TODAY, keepfile({"9001": 5}, gen="2026-11-21"))
chk("а: рівно 14 діб — ще дійсний", r == {"9001": 5})
bad = TMP / "bad.json"
write(bad, "{ не json")
r, e = run(bs._load_gsc_keep, TODAY, str(bad))
chk("а: поламаний JSON → {} + попередження", r == {} and "НЕ прочитано" in e)
write(bad, {"items": {"9001": {"impressions": 3}}})
r, e = run(bs._load_gsc_keep, TODAY, str(bad))
chk("а: без generated → {} + попередження", r == {} and "очікується" in e)
write(bad, [])
r, e = run(bs._load_gsc_keep, TODAY, str(bad))
chk("а: корінь — список → {} + попередження", r == {} and "очікується" in e)

# ═══ б) липкість ═══
st = str(TMP / "sticky.json")
m, _ = run(bs._gsc_keep_sticky, {"9001": 7}, TODAY, st)
chk("б: 1-й запуск: keep → є, файл стану записано", m == {"9001": 7} and json.loads(Path(st).read_text(encoding="utf-8")) == {"9001": "2026-12-05"})
m, _ = run(bs._gsc_keep_sticky, {"9002": 3}, TODAY + timedelta(days=30), st)
chk("б: через 30 діб 9001 (не в keep) лишається, 9002 додано", set(m) == {"9001", "9002"} and m["9002"] == 3)
m, _ = run(bs._gsc_keep_sticky, {"9002": 3}, TODAY + timedelta(days=61), st)
chk("б: через 61 добу після останньої появи 9001 зникає; 9002 (оновлено на день 30) лишається", set(m) == {"9002"})
chk("б: стан зберігся без 9001", set(json.loads(Path(st).read_text(encoding="utf-8"))) == {"9002"})
m, _ = run(bs._gsc_keep_sticky, {"9002": 3}, TODAY + timedelta(days=62), str(TMP / "no_such_dir" / "sticky.json"))
chk("б: каталог стану можна створити; без прав/шляху збірка не падає", m == {"9002": 3})

# ═══ в/г) відбір і фото ═══
real_gone = json.load(open(HERE / "site" / "gone_redirects.json", encoding="utf-8"))["redirects"]
GID = sorted(real_gone)[0]
real_rm = json.load(open(HERE / "site" / "removed_pages.json", encoding="utf-8")).get("products") or {}
RID = sorted(i for i in real_rm if i.isdigit())[0] if real_rm else None


def rec(pid, name="Сквіш «Кубик»", cat=CAT, price="100", pics=None):
    return {"id": str(pid), "name": name, "vendor": "T", "price": price, "stock": 0, "category_name": cat, "category_id": "10",
            "pictures": pics if pics is not None else [f"https://toysi.ua/p/enl_{pid}.jpg"], "barcode": "", "description": "Опис <b>товару</b>"}


cache = {i: rec(i) for i in ("9001", "9002", "9003", "9004", "9005", "9006", GID)}
cache["9003"]["category_name"] = "Категорії нема на сайті"
cache["9004"]["price"] = "0"
cache["9005"]["pictures"] = []
cache["9006"]["pictures"] = ["http://evil.example/x.jpg"]
if RID:
    cache[RID] = rec(RID)
cp_ = TMP / "cache.json"
write(cp_, cache)
keep_ids = {"9001": 9, "9002": 8, "9003": 7, "9004": 6, "9005": 5, "9006": 4, "9007": 3, GID: 2, "7777": 1}   # 9007 — нема в кеші; 7777 — у фіді (known)
if RID:
    keep_ids[RID] = 2
kp = keepfile(keep_ids, name="keep2.json")
calls = []


def fake_fetch(url):
    calls.append(url)
    return JPEG


imgd = str(TMP / "img_auto")
bs.price_of = lambda it: int(float(it["price"]))   # без прод-формули ціни: перевіряємо відбір, а не націнку
auto, e = run(bs._auto_retained_from_gsc, {"7777"}, {CAT}, TODAY, fake_fetch, imgd, str(cp_), kp, str(TMP / "st2.json"))
chk(f"в: опубліковано лише 9001 і 9002 ({sorted(auto)})", sorted(auto) == ["9001", "9002"])
it = auto.get("9001", {})
chk("в: форма елемента як у ручних retained (stock 0, retained, name, category_name, pictures, site_price)", it.get("stock") == "0" and it.get("retained") is True and it.get("name") == "Сквіш «Кубик»" and it.get("category_name") == CAT and it.get("site_price") == 100 and it.get("price") == 100 and it.get("description") == "")
chk("г: фото — власна адреса /retained_img_auto/<id>.jpg, файл є", it.get("pictures") == ["https://plutustoys.com.ua/retained_img_auto/9001.jpg"] and (Path(imgd) / "9001.jpg").read_bytes() == JPEG)
chk("в: попередження називає причини (нема в кеші / категорії / ціни / фото)", all(x in e for x in ("нема в кеші", "категорії нема на сайті", "нема ціни", "нема фото")))
chk(f"в: id з gone_redirects.json ({GID}) не береться, незалежно від кешу", GID not in auto)
if RID:
    chk(f"в: id з removed_pages.json ({RID}) не береться", RID not in auto)
chk("в: id, що вже в каталозі збірки (7777), не береться", "7777" not in auto)
chk(f"г: качалося рівно 2 фото (дійсні 9001, 9002; 9006 — не https toysi.ua не качаємо) — {calls}", sorted(calls) == ["https://toysi.ua/p/enl_9001.jpg", "https://toysi.ua/p/enl_9002.jpg"])
calls.clear()
auto2, e2 = run(bs._auto_retained_from_gsc, {"7777"}, {CAT}, TODAY, fake_fetch, imgd, str(cp_), kp, str(TMP / "st2.json"))
chk("г: друга збірка — файли вже є, мережі не чіпаємо; результат той самий", calls == [] and sorted(auto2) == ["9001", "9002"])
# не-зображення
imgd2 = str(TMP / "img_auto2")
auto3, e3 = run(bs._auto_retained_from_gsc, set(), {CAT}, TODAY, lambda u: b"<html>captcha</html>", imgd2, str(cp_), kp, str(TMP / "st3.json"))
chk("г: відповідь не-зображення → картку не публікуємо, файл не створено", auto3 == {} and not list(Path(imgd2).glob("*.jpg")) and "не зображення" in e3)


def boom(u):
    raise OSError("timeout")


auto4, e4 = run(bs._auto_retained_from_gsc, set(), {CAT}, TODAY, boom, str(TMP / "img_auto3"), str(cp_), kp, str(TMP / "st4.json"))
chk("г: мережева помилка → картку пропущено, збірка не падає", auto4 == {} and "не завантажено" in e4)
old_budget = bs.GSC_KEEP_MAX_NEW_PHOTOS
bs.GSC_KEEP_MAX_NEW_PHOTOS = 1
auto5, e5 = run(bs._auto_retained_from_gsc, set(), {CAT}, TODAY, fake_fetch, str(TMP / "img_auto4"), str(cp_), kp, str(TMP / "st5.json"))
bs.GSC_KEEP_MAX_NEW_PHOTOS = old_budget
chk("г: ліміт нових фото за збірку (1): публікується лише 1, решта — наступної", sorted(auto5) == ["9001"])
nocache, e6 = run(bs._auto_retained_from_gsc, set(), {CAT}, TODAY, fake_fetch, imgd, str(TMP / "no_cache.json"), kp, str(TMP / "st6.json"))
chk("в: нема кешу каталогу → {} + голосне попередження, без падіння", nocache == {} and "кеш каталогу Toysi НЕ прочитано" in e6)
none, e7 = run(bs._auto_retained_from_gsc, set(), {CAT}, TODAY, fake_fetch, imgd, str(cp_), str(TMP / "nope.json"), str(TMP / "st7.json"))
chk("е: нема файлу keep → {} без попереджень", none == {} and e7 == "")

# ═══ д) повний build() ═══
def item(pid, name, category, price, stock=5):
    return {"id": str(pid), "name": name, "vendor": "T", "price": price, "stock": stock, "category_name": category, "category_id": "10",
            "pictures": [f"https://toysi.ua/p/enl_{pid}.jpg"], "barcode": "",
            "description": "Опис товару достатньої довжини для картки сайту, понад сорок символів.<br><b>Бренд:</b> Тест"}


catalog = {str(101 + i): item(101 + i, f"Сквіш {i}", CAT, 100 + i) for i in range(8)}
bs.tp.fetch_toysi_catalog = lambda: dict(catalog)
bs.tp.assert_catalog_size_sane = lambda c, *a, **k: None
bs.price_of = lambda it: int(it.get("site_price") or float(it["price"]))
bs.LIMIT = 0
import site_photo_probe  # noqa: E402
site_photo_probe.run = lambda idx: None
PT = TMP / "pt.json"
PT.write_text("{}", encoding="utf-8")
bs._PRODUCT_TEXTS_FILE = str(PT)
RV = TMP / "reviews.json"
RV.write_text(json.dumps({"_meta": {"exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "count": 0}}), encoding="utf-8")
bs._REVIEWS_FILE = str(RV)
write(TMP / "cache_b.json", {"9001": rec("9001", name="Сквіш «Масло» зі знятого товару")})


def build_with(keep_path):
    out = Path(tempfile.mkdtemp())
    bs.OUT = str(out)
    bs.GSC_KEEP_IMG_DIR = str(out / "retained_img_auto")
    bs.GSC_KEEP_FILE = keep_path
    bs.GSC_KEEP_STICKY_FILE = str(TMP / "st_build.json")
    bs.TOYSI_CACHE_FILE = str(TMP / "cache_b.json")
    bs.RETAINED_PRODUCTS_FILE = str(TMP / "no_manual.json")
    bs._fetch_keep_photo_bytes = lambda url: JPEG
    bs._today = lambda: date.today()
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        bs.build()
    return out, err.getvalue()


base, berr = build_with(str(TMP / "none.json"))
chk("е: без keep-файлу — 9001 нема, збірка без попереджень gsc_keep", not (base / "product-9001.html").exists() and "gsc_keep" not in berr)
kb = TMP / "keep_b.json"
write(kb, {"generated": date.today().isoformat(), "window_days": 90, "source": "t", "items": {"9001": {"prom_ids": ["1"], "impressions": 12, "clicks": 1}}})
out, err = build_with(str(kb))
f = out / "product-9001.html"
h = f.read_text(encoding="utf-8") if f.exists() else ""
chk("д: product-9001.html жива, «Немає в наявності», OutOfStock", f.exists() and "Немає в наявності" in h and "schema.org/OutOfStock" in h)
chk("д: фото — наша копія /retained_img_auto/9001.jpg (не toysi.ua), файл збережено", "retained_img_auto/9001.jpg" in h and "enl_9001.jpg" not in h and (out / "retained_img_auto" / "9001.jpg").exists())
ids = {str(x["id"]) for x in json.loads((out / "index.json").read_text(encoding="utf-8"))}
sm = "".join(p.read_text(encoding="utf-8") for p in out.glob("sitemap*.xml"))
chk("д: 9001 НЕ в index.json, Є в sitemap рівно один раз, без noindex", "9001" not in ids and sm.count("product-9001.html") == 1 and 'content="noindex' not in h)
chk("д: назва — з кешу", "Сквіш «Масло» зі знятого товару" in h)

# ═══ ж) проводка у build() ═══
src = (HERE / "site" / "build_site.py").read_text(encoding="utf-8")
chk("ж: build() викликає _auto_retained_from_gsc після ручних retained; фід головніший (setdefault)", "_auto = _auto_retained_from_gsc(set(cat)," in src and "cat.setdefault(_rid, _rit)" in src)
chk("ж: .gitignore має /site/retained_img_auto/", "/site/retained_img_auto/" in (HERE / ".gitignore").read_text(encoding="utf-8"))

if F:
    print(f"\n❌ ПРОВАЛЕНО: {len(F)}")
    sys.exit(1)
print("\nALL OK")
