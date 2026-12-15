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
import rt_order_runner as rr  # noqa: E402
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
OKPRE = lambda: (True, "")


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
    chk("7: брама закрита → run_all нічого не робить", ema.run_all(c, d, ledger_dir=LD, alert=alert, pre=OKPRE) == [] and d.calls == [])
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
    reps = ema.run_all(c, d, ledger_dir=LD, alert=alert, pre=OKPRE)
o = get(O7)
L = ems.Ledger(O7, LD).load()
chk("3a: ланцюг завершено без проблем", len(reps) == 1 and reps[0]["done"] and reps[0]["problems"] == [])
chk("3b: чек видано, Toysi отримав лише Toysi-позиції, RT — лише rt-", "ensure_receipt" in d.calls and d.seen.get("submit_items") and all(not c.startswith("rt-") for c in d.seen["submit_items"]) and d.seen.get("rt_items") and all(c.startswith("rt-") for c in d.seen["rt_items"]))
chk("3c: ТТН RT створено, резерв оформлено й підтверджено «З балансу»", "create_ttn" in d.calls and "rt_order" in d.calls and "rt_confirm_apply" in d.calls and L.get("rt_confirmed_at"))
chk("3d: ТТН передано в EVA (RT-частина більша за вартістю)", "eva_push_ttn" in d.calls and o["eva_ttn_pushed_at"] and o["rt_state"] == "manual")
chk("3e: алерт «готово» один раз", [a[1] for a in ALERTS] == ["mixed_done"])
d2 = AFake()
with orders_db.get_connection() as c:
    r2 = ema.run_all(c, d2, ledger_dir=LD, alert=alert, pre=OKPRE)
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


# ── 9. зауваження аудиту #2806 ──
from datetime import datetime, timedelta  # noqa: E402
os.environ["EVA_MIXED_AUTO"] = "2000-01-01T00:00"
SMALL_RT = [i for i in mk_items() if not i["toysi_code"].startswith("rt-")] + [{"toysi_code": "rt-60001", "name": "т", "qty": 1, "price": 500.0}]      # Toysi 1482 > RT 500 → вибір toysi
TOT = ems.items_total(SMALL_RT)
# T1/T2: вибір toysi — трекер передав ТТН ДО підтвердження RT → замовлення лишається кандидатом (блокер 1)
OT = new_order("8-200000020", items=SMALL_RT)
d = AFake(live_total=TOT)
d.ledger = ems.Ledger(OT, LD)
d.confirm_result = lambda apply: {"ready": False, "unknown_status": True, "problems": [], "status_block": "Новий"}
rep = ema.run_order(OT, d, ledger_dir=LD, alert=alert)
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET toysi_ttn='20450000000077', eva_ttn_pushed_at='2026-12-15T09:00:00' WHERE internal_order_id=?", (OT,))
    c.commit()
with orders_db.get_connection() as c:
    chk("9a (блокер 1): вибір toysi, трекер уже передав ТТН, але RT не підтверджено → лишається кандидатом", rep["waiting"] and OT in ema.find_candidates(c, "2000-01-01T00:00:00", LD))
d = AFake(live_total=TOT)
d.ledger = ems.Ledger(OT, LD)
rep = ema.run_order(OT, d, ledger_dir=LD, alert=alert)
chk("9b: після підтвердження RT — done без власного PATCH 12 (ТТН Toysi передає трекер)", rep["done"] and "eva_push_ttn" not in d.calls and "rt_confirm_apply" in d.calls)
with orders_db.get_connection() as c:
    chk("9c: done → більше не кандидат", OT not in ema.find_candidates(c, "2000-01-01T00:00:00", LD))
OT2 = new_order("8-200000021", items=SMALL_RT)
d = AFake(live_total=TOT)
d.ledger = ems.Ledger(OT2, LD)
ALERTS.clear()
rep = ema.run_order(OT2, d, ledger_dir=LD, alert=alert)
chk("9d (п.7): вибір toysi, ТТН Toysi ще нема → очікування без проблеми й без алерту, PATCH 12 не робимо", rep["waiting"] and not rep["problems"] and "eva_push_ttn" not in d.calls and not ALERTS)
# T4: ворота закриті → жодного кроку
OG = new_order("8-200000022")
d = AFake()
ALERTS.clear()
with orders_db.get_connection() as c:
    for o2 in ("eva_8-200000012", "eva_8-200000013"):
        pass
    reps = ema.run_all(c, d, ledger_dir=LD, alert=alert, pre=lambda: (False, "NP_TTN_APPLY≠1"))
