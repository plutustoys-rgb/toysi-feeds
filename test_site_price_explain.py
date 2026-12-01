#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_price_explain.py — розклад ціни сайту для одного товару (site_price_explain.py). Без мережі. exit 0/1."""
import os
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["SITE_MARKET_PRICE"] = "1"
import competitor_pricing as cp  # noqa: E402
import site_price_explain as sx  # noqa: E402

F = []


def chk(n, c):
    print(("OK   " if c else "FAIL ") + n)
    if not c:
        F.append(n)


# товар 230051 (30.11): каталожна 192,22, знижка 15 % -> 163,39; «Збірка» 15; підлога 184; ×1,5 = 246
item = {"id": "230051", "vendor_code": "230051", "name": "Гр Творча майстерня 44184", "price": 192.22, "stock": 5, "is_import": True}
for bench, want_final, want_which in ((165.13, 184, "підлога"), (237.12, 234, "ринкова"), (None, 246, "формула"), (400.0, 246, "стеля")):
    ex = sx.explain(item, bench)
    chk(f"контрольна {bench}: підсумок {want_final}", ex["final"] == want_final)
    chk(f"контрольна {bench}: причина містить «{want_which}»", want_which in ex["which"])
    got = cp.site_retail_price(item) if bench is None else cp.site_market_price(item, ex["floor"], {"230051": bench}, ex["formula"])
    chk(f"контрольна {bench}: збігається з competitor_pricing", (got if got is not None else ex["formula"]) == ex["final"])

ex = sx.explain(item, 237.12)
chk("кроки: ×1,5 = 246, підлога = 184, контрольна−3 = 234", (ex["base_x15"], ex["floor"], ex["target"]) == (246, 184, 234))

# історія з CSV
with tempfile.TemporaryDirectory() as td:
    d = Path(td)
    for day, row in (("2026-11-29", "230051,246.0,165.13,1.4897,pricier"), ("2026-11-30", "230051,203.0,237.12,0.8561,vyhidni"), ("2026-12-01", "999,10,10,1,ni")):
        (d / f"gmc_price_detail_{day}.csv").write_text("offer_id,our_price_uah,benchmark_price_uah,ratio,class\n" + row + "\n", encoding="utf-8-sig")
    h = sx.load_history("230051", 14, d)
    chk("історія: 2 дні для товару (третій день без рядка пропущено)", [x[0] for x in h] == ["2026-11-29", "2026-11-30"])
    chk("історія: контрольна 165,13 → 237,12", [x[2] for x in h] == [165.13, 237.12])
    chk("історія: порожня тека → []", sx.load_history("230051", 14, d / "nope") == [])
    txt = sx.render("230051", item, ex, h, 234, True)
    chk("render містить підсумок і історію", "ПІДСУМОК ціни сайту: 234" in txt and "2026-11-29" in txt)
    chk("render без розбіжності не друкує ‼", "‼" not in txt)
    chk("render з розбіжністю друкує ‼", "‼" in sx.render("230051", item, ex, h, 999, True))

print("\n" + ("ВСІ ТЕСТИ ПРОЙДЕНО" if not F else "ПРОВАЛЕНО: " + str(len(F))))
sys.exit(1 if F else 0)
