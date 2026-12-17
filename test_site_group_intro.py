#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_group_intro.py — 15.12.2026 (SEO): вступний текст сторінки групи (group-<slug>.html) із site/category_texts.json за ключем «group-<slug>».
Показується після H1+фільтрів, до сітки; HTML екранується; нема ключа — сторінка як раніше; ключ категорії не чіпає групу й навпаки."""
import sys
from pathlib import Path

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


bs._CATEGORY_TEXTS = {"group-konstruktory": "Перший абзац <b>групи</b>.\n\nДругий абзац.", "konstruktory": "Текст категорії."}
bs._CATEGORY_SEO = {}
bs._CATEGORY_RU_ALT = {}
h = bs._category_intro_html("group-konstruktory.html")
chk("група: два абзаци в .cat-intro, HTML екранується", h == '<div class="cat-intro"><p>Перший абзац &lt;b&gt;групи&lt;/b&gt;.</p><p>Другий абзац.</p></div>\n')
chk("група без ключа: порожньо", bs._category_intro_html("group-nema.html") == "")
chk("категорія працює як раніше", "<p>Текст категорії.</p>" in bs._category_intro_html("category-konstruktory.html"))
chk("не-група, не-категорія: порожньо", bs._category_intro_html("catalog.html") == "" and bs._category_intro_html(None) == "")

# інтеграція: write_groups кладе вступ між H1+фільтрами і сіткою; без ключа — без блоку
written = {}
bs._write = lambda fname, content: written.__setitem__(fname, content)
bs.grid = lambda prods, eager_n=0, badge=False, buy=False: '<div class="grid">G</div>'
cats = {"Кубики": [{"id": "1", "name": "Кубики", "price": 100}]}
groups = [{"name": "Конструктори", "display": "Конструктори", "file": "group-konstruktory.html", "subs": [("Кубики", 1)], "total": 1, "own": None, "main": [("Кубики", 1)], "other": [], "former": []},
          {"name": "Книги", "display": "Книги", "file": "group-knyhy.html", "subs": [("Кубики", 1)], "total": 1, "own": None, "main": [("Кубики", 1)], "other": [], "former": []}]
bs.write_groups(groups, cats, {"Кубики": "kubyky"})
a, b = written.get("group-konstruktory.html", ""), written.get("group-knyhy.html", "")
chk("сторінка групи зібрана, вступ є", a != "" and 'class="cat-intro"' in a and "Другий абзац." in a)
chk("вступ стоїть після H1 і до сітки", a.find("<h1") < a.find('class="cat-intro"') < a.find('class="grid"'))
chk("група без ключа — без блоку вступу", b != "" and 'class="cat-intro"' not in b)
print()
if F:
    print(f"FAILED ({len(F)}):")
    sys.exit(1)
print("ALL OK")