chk("9e (п.2): ворота закриті → чек/Toysi/ТТН не чіпаємо + алерт mixed_gates", not (set(d.calls) & MUTATING) and any(a[1] == "mixed_gates" for a in ALERTS) and reps and all(r["problems"] for r in reps))
# T5: довге очікування → алерт
OW = new_order("8-200000023")
d = AFake()
d.ledger = ems.Ledger(OW, LD)
d.confirm_result = lambda apply: {"ready": False, "already": True, "problems": []}
t0 = datetime(2026, 12, 15, 8, 0)
ALERTS.clear()
ema.run_order(OW, d, ledger_dir=LD, alert=alert, now=t0)
a1 = [a for a in ALERTS if a[1] == "mixed_wait"]
ema.run_order(OW, d, ledger_dir=LD, alert=alert, now=t0 + timedelta(hours=7))
chk("9f (п.3): очікування RT: до 6 год алерту нема, після 6 год — є", not a1 and any(a[1] == "mixed_wait" for a in ALERTS))
# T6: NaN/0/від'ємне/рядок
for bad in (float("nan"), 0, -5, float("inf"), "abc", None):
    chk(f"9g (п.8): сума EVA {bad!r} → не прочитана", ema._live_total(AFake(live_total=bad), "x") is None)
chk("9g2: сума-рядок \"408.09\" → 408.09", ema._live_total(AFake(live_total="408.09"), "x") == 408.09)
# T7: скасування посеред ланцюга
OC = new_order("8-200000024")
d = AFake()
d.ledger = ems.Ledger(OC, LD)
d.confirm_result = lambda apply: {"ready": False, "unknown_status": True, "problems": [], "status_block": "Новий"}
ema.run_order(OC, d, ledger_dir=LD, alert=alert)
d = AFake()
d.eva_status = 9
ALERTS.clear()
rep = ema.run_order(OC, d, ledger_dir=LD, alert=alert)
txt = " ".join(a[2] for a in ALERTS)
with orders_db.get_connection() as c:
    chk("9h (п.5): скасовано покупцем посеред ланцюга → алерт із переліком виконаного, автоматику зупинено, не кандидат", rep["problems"] and "СКАСУВАВ" in txt and "чек ВИДАНО" in txt and OC not in ema.find_candidates(c, "2000-01-01T00:00:00", LD))
# T3/T9: eligible
base = get(OC)
chk("9i (п.4): mixed+kv- позиція → не eligible (лишається в старому шляху з блокером)", not ema.eligible({**get(O7), "items": mk_items([{"toysi_code": "kv-5", "qty": 1, "price": 1}])}, "2000-01-01T00:00:00", {}))
chk("9j: створене раніше за дату брами → не eligible", not ema.eligible({**base, "rt_state": None, "created_at": "2026-01-01T00:00:00"}, "2026-12-01T00:00:00", {}))
chk("9k (п.6): rt_state=manual без журналу й без PARK_NOTE → не eligible; з PARK_NOTE → eligible", not ema.eligible({**base, "rt_state": "manual", "rt_error": "вручну", "payment_confirmed": 1}, "2000-01-01T00:00:00", {}) and ema.eligible({**base, "rt_state": "manual", "rt_error": ems.PARK_NOTE, "payment_confirmed": 1, "created_at": "2026-12-15T00:00:00"}, "2000-01-01T00:00:00", {}))
# п.11: зіпсований журнал не блокує решту
OB = new_order("8-200000025")
(LD / f"{OB}.json").write_text("{не json", encoding="utf-8")
ALERTS.clear()
with orders_db.get_connection() as c:
    cands = ema.find_candidates(c, "2000-01-01T00:00:00", LD, alert)
chk("9l (п.11): зіпсований журнал одного замовлення → алерт і пропуск, інші кандидати живі", OB not in cands and any(a[1] == "mixed_ledger" for a in ALERTS))
(LD / f"{OB}.json").unlink()


# ── 10. повторний аудит #2806: Б1/Б2/Б5 ──
def _only(*iids):
    with orders_db.get_connection() as c:
        c.execute("UPDATE orders SET payment_confirmed=0")
        for i in iids:
            c.execute("UPDATE orders SET payment_confirmed=1 WHERE internal_order_id=?", (i,))
        c.commit()


# Б1: очікування RT не займає слоти — третє замовлення теж обробляється
W = [new_order(f"8-20000003{k}") for k in range(3)]
_only(*W)
d = AFake()
d.confirm_result = lambda apply: {"ready": False, "unknown_status": True, "problems": [], "status_block": "Новий"}
with orders_db.get_connection() as c:
    reps = ema.run_all(c, d, ledger_dir=LD, alert=alert, pre=OKPRE)
