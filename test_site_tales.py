#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_tales.py — 20.12.2026 (SEO TALES1, рішення власника «Так, запускай»): розділ «Казки Плутуса».
Хаб /kazky-plutusa.html + сторінки /kazka-<slug>.html; тексти — site/tales.json (Копірайтер). Нема файлу/казок — розділу й посилань на нього нема.
Перевіряємо: завантажувач (кривий запис — голосно пропущено), порядок за n, Article + BreadcrumbList + canonical без noindex, вік/час читання/питання/м'яке посилання (лише на збудовану сторінку),
підвал, sitemap, llms.txt, прибирання застарілої казки; для реального site/tales.json (коли з'явиться) — правила власника до змісту (без грошових слів, Миколая, 18+, <>)."""
import contextlib
import io
import json
import os
import re
import struct
import sys
import tempfile
import zlib
from pathlib import Path

os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ["SITE_PICK_DATE"] = "2026-10-10"
HERE = Path(__file__).parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(HERE / "site"))
sys.path.insert(0, str(HERE))
import build_site as bs  # noqa: E402
import site_photo_probe  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


site_photo_probe.run = lambda idx: None
SITE = HERE / "site"
tmp = Path(tempfile.mkdtemp())


def tale(n, **kw):
    words = " ".join(["слово"] * 180)
    d = {"n": n, "title": f"Казка {n} — Казки Плутуса", "h1": f"Казка номер {n}", "description": f"Коротко про казку {n}.", "age": "3–6 років", "minutes": 4,
         "text": f"Перший абзац казки {n}. {words}\n\nДругий абзац.\nРядок вірша.", "questions": ["Хто допоміг Плутусу?", "Що було далі?"], "link": {"url": "catalog.html", "anchor": "Подивитися м'які іграшки"}}
    d.update(kw)
    return d


# ── (1) завантажувач ──
GOOD = {"kazka-b": tale(2), "kazka-a": tale(1), "_hub": {"h1": "Мої казки", "intro": "Вступ до розділу."}}
BAD = {"kazka-ok": tale(1), "Kazka-Bad": tale(2, h1="Інша 2"), "kazka-short": tale(3, h1="Інша 3", text="Занадто коротка казка."), "kazka-min0": tale(4, h1="Інша 4", minutes=0),
       "kazka-noq": tale(5, h1="Інша 5", questions=[]), "kazka-lt": tale(6, h1="Інша 6", text=tale(6)["text"] + " <b>"), "kazka-dup": tale(7, h1="Казка номер 1"),
       "kazka-nodate": tale(8, h1="Інша 8", published="20.12.2026"), "kazka-baddate": tale(11, h1="Інша 11", published="2026-13-45"), "kazka-nolink": tale(9, h1="Інша 9", link={"url": "http://evil.example/x", "anchor": "x"}), "kazka-abs": tale(10, h1="Інша 10", link={"url": "https://plutustoys.com.ua/podarunky.html", "anchor": "Подарунки"})}
(tmp / "g.json").write_text(json.dumps(GOOD, ensure_ascii=False), encoding="utf-8")
(tmp / "b.json").write_text(json.dumps(BAD, ensure_ascii=False), encoding="utf-8")
t_good, hub_good = bs._load_tales(str(tmp / "g.json"))
chk("завантажувач: порядок за полем n (kazka-a перед kazka-b), _hub підхоплено", list(t_good) == ["kazka-a", "kazka-b"] and hub_good["h1"] == "Мої казки" and hub_good["intro"] == "Вступ до розділу." and hub_good["title"] == bs.TALES_HUB_DEFAULT["title"])
err = io.StringIO()
with contextlib.redirect_stderr(err):
    t_bad, _h = bs._load_tales(str(tmp / "b.json"))
chk("кривий slug, короткий текст, minutes=0, нема питань, «<», дубль h1, кривий published — пропущено ГОЛОСНО; лишились kazka-ok і kazka-nolink (кривий link відкинуто, казка лишається)",
    set(t_bad) == {"kazka-ok", "kazka-nolink", "kazka-abs"} and t_bad["kazka-abs"]["link"]["url"] == "podarunky.html" and all(x in err.getvalue() for x in ("Kazka-Bad", "kazka-short", "kazka-min0", "kazka-noq", "kazka-lt", "kazka-dup", "kazka-nodate", "kazka-baddate")) and t_bad["kazka-nolink"]["link"] is None)
