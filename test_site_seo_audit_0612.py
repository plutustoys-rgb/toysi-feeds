# -*- coding: utf-8 -*-
"""Регрес (SEO аудит сайту 06.12.2026, пп. 1, 3, 4):
 1) JSON-LD Product.description = наш текст картки (product_texts.json), опис постачальника лише коли нашого тексту нема (перевірка helper-ом);
 3) llms.txt: нові розділи («Подарунки на Новий рік і Різдво», «Добірки за бюджетом і віком») + блок фактів; сторінки, яких нема, пропускаються (без 404);
 4) about.html: ФОП і місто, JSON-LD OnlineStore (sameAs, contactPoint, legalName); головна лишається Organization."""
import json, re, sys, tempfile
from pathlib import Path
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).parent
sys.path.insert(0, str(HERE / "site"))
import build_site as bs

F = []
def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c: F.append(n)

# 1) helper
bs._PRODUCT_TEXTS = {"rt-1": "Перший абзац.\n\nДругий абзац.", "7": "  Текст   з\tпробілами. "}
chk("1: _product_text_plain: усі абзаци в один рядок", bs._product_text_plain("rt-1") == "Перший абзац. Другий абзац." and bs._product_text_plain("7") == "Текст з пробілами.")
chk("1: нема нашого тексту → порожньо (тоді береться опис постачальника)", bs._product_text_plain("rt-2") == "" and bs._product_text_plain("zz") == "")
src = (HERE / "site" / "build_site.py").read_text(encoding="utf-8")
chk("1: у Product-JSON-LD description = _cut(_product_text_plain(...) or plain, 500)", '"description": _cut(_product_text_plain(p["id"]) or plain, 500)' in src)

# 3) llms.txt
def llms(files):
    with tempfile.TemporaryDirectory() as d:
        out = Path(d)
        for f in files:
            (out / f).write_text("x", encoding="utf-8")
        old = bs.OUT; bs.OUT = str(out)
        try:
            bs.write_llms()
        finally:
            bs.OUT = old
        return (out / "llms.txt").read_text(encoding="utf-8")
NY = ["novorichnyi-podarunok-dytyni.html", "novorichnyi-podarunok-khlopchyku.html", "podarunok-na-rizdvo.html", "porady-shcho-podaruvaty-dytyni-na-novyi-rik-i-rizdvo.html", "rozmalovky-novorichni.html"]
BUD = ["podarunok-do-200-hrn.html", "podarunok-do-500-hrn.html", "podarunok-na-3-roky.html", "podarunok-na-10-rokiv.html"]
t = llms(["catalog.html", "about.html"] + NY + BUD)
chk("3: розділ «Подарунки на Новий рік і Різдво» з 5 збудованими сторінками", "## Подарунки на Новий рік і Різдво" in t and all(f"https://plutustoys.com.ua/{f}" in t for f in NY))
chk("3: розділ «Добірки за бюджетом і віком» з 4 збудованими сторінками", "## Добірки за бюджетом і віком" in t and all(f"https://plutustoys.com.ua/{f}" in t for f in BUD))
chk("3: не збудовані сторінки (…-khlopchyku Різдва, podarunok-do-100-hrn) не потрапили", "podarunok-na-rizdvo-khlopchyku" not in t and "podarunok-do-100-hrn" not in t)
chk("3: блок фактів лише з about.html: Нова Пошта, до 12:00, 14 днів, фіскальний чек", all(x in t for x in ("Новою Поштою", "до 12:00", "14 днів", "фіскальний чек")))
chk("3: без Миколая, без року старту й кількості замовлень", "Миколай" not in t and not re.search(r"20\d\d|замовлень", t))
t2 = llms(["catalog.html"])
chk("3: без about.html блоку фактів нема; без збудованих сезонних сторінок розділів нема", "Коротко про умови" not in t2 and "Новий рік" not in t2 and "бюджетом" not in t2)
chk("3: усі посилання абсолютні https://plutustoys.com.ua/", all(u.startswith("https://plutustoys.com.ua/") for u in re.findall(r"\]\((https://[^)]+)\)", t)))

# 4) about
about = bs._ABOUT
chk("4: «Про нас» містить ФОП і м. Київ", "ФОП Чечетенко Олександр Юрійович, м. Київ" in about and "{SELLER_NAME}" not in about)
_CAT_SENT = "Зараз у каталозі понад 25 тисяч товарів у наявності — у понад 200 категоріях."
chk("4: рік старту й кількість замовлень у «Про нас» не вказано (єдиний дозволений «понад N» — речення про розмір каталогу)", not re.search(r"з 20\d\d|\d+ замовлень|понад \d", about.replace(_CAT_SENT, "")))
chk("4: розмір каталогу в «Про нас» — заокруглений донизу, без точних чисел", "понад 25 тисяч товарів у наявності — у понад 200 категоріях" in about)
ld = bs.about_jsonld()
m = re.search(r'<script type="application/ld\+json">(.*?)</script>', ld, re.S)
d = json.loads(m.group(1).replace("\u003c", "<"))
chk("4: about JSON-LD: OnlineStore, legalName=ФОП, Київ/UA", d["@type"] == "OnlineStore" and d["legalName"] == bs.SELLER_NAME and d["address"]["addressLocality"] == "Київ" and d["address"]["addressCountry"] == "UA")
chk("4: about JSON-LD: sameAs (Instagram, Facebook, Pinterest, YouTube, TikTok) і contactPoint = як на головній",
    set(d["sameAs"]) == set(bs.SOCIAL_URLS + [bs.PINTEREST_URL, bs.YOUTUBE_URL, bs.TIKTOK_URL]) and d["contactPoint"][0]["telephone"] == "+380730150815")
home = bs.home_jsonld()
chk("4: головна лишається Organization (sameAs є) без OnlineStore", '"@type": "Organization"' in home and "OnlineStore" not in home and "sameAs" in home)
with tempfile.TemporaryDirectory() as dd:
    old = bs.OUT; bs.OUT = dd
    try:
        bs.write_trust_pages()
        ab = (Path(dd) / "about.html").read_text(encoding="utf-8"); ct = (Path(dd) / "contacts.html").read_text(encoding="utf-8")
    finally:
        bs.OUT = old
chk("4: about.html у збірці має JSON-LD OnlineStore і ФОП; contacts.html без OnlineStore", "OnlineStore" in ab and "ФОП Чечетенко" in ab and "OnlineStore" not in ct)
print("\nALL OK" if not F else f"\nFAIL: {len(F)}")
sys.exit(1 if F else 0)