chk("10a (Б1): 3 замовлення чекають RT → усі 3 оброблені (очікування не їсть слоти)", len(reps) == 3 and all(r["waiting"] for r in reps) and all(get(i)["checkbox_ettn_registered_at"] for i in W))
# понад ліміт слотів: 3 «активні» → обробляємо 2, третє лишається в старому шляху (не handled)
A3 = [new_order(f"8-20000004{k}") for k in range(3)]
_only(*A3)
d = AFake()
with orders_db.get_connection() as c:
    reps = ema.run_all(c, d, ledger_dir=LD, alert=alert, pre=OKPRE)
chk("10b (Б1): 3 активні → за запуск обробляється MAX_ORDERS_PER_RUN=2, третє не чіпається", len(reps) == 2 and get(A3[2])["rt_state"] is None and not get(A3[2])["checkbox_ettn_registered_at"])
# раннер: третє (не handled) лишається в pending старого шляху → дає блокер «mixed», а не тихий дроп
os.environ["RT_RUNNER_APPLY"] = "1"
os.environ["RT_RUNNER_SINCE"] = "2000-01-01"
SUP_T = _ns["SUP"]
_only(A3[2])
d = AFake()
ALERTS.clear()
_oa = rr._alert
rr._alert = alert
try:
    ems.SPLIT_DIR = LD
    full = [new_order(f"8-20000005{k}") for k in range(3)]
    _only(*full)
    _seen_old = []
    _ols, _opo = rr.load_supplier, rr.process_order
    rr.load_supplier = lambda: SUP_T
    rr.process_order = lambda conn, order, supplier, apply, deps=None: (_seen_old.append(order["internal_order_id"]) or {"order": order["internal_order_id"], "problems": ["eva_mixed (старий шлях)"], "actions": []})
    try:
        reps = rr._run_pipeline(True, deps=None, mixed_deps=d)
    finally:
        rr.load_supplier, rr.process_order = _ols, _opo
finally:
    rr._alert = _oa
chk("10c (Б1): понад ліміт слотів → 2 оброблено оркестратором, третє лишається в pending СТАРОГО шляху (не зникає), оброблені туди не потрапляють", sum(1 for r in reps if r.get("order") in full and r.get("done")) == 2 and _seen_old == [full[2]])
# Б2: зіпсований журнал не валить раннер
OBJ = new_order("8-200000060")
_only(OBJ)
(LD / f"{OBJ}.json").write_text("{broken", encoding="utf-8")
try:
    rr._alert = alert
    ems.SPLIT_DIR = LD
    reps = rr._run_pipeline(True, deps=None, mixed_deps=AFake())
    crashed = False
except Exception as e:      # noqa: BLE001
    crashed = repr(e)
finally:
    rr._alert = _oa
chk("10d (Б2): зіпсований журнал змішаного замовлення — раннер не падає", crashed is False)
(LD / f"{OBJ}.json").unlink()
# Б5: вибір toysi, EVA уже 5 (трекер передав ТТН, EVA відправила) — «З балансу» за RT-частину все одно виконується
O5T = new_order("8-200000061", items=SMALL_RT)
_only(O5T)
d = AFake(live_total=TOT)
d.ledger = ems.Ledger(O5T, LD)
d.confirm_result = lambda apply: {"ready": False, "unknown_status": True, "problems": [], "status_block": "Новий"}
ema.run_order(O5T, d, ledger_dir=LD, alert=alert)
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET toysi_ttn='20450000000088', eva_ttn_pushed_at='2026-12-15T09:00:00' WHERE internal_order_id=?", (O5T,))
    c.commit()
d = AFake(live_total=TOT)
d.ledger = ems.Ledger(O5T, LD)
d.eva_status = 5
rep = ema.run_order(O5T, d, ledger_dir=LD, alert=alert)
chk("10e (Б5): EVA статус 5 при виборі toysi → rt-confirm виконується (done), без повторних чека/Toysi/ТТН", rep["done"] and "rt_confirm_apply" in d.calls and not ({"ensure_receipt", "toysi_submit", "create_ttn", "rt_order"} & set(d.calls)))
d = AFake(live_total=TOT)
O9S = new_order("8-200000062", items=SMALL_RT)
_only(O9S)
d.ledger = ems.Ledger(O9S, LD)
d.confirm_result = lambda apply: {"ready": False, "unknown_status": True, "problems": [], "status_block": "Новий"}
ema.run_order(O9S, d, ledger_dir=LD, alert=alert)
d = AFake(live_total=TOT)
d.eva_status = 9
rep = ema.run_order(O9S, d, ledger_dir=LD, alert=alert)
chk("10f (Б5): скасовано (9) — rt-confirm і далі блокується", rep["problems"] and "rt_confirm_apply" not in d.calls)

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