chk("немає файлу → розділу немає", bs._load_tales(str(tmp / "nope.json"))[0] == {})
(tmp / "garbage.json").write_text("{не json", encoding="utf-8")
with contextlib.redirect_stderr(io.StringIO()):
    chk("зіпсований файл → розділу немає, збірка не падає", bs._load_tales(str(tmp / "garbage.json"))[0] == {})

# ── (2) збірка ──
OUTD = Path(tempfile.mkdtemp())


def toysi(pid, name, cat, stock=5):
    return {"id": str(pid), "name": name, "vendor": "T", "price": 120 + pid % 100, "stock": stock, "category_name": cat, "category_id": "10", "pictures": [f"https://toysi.ua/p/enl_{pid}.jpg"],
            "description": "Опис товару достатньої довжини для картки сайту, понад сорок символів.", "params": {}, "url": f"https://toysi.ua/p/{pid}"}


catalog = {str(i): toysi(i, f"Іграшка {i}", "Машинки" if i % 2 else "Конструктори") for i in range(1, 41)}
bs.tp.fetch_toysi_catalog = lambda: dict(catalog)
bs.tp.assert_catalog_size_sane = lambda c, *a, **k: None
bs.CATEGORY_GROUPS_FILE = str(tmp / "none.json")
bs.SUPPLIER_RT_FILE = str(tmp / "no_rt.json")
bs.SUPPLIER_KV_FILE = str(tmp / "no_kv.json")
bs.COLORING_MANIFEST_FILE = str(tmp / "no_man.json")
bs.OUT = str(OUTD)
bs.TALES_FILE = str(tmp / "tales.json")


def build():
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        bs.build()
    return err.getvalue()


def pg(f):
    q = OUTD / f
    return q.read_text(encoding="utf-8") if q.exists() else ""


build()
chk("без tales.json: жодної сторінки kazka*/kazky*, у підвалі й llms.txt розділу нема", not list(OUTD.glob("kazk*.html")) and "kazky-plutusa" not in pg("index.html") and "Казки Плутуса" not in pg("llms.txt"))

TALES = {"kazka-pro-zaichyka": tale(1, h1="Казка про зайчика, який боявся темряви", title="Казка про зайчика, який боявся темряви — Казки Плутуса", link={"url": "category-masheni.html", "anchor": "Подивитися машинки"}),
         "kazka-pro-kotyka": tale(2, h1="Казка про котика, що загубив клубок", title="Казка про котика — Казки Плутуса"),
         "kazka-pro-dobro": tale(3, h1="Плутус і добре слово", title="Плутус і добре слово — Казки Плутуса")}
(tmp / "tales.json").write_text(json.dumps(TALES, ensure_ascii=False), encoding="utf-8")
err = build()
built = {q.name for q in OUTD.glob("kazk*.html")}
chk(f"збудовано хаб + 3 казки: {sorted(built)}", built == {"kazky-plutusa.html", "kazka-pro-zaichyka.html", "kazka-pro-kotyka.html", "kazka-pro-dobro.html"})
chk("link на небудовану сторінку (category-masheni.html) відкинуто ГОЛОСНО, казка лишилась", "category-masheni.html" in err and "Подивитися машинки" not in pg("kazka-pro-zaichyka.html"))
h = pg("kazka-pro-kotyka.html")
chk("казка: H1, «Вік: 3–6 років · Час читання: ≈ 4 хв», 2 питання, м'яке посилання (catalog.html), абзаци й рядки вірша (<br>), без форм/кошика-кнопок",
    '<h1 class="page tale-h1">Казка про котика, що загубив клубок</h1>' in h and "Вік: 3–6 років · Час читання: ≈ 4 хв" in h and h.count("<li>Хто допоміг Плутусу?</li>") == 1 and "Питання до дитини" in h
    and '<a href="catalog.html">Подивитися м&#x27;які іграшки</a>' in h.replace("&#39;", "&#x27;").replace("&apos;", "&#x27;") and "Другий абзац.<br>Рядок вірша." in h and "<form" not in h)
