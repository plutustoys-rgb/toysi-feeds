#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_error_page_picks.py — 29.11.2026 (SMM, GA4): людина з опублікованого поста/піна потрапляла на «Такої сторінки немає» без жодного товару (знятий товар 121990, Facebook-пост 21.11).
404.html (її віддають і 404, і 410; noindex) тепер після повідомлення має «Популярне зараз» (перевірені картки з головної: _demand_ok) і найбільші розділи.
Інваріанти: (1) write_404() БЕЗ аргументів — сторінка як була (без секцій); (2) з picks — секція «Популярне зараз» із сіткою; (3) з cats — рядок розділів із відносними посиланнями, значення екрановані;
(4) сторінка лишається noindex і з <base> (працює з глибоких адрес типу /ua/pNNN…html); (5) build() передає у write_404 і картки, і розділи (статично, без запитів у браузері)."""
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["AUDIT_NO_TELEGRAM"] = "1"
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


def render(**kw):
    out = tempfile.mkdtemp()
    bs.OUT = out
    bs.write_404(**kw)
    return (Path(out) / "404.html").read_text(encoding="utf-8")


h0 = render()
chk("без аргументів: сторінка як була — повідомлення, «До каталогу», «Усі категорії»", "Такої сторінки немає" in h0 and "До каталогу" in h0 and "Усі категорії" in h0)
chk("без аргументів: секцій «Популярне зараз» і розділів немає", "err-picks" not in h0 and "err-cats" not in h0)
chk("сторінка noindex", re.search(r'<meta name="robots" content="[^"]*noindex', h0) is not None)
chk("сторінка має <base> (відносні посилання працюють на глибоких адресах)", "<base " in h0)

orig_grid = bs.grid
bs.grid = lambda prods, eager_n=0, badge=False, buy=False: '<div class="grid">MARK-' + ",".join(str(p["id"]) for p in prods) + "</div>"
try:
    h1 = render(picks=[{"id": "111"}, {"id": "222"}], cats=[("category-skvishi.html", "Сквіші"), ("category-x.html", 'A<b>"&')])
finally:
    bs.grid = orig_grid
chk("з picks: секція «Популярне зараз» із сіткою карток", 'class="err-picks"' in h1 and "Популярне зараз" in h1 and "MARK-111,222" in h1)
chk("з cats: рядок розділів, посилання відносні й не вказують на чужі домени", 'class="err-cats"' in h1 and 'href="category-skvishi.html">Сквіші</a>' in h1 and "http" not in re.search(r'class="err-cats".*?</nav>', h1, re.S).group(0))
chk("з cats: значення екрановані (немає сирого <b>)", "<b>" not in re.search(r'class="err-cats".*?</nav>', h1, re.S).group(0) and "&lt;b&gt;" in h1)
chk("секції після повідомлення, не перед ним", h1.index("Такої сторінки немає") < h1.index("err-picks") < h1.index("err-cats"))
chk("з picks, але без cats — лише картки", "err-cats" not in (lambda: (setattr(bs, "grid", lambda p, eager_n=0, badge=False, buy=False: "G"), render(picks=[{"id": "1"}]), setattr(bs, "grid", orig_grid))[1])())

src = (HERE / "site" / "build_site.py").read_text(encoding="utf-8").replace("\r\n", "\n")
m = re.search(r"\n    write_404\(picks=([^\n]*), cats=([^\n]*)\)\n", src)
chk("build() передає у write_404 і картки (_pop_picks = _demand_ok(...)[:6]), і розділи", m is not None and m.group(1) == "_pop_picks" and "_pop_picks = _demand_ok(toysi_prods)[:6]" in src and "category-" in m.group(2) and "rozmalovky.html" in m.group(2))

print()
if F:
    print(f"FAILED ({len(F)}):")
    for n in F:
        print("  -", n)
    sys.exit(1)
print("ALL OK")
