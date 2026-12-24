#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_price_overrides.py — ручні ціни сайту на час кампанії (competitor_pricing.site_price_override / site_retail_price). Синтетичні дані.
Інваріанти: активний override застосовується; підлога cost×1,03 НЕ порушується (max); після `until` — формула/ринкове правило; без файлу/з битим файлом/
битим записом/нечисловою ціною — формула; невідома собівартість → override ігнорується; override перемагає ринкове правило; чужий offerId не зачіпає."""
import json
import math
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["AUDIT_NO_TELEGRAM"] = "1"
sys.path.insert(0, str(Path(__file__).parent))
import competitor_pricing as cp  # noqa: E402

F = []


def chk(label, ok):
    print(("[OK ] " if ok else "[FAIL] ") + label)
    if not ok:
        F.append(label)


def item(pid, price, vc=""):
    return {"id": str(pid), "vendor_code": vc, "price": str(price)}


td = tempfile.mkdtemp()
cp.SITE_PRICE_OVERRIDES_FILE = Path(td, "ovr.json")
os.environ.pop("SITE_MARKET_PRICE", None)
cp._MARKET_BENCH_CACHE = None
A = item(1, 200, "VC1")
formula = cp.site_retail_price(A)                       # файлу нема → формула
fl = math.ceil(cp.real_toysi_cost(A) * (1 + cp.SITE_MIN_MARGIN))
chk("файлу overrides нема → ціна за формулою", formula > fl and cp.site_price_override(A, fl) is None)

TODAY = date(2026, 12, 28)
good = fl + 20
cp.SITE_PRICE_OVERRIDES_FILE.write_text(json.dumps({"VC1": {"price": good, "until": "2026-12-29"}}), encoding="utf-8")
chk("активний override (until ≥ сьогодні) вище підлоги → застосовується", cp.site_price_override(A, fl, TODAY) == good)
chk("until включно: останній день діє", cp.site_price_override(A, fl, date(2026, 12, 29)) == good)
chk("після until (30.12) → None", cp.site_price_override(A, fl, date(2026, 12, 30)) is None)
cp.SITE_PRICE_OVERRIDES_FILE.write_text(json.dumps({"VC1": {"price": fl - 50, "until": "2999-01-01"}}), encoding="utf-8")
chk("override нижче підлоги → ціна = ПІДЛОГА (cost×1,03 не порушується)", cp.site_price_override(A, fl, TODAY) == fl and cp.site_retail_price(A) == fl)
cp.SITE_PRICE_OVERRIDES_FILE.write_text(json.dumps({"VC1": {"price": good, "until": "2999-01-01"}}), encoding="utf-8")
chk("site_retail_price бере override (вище підлоги, нижче формули)", cp.site_retail_price(A) == good and good < formula)
chk("інший товар (offerId нема у файлі) не зачеплений", cp.site_retail_price(item(2, 200, "VC2")) == formula)
chk("ціна дробова → вгору до цілого, не нижче підлоги", (cp.SITE_PRICE_OVERRIDES_FILE.write_text(json.dumps({"VC1": {"price": good + 0.2, "until": "2999-01-01"}}), encoding="utf-8") or True) and cp.site_retail_price(A) == good + 1)

# друкарська помилка (×10) і гігантські числа → формула, без винятку (аудит #2994 R1/R2)
for label, price in [("×10 від потрібного", formula * 10), ("рівно формула×1,2+1", int(formula * 1.2) + 1), ("ціле на 400 цифр", 10 ** 400)]:
    cp.SITE_PRICE_OVERRIDES_FILE.write_text('{"VC1": {"price": %s, "until": "2999-01-01"}}' % price, encoding="utf-8")
    chk(f"{label} → формула (стеля +20 %), без винятку", cp.site_retail_price(A) == formula)
cp.SITE_PRICE_OVERRIDES_FILE.write_text(json.dumps({"VC1": {"price": int(formula * 1.2), "until": "2999-01-01"}}), encoding="utf-8")
chk("рівно формула×1,2 → ще діє", cp.site_retail_price(A) == int(formula * 1.2))
# кеш за mtime: зміна файлу підхоплюється
cp.SITE_PRICE_OVERRIDES_FILE.write_text(json.dumps({"VC1": {"price": good, "until": "2999-01-01"}}), encoding="utf-8")
p1 = cp.site_retail_price(A)
import time
time.sleep(0.02)
cp.SITE_PRICE_OVERRIDES_FILE.write_text(json.dumps({"VC1": {"price": good + 5, "until": "2999-01-01"}}), encoding="utf-8")
chk("кеш за mtime: після зміни файлу нова ціна підхоплена", p1 == good and cp.site_retail_price(A) == good + 5)
cp.SITE_PRICE_OVERRIDES_FILE.unlink()
chk("файл видалено → формула", cp.site_retail_price(A) == formula)
cp.SITE_PRICE_OVERRIDES_FILE.write_text(json.dumps({"VC1": {"price": good, "until": "2999-01-01"}}), encoding="utf-8")

# ринкове правило не перебиває override
os.environ["SITE_MARKET_PRICE"] = "1"
cp._MARKET_BENCH_CACHE = {"VC1": float(formula + 3)}
cp.SITE_PRICE_OVERRIDES_FILE.write_text(json.dumps({"VC1": {"price": good, "until": "2999-01-01"}}), encoding="utf-8")
chk("SITE_MARKET_PRICE=1 і контрольна є → override все одно перемагає", cp.site_retail_price(A) == good)
os.environ.pop("SITE_MARKET_PRICE", None)

# биті входи → формула
for label, content in [("битий JSON", "{oops"), ("не словник", "[1,2]"), ("запис не словник", '{"VC1": 5}'), ("ціна рядок", '{"VC1": {"price": "x", "until": "2999-01-01"}}'),
                       ("ціна 0", '{"VC1": {"price": 0, "until": "2999-01-01"}}'), ("ціна від'ємна", '{"VC1": {"price": -5, "until": "2999-01-01"}}'),
                       ("ціна bool", '{"VC1": {"price": true, "until": "2999-01-01"}}'), ("ціна inf", '{"VC1": {"price": Infinity, "until": "2999-01-01"}}'),
                       ("until биту", '{"VC1": {"price": 100, "until": "вчора"}}'), ("until нема", '{"VC1": {"price": 100}}')]:
    cp.SITE_PRICE_OVERRIDES_FILE.write_text(content, encoding="utf-8")
    chk(f"{label} → формула, без винятку", cp.site_retail_price(A) == formula)

# невідома собівартість → override ігнорується
cp.SITE_PRICE_OVERRIDES_FILE.write_text(json.dumps({"VCX": {"price": 7, "until": "2999-01-01"}}), encoding="utf-8")
Z = {"id": "9", "vendor_code": "VCX", "price": "0"}
chk("собівартість невідома/нульова → override ігнорується (підлогу не перевірити)", cp.site_retail_price(Z) == cp.site_retail_price({"id": "9", "vendor_code": "VCY", "price": "0"}))

print("\nALL OK" if not F else f"\nFAILED: {len(F)}")
sys.exit(1 if F else 0)
