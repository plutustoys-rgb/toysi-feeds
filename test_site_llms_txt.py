# -*- coding: utf-8 -*-
"""Регрес (SEO 23.11): /llms.txt — короткий опис для ШІ-пошуку. Без цін/обіцянок/грн, лише збудовані сторінки, абсолютні https-посилання."""
import re, sys, tempfile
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

with tempfile.TemporaryDirectory() as d:
    out = Path(d)
    for f in ("catalog.html", "brendy.html", "podarunky.html", "rozmalovky.html", "category-pisochni-nabory.html", "about.html",
              "category-skvishi.html", "brend-baby-born.html", "brend-funko-pop.html", "group-konstruktory.html", "group-sporttovary.html"):
        (out / f).write_text("x", encoding="utf-8")
    old = bs.OUT
    bs.OUT = str(out)
    try:
        bs.write_llms()
    finally:
        bs.OUT = old
    t = (out / "llms.txt").read_text(encoding="utf-8")

chk("заголовок і опис: PlutusToys, інтернет-магазин дитячих іграшок, Україна", t.startswith("# PlutusToys") and "Інтернет-магазин дитячих іграшок в Україні" in t)
links = re.findall(r"\]\((https://[^)]+)\)", t)
chk("лише збудовані сторінки (11 з 11 створених; решту пропущено)", len(links) == 11)
chk("посилання абсолютні на https://plutustoys.com.ua/", all(u.startswith("https://plutustoys.com.ua/") for u in links))
chk("хаби: brendy, podarunky, rozmalovky", all(f"https://plutustoys.com.ua/{h}.html" in links for h in ("brendy", "podarunky", "rozmalovky")))
B = "https://plutustoys.com.ua/"
chk("category-skvishi.html у «Популярні категорії» (SEO 16.12: №1 вхід з ChatGPT)", f"- [Сквіші]({B}category-skvishi.html)" in t and t.index("## Популярні категорії") < t.index("category-skvishi.html") < t.index("## Бренди"))
chk("секція «Бренди»: збудовані brend-* (2 з 8), незбудований brend-bratz пропущено", "## Бренди\n" in t and f"]({B}brend-baby-born.html)" in t and f"]({B}brend-funko-pop.html)" in t and "brend-bratz" not in t)
chk("секція «Розділи каталогу»: збудовані group-* (2 з 20), решту пропущено", "## Розділи каталогу\n" in t and f"- [Конструктори]({B}group-konstruktory.html)" in t and f"- [Спорттовари]({B}group-sporttovary.html)" in t and t.count("group-") == 2)
_ls = [(f, l) for _, it in bs.LLMS_SECTIONS for f, l in it]
chk("у LLMS_SECTIONS 8 брендів і 20 розділів, без дублів файлів", sum(f.startswith("brend-") for f, _ in _ls) == 8 and sum(f.startswith("group-") for f, _ in _ls) == 20 and len({f for f, _ in _ls}) == len(_ls))
chk("без цін і обіцянок (грн/₴/безкоштовн/гарант/знижк)", not re.search(r"грн|₴|безкоштовн|гарант|знижк|найкращ|дешев", t, re.I))
chk("без вкладених < > і CRLF", "<" not in t and ">" not in t.replace("> Інтернет", "") and "\r" not in t)
chk("sameAs головної містить Pinterest і YouTube", bs.PINTEREST_URL == "https://www.pinterest.com/plutustoys/" and bs.PINTEREST_URL in bs.home_jsonld() and bs.YOUTUBE_URL in bs.home_jsonld())
src = (HERE / "site" / "build_site.py").read_text(encoding="utf-8")
chk("write_llms() у build() викликається ПІСЛЯ кроку прибирання застарілих сторінок (аудит #2039: старий файл не потрапляє в llms.txt і не зникає після)",
    src.index("    write_llms()   #") > src.index("# 8) ПРИБИРАННЯ ЗАСТАРІЛИХ") and src.count("write_llms()") == 2)
print("\nALL OK" if not F else f"\nFAIL: {len(F)}")
sys.exit(1 if F else 0)