chk("казка: canonical на себе, без noindex, title з файлу, description, og:type=article", '<link rel="canonical" href="https://plutustoys.com.ua/kazka-pro-kotyka.html">' in h and "noindex" not in h and "<title>Казка про котика — Казки Плутуса</title>" in h and 'content="article"' in h)
ld = [json.loads(m) for m in re.findall(r'<script type="application/ld\+json">(.*?)</script>', h, re.S)]
art = next((x for x in ld if x.get("@type") == "Article"), {})
bc = next((x for x in ld if x.get("@type") == "BreadcrumbList"), {})
chk("Article: headline, inLanguage uk, author/publisher PlutusToys, datePublished = дата запуску, timeRequired PT4M, mainEntityOfPage",
    art.get("headline") == "Казка про котика, що загубив клубок" and art.get("inLanguage") == "uk" and art["author"]["name"] == "PlutusToys" and art["publisher"]["name"] == "PlutusToys"
    and art.get("datePublished") == bs.TALES_LAUNCH_DATE and art.get("timeRequired") == "PT4M" and art.get("mainEntityOfPage", "").endswith("/kazka-pro-kotyka.html"))
chk("BreadcrumbList: Головна › Казки Плутуса › казка (3 пункти, хаб з item)", [i["name"] for i in bc.get("itemListElement", [])] == ["Головна", "Казки Плутуса", "Казка про котика, що загубив клубок"] and bc["itemListElement"][1]["item"].endswith("/kazky-plutusa.html"))
hb = pg("kazky-plutusa.html")
ldh = [json.loads(m) for m in re.findall(r'<script type="application/ld\+json">(.*?)</script>', hb, re.S)]
cp = next((x for x in ldh if x.get("@type") == "CollectionPage"), {})
chk("хаб: H1 «Казки Плутуса», 3 казки за порядком n з описами, вік/час, ItemList із 3 url, без noindex",
    '<h1 class="page">Казки Плутуса</h1>' in hb and [m for m in re.findall(r'<li class="tale-card"><a href="(kazka-[^"]+)\.html">', hb)] == ["kazka-pro-zaichyka", "kazka-pro-kotyka", "kazka-pro-dobro"] and "Коротко про казку 2." in hb and "Вік: 3–6 років" in hb
    and len(cp.get("mainEntity", {}).get("itemListElement", [])) == 3 and "noindex" not in hb)
chk("підвал будь-якої сторінки має «Казки Плутуса» → хаб", 'href="kazky-plutusa.html">Казки Плутуса</a>' in pg("index.html") and 'href="kazky-plutusa.html">Казки Плутуса</a>' in h)
sm = "".join(q.read_text(encoding="utf-8") for q in OUTD.glob("sitemap-*.xml"))
chk("sitemap: хаб і 3 казки — рівно раз", all(sm.count(f"/{s}.html") == 1 for s in ("kazky-plutusa", *TALES)))
ll = pg("llms.txt")
chk("llms.txt: розділ «Казки Плутуса» — хаб і 3 казки", "## Казки Плутуса" in ll and all(f"/{s}.html" in ll for s in ("kazky-plutusa", *TALES)))
# ── (2б) CROSSLINK A1 (SEO 20.12): «Розмалюй Плутуса» — аркуш розмальовки (якір) або хаб; без розмальовок у збірці рядка нема ──
chk("без розмальовок у збірці: рядка «Розмалюй Плутуса» нема", "Розмалюй Плутуса" not in h and "Розмалюй Плутуса" not in pg("kazka-pro-zaichyka.html"))
with contextlib.redirect_stderr(io.StringIO()):
    _tc, _ = bs._load_tales(str(tmp / "col.json")) if (tmp / "col.json").write_text(json.dumps({"kazka-x": tale(1, coloring="plutus-shapka-mykolaia-rozmalovka"), "kazka-y": tale(2, h1="Інша 2", coloring="plutus-yalynka-rozmalovka"), "kazka-z": tale(3, h1="Інша 3", coloring="plutus-vikno-rozmalovka"), "kazka-w": tale(4, h1="Інша 4", coloring="Bad Id!")}, ensure_ascii=False), encoding="utf-8") else ({}, {})
