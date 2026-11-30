#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_reel_extra_licensed.py — додаткові ліцензійні марки для рілсів (Baby Shark/Pinkfong, Gabby's Dollhouse, Bluey, BTS, Hogwarts, Cat Noir; слово SMM 30.11.2026).
Без мережі. `python test_reel_extra_licensed.py` → exit 0/1."""
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import reel_weekly as rw  # noqa: E402

F = []


def chk(n, c):
    print(("OK   " if c else "FAIL ") + n)
    if not c:
        F.append(n)


rx = rw._REEL_EXTRA_LICENSED_RX
POS = ["Baby Shark іграшка", "Pinkfong Baby Shark пазл", "Набір Gabby's Dollhouse", "Габбі і чарівний будинок", "Габі та Котик", "Bluey Блюі фігурка",
       "Блуі та Бінго", "BTS Фігурка", "Фігурка BTS Jungkook", "Пазл Гоґвортс", "Hogwarts замок", "Іграшка Cat Noir", "Кіт Нуар м'яка", "Фігурка БТС", "БТС Jungkook", "Блюї та Бінго", "Блуї набір", "Кіт-Нуар м'яка", "Кот Нуар"]
NEG = ["Ляльковий будиночок для ляльок", "Божа корівка мʼяка", "Лялька Габріель", "Набір кубиків ABTS", "Пазл Замок принцеси", "Блуза Блуда", "Габарит коробки", "Кубики ABC", "Габаритний набір", "Лампа Блюдо", "Кубики BTSX"]
for t in POS:
    chk(f"ловить: {t}", bool(rx.search(t)))
for t in NEG:
    chk(f"НЕ ловить: {t}", not rx.search(t))

# інтеграція: candidates() відсіює такі назви навіть коли перелік feed_licensed_marks.json їх не знає
theme = {"key": "t", "categories": ["Категорія"], "price_min": 0}
index = [
    {"id": "1", "n": "Пазл Pinkfong Baby Shark", "c": "Категорія", "s": 1, "pr": 200},
    {"id": "2", "n": "Пазл Замок принцеси", "c": "Категорія", "s": 1, "pr": 200},
]
feed = {"1": {"avail": "in stock", "image": "x"}, "2": {"avail": "in stock", "image": "x"}}
rw._LICENSED_RX = __import__("re").compile("ZZZNEVERMATCH")          # перелік «порожній»: гейт має спрацювати від доповнення
try:
    out = rw.candidates(theme, index, feed, set(), set())
    ids = [str(x["id"]) for _s, x in out] if out and isinstance(out[0], tuple) else [str(x["id"]) for x in out]
    chk("candidates(): Baby Shark відсіяно, звичайний пазл лишився", "1" not in ids and "2" in ids)
except Exception as e:  # noqa: BLE001
    chk(f"candidates() запускається ({type(e).__name__}: {str(e)[:80]})", False)

print("\n" + ("ВСІ ТЕСТИ ПРОЙДЕНО" if not F else "ПРОВАЛЕНО: " + str(len(F))))
sys.exit(1 if F else 0)
