#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_retained_auto.py — П.3 (SEO 05.12.2026): автоматичні retained-картки знятих товарів із показами GSC
(reports/gmc/gsc_keep_ids.json від gsc_report.py + кеш каталогу Toysi → build_site._auto_retained_from_gsc).
Перевіряє:
  а) _load_gsc_keep: нема файлу → {}, без шуму; застарілий (>21 доби від window_end), поламаний, без generated/items → {} із попередженням; id/покази валідуються;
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
def keepfile(items, gen="2026-12-05", name="keep.json", window_end=None):
    p = TMP / name
    doc = {"generated": gen, "window_days": 90, "source": "t.csv", "items": {k: ({"prom_ids": ["1"], "impressions": v, "clicks": 0} if not isinstance(v, dict) else v) for k, v in items.items()}}
    if window_end:
        doc["window_end"] = window_end
    write(p, doc)
    return str(p)


r, e = run(bs._load_gsc_keep, TODAY, str(TMP / "nope.json"))
chk("а: нема файлу → ({}, missing) без попереджень", r == ({}, "missing") and e == "")
r, e = run(bs._load_gsc_keep, TODAY, keepfile({"9001": 5, "9002": 0, "0123": 3, "abc": 4, "9003": True, "9004": None, "9005": "12", "9006": 7.0}))
chk(f"а: валідні: int>0, число-рядок, float; відхилені 0/bool/null/нецифрові ({r[0]}); відхилення названо", r[0] == {"9001": 5, "9005": 12, "9006": 7} and r[1] == "ok" and "відхилено 5" in e)
r, e = run(bs._load_gsc_keep, TODAY, keepfile({"9001": 5}, gen="2026-12-05", window_end="2026-11-14"))
chk("а: свіжість за window_end, не generated: window_end 21 день тому — ще дійсний", r == ({"9001": 5}, "ok"))
r, e = run(bs._load_gsc_keep, TODAY, keepfile({"9001": 5}, gen="2026-12-05", window_end="2026-11-13"))
chk("а: window_end 22 дні тому → stale + попередження (хоч generated свіжий)", r == ({}, "stale") and "застарів" in e)
r, e = run(bs._load_gsc_keep, TODAY, keepfile({"9001": 5}, gen="2026-11-20"))
chk("а: без window_end — за generated: 15 діб ще дійсний", r == ({"9001": 5}, "ok"))
bad = TMP / "bad.json"
write(bad, "{ не json")
r, e = run(bs._load_gsc_keep, TODAY, str(bad))
chk("а: поламаний JSON → broken + попередження", r == ({}, "broken") and "НЕ прочитано" in e)
write(bad, {"items": {"9001": {"impressions": 3}}})
r, e = run(bs._load_gsc_keep, TODAY, str(bad))
chk("а: без window_end/generated → broken + попередження", r == ({}, "broken") and "очікується" in e)
write(bad, [])
r, e = run(bs._load_gsc_keep, TODAY, str(bad))
chk("а: корінь — список → broken + попередження", r == ({}, "broken") and "очікується" in e)
r, e = run(bs._load_gsc_keep, TODAY, keepfile({"9001": None, "9002": "x", "9003": 0}))
chk("а: непорожній items, а валідних 0 → broken і ГОЛОСНЕ попередження (не мовчки)", r == ({}, "broken") and "жодної валідної" in e)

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
m, _ = run(bs._gsc_keep_sticky, {}, TODAY + timedelta(days=40), st)
chk("б: порожній keep (збій генератора): вже відомі id повертаються, файл не затирається", set(m) == {"9002"} and set(json.loads(Path(st).read_text(encoding="utf-8"))) == {"9002"})

# ═══ в/г) відбір, сховище і фото ═══
real_gone = json.load(open(HERE / "site" / "gone_redirects.json", encoding="utf-8"))["redirects"]
GID = sorted(real_gone)[0]
real_rm = json.load(open(HERE / "site" / "removed_pages.json", encoding="utf-8")).get("products") or {}
RID = sorted(i for i in real_rm if i.isdigit())[0] if real_rm else None
import forbidden_products as _fp  # noqa: E402
FID = sorted(i for i in _fp.FORBIDDEN_PRODUCT_IDS if str(i).isdigit())[0]
real_ex = json.load(open(HERE / "site" / "gsc_keep_exclude.json", encoding="utf-8")).get("products") or {}
EID = sorted(real_ex)[0]   # id із ручного виключення (276019)


def rec(pid, name="Сквіш «Кубик»", cat=CAT, price="100", pics=None):
    return {"id": str(pid), "name": name, "vendor": "T", "price": price, "stock": 0, "category_name": cat, "category_id": "10",
            "pictures": pics if pics is not None else [f"https://toysi.ua/p/enl_{pid}.jpg"], "barcode": "", "description": "Опис <b>товару</b>"}