chk("coloring: Миколай/ялинка/некоректний id відкидаються (лишається хаб), нормальний — приймається", [_tc[k]["coloring"] for k in ("kazka-x", "kazka-y", "kazka-z", "kazka-w")] == [None, None, "plutus-vikno-rozmalovka", None])


def _png(w=1240, h=1754):
    def chunk(t_, d_):
        return struct.pack(">I", len(d_)) + t_ + d_ + struct.pack(">I", zlib.crc32(t_ + d_) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"\x00" * 4)) + chunk(b"IEND", b"")


(OUTD / bs.COLORING_DIR).mkdir(parents=True, exist_ok=True)
_sheets = []
for i_, k_ in enumerate("abc"):
    (OUTD / bs.COLORING_DIR / f"plutus-test-{k_}-rozmalovka.png").write_bytes(_png())
    (OUTD / bs.COLORING_DIR / f"plutus-test-{k_}-rozmalovka.pdf").write_bytes(b"%PDF-1.4\n")
    _sheets.append({"id": f"plutus-test-{k_}-rozmalovka", "title": f"Плутус із гірляндою {k_}", "alt": f"Розмальовка: Плутус {k_}"})
(tmp / "man.json").write_text(json.dumps({"rozmalovky-dlia-ditei": {"sheets": _sheets}}, ensure_ascii=False), encoding="utf-8")
bs.COLORING_MANIFEST_FILE = str(tmp / "man.json")
bs.COLORING_TEXTS_FILE = str(SITE / "rozmalovky_texts.json")
_T2 = {k: dict(v) for k, v in TALES.items()}
_T2["kazka-pro-zaichyka"]["coloring"] = "plutus-test-b-rozmalovka"
_T2["kazka-pro-dobro"]["coloring"] = "plutus-nema-rozmalovka"
(tmp / "tales.json").write_text(json.dumps(_T2, ensure_ascii=False), encoding="utf-8")
err = build()
rz = pg("rozmalovky.html")
chk("розмальовки збудовано (хаб є), аркуші мають якорі id=<id аркуша>", 'id="plutus-test-b-rozmalovka"' in rz and rz.count('class="coloring-sheet"') == 3)
za = pg("kazka-pro-zaichyka.html")
chk("казка з coloring: «Розмалюй Плутуса: <назва аркуша>» → rozmalovky.html#<id>", '<b>Розмалюй Плутуса:</b> <a href="rozmalovky.html#plutus-test-b-rozmalovka">Плутус із гірляндою b</a>' in za)
chk("казка без coloring: рядок веде на хаб розмальовок", '<b>Розмалюй Плутуса:</b> <a href="rozmalovky.html">безкоштовні розмальовки з Плутусом для друку</a>' in pg("kazka-pro-kotyka.html"))
chk("coloring, якого нема на хабі: посилання на хаб + голосне попередження", 'href="rozmalovky.html">безкоштовні' in pg("kazka-pro-dobro.html") and "plutus-nema-rozmalovka" in err)
chk("смужка «Казки Плутуса» на хабі розмальовок і розмальовки в казці — взаємні", 'href="kazky-plutusa.html"><b>Казки Плутуса</b>' in rz)
chk("CROSSLINK A6: article:published_time і article:section у казці; og:title/description/image є", '<meta property="article:published_time" content="2026-12-20">' in za and '<meta property="article:section" content="Казки Плутуса">' in za and 'property="og:title"' in za and 'property="og:description"' in za and 'property="og:image"' in za)
(tmp / "tales.json").write_text(json.dumps(TALES, ensure_ascii=False), encoding="utf-8")

