# -*- coding: utf-8 -*-
"""kodv_void_expired_reversals: пара сторно+void = 0, ідемпотентність, лише reason=expired, dry-run нічого не пише. Синтетичні дані."""
import json, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kodv_void_expired_reversals as kv
import daily_report as dr

FAILS = []
def check(n, c):
    print(("OK   " if c else "FAIL ") + n)
    if not c: FAILS.append(n)

rows = [
    {"date": "2026-01-01", "platform": "prom", "order_id": "A", "revenue": 100.0, "graph6_cogs": 60.0, "graph9_commission": 5.0},
    {"date": "2026-02-10", "platform": "prom", "order_id": "A", "revenue": -100.0, "graph6_cogs": -60.0, "graph9_commission": -5.0, "type": "reversal", "reason": "expired"},
    {"date": "2026-02-11", "platform": "eva", "order_id": "B", "revenue": -50.0, "graph6_cogs": -30.0, "graph9_commission": -2.0, "type": "reversal", "reason": "returned"},
]
d = Path(tempfile.mkdtemp()); f = d / "kodv_ledger.jsonl"
f.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
before = f.read_text(encoding="utf-8")
kv.main(["--file", str(f)])
check("dry-run нічого не пише", f.read_text(encoding="utf-8") == before)
kv.main(["--file", str(f), "--apply"])
lines = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
voids = [l for l in lines if l.get("type") == "reversal_void"]
check("рівно один void (лише expired, returned не чіпає)", len(voids) == 1 and voids[0]["order_id"] == "A")
check("void компенсує: amount=+100, ключ voids", voids[0]["amount"] == 100.0 and voids[0]["voids"] == "prom:A:2026-02-10" and voids[0]["fixed_in"] == "PR #2918")
check("сума reversal+void = 0", rows[1]["revenue"] + voids[0]["revenue"] == 0 and rows[1]["graph6_cogs"] + voids[0]["graph6_cogs"] == 0)
check("оригінальні рядки не змінені", all(lines[i] == rows[i] for i in range(3)))
check("є резервна копія", any(p.name.startswith("kodv_ledger.jsonl.bak_void_") for p in d.iterdir()))
kv.main(["--file", str(f), "--apply"])
check("повторний запуск ідемпотентний", len([l for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]) == 4)
f2 = d / "order_swapped.jsonl"      # void ПЕРЕД оригіналом: без пропуску reversal_void читач повернув би void замість оригіналу
f2.write_text(json.dumps({"type": "reversal_void", "order_id": "A", "platform": "prom", "revenue": 100}) + "\n" + json.dumps({"order_id": "A", "platform": "prom", "revenue": 100}) + "\n", encoding="utf-8")
dr.KODV_LEDGER_FILE = f2
check("_find_kodv_ledger_entry пропускає reversal_void і знаходить оригінал", dr._find_kodv_ledger_entry("A", "prom").get("type") is None)

# файл БЕЗ фінального \n: перший доданий рядок не має склеїтись з останнім наявним
f3 = d / "no_final_nl.jsonl"
f3.write_text(json.dumps(rows[0]) + "\n" + json.dumps(rows[1]), encoding="utf-8")
kv.main(["--file", str(f3), "--apply"])
ls3 = [l for l in f3.read_text(encoding="utf-8").split("\n") if l.strip()]
ok3 = len(ls3) == 3
try:
    [json.loads(l) for l in ls3]
except ValueError:
    ok3 = False
check("файл без фінального \\n: 3 валідні JSON-рядки, нічого не склеїлось", ok3)
# два сторно expired одного замовлення в ОДИН день: два різні void
f4 = d / "same_day.jsonl"
r2 = dict(rows[1])
f4.write_text("".join(json.dumps(r) + "\n" for r in (rows[0], rows[1], r2)), encoding="utf-8")
kv.main(["--file", str(f4), "--apply"])
v4 = [json.loads(l) for l in f4.read_text(encoding="utf-8").splitlines() if '"reversal_void"' in l]
check("два сторно в один день → два void з різними ключами", len(v4) == 2 and v4[0]["voids"] != v4[1]["voids"])
print("\nALL OK" if not FAILS else f"\n{len(FAILS)} FAIL")
sys.exit(1 if FAILS else 0)
