#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_santa_season.py — 26.12.2026 (SEO): «Таємний Санта до 150/200 грн» — сезонні сторінки. 1.11–31.12 вони в списках-навігації (хаб, «Інші добірки», «Поради») і в llms.txt;
з 1.01 до 31.10 (до наступного сезону) — без посилань, сторінки БУДУЮТЬСЯ й лишаються в sitemap. Також: llms-пункти фільтруються, решта сторінок не зачеплена.
`python test_site_santa_season.py` → exit 0/1."""
import datetime
import os
import sys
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


D = datetime.date
S150, S200 = "taiemnyi-santa-do-150-hrn", "taiemnyi-santa-do-200-hrn"
bs.GIFT_BUILT[:] = [("podarunok-do-150-hrn", "H", "L"), (S150, "H", "L"), (S200, "H", "L"), ("podarunok-na-5-rokiv", "H", "L"), ("podarunok-na-mykolaia", "H", "L")]
items = [(f"{S150}.html", "Таємний Санта до 150 грн"), (f"{S200}.html", "Таємний Санта до 200 грн"), ("podarunok-do-150-hrn.html", "Подарунок до 150 грн"), ("podarunok-na-5-rokiv.html", "5 років")]
for (y, m, d), want in (((2026, 10, 31), False), ((2026, 11, 1), True), ((2026, 12, 25), True), ((2026, 12, 31), True), ((2027, 1, 1), False), ((2027, 3, 15), False)):
    bs._today = lambda y=y, m=m, d=d: D(y, m, d)
    nav = {s for s, _h, _lb in bs.gift_nav_built()}
    vis = {f for f, _l in bs._llms_items_visible(items)}
    chk(f"{d:02d}.{m:02d}.{y}: Санта в навігації і llms — {'є' if want else 'нема'}; решта сторінок без змін",
        ((S150 in nav) == want and (S200 in nav) == want and (f"{S150}.html" in vis) == want and (f"{S200}.html" in vis) == want)
        and "podarunok-do-150-hrn" in nav and "podarunok-na-5-rokiv" in nav and "podarunok-do-150-hrn.html" in vis and "podarunok-na-5-rokiv.html" in vis)
chk("сторінки Санти лишаються в GIFT_BUILT (будуються й потрапляють у sitemap) поза сезоном", S150 in {s for s, _h, _lb in bs.GIFT_BUILT})
chk("llms: порядок решти пунктів не змінено", [f for f, _l in bs._llms_items_visible(items)][-2:] == ["podarunok-do-150-hrn.html", "podarunok-na-5-rokiv.html"])

print("\nFAIL:", len(F)) if F else print("\nALL OK")
sys.exit(1 if F else 0)