# ── (2в) CROSSLINK A3/A4/A5 (SEO 20.12, дані SMM): «Мульти з Плутусом» на хабі (3 останні Shorts, youtube-nocookie lazy, VideoObject), «Подивись мульт» у казці, TikTok у sameAs ──
VID = [{"id": f"vid{i:08d}", "title": f"Мульт {i}", "date": f"2026-12-{10 + i:02d}", "seconds": 12} for i in range(1, 6)]
(tmp / "vids.json").write_text(json.dumps({"channel": "https://www.youtube.com/@PlutusToys", "shorts": VID + [{"id": "bad", "title": "x", "date": "2026-12-01"}, {"id": "vid00000001", "title": "дубль", "date": "2026-12-01"}, {"id": "vid99999999", "title": "<b>", "date": "2026-12-01"}, {"id": "vid88888888", "title": "Дата", "date": "2026-13-45"}]}, ensure_ascii=False), encoding="utf-8")
with contextlib.redirect_stderr(io.StringIO()) as _e:
    _vm, _vl = bs._load_videos(str(tmp / "vids.json"))
chk("_load_videos: 5 коректних, за датою від нових; кривий id, дубль, «<», кривa дата — пропущено ГОЛОСНО", [v["id"] for v in _vl] == [f"vid{i:08d}" for i in (5, 4, 3, 2, 1)] and _e.getvalue().count("пропущено") == 4 and _vm["channel"].startswith("https://www.youtube.com/"))
chk("нема файлу відео → порожньо", bs._load_videos(str(tmp / "no.json")) == ({}, []))
bs.TALES_VIDEOS_FILE = str(tmp / "vids.json")
_T3 = {k: dict(v) for k, v in TALES.items()}
_T3["kazka-pro-kotyka"]["multy"] = True
(tmp / "tales.json").write_text(json.dumps(_T3, ensure_ascii=False), encoding="utf-8")
err = build()
hb = pg("kazky-plutusa.html")
ldv = [json.loads(m) for m in re.findall(r'<script type="application/ld\+json">(.*?)</script>', hb, re.S)]
vo = [x for x in ldv if x.get("@type") == "VideoObject"]
chk("хаб: «Мульти з Плутусом» — карусель з усіма 5 (5…1) як фасад click-to-load: ЖОДНОГО iframe і жодного запиту до YouTube/ytimg до кліку, кнопка з data-yt, посилання на Short і канал",
    "<h2>Мульти з Плутусом</h2>" in hb and "<iframe" not in hb and "youtube-nocookie" not in re.sub(r'<script type="application/ld\+json">.*?</script>', "", hb, flags=re.S) and "ytimg" not in re.sub(r'<script type="application/ld\+json">.*?</script>', "", hb, flags=re.S)
    and all(f'data-yt="vid{i:08d}"' in hb for i in (5, 4, 3, 2, 1)) and hb.count('class="tv-facade"') == 5 and 'class="tv-carousel"' in hb and hb.index('class="tale-grid') < hb.index('id="multy"') and 'href="https://www.youtube.com/shorts/vid00000005"' in hb and 'href="https://www.youtube.com/@PlutusToys"' in hb)
_appjs = (SITE / "assets" / "app.js").read_text(encoding="utf-8")
chk("app.js: після кліку по .tv-facade вставляє iframe youtube-nocookie лише з валідним 11-символьним id", ".tv-facade[data-yt]" in _appjs and "youtube-nocookie.com/embed/" in _appjs and "[A-Za-z0-9_-]{11}" in _appjs)
chk("хаб: VideoObject ×5 — name, description, thumbnailUrl (i.ytimg.com), uploadDate, duration PT12S, embedUrl", len(vo) == 5 and all(x["duration"] == "PT12S" and x["thumbnailUrl"].startswith("https://i.ytimg.com/vi/") and x["embedUrl"].startswith("https://www.youtube-nocookie.com/embed/") and re.fullmatch(r"2026-12-\d\dT00:00:00\+02:00", x["uploadDate"]) and x["description"] and x["name"] for x in vo))
kk = pg("kazka-pro-kotyka.html")
chk("казка з multy: м'яке посилання «Мульти з Плутусом» → kazky-plutusa.html#multy (без назви й id окремого Short); казка без multy — рядка нема; на хабі є id=multy",
    '<b>Подивись мульти про Плутуса:</b> <a href="kazky-plutusa.html#multy">Мульти з Плутусом</a>' in kk and "youtube.com/shorts" not in kk and "Подивись мульти" not in pg("kazka-pro-zaichyka.html") and 'id="multy"' in hb)
