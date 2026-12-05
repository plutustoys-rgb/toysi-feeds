#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_hub_no_mykolai.py — 05.12.2026 (слово власника через SEO: «миколай вже ви спізнились, упор на різдво та новий рік»; SEO 17:5x).
Після SEASON_HEADER_MYKOLAI_TO (4.12) Миколая немає в СПИСКАХ-НАВІГАЦІЇ: хаб podarunky.html (опис, перелік, ItemList, «Поради»), «Інші добірки подарунків» і «Поради» на сторінках подарунків,
«Інші поради» у статтях, чип «Миколай і Новий рік» (назва, сповіщення). Самі сторінки Миколая БУДУЮТЬСЯ і лишаються в sitemap (не видаляємо, без 301). У сезоні (1.11–4.12) усе як було.
`python test_site_hub_no_mykolai.py` → exit 0/1."""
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



IMG = "data:image/gif;base64,R0lGODlhAQABAAAAACw="
_n = [0]
W = ["Калина", "Мальви", "Барвінок", "Соняшник", "Лелека", "Журавель", "Ромашка", "Волошка", "Тополя", "Берегиня", "Веселка", "Зірка", "Ялинка", "Мрія", "Казка", "Промінь", "Хмаринка", "Джміль", "Метелик", "Бузок"]


def P(name, price, cat, desc="", contrib=60, stock=5, old=None):
    _n[0] += 1
    return {"id": str(7000 + _n[0]), "name": name, "category": cat, "price": price, "contribution": contrib, "stock": stock, "photo": IMG, "old_price": old, "desc": desc}


def many(fmt, n, price, cat_fmt, desc="", contrib=60, start=0):
    return [P(fmt.format(W[(start + i) % 20] + str(start + i)), price, cat_fmt.format(start + i), desc, contrib) for i in range(n)]


# ── вік з опису ──
A = bs.gift_min_age
chk("вік: «Рекомендовано для дітей від 3 років» → 3", A("Рекомендовано для дітей від 3 років") == 3.0)
chk("вік: «від 2-х років» → 2", A("Для малюків від 2-х років") == 2.0)
chk("вік: «від 6 міс» → 0,5 року", abs(A("Від 6 міс до 3 років") - 0.5) < 1e-9)
chk("вік: «3+» → 3", A("Позначка 3+ на коробці") == 3.0)
chk("вік: діапазон «5–7 років» → 5", A("Для дітей 5–7 років") == 5.0)
chk("вік: нема → None", A("Просто іграшка без віку") is None)
chk("вік: «Вік: 3 роки» (без «від») → 3", A("Вік: 3 роки") == 3.0 and A("Рекомендований вік 4 роки") is None or A("Вік: 3 роки") == 3.0)
chk("вік: «Час роботи від 2 годин» / «від 5 год» (години) → None", A("Час роботи від 2 годин") is None and A("Заряджається від 5 год") is None)
chk("вік: «Набір 3 + 1 в подарунок» → None; «3+» упритул → 3", A("Набір 3 + 1 в подарунок") is None and A("Для дітей 3+") == 3.0)
chk("вік: «від 1 года» → 1", A("Для малят от 1 года") == 1.0)
chk("вік: «N+» не плутається з кількістю («50+ деталей», «20+ елементів», «5+ кольорів», «3x3+ см») — аудит #1505", all(A(x) is None for x in ("Конструктор 50+ деталей", "Включає 20+ елементів", "Набір 5+ кольорів", "Розмір 3x3+ см")) and A("Позначка 12+") == 12.0 and A("Для віку 3+.") == 3.0)
chk("вік: HTML і &nbsp; не заважають", A("<p>Вік:&nbsp;від&nbsp;4 років</p>") == 4.0)

prods = []
prods += many("Іграшка вік3 «{}»", 40, 150, "Вік3-{}", "Рекомендовано для дітей від 3 років")
prods += many("Іграшка вік5 «{}»", 40, 250, "Вік5-{}", "Рекомендовано для дітей від 5 років", start=3)
prods += many("Іграшка вік1 «{}»", 40, 90, "Вік1-{}", "Вік: від 12 міс", start=5)
prods += many("Новорічна іграшка «{}»", 40, 320, "Нр{}", "Для малечі від 3 років", start=7)
prods += many("Звичайна іграшка «{}»", 40, 600, "Зв{}", "", start=9)
prods += [P("Автомат військовий іграшковий", 200, "Зброя-X", "від 5 років"), P("Іграшка з наслідком», Уцінка", 120, "Уцінка", "від 3 років", old=300),
          P("Книжка про звірят", 140, "Книги для малят", "від 3 років"), P("Іграшка нема в наявності", 140, "Нема", "від 3 років", stock=0)]
# 3 товари однієї категорії (ліміт 2 на категорію)
prods += [P(n_, 180, "ОднаКатегорія", "від 3 років", contrib=500) for n_ in ("Лялька Аліса", "Машинка Тріо", "Конструктор Місто")]
prods += [P(f"Іграшка 14+ {W[i]}{i}", 90, f"Дорослі{i}", "Для дітей 14+", contrib=400) for i in range(3)]
prods += [P(f"Безкоштовна {W[i]}{i}", 0, f"Нуль{i}", "від 3 років", contrib=400) for i in range(3)]

texts = {s: {"intro": f"Вступ для {s}. Другий абзац.\n\nТретє речення.", "faq": [{"q": f"Питання {i}?", "a": f"Відповідь {i}."} for i in range(3)]} for s, _h, _l, _r in bs.GIFT_PAGES}
tf = Path(tempfile.mkdtemp()) / "gift_pages.json"
tf.write_text(json.dumps(texts, ensure_ascii=False), encoding="utf-8")
lt = bs._load_gift_texts(str(tf))

MYK = ("podarunok-na-mykolaia", "podarunok-na-mykolaia-khlopchyku", "podarunok-na-mykolaia-divchynci")
ART_MYK = "porady-shcho-podaruvaty-na-mykolaia"
bs.HELOVIN_JSON = str(Path(tempfile.mkdtemp()) / "none.json")


def build(date):
    os.environ["SITE_PICK_DATE"] = date
    out = Path(tempfile.mkdtemp())
    bs.OUT = str(out)
    bs.GIFT_ARTICLES_BUILT[:] = [(ART_MYK, "Що подарувати на Миколая"), ("porady-podarunok-na-5-rokiv", "Подарунок на 5 років")]
    urls = bs.write_gift_pages(prods, lt)
    return out, urls


def ctx(date):
    out, urls = build(date)
    files = {u for u, _p, _f in urls}
    hub = (out / "podarunky.html").read_text(encoding="utf-8")
    p3 = (out / "podarunok-na-3-roky.html").read_text(encoding="utf-8")
    return out, files, hub, p3


for date, season in (("2026-12-02", True), ("2026-12-04", True), ("2026-12-05", False), ("2027-01-10", False)):
    out, files, hub, p3 = ctx(date)
    tag = f"{date} ({'сезон Миколая' if season else 'після сезону'})"
    chk(f"{tag}: сторінка Миколая БУДУЄТЬСЯ і є в sitemap-кортежах (у будь-яку дату)", "podarunok-na-mykolaia.html" in files and (out / "podarunok-na-mykolaia.html").exists())
    chk(f"{tag}: хаб {'лінкує' if season else 'НЕ лінкує'} на сторінки Миколая", ('href="podarunok-na-mykolaia.html"' in hub) == season)
    chk(f"{tag}: «Інші добірки» на сторінці «на 3 роки» {'лінкують' if season else 'НЕ лінкують'} на Миколая", ('href="podarunok-na-mykolaia.html"' in p3) == season)
    chk(f"{tag}: стаття Миколая {'є' if season else 'нема'} в «Порадах» хаба і сторінки подарунків", ((f'href="{ART_MYK}.html"' in hub) == season) and ((f'href="{ART_MYK}.html"' in p3) == season or ART_MYK not in bs.PORADY_FOR_GIFT["podarunok-na-3-roky"]))
    chk(f"{tag}: стаття про 5 років лишається в «Порадах» хаба", 'href="porady-podarunok-na-5-rokiv.html"' in hub)
    lds = [json.loads(x.replace("\\u003c", "<")) for x in re.findall(r'<script type="application/ld\+json">(.*?)</script>', hub, re.S)]
    il = next(d for d in lds if d["@type"] == "ItemList")
    urls_il = [e["url"] for e in il["itemListElement"]]
    chk(f"{tag}: ItemList хаба {'містить' if season else 'не містить'} Миколая; ItemList = перелік у видимому списку", ("/podarunok-na-mykolaia.html" in " ".join(urls_il)) == season and len(urls_il) == hub.split('aria-label="Добірки подарунків"')[1].split("</nav>")[0].count("<li>"))
    desc = re.search(r'<meta name="description" content="([^"]*)"', hub).group(1)
    lead = re.search(r'<p class="gift-hub-lead">Добірки іграшок у наявності: ([^<]*)</p>', hub).group(1)
    chk(f"{tag}: опис і вступ хаба {'з Миколаєм' if season else 'без Миколая, про Новий рік і Різдво'} ({lead!r})", ("Миколая" in lead) == season and ("Миколая" in desc) == season and "Новий рік" in lead and ("Різдво" in lead))
    # статті-поради: блок «Добірки товарів за темою» (write_porady) — аудит #2545
    art_slug = "porady-podarunok-na-5-rokiv"
    pj = {art_slug: {"title": "Подарунок на 5 років", "published": "2026-12-05", "lead": "Вступ.", "sections": [("Питання 1?", "Коротко.", "Текст."), ("Питання 2?", "Коротко 2.", "Абзац."), ("Питання 3?", "Коротко 3.", "Абзац.")], "faq": [("Що?", "Так.")]},
          ART_MYK: {"title": "Що подарувати на Миколая", "published": "2026-12-05", "lead": "Вступ.", "sections": [("Питання 1?", "Коротко.", "Текст."), ("Питання 2?", "Коротко 2.", "Абзац."), ("Питання 3?", "Коротко 3.", "Абзац.")], "faq": [("Що?", "Так.")]}}
    bs.GIFT_ARTICLES_BUILT[:] = [(art_slug, "Подарунок на 5 років"), (ART_MYK, "Що подарувати на Миколая")]
    bs.write_porady(pj, link_ok=None)
    leaks = [f for f in (art_slug, ART_MYK) for s in MYK if f'href="{s}.html"' in (out / f"{f}.html").read_text(encoding="utf-8")]
    chk(f"{tag}: у статтях-порадах (write_porady) посилання на Миколая {'є' if season else 'НЕМА'} (знайдено: {leaks})", bool(leaks) == season)
    # чип (вікно «ny» 25.11–31.12; у січні чипа нема взагалі)
    if not date.startswith("2026"):
        continue
    prods_ny = [P(f"Новорічна ялинка «{W[i % 20]}{i}»", 250, f"Ялинки{i}", "", contrib=70) for i in range(40)]
    cats = {}
    for p_ in prods_ny:
        cats.setdefault(p_["category"], []).append(p_)
    bs.OUT = str(out)
    w = bs.write_chip_pages(prods_ny, sorted(cats), {c: bs.slugify(c) for c in cats})
    cp = (out / bs.CHIP_PAGE_FILES["ny"]).read_text(encoding="utf-8")
    h1 = re.search(r'<h1[^>]*>(.*?)</h1>', cp, re.S).group(1)
    chk(f"{tag}: чип «ny» — H1 {h1!r}, сповіщення {'з Миколаєм' if season else 'без Миколая'}; адреса чипа та сама; посилання на хаб є", bs.CHIP_PAGE_FILES["ny"] in w and ((h1 == "Миколай і Новий рік") == season) and (("Миколая" in cp.split('class="sale-lead"')[1].split("</p>")[0]) == season) and 'href="podarunky.html"' in cp)
    chk(f"{tag}: у сповіщенні чипа після сезону — «Новий рік і Різдво»", season or "Подарунки на Новий рік і Різдво" in cp)
# footer: без прямих посилань на Миколая в усі дати
chk("footer(): посилань на сторінки Миколая нема (лише хаб)", "mykolai" not in bs.footer())
chk("myk_season(): межі 1.11–4.12", [(os.environ.__setitem__("SITE_PICK_DATE", d), bs.myk_season())[1] for d in ("2026-10-31", "2026-11-01", "2026-12-04", "2026-12-05", "2027-01-10")] == [False, True, True, False, False])

if F:
    print(f"\n❌ FAIL: {len(F)}")
    sys.exit(1)
print("\n✅ Хаб і списки без Миколая після 4.12 (у сезоні — як було): усі перевірки коректні.")