cache = {i: rec(i) for i in ("9001", "9002", "9003", "9004", "9005", "9006", "9008", GID, FID, EID)}
cache["9003"]["category_name"] = "Категорії нема на сайті"
cache["9004"]["price"] = "0"
cache["9005"]["pictures"] = []
cache["9006"]["pictures"] = ["http://evil.example/x.jpg"]
cache["9008"]["name"] = "Іграшка (рос) для тесту"
if RID:
    cache[RID] = rec(RID)
cp_ = TMP / "cache.json"
write(cp_, cache)
keep_ids = {"9001": 9, "9002": 8, "9003": 7, "9004": 6, "9005": 5, "9006": 4, "9007": 3, "9008": 3, GID: 2, FID: 2, EID: 2, "7777": 1}   # 9007 — нема даних; 9008 — рос. назва; 7777 — у фіді (known)
if RID:
    keep_ids[RID] = 2
kp = keepfile(keep_ids, name="keep2.json")
calls = []
bs.price_of = lambda it: int(float(it["price"]) if "price" in it else it["site_price"])   # без прод-формули ціни: перевіряємо відбір, а не націнку
_n = [0]


def A(known, fetch, tag, cache_path=None, keep_path=None, feed=None, today=TODAY, cats=None, records=None, sticky=None):
    _n[0] += 1
    return run(bs._auto_retained_from_gsc, set(known), cats or {CAT}, today, fetch, str(TMP / f"img_{tag}"), str(cache_path or cp_), str(keep_path or kp),
               str(sticky or TMP / f"st_{tag}.json"), feed, str(records or TMP / f"rec_{tag}.json"))


def fake_fetch(url):
    calls.append(url)
    return JPEG


auto, e = A({"7777"}, fake_fetch, "a")
chk(f"в: опубліковано лише 9001 і 9002 ({sorted(auto)})", sorted(auto) == ["9001", "9002"])
it = auto.get("9001", {})
chk("в: форма елемента як у ручних retained (stock 0, retained, name, category_name, pictures, site_price)", it.get("stock") == "0" and it.get("retained") is True and it.get("name") == "Сквіш «Кубик»" and it.get("category_name") == CAT and it.get("site_price") == 100 and it.get("price") == 100 and it.get("description") == "")
chk("г: фото — власна адреса /retained_img_auto/<id>.jpg, файл є", it.get("pictures") == ["https://plutustoys.com.ua/retained_img_auto/9001.jpg"] and (TMP / "img_a" / "9001.jpg").read_bytes() == JPEG)
chk("в: попередження називає причини (нема даних / категорії / ціни / фото / фільтри)", all(x in e for x in ("нема даних", "категорії нема на сайті", "відсіяно фільтрами", "нема фото")))
chk("в: id з gone_redirects.json, removed_pages.json, forbidden, у фіді (7777) не публікуються", GID not in auto and (RID is None or RID not in auto) and FID not in auto and "7777" not in auto)
chk(f"в: id із gsc_keep_exclude.json ({EID}) не публікується і його фото не качається", EID not in auto and not any(EID in c for c in calls) and EID.isdigit() and EID in real_ex and "reason" in real_ex[EID])
chk(f"г: качалося рівно 2 фото — рос. назва (9008), forbidden та не-https-toysi (9006) НЕ качаємо ДО фільтрів: {calls}", sorted(calls) == ["https://toysi.ua/p/enl_9001.jpg", "https://toysi.ua/p/enl_9002.jpg"])
store = json.load(open(TMP / "rec_a.json", encoding="utf-8"))
chk("в: дані збережено у сховищі записів (кеш більше не потрібен)", {"9001", "9002"} <= set(store) and store["9001"]["site_price"] == 100 and store["9001"]["category_name"] == CAT)
calls.clear()
auto2, e2 = A({"7777"}, fake_fetch, "a")
chk("г: друга збірка — файли вже є, мережі не чіпаємо; результат той самий", calls == [] and sorted(auto2) == ["9001", "9002"])
# сховище → кеш Toysi більше не потрібен (оновився без знятих id / зник)
auto2b, e2b = A({"7777"}, fake_fetch, "a", cache_path=TMP / "no_cache_now.json")
chk("в: після зникнення id з кешу картка живе зі сховища (кеш оновився — мигання 200→410 нема)", sorted(auto2b) == ["9001", "9002"])
# не-зображення
auto3, e3 = A(set(), lambda u: b"<html>captcha</html>", "c")
chk("г: відповідь не-зображення → картку не публікуємо, файл не створено", auto3 == {} and not list((TMP / "img_c").glob("*.jpg")) and "не зображення" in e3)