home = pg("index.html")
chk("A5: sameAs головної містить TikTok", bs.TIKTOK_URL == "https://www.tiktok.com/@plutustoys.ua" and "https://www.tiktok.com/@plutustoys.ua" in home)
bs.TALES_VIDEOS_FILE = str(tmp / "no_vids.json")
build()
chk("без plutus_videos.json: блоку «Мульти з Плутусом» і VideoObject нема", "Мульти з Плутусом" not in pg("kazky-plutusa.html") and "VideoObject" not in pg("kazky-plutusa.html"))
(tmp / "tales.json").write_text(json.dumps(TALES, ensure_ascii=False), encoding="utf-8")

# ── (2г) ДИЗАЙН (власник 20.12): плитки з обкладинками 4:3 на хабі, велика шапка в казці, og:image = обкладинка; без файлу — заглушка з маскотом і казка без шапки ──
chk("без обкладинок: хаб — сітка плиток із заглушкою (маскот), у казці шапки нема, og:image — загальний, «Інші казки» — плитки", 'class="tale-grid tale-grid-hub"' in hb and hb.count('class="tale-card"') == 3 and hb.count('class="tale-card-img ph"') == 3 and "tale-hero" not in h and 'class="tale-grid"' in h and h.count('class="tale-card"') == 2 and bs.OG_IMAGE in h)
(OUTD / bs.TALES_IMG_DIR).mkdir(parents=True, exist_ok=True)
(OUTD / bs.TALES_IMG_DIR / "kazka-pro-kotyka.jpg").write_bytes(b"\xff\xd8\xff\xd9")
build()
h = pg("kazka-pro-kotyka.html")
hb = pg("kazky-plutusa.html")
chk("з обкладинкою: шапка 4:3 у казці (alt, width/height, fetchpriority), плитка на хабі з тією ж картинкою, у «Інших казках» інших казок, og:image і Article.image = обкладинка",
    '<figure class="tale-hero"><img src="tales_img/kazka-pro-kotyka.jpg" alt="Ілюстрація до казки: Казка про котика, що загубив клубок" width="1280" height="960"' in h and 'fetchpriority="high"' in h
    and 'content="https://plutustoys.com.ua/tales_img/kazka-pro-kotyka.jpg"' in h and '"image": "https://plutustoys.com.ua/tales_img/kazka-pro-kotyka.jpg"' in h.replace('\\/', '/')
    and 'src="tales_img/kazka-pro-kotyka.jpg"' in hb and hb.count('class="tale-card-img ph"') == 2 and 'tales_img/kazka-pro-kotyka.jpg' in pg("kazka-pro-dobro.html") and "tale-hero" not in pg("kazka-pro-dobro.html"))
(OUTD / bs.TALES_IMG_DIR / "kazka-pro-kotyka.jpg").unlink()
build()

# застаріла казка прибирається
(tmp / "tales.json").write_text(json.dumps({k: v for k, v in TALES.items() if k != "kazka-pro-dobro"}, ensure_ascii=False), encoding="utf-8")
build()
chk("казку прибрано з tales.json → її сторінка зникла з сайту, хаб оновлено", not (OUTD / "kazka-pro-dobro.html").exists() and "kazka-pro-dobro" not in pg("kazky-plutusa.html") and "kazka-pro-dobro" not in pg("llms.txt"))
(tmp / "tales.json").unlink()
build()
chk("tales.json зник → розділ зник повністю (сторінки, підвал)", not list(OUTD.glob("kazk*.html")) and "kazky-plutusa" not in pg("index.html"))

