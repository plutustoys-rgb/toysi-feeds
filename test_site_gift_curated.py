#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_gift_curated.py — 05.12.2026 (слово власника: «миколай вже ви спізнились, упор на різдво та новий рік»; SEO 16:42/16:44):
ручні добірки «Новорічний подарунок хлопчику/дівчинці» і «Подарунок на Різдво хлопчику/дівчинці» за id (site/gift_curated.json) + тексти в gift_pages.json.
Інваріанти:
(1) _curated_blocks: лише живі товари (у наявності, фото, ціна > 0, не уцінка); нема в каталозі — пропуск; дублі між блоками прибрано; порожній блок не виводиться; порядок id збережено;
(2) gift_pick з rule["curated"] = плоский список блоків; сторінка: <h1>, інтро, блоки <h2>+<p>+сітка, FAQPage, ItemList = видимі картки, не noindex;
(3) менше GIFT_MIN_ITEMS живих товарів → сторінку не будуємо (голосне попередження), без 404-посилань;
(4) реальні site/gift_curated.json і gift_pages.json: 4 slug є в GIFT_PAGES, H1 збігається, 28–36 id, без дублів між блоками, без грошових слів і кутових дужок, FAQ ≥3.
`python test_site_gift_curated.py` → exit 0/1."""
import io
import json
import os
import re
import sys
import tempfile
import contextlib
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
SLUG = "novorichnyi-podarunok-khlopchyku"


def prod(i, stock=5, price=200, photo=IMG, name=None):
    return {"id": str(i), "name": name or f"Тестова іграшка {i}", "category": f"Кат{i}", "price": price, "contribution": 60, "stock": stock, "photo": photo, "old_price": None, "desc": ""}


# ── (1) відбір
prods = [prod(i) for i in range(1, 31)]
prods[2]["stock"] = 0                       # 3: нема в наявності
prods[4]["photo"] = ""                      # 5: нема фото
prods[6]["price"] = 0                       # 7: ціни нема
prods[8]["name"] = "Іграшка — уцінка; дефект, зазначений у назві: «подряпина»"   # 9: уцінка
prods[10]["rt"] = True                      # 11: RoyalToys/KIDDISVIT не пускаємо на спец-сторінки подарунків
prods[11]["noindex"] = True                 # 12: noindex-картка
prods[12]["category"] = "Дитяча косметика"  # 13: категорія «космет…» виключена на сторінках подарунків (_gift_ok)
prods[13]["contribution"] = None            # 14: маржа невідома (_gift_ok)
cur = {SLUG: {"blocks": [{"h2": "А", "text": "Текст А.", "ids": ["1", "2", "3", "5", "7", "9", "11", "12", "13", "14", "999"]},
                         {"h2": "Б", "text": "Текст Б.", "ids": ["2", "10", "11"]},
                         {"h2": "В", "text": "Текст В.", "ids": ["3", "5"]}]}}
with contextlib.redirect_stderr(io.StringIO()) as _e:
    blocks = bs._curated_blocks(prods, SLUG, cur)
ids = [[p["id"] for p in its] for _h, _t, its in blocks]
chk(f"відбір: нема в наявності/фото/ціни/уцінка/rt/noindex/косметика/маржа невідома/невідомий id — пропущено; дубль «2» лише в 1-му блоці; порожній блок «В» не виводиться: {ids}", ids == [["1", "2"], ["10"]])
chk("відбір: порядок id збережено, h2/text як у файлі", [(h, t) for h, t, _i in blocks] == [("А", "Текст А."), ("Б", "Текст Б.")])
chk("відбір: про кожен непридатний id є голосне попередження", all(x in _e.getvalue() for x in ("3 ", "5 ", "7 ", "9 ", "11 ", "12 ", "13 ", "14 ", "999 ")) and "gift_curated" in _e.getvalue())
chk("відбір: невідомий slug → []", bs._curated_blocks(prods, "no-such", cur) == [])

# ── (2) сторінка
prods = [prod(i) for i in range(1, 41)]
cur = {SLUG: {"blocks": [{"h2": "Конструктори", "text": "Про конструктори.", "ids": [str(i) for i in range(1, 15)]},
                         {"h2": "Машинки", "text": "Про машинки.", "ids": [str(i) for i in range(15, 31)]}]}}
rule = {"curated": SLUG}
orig_load = bs._load_curated
bs._load_curated = lambda path=None: cur
try:
    items = bs.gift_pick(prods, rule)
    chk("gift_pick(curated) = плоский список блоків (30)", [p["id"] for p in items] == [str(i) for i in range(1, 31)])
    texts = {SLUG: {"intro": "Перший абзац.\n\nДругий абзац.", "faq": [(f"Питання {i}?", f"Відповідь {i}.") for i in range(3)]}}
    out = Path(tempfile.mkdtemp())
    bs.OUT = str(out)
    bs._CURATED_CACHE.clear()
    gp_saved = bs.GIFT_PAGES
    bs.GIFT_PAGES = ((SLUG, "Новорічний подарунок хлопчику", "Хлопчику", rule),)
    try:
        plan = bs.gift_plan(prods, texts)
        chk("план: сторінка будується (30 ≥ GIFT_MIN_ITEMS)", [s for s, _h, _l, _r, _i in plan] == [SLUG])
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            urls = bs.write_gift_pages(prods, texts, plan)
        pg = (out / f"{SLUG}.html").read_text(encoding="utf-8")
        chk("sitemap-кортеж сторінки є", (f"{SLUG}.html", "0.6", "weekly") in urls)
        chk("H1, canonical на себе, не noindex", '<h1 class="page">Новорічний подарунок хлопчику</h1>' in pg and f'rel="canonical" href="https://plutustoys.com.ua/{SLUG}.html"' in pg and "noindex" not in pg)
        chk("інтро: два абзаци", "<p>Перший абзац.</p>" in pg and "<p>Другий абзац.</p>" in pg)
        chk("блоки: <h2> + <p> + сітка в порядку файлу", pg.index("<h2>Конструктори</h2><p>Про конструктори.</p>") < pg.index("<h2>Машинки</h2><p>Про машинки.</p>") < pg.index("Питання й відповіді"))
        lds = [json.loads(x.replace("\\u003c", "<")) for x in re.findall(r'<script type="application/ld\+json">(.*?)</script>', pg, re.S)]
        il = next(d for d in lds if d["@type"] == "ItemList")
        chk(f"ItemList = видимі картки ({len(il['itemListElement'])} = {pg.count('<a class=\"card\"')} = 30)", len(il["itemListElement"]) == pg.count('<a class="card"') == 30)
        chk("FAQPage є", any(d["@type"] == "FAQPage" for d in lds))
    finally:
        bs.GIFT_PAGES = gp_saved
    # ── (3) замало живих → не будуємо
    few = [prod(i) for i in range(1, 41)]
    for p in few[10:]:
        p["stock"] = 0
    bs.GIFT_PAGES = ((SLUG, "Новорічний подарунок хлопчику", "Хлопчику", rule),)
    try:
        with contextlib.redirect_stderr(io.StringIO()) as _e2:
            plan2 = bs.gift_plan(few, texts)
        chk("замало живих товарів (10 < 12) → сторінку не будуємо, попередження в журнал", plan2 == [] and "лише 10" in _e2.getvalue())
    finally:
        bs.GIFT_PAGES = gp_saved
finally:
    bs._load_curated = orig_load

# ── (4) реальні файли
real = json.load(open(HERE / "site" / "gift_curated.json", encoding="utf-8"))
texts_real = bs._load_gift_texts()
pages = {s: (h, r) for s, h, _l, r in bs.GIFT_PAGES}
NEW = ("novorichnyi-podarunok-khlopchyku", "novorichnyi-podarunok-divchynci", "podarunok-na-rizdvo-khlopchyku", "podarunok-na-rizdvo-divchynci")
chk("gift_curated.json: лише відомі slug з rule curated=slug у GIFT_PAGES", set(real) <= set(NEW) and all(pages[s][1].get("curated") == s for s in NEW))
chk("кожна curated-сторінка має і добірку (gift_curated.json), і текст (gift_pages.json), або жодного (сторінку тоді не будуємо)", all((s in real) == (s in texts_real) for s in NEW))
chk("H1 у gift_curated.json = H1 у GIFT_PAGES", all(real[s]["h1"] == pages[s][0] for s in real))
_money = re.compile(r"₴|грн|гривн|\bціна\b|\bціни\b|\bціну\b|коштує|коштують|знижк|дешев", re.I)
for s in real:
    allids = [str(i) for b in real[s]["blocks"] for i in b["ids"]]
    chk(f"{s}: 28–36 id, без дублів, 4 блоки з h2/text ({len(allids)})", 28 <= len(allids) <= 36 and len(set(allids)) == len(allids) and len(real[s]["blocks"]) == 4 and all(b["h2"].strip() and b["text"].strip() and b["ids"] for b in real[s]["blocks"]))
    chk(f"{s}: лише числові Toysi-id (rt-/kv- на спец-сторінки подарунків не пускаємо: gift_plan без RT, картки noindex; аудит коду 05.12)", all(re.fullmatch(r"\d+", i) for i in allids))
    blob = json.dumps(real[s], ensure_ascii=False) + json.dumps(texts_real[s], ensure_ascii=False)
    chk(f"{s}: без грошових слів і кутових дужок; інтро ≥2 абзаців; FAQ ≥3", not _money.search(blob) and "<" not in blob and ">" not in blob and len(texts_real[s]["intro"].split("\n\n")) >= 2 and len(texts_real[s]["faq"]) >= 3)
# сторінки не мають перетинатися «хлопчику ↔ дівчинці» всередині одного свята
for a, b in ((NEW[0], NEW[1]), (NEW[2], NEW[3])):
    if a not in real or b not in real:
        continue
    ia = {str(i) for bl in real[a]["blocks"] for i in bl["ids"]}
    ib = {str(i) for bl in real[b]["blocks"] for i in bl["ids"]}
    chk(f"{a} ∩ {b} = ∅ (добірки хлопчику й дівчинці не повторюються)", not (ia & ib))

if F:
    print(f"\n❌ FAIL: {len(F)}")
    sys.exit(1)
print("\n✅ Ручні добірки подарунків (Новий рік / Різдво): усі перевірки коректні.")