def boom(u):
    raise OSError("timeout")


auto4, e4 = A(set(), boom, "d")
chk("г: мережева помилка → картку пропущено, збірка не падає", auto4 == {} and "не завантажено" in e4)
old_budget = bs.GSC_KEEP_MAX_NEW_PHOTOS
bs.GSC_KEEP_MAX_NEW_PHOTOS = 1
auto5, e5 = A(set(), fake_fetch, "e")
chk("г: ліміт спроб за збірку (1): публікується лише 1, решта — наступної", sorted(auto5) == ["9001"])
# пам'ять про збої: id з мертвим фото йде в кінець і не їсть бюджет інших
dead_calls = []


def dead_first(url):
    dead_calls.append(url)
    if url.endswith("enl_9001.jpg"):
        raise OSError("404")
    return JPEG


recp = TMP / "rec_f.json"
stp = TMP / "st_f.json"
a6, _ = A(set(), dead_first, "f", records=recp, sticky=stp)
chk("г: 1-й запуск (бюджет 1): спроба на найпоказовішому 9001 — мертве фото, нічого не опубліковано", a6 == {} and dead_calls == ["https://toysi.ua/p/enl_9001.jpg"])
a7, _ = A(set(), dead_first, "f", records=recp, sticky=stp)
chk("г: 2-й запуск: 9001 (збій) пішов у кінець, бюджет дістався 9002 → опубліковано 9002", sorted(a7) == ["9002"] and dead_calls[-1] == "https://toysi.ua/p/enl_9002.jpg")
bs.GSC_KEEP_MAX_NEW_PHOTOS = old_budget
# загальний часовий ліміт
old_sec = bs.GSC_KEEP_PHOTO_SECONDS
bs.GSC_KEEP_PHOTO_SECONDS = -1
calls.clear()
a8, e8 = A(set(), fake_fetch, "g")
bs.GSC_KEEP_PHOTO_SECONDS = old_sec
chk("г: вичерпано час на фото → мережі не чіпаємо, збірка не падає", a8 == {} and calls == [])
nocache, e6 = A(set(), fake_fetch, "h", cache_path=TMP / "no_cache.json")
chk("в: нема кешу й сховища → {} + голосне попередження, без падіння", nocache == {} and "кеш каталогу Toysi НЕ прочитано" in e6)
none, e7 = A(set(), fake_fetch, "i", keep_path=TMP / "nope.json")
chk("е: нема файлу keep і нема липкого списку → {} без попереджень", none == {} and e7 == "")
# сховище поновлюється з фіду, поки товар живий
feedrec = rec("9001", name="Сквіш «Живий»", price="150")
recp2 = TMP / "rec_j.json"
a9, e9 = A({"9001"}, fake_fetch, "j", feed={"9001": feedrec}, records=recp2)
store2 = json.load(open(recp2, encoding="utf-8"))
chk("в: id ще у фіді → не публікується (фід головніший), але дані записано у сховище", "9001" not in a9 and store2.get("9001", {}).get("name") == "Сквіш «Живий»" and store2["9001"]["site_price"] == 150)
a10, _ = A(set(), fake_fetch, "j", records=recp2, sticky=TMP / "st_j.json")
chk("в: після зникнення з фіду (кеш без id) картка береться зі сховища з даними живого товару", a10.get("9001", {}).get("name") == "Сквіш «Живий»" and a10["9001"]["site_price"] == 150)

# ═══ в3) зіпсоване сховище/липкий файл, ліміт кандидатів, передзавантаження фото ═══
badrec = TMP / "rec_bad.json"
write(badrec, {"9001": "x", "9002": {"name": "Сквіш", "category_name": CAT, "src": "https://toysi.ua/p/enl_9002.jpg", "site_price": 100, "photo_fail": "x"},
               "9003": {"name": "Без категорії", "site_price": 50, "src": "https://toysi.ua/p/enl_9003.jpg"}, "abc": {}})
try:
    ab, eb = A(set(), fake_fetch, "m", records=badrec)
    chk("в3: сховище неправильної форми не валить збірку; хибні записи відкинуто з попередженням; дані беруться з кешу", "відкинуто 4 записів" in eb and sorted(ab) == ["9001", "9002"])
except Exception as ex:  # noqa: BLE001
    chk(f"в3: сховище неправильної форми не валить збірку ({type(ex).__name__}: {ex})", False)