# ── (3) реальний site/tales.json (коли Копірайтер здасть): правила власника до змісту ──
real_p = SITE / "tales.json"
if real_p.exists():
    real, rhub = bs._load_tales(str(real_p))
    raw = json.loads(real_p.read_text(encoding="utf-8"))
    n_raw = len([k for k in raw if not k.startswith("_")])
    chk(f"реальний tales.json: усі {n_raw} казок проходять завантажувач (без тихих втрат)", len(real) == n_raw and n_raw >= 1)
    BADW = re.compile(r"₴|грн|гривн|\bціна\b|\bціни\b|\bціну\b|знижк|безкоштовн\w* доставк|купуйте|замовляйте|замовте|Микола|Николая|18\+|зрубан|на цій сторінці|шукають як|шукають «", re.I)
    chk("реальні казки: без грошових слів, закликів «купуйте», доставки, Миколая, 18+, «шукають», зрубаних ялинок", not any(BADW.search(json.dumps(e, ensure_ascii=False)) for e in real.values()))
    chk("реальні казки: 400–700 слів, title ≤ TITLE_MAX, description ≤ DESC_MAX, 2–3 питання, унікальні title", all(400 <= bs._tales_words(e["text"]) <= 700 and len(e["title"]) <= bs.TITLE_MAX and len(e["description"]) <= bs.DESC_MAX and 2 <= len(e["questions"]) <= 3 for e in real.values())
        and len({e["title"] for e in real.values()}) == len(real))

real_v = SITE / "plutus_videos.json"
if real_v.exists():
    _rm, _rv = bs._load_videos(str(real_v))
    _rawv = json.loads(real_v.read_text(encoding="utf-8"))
    chk("реальний plutus_videos.json: усі Shorts проходять завантажувач (без тихих втрат), канал і TikTok задано; у казках нема застарілого поля short", len(_rv) == len(_rawv["shorts"]) >= 3 and _rm.get("channel") and _rm.get("tiktok") == bs.TIKTOK_URL
        and not any("short" in e for e in real.values()))

_np = bs._tales_paras("— Я буду поруч, — сказав Плутус. Він і я в лісі.\n\nВ лісі жив заєць — маленький.")
chk("книжкова типографіка: однолітерні слова й тире не відриваються від сусіднього слова (nbsp)",
    "—\u00a0Я\u00a0буду" in _np and "\u00a0— сказав" in _np and "Він і\u00a0я\u00a0в\u00a0лісі" in _np and "<p>В\u00a0лісі" in _np and "заєць\u00a0— маленький" in _np)
chk("типографіка: слово після апострофа (подвір'я) не вважається однолітерним, діалог після <br> теж склеюється з тире",
    "подвір&#x27;я стало" in bs._tales_paras("У подвір'я стало тихо.") and "<br>—\u00a0Я" in bs._tales_paras("Рядок.\n— Я йду."))
chk("типографіка не чіпає слів, що містять однолітерні склади", "Плутус" in _np and "\u00a0лутус" not in _np)

import tempfile as _tf
_old_out = bs.OUT
with _tf.TemporaryDirectory() as _td:
    os.makedirs(os.path.join(_td, "video_thumbs"))
    open(os.path.join(_td, "video_thumbs", "abcdefghijk.jpg"), "wb").write(b"x")
    bs.OUT = _td
    chk("обкладинка мульта: є файл video_thumbs/<id>.jpg — своя копія 9:16 (без URL YouTube), нема файлу або id некоректний — маскот",
        'class="tv-thumb" src="video_thumbs/abcdefghijk.jpg"' in bs._video_thumb_img("abcdefghijk") and "ytimg" not in bs._video_thumb_img("abcdefghijk")
        and "plutus_mascot_s.png" in bs._video_thumb_img("zzzzzzzzzzz") and "plutus_mascot_s.png" in bs._video_thumb_img("../etc/passwd"))
bs.OUT = _old_out
if real_v.exists():
    chk("реальні Shorts: для кожного id є кадр site/video_thumbs/<id>.jpg (360×640, ≤60 KB)",
        all((SITE / "video_thumbs" / f"{v['id']}.jpg").is_file() and (SITE / "video_thumbs" / f"{v['id']}.jpg").stat().st_size <= 60000 for v in _rawv["shorts"]))

print("\n" + ("ALL OK" if not F else f"FAIL: {len(F)}"))
sys.exit(1 if F else 0)
