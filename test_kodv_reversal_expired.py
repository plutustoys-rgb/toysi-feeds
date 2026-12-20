# -*- coding: utf-8 -*-
"""Сторно КОДВ: лише cancelled/returned; «expired» (Toysi >40 днів) НЕ сторнується. Синтетичні дані, без реальних номерів/сум."""
import json, os, sqlite3, sys, tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import daily_report as dr

FAILS = []


def check(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def _run(status):
    tmp = Path(tempfile.mkdtemp())
    dr.KODV_LEDGER_FILE = tmp / "kodv_ledger.jsonl"
    dr.KODV_LEDGER_FILE.write_text(json.dumps({"date": "2026-01-01", "platform": "prom", "order_id": "T1", "product": "x",
        "revenue": 100.0, "graph6_cogs": 60.0, "graph9_commission": 5.0}) + "\n", encoding="utf-8")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE orders (internal_order_id TEXT, order_id TEXT, platform TEXT, delivery_status TEXT, kodv_logged_at TEXT, kodv_reversed_at TEXT)")
    conn.execute("INSERT INTO orders VALUES ('prom_T1','T1','prom',?, '2026-01-01T00:00:00', NULL)", (status,))
    n = dr._append_kodv_reversal_entries(conn)
    rev = conn.execute("SELECT kodv_reversed_at FROM orders").fetchone()[0]
    lines = [ln for ln in dr.KODV_LEDGER_FILE.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return n, rev, lines


n, rev, lines = _run("expired")
check("expired: сторно НЕ створюється", n == 0 and len(lines) == 1 and rev is None)
n, rev, lines = _run("returned")
check("returned: сторно створюється з від'ємною сумою", n == 1 and len(lines) == 2 and json.loads(lines[1])["revenue"] == -100.0 and rev)
n, rev, lines = _run("cancelled")
check("cancelled: сторно створюється", n == 1 and len(lines) == 2 and json.loads(lines[1])["reason"] == "cancelled")
check("первинний запис і далі виключає expired", "expired" in dr.KODV_FAILED_DELIVERY_STATUSES and "expired" not in dr.KODV_REVERSAL_STATUSES)

print("\nALL OK" if not FAILS else f"\n{len(FAILS)} FAIL")
sys.exit(1 if FAILS else 0)