badst = TMP / "st_bad.json"
write(badst, "{ не json")
_, est = A(set(), fake_fetch, "n", sticky=badst)
chk("в3: поламаний липкий файл — попередження, збірка не падає", "липкий список НЕ прочитано" in est)
# ліміт: опублікована (фото є) не виштовхується; відсічення названо
old_max = bs.GSC_KEEP_MAX_ITEMS
bs.GSC_KEEP_MAX_ITEMS = 1
pre = TMP / "img_o"
pre.mkdir(exist_ok=True)
(pre / "9002.jpg").write_bytes(JPEG)   # 9002 уже опублікована раніше, хоч показів менше, ніж у 9001
ao, eo = run(bs._auto_retained_from_gsc, set(), {CAT}, TODAY, fake_fetch, str(pre), str(cp_), kp, str(TMP / "st_o.json"), None, str(TMP / "rec_o.json"))
bs.GSC_KEEP_MAX_ITEMS = old_max
chk("в3: ліміт кандидатів: уже опублікована (є фото) лишається, нова відсічена; є попередження «відсічено»", sorted(ao) == ["9002"] and "відсічено" in eo)
# передзавантаження фото, поки товар у фіді
calls.clear()
feed_live = {"9001": rec("9001", name="Сквіш «Ще живий»", price="150")}
ap, ep = A({"9001"}, fake_fetch, "p", feed=feed_live, records=TMP / "rec_p.json")
chk("в3: товар ще у фіді → не публікуємо, але фото вже скопійовано (на випадок зняття)", "9001" not in ap and (TMP / "img_p" / "9001.jpg").is_file() and "https://toysi.ua/p/enl_9001.jpg" in calls)
calls.clear()
aq, eq = A(set(), fake_fetch, "p", records=TMP / "rec_p.json", sticky=TMP / "st_p.json")
chk("в3: після зняття з фіду картка публікується без жодного завантаження (фото й дані вже наші)", "9001" in aq and calls == [] and aq["9001"]["name"] == "Сквіш «Ще живий»")

# передзавантаження: id з мертвим фото йде в кінець і не годується бюджетом щозбірки
feed_dead = {"9001": rec("9001", name="Мертве фото"), "9002": rec("9002", name="Живе фото")}
dead_calls2 = []


def dead_9001(url):
    dead_calls2.append(url)
    if url.endswith("enl_9001.jpg"):
        raise OSError("404")
    return JPEG


bs.GSC_KEEP_MAX_NEW_PHOTOS = 1
rp = TMP / "rec_pf.json"
for _ in range(2):
    A({"9001", "9002"}, dead_9001, "pf", feed=feed_dead, records=rp, sticky=TMP / "st_pf.json")
bs.GSC_KEEP_MAX_NEW_PHOTOS = old_budget
chk(f"в3: передзавантаження (бюджет 1): 1-й запуск пробує 9001 (мертве), 2-й — уже 9002 і фото є ({dead_calls2})", dead_calls2 == ["https://toysi.ua/p/enl_9001.jpg", "https://toysi.ua/p/enl_9002.jpg"] and (TMP / "img_pf" / "9002.jpg").is_file())

# ═══ в2) збій генератора keep: уже опубліковані не зникають ═══
sticky_p = TMP / "st_k.json"
rec_k = TMP / "rec_k.json"
good_keep = keepfile({"9001": 9, "9002": 8}, name="keep_k.json")
ak1, _ = A(set(), fake_fetch, "k", keep_path=good_keep, sticky=sticky_p, records=rec_k)
chk("в2: нормальний запуск: 9001, 9002 опубліковано", sorted(ak1) == ["9001", "9002"])
ak2, ek2 = A(set(), fake_fetch, "k", keep_path=TMP / "gone.json", sticky=sticky_p, records=rec_k)
chk("в2: файл keep ЗНИК → опубліковані лишаються (липкий список) + голосне попередження", sorted(ak2) == ["9001", "9002"] and "ВІДСУТНІЙ" in ek2)
ak3, ek3 = A(set(), fake_fetch, "k", keep_path=keepfile({"9001": 9}, window_end="2026-10-01", name="stale_k.json"), sticky=sticky_p, records=rec_k)
chk("в2: keep застарілий → опубліковані лишаються + попередження про застарілість", sorted(ak3) == ["9001", "9002"] and "застарів" in ek3)
ak4, _ = A(set(), fake_fetch, "k", keep_path=TMP / "gone.json", sticky=sticky_p, records=rec_k, today=TODAY + timedelta(days=61))
chk("в2: через 61 добу без keep липкий список спорожнів → картки зникають", ak4 == {})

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
    bs.GSC_KEEP_RECORDS_FILE = str(TMP / "rec_build.json")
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
write(kb, {"generated": date.today().isoformat(), "window_end": date.today().isoformat(), "window_days": 90, "source": "t", "items": {"9001": {"prom_ids": ["1"], "impressions": 12, "clicks": 1}}})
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
