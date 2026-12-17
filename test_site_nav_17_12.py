#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_nav_17_12.py — SEO 17.12 (план після GEO-аудиту): п.5 пейджер каталогу без «драбини», п.6 тематичні посилання на головній, відмінки на «Усі категорії»."""
import os
import re
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "site"))
import build_site as bs  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


# п.5
chk("ladder=False: лише 1, вікно ±2 і остання (k=500 із 1325)", bs._pager_pages(500, 1325, ladder=False) == {1, 1325, 498, 499, 500, 501, 502})
chk("ladder=True (категорії): орієнтири лишились, їх багато більше", len(bs._pager_pages(500, 1325)) > 20)
h = bs._pager("catalog.html", 1, 1325, ladder=False)
links = re.findall(r'<a class="pg[^"]*" href="([^"]+)"', h)
chk(f"catalog.html стор. 1 без драбини: ≤ 6 посилань ({len(links)}), «Далі» → catalog_2.html, остання catalog_1325.html", len(links) <= 6 and "catalog_2.html" in links and "catalog_1325.html" in links and ">Далі →<" in h)
h2 = bs._pager("catalog.html", 700, 1325, ladder=False)
chk("catalog_700: «Назад» і «Далі» є, посилань ≤ 10", ">← Назад<" in h2 and ">Далі →<" in h2 and len(re.findall(r'<a class="pg', h2)) <= 10)
chk("≤7 сторінок: усі номери лишаються і без драбини", bs._pager_pages(3, 7, ladder=False) == set(range(1, 8)))
# відмінки
f = bs._uk_forms
chk("«категорія/категорії/категорій»: 1, 2, 5, 11, 21, 22, 25, 263", [f(n, "категорія", "категорії", "категорій") for n in (1, 2, 5, 11, 21, 22, 25, 263)] == ["категорія", "категорії", "категорій", "категорій", "категорія", "категорії", "категорій", "категорії"])
chk("«у N розділі/розділах»: 21 → розділі, 20 і 3 → розділах", [f(n, "розділі", "розділах", "розділах") for n in (21, 20, 3, 1)] == ["розділі", "розділах", "розділах", "розділі"])
# п.6
cs = {"М'які іграшки": "miaki-ihrashky", "Іграшки для ванної": "ihrashky-dlia-vannoi", "Інша": "insha"}
cats = {"М'які іграшки": [1], "Іграшки для ванної": [2], "Інша": [3]}
old = list(bs.SELECTION_BUILT)
bs.SELECTION_BUILT[:] = [("zoshyty-u-kosu-liniiu", "Зошити", None)]
t = bs._home_topics_html(cats, cs)
chk("головна: 3 тематичні посилання на збудовані сторінки (М'які, Для ванни, Зошити в косу лінію)", all(x in t for x in ('href="category-miaki-ihrashky.html"', 'href="category-ihrashky-dlia-vannoi.html"', 'href="zoshyty-u-kosu-liniiu.html"', "Іграшки для ванни", "Зошити в косу лінію")))
chk("апостроф ’ у назві категорії теж знаходиться", 'category-miaki-ihrashky.html' in bs._home_topics_html({"М’які іграшки": [1]}, {"М’які іграшки": "miaki-ihrashky"}))
bs.SELECTION_BUILT[:] = []
t2 = bs._home_topics_html({"М'які іграшки": [], "Іграшки для ванної": [2]}, cs)
chk("нема збудованої сторінки / порожня категорія → посилання нема; нема жодного → порожньо", "zoshyty" not in t2 and "miaki" not in t2 and "ihrashky-dlia-vannoi" in t2 and bs._home_topics_html({}, {}) == "")
bs.SELECTION_BUILT[:] = old
print()
if F:
    print(f"FAILED ({len(F)}):")
    for n in F:
        print("  -", n)
    sys.exit(1)
print("ALL OK")
