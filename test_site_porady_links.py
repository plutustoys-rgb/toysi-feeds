#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_porady_links.py — 05.12.2026 (SEO: статті-поради з внутрішніми посиланнями на живі картки/категорії/добірки).
Інваріанти:
(1) [анкор](/файл.html) у тексті статті → <a href="файл.html">; посилання на сторінку, якої ця збірка не записала, → анкор без <a> + запис у PORADY_LINKS_DROPPED (нема 404 зі статті);
(2) блок із рядків «- …» → <ul><li>; решта абзаців → <p>; HTML у тексті екранується;
(3) у JSON-LD (FAQPage, Article.description) і мета-опис іде чистий текст без markdown;
(4) реальний site/porady.json: кожне «](» — коректне посилання формату [анкор](/файл.html) (без абсолютних/зовнішніх/неправильних), без грошових слів і кутових дужок;
(5) стаття лінкується зі сторінок подарунків із PORADY_FOR_GIFT (лише слаги, які існують у PORADY_SLUGS).
`python test_site_porady_links.py` → exit 0/1."""
import json
import os
import re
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


OK = {"product-111.html", "category-a.html"}
bs.PORADY_LINKS_DROPPED[:] = []
h = bs._porady_inline("Дивіться [картку «А»](/product-111.html) і [категорію](/category-a.html).", OK)
chk("посилання на існуючу сторінку → <a href> (відносно, без «/»)", h == 'Дивіться <a href="product-111.html">картку «А»</a> і <a href="category-a.html">категорію</a>.' and not bs.PORADY_LINKS_DROPPED)
h = bs._porady_inline("Є [зниклий товар](/product-999.html) тут.", OK)
chk("посилання на сторінку, якої нема в збірці → лише анкор, без <a>, запис у PORADY_LINKS_DROPPED", h == "Є зниклий товар тут." and bs.PORADY_LINKS_DROPPED == ["product-999.html"])
h = bs._porady_inline("[x](https://evil.example/a.html) [y](/../a.html) [z](/Product-1.html) <b>t</b> & q", OK)
chk("абсолютні/зовнішні/некоректні посилання не стають <a>; HTML екранується", "<a " not in h and "<b>" not in h and "&lt;b&gt;" in h and "&amp;" in h)
chk("ok=None → без перевірки наявності (усі коректні посилання)", bs._porady_inline("[a](/product-1.html)", None) == '<a href="product-1.html">a</a>')

t = "Вступ:\n\n- [Один](/product-111.html) — 5 шт.\n- Два <i>\n\nКінець [категорії](/category-a.html)."
ph = bs._porady_paras(t, OK)
chk("абзац → <p>, блок «- …» → <ul><li>, кінцевий абзац → <p>", ph == '<p>Вступ:</p><ul><li><a href="product-111.html">Один</a> — 5 шт.</li><li>Два &lt;i&gt;</li></ul><p>Кінець <a href="category-a.html">категорії</a>.</p>')
chk("багаторядковий абзац без «- » зливається в один <p>", bs._porady_paras("рядок 1\nрядок 2", OK) == "<p>рядок 1 рядок 2</p>")
chk("_porady_plain прибирає markdown-посилання", bs._porady_plain("див. [таблицю](/a.html) і [ще](/b.html)") == "див. таблицю і ще")

# ── повна сторінка статті
slug = bs.PORADY_SLUGS[-1]
art = {slug: {"title": "Тестова стаття", "published": "2026-12-05", "lead": "Вступ із [добіркою](/category-a.html).",
              "sections": [("Питання 1?", "Коротко.", "Текст:\n\n- [Картка](/product-111.html) — опис.\n- [Немає](/product-404.html) — зникла.\n\nКінець."),
                           ("Питання 2?", "Коротко 2.", "Абзац."), ("Питання 3?", "Коротко 3.", "Абзац.")],
              "faq": [("Що?", "Дивіться [категорію](/category-a.html).")]}}
out = Path(tempfile.mkdtemp())
bs.OUT = str(out)
bs.GIFT_BUILT[:] = []
bs.GIFT_ARTICLES_BUILT[:] = [(slug, art[slug]["title"])]
bs.PORADY_LINKS_DROPPED[:] = []
bs.write_porady(art, link_ok=OK)
pg = (out / f"{slug}.html").read_text(encoding="utf-8")
chk("сторінка: <ul> зі списком, живе посилання є, зниклої картки в <a> нема", '<ul><li><a href="product-111.html">Картка</a>' in pg and "product-404.html" not in pg and "Немає — зникла." in pg)
chk("FAQ-відповідь на сторінці має живе посилання", '<p>Дивіться <a href="category-a.html">категорію</a>.</p>' in pg)
lds = [json.loads(x.replace("\\u003c", "<")) for x in re.findall(r'<script type="application/ld\+json">(.*?)</script>', pg, re.S)]
faq_ld = next(d for d in lds if d["@type"] == "FAQPage")
art_ld = next(d for d in lds if d["@type"] == "Article")
chk("JSON-LD FAQPage — чистий текст без markdown/«<a»", faq_ld["mainEntity"][0]["acceptedAnswer"]["text"] == "Дивіться категорію." and "](" not in json.dumps(lds, ensure_ascii=False) and "<a " not in json.dumps(lds, ensure_ascii=False))
chk("Article.description і мета-опис без markdown", "](" not in art_ld["description"] and "](" not in re.search(r'<meta name="description" content="([^"]*)"', pg).group(1))
chk("писання в PORADY_LINKS_DROPPED: лише зникла картка", bs.PORADY_LINKS_DROPPED == ["product-404.html"])

# ── реальний site/porady.json
raw = json.load(open(HERE / "site" / "porady.json", encoding="utf-8"))
_rx = bs._PORADY_LINK_RX
bad_links, money, angle = [], [], []
_money = re.compile(r"₴|грн|гривн|\bціна\b|\bціни\b|\bціну\b|коштує|коштують", re.I)
_LEGACY = set(bs.PORADY_SLUGS[:5])   # статті 15.11 уже містять «до N грн» як назву добірки (дозволено: money_guard — для карток); нові статті — без грошових слів
for s_, a in raw.items():
    if s_.startswith("_"):
        continue
    blob = json.dumps(a, ensure_ascii=False)
    if blob.count("](") != len(_rx.findall(blob.replace("\\n", "\n"))):
        bad_links.append(s_)
    if s_ not in _LEGACY and _money.search(blob):
        money.append(s_)
    if "<" in blob or ">" in blob:
        angle.append(s_)
chk(f"реальний porady.json: усі «](» — коректні [анкор](/файл.html) (поганих: {bad_links})", not bad_links)
chk(f"реальний porady.json: без грошових слів ({money}) і кутових дужок ({angle})", not money and not angle)
chk("PORADY_FOR_GIFT посилається лише на slug з PORADY_SLUGS", all(x in bs.PORADY_SLUGS for v in bs.PORADY_FOR_GIFT.values() for x in v))
_css = (HERE / "site" / "assets" / "styles.css").read_text(encoding="utf-8")
chk("CSS: посилання в розділах статті і FAQ видимі (колір+підкреслення), не зливаються з текстом", ".porady-sec a" in _css and ".gift-faq a" in _css and ".porady-sec a:hover" in _css)
_NYART = "porady-shcho-podaruvaty-dytyni-na-novyi-rik-i-rizdvo"
_OFFSEASON = ["podarunok-do-%s-hrn" % s_ for s_ in (100, 150, 200, 250, 300, 400, 500, 1000)] + ["podarunok-na-4-roky", "podarunok-na-6-rokiv", "podarunok-na-8-rokiv"]
chk("SEO 21.12: бюджетні добірки і вікові 4/6/8 лінкують статтю про Новий рік і Різдво (поза сезоном стаття про Миколая схована — лишалося 0 посилань на порадник)", all(_NYART in bs.PORADY_FOR_GIFT[s_] for s_ in _OFFSEASON))
chk("PORADY_SLUGS без дублів", len(set(bs.PORADY_SLUGS)) == len(bs.PORADY_SLUGS))

if F:
    print(f"\n❌ FAIL: {len(F)}")
    sys.exit(1)
print("\n✅ Статті-поради: посилання — усі перевірки коректні.")
