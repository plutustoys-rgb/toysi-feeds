#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_eva_mixed_auto.py — eva_mixed_auto.py (автоматичне розділення змішаного EVA-замовлення) + хук у rt_order_runner._run_pipeline. Офлайн.
Інваріанти: (1) брама EVA_MIXED_AUTO (нема/0/некоректна/з зоною → вимкнено); (2) кандидати: лише змішані EVA, оплачені, створені ≥ дати брами, без переданої ТТН;
(3) повний ланцюг на Fake: чек → Toysi (лише Toysi-позиції) → ТТН RT → резерв → «З балансу» → ТТН в EVA; повтор нічого не дублює;
(4) сума EVA ≠ сумі позицій / сума не прочитана → чек НЕ видається, далі нічого; (5) перша проблема зупиняє ланцюг + алерт; (6) очікування RoyalToys — не проблема,
наступний запуск продовжує; (7) брама закрита → нуль викликів; (8) хук раннера: змішане EVA не потрапляє у звичайний шлях (нема «mixed»-блокера)."""
import ast
import os
import sys
import tempfile
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ["ORDERS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "orders.db")
os.environ["RT_MARKING_DIR"] = tempfile.mkdtemp()
for k in ("NP_TTN_APPLY", "RT_ORDER_SUBMIT", "RT_AUTO_CONFIRM", "EVA_MIXED_AUTO", "RT_RUNNER_APPLY", "RT_RUNNER_SINCE"):
    os.environ.pop(k, None)
HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import orders_db  # noqa: E402
import eva_mixed_split as ems  # noqa: E402
import eva_mixed_auto as ema  # noqa: E402

F = []
LD = Path(tempfile.mkdtemp())


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


# Fake/дані беремо з test_eva_mixed_split.py (той самий перевірений набір підмін), не виконуючи його тестів.
_src = (HERE / "test_eva_mixed_split.py").read_text(encoding="utf-8")
_tree = ast.parse(_src)
_want = {"TOYSI", "RT", "SUP", "mk_items", "new_order", "Fake", "MUTATING"}
_ns = {"orders_db": orders_db, "Path": Path, "time": time, "ems": ems, "os": os}
for node in _tree.body:
    names = {t.id for t in getattr(node, "targets", []) if isinstance(t, ast.Name)} | ({node.name} if isinstance(node, (ast.ClassDef, ast.FunctionDef)) else set())
    if names & _want:
        exec(compile(ast.Module([node], []), "test_eva_mixed_split.py", "exec"), _ns)
Fake0, new_order, mk_items, MUTATING = _ns["Fake"], _ns["new_order"], _ns["mk_items"], _ns["MUTATING"]


class AFake(Fake0):
    def __init__(self, live_total="items", **kw):
        super().__init__(**kw)
        self.live_total = live_total

    def eva_live_total(self, oid):
        self._c("eva_live_total")
        if isinstance(self.live_total, Exception):
            raise self.live_total
        return ems.items_total(mk_items()) if self.live_total == "items" else self.live_total


def get(iid):
    with orders_db.get_connection() as c:
        return orders_db.get_order(c, iid)


ALERTS = []


def alert(oid, key, text, **kw):
    ALERTS.append((oid, key, text))


# ── 1. брама ──
for val, exp in ((None, None), ("", None), ("0", None), ("мусор", "INVALID"), ("2026-12-15T08:00:00+02:00", "INVALID"), ("2026-12-15T08:00", "2026-12-15T08:00:00")):
    if val is None:
        os.environ.pop("EVA_MIXED_AUTO", None)
    else:
        os.environ["EVA_MIXED_AUTO"] = val
    chk(f"1: EVA_MIXED_AUTO={val!r} → {exp}", ema.gate_since() == exp)
chk("1b: активна лише з валідною датою", ema.gate_active() is True)
os.environ["EVA_MIXED_AUTO"] = "мусор"
chk("1c: некоректна → не активна", ema.gate_active() is False)

# ── 7. брама закрита → нуль викликів ──
os.environ.pop("EVA_MIXED_AUTO", None)
O7 = new_order("8-200000007")
d = AFake()
with orders_db.get_connection() as c:
    chk("7: брама закрита → run_all нічого не робить", ema.run_all(c, d, ledger_dir=LD, alert=alert) == [] and d.calls == [])
os.environ["EVA_MIXED_AUTO"] = "мусор"
ALERTS.clear()
with orders_db.get_connection() as c:
    chk("7b: некоректна брама → вимкнено + алерт", ema.run_all(c, AFake(), ledger_dir=LD, alert=alert) == [] and any(a[1] == "mixed_gate_invalid" for a in ALERTS))

# ── 2. кандидати ──
os.environ["EVA_MIXED_AUTO"] = "2000-01-01T00:00"
O_ONLY_TOYSI = new_order("8-200000008", items=mk_items()[:6])
O_UNPAID = new_order("8-200000009", paid=0)
with orders_db.get_connection() as c:
    cands = ema.find_candidates(c, "2000-01-01T00:00:00", LD)
chk("2a: кандидати — лише змішані оплачені (не «лише Toysi», не неоплачені)", O7 in cands and O_ONLY_TOYSI not in cands and O_UNPAID not in cands)
with orders_db.get_connection() as c:
    chk("2b: дата брами в майбутньому → кандидатів нема", ema.find_candidates(c, "2099-01-01T00:00:00", LD) == [])

# ── 3. повний ланцюг ──
os.environ["NP_TTN_APPLY"] = "1"
os.environ["RT_ORDER_SUBMIT"] = "1"
os.environ["RT_AUTO_CONFIRM"] = "1"
for oid in ("8-200000007",):
    pass
# лишаємо єдиного кандидата O7
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET payment_confirmed=0 WHERE internal_order_id IN (?,?)", (O_ONLY_TOYSI, O_UNPAID))
    c.commit()
d = AFake()
d.ledger = ems.Ledger(O7, LD)
ALERTS.clear()
with orders_db.get_connection() as c:
    reps = ema.run_all(c, d, ledger_dir=LD, alert=alert)
o = get(O7)
L = ems.Ledger(O7, LD).load()
chk("3a: ланцюг завершено без проблем", len(reps) == 1 and reps[0]["done"] and reps[0]["problems"] == [])
chk("3b: чек видано, Toysi отримав лише Toysi-позиції, RT — лише rt-", "ensure_receipt" in d.calls and d.seen.get("submit_items") and all(not c.startswith("rt-") for c in d.seen["submit_items"]) and d.seen.get("rt_items") and all(c.startswith("rt-") for c in d.seen["rt_items"]))
chk("3c: ТТН RT створено, резерв оформлено й підтверджено «З балансу»", "create_ttn" in d.calls and "rt_order" in d.calls and "rt_confirm_apply" in d.calls and L.get("rt_confirmed_at"))
chk("3d: ТТН передано в EVA (RT-частина більша за вартістю)", "eva_push_ttn" in d.calls and o["eva_ttn_pushed_at"] and o["rt_state"] == "manual")
chk("3e: алерт «готово» один раз", [a[1] for a in ALERTS] == ["mixed_done"])
d2 = AFake()
with orders_db.get_connection() as c:
    r2 = ema.run_all(c, d2, ledger_dir=LD, alert=alert)
chk("3f: повторний запуск — кандидатів нема, жодної дії", r2 == [] and not (set(d2.calls) & MUTATING))

# ── 4. сума ──
O4 = new_order("8-200000010")
d = AFake(live_total=ems.items_total(mk_items()) + 10)
ALERTS.clear()
rep = ema.run_order(O4, d, ledger_dir=LD, alert=alert)
chk("4a: сума EVA ≠ сумі позицій → чек НЕ видається, нічого мутуючого", not rep["done"] and rep["problems"] and not (set(d.calls) & MUTATING) and not get(O4)["checkbox_ettn_registered_at"])
chk("4b: зупинка вже на plan (звірка суми) + алерт з ключем кроку", list(rep["steps"])[-1] == "plan" and ALERTS and ALERTS[-1][1] == "mixed_plan")
d = AFake(live_total=RuntimeError("api"))
rep = ema.run_order(new_order("8-200000011"), d, ledger_dir=LD, alert=alert)
chk("4c: сума EVA не прочитана → fail-closed, жодного кроку", rep["problems"] and not rep["steps"] and not (set(d.calls) & MUTATING))

# ── 5. перша проблема зупиняє ──
O5 = new_order("8-200000012")
d = AFake()
d.eva_status = 9          # скасовано покупцем
rep = ema.run_order(O5, d, ledger_dir=LD, alert=alert)
chk("5: EVA скасовано → стоп без чека/Toysi/RT", rep["problems"] and not (set(d.calls) & MUTATING))

# ── 6. очікування RoyalToys + продовження ──
O6 = new_order("8-200000013")
d = AFake()
d.ledger = ems.Ledger(O6, LD)
d.confirm_result = lambda apply: {"ready": False, "unknown_status": True, "problems": [], "status_block": "Новий"}
rep = ema.run_order(O6, d, ledger_dir=LD, alert=alert)
chk("6a: статус «Новий» у RoyalToys → очікування, не проблема, ТТН в EVA не передано", rep["waiting"] and rep["problems"] == [] and not rep["done"] and "eva_push_ttn" not in d.calls)
with orders_db.get_connection() as c:
    chk("6b: resume — замовлення (rt_state=manual) лишається кандидатом", O6 in ema.find_candidates(c, "2000-01-01T00:00:00", LD) and get(O6)["rt_state"] == "manual")
d = AFake()
d.ledger = ems.Ledger(O6, LD)
rep = ema.run_order(O6, d, ledger_dir=LD, alert=alert)
chk("6c: наступний цикл довершує без дублів (чек/Toysi/ТТН/резерв не повторюються)", rep["done"] and not ({"ensure_receipt", "toysi_submit", "create_ttn", "rt_order"} & set(d.calls)) and "rt_confirm_apply" in d.calls and "eva_push_ttn" in d.calls)

# ── 8. хук раннера ──
import rt_order_runner as rr  # noqa: E402
with orders_db.get_connection() as c:          # лишаємо єдиного кандидата (решта — незавершені сценарії попередніх блоків)
    c.execute("UPDATE orders SET payment_confirmed=0")
    c.commit()
O8 = new_order("8-200000014")
os.environ["RT_RUNNER_APPLY"] = "1"
os.environ["RT_RUNNER_SINCE"] = "2000-01-01"
d = AFake()
d.ledger = ems.Ledger(O8, LD)
ALERTS.clear()
_orig_alert = rr._alert
rr._alert = alert
try:
    ems_ledger_dir_orig = ems.SPLIT_DIR
    ems.SPLIT_DIR = LD
    reps = rr._run_pipeline(True, deps=None, mixed_deps=d)
finally:
    rr._alert = _orig_alert
    ems.SPLIT_DIR = ems_ledger_dir_orig
mine = [r for r in reps if r.get("order") == O8]
chk("8a: раннер веде змішане EVA через eva_mixed_auto (done), без «mixed»-блокера", mine and mine[0]["done"] and not any("ЗМІШАНИМ" in str(r) for r in reps))
os.environ.pop("EVA_MIXED_AUTO")
O9 = new_order("8-200000015")
_pend = []
with orders_db.get_connection() as c:
    _pend = orders_db.get_rt_orders_pending(c)
chk("8b: брама закрита → змішане лишається в pending (стара поведінка з блокером)", any(p["internal_order_id"] == O9 for p in _pend))

print("\nFAILED:" if F else "\nALL OK", F or "")
sys.exit(1 if F else 0)
