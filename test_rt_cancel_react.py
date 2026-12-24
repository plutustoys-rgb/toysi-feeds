#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_rt_cancel_react.py — автореакція на скасування покупцем ПІСЛЯ оформлення RoyalToys (рішення власника 18.12.2026).
Офлайн: тимчасова БД, підміна НП/EVA/Prom. Усі дані СИНТЕТИЧНІ (публічний репозиторій).
Інваріанти: (1) НП «створена, не передана» (код 1) → ТТН видаляється, rt_state→manual, алерт buyer_cancel_reacted з текстом менеджеру, «З балансу»/ретрай НЕ виконуються;
(2) НП код 2 (вже видалена) → без повторного видалення, стан manual; (3) посилка вже в НП (інший код) → НІЧОГО не видаляємо, стан rt_ordered; (4) НП недоступна → не видаляємо, повтор; (5) видалення не вдалось/брама закрита → стан rt_ordered, повтор;
(3-5) власник 18.12: успіх — ⚪ звіт (не в Telegram); невдача — тихий ⚪ перші 2 цикли, справжній 🟠 алерт лише на 3-му невдалому циклі поспіль;
(6) повторний цикл після manual — замовлення вже не в черзі, нових видалень нема; (7) RT_CANCEL_REACT=0 → стара поведінка (алерт eva_cancelled, ТТН не чіпаємо);
(8) без rt_ttn_ref → стара поведінка; (9) Prom canceled → те саме; (10) НЕ скасоване покупцем → жодної реакції."""
import os
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ.pop("RT_AUTO_CONFIRM", None)
os.environ.pop("RT_CANCEL_REACT", None)
os.environ["ORDERS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "orders.db")
sys.path.insert(0, str(Path(__file__).parent))
import orders_db  # noqa: E402
import rt_order_runner as rr  # noqa: E402
import telegram_notify as _tn  # noqa: E402
_tmp = Path(tempfile.mkdtemp())
_tn.ALERTS_LOG_FILE = _tmp / "telegram_alerts.md"
_tn.ALERT_THROTTLE_FILE = _tmp / ".alert_throttle.json"

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


SUP = {"rt-1": {"vendor_code": "V1", "cost": 87, "dims_cm": [10, 10, 2], "weight_kg": 0.3, "stock": 9}}
alerts = []
rr._alert = lambda oid, key, text, cooldown=0: alerts.append((oid, key, text))


def mk(oid, platform="eva", ttn="20450000000001", ref="ref-0001", state="rt_ordered", total=123.0):
    orders_db.init_db()
    with orders_db.get_connection() as c:
        orders_db.insert_order(c, {"order_id": oid, "platform": platform, "payment_method": "prepaid", "payment_confirmed": 0, "customer_name": "Тест Тестович",
                                   "phone": "380000000000", "email": "t@example.com", "np_branch": "Київ, Відділення №1", "np_city_ref": "CITY", "np_warehouse_number": "1",
                                   "carrier": "nova_poshta", "items": [{"toysi_code": "rt-1", "name": "Зошит", "qty": 4, "price": 131}]})
        iid = f"{platform}_{oid}"
        c.execute("UPDATE orders SET payment_confirmed=1, checkbox_ettn_registered_at='2026-12-17T10:00:00' WHERE internal_order_id=?", (iid,))
        orders_db.set_rt_state(c, iid, state, rt_order_ref="RT000000001", toysi_ttn=ttn, rt_ttn_ref=ref, rt_total=total)
        c.commit()
    return iid


def get(iid):
    with orders_db.get_connection() as c:
        return orders_db._row_to_dict(c.execute("SELECT * FROM orders WHERE internal_order_id=?", (iid,)).fetchone())


class D:
    def __init__(self, np_code="1", np_status="Відправник самостійно створив накладну, але ще не надав до відправки", delete_ok=True, np_boom=False, cancelled=True, prom_live="canceled"):
        self.np_code, self.np_status, self.delete_ok, self.np_boom, self.cancelled, self.prom_live = np_code, np_status, delete_ok, np_boom, cancelled, prom_live
        self.deleted, self.calls = [], []

    def tracking(self, ttn):
        self.calls.append("tracking")
        if self.np_boom:
            raise TimeoutError("np down")
        return {"status": self.np_status, "status_code": self.np_code}

    def delete_ttn(self, ref):
        self.calls.append("delete_ttn")
        if self.delete_ok == "raise":
            raise RuntimeError("api error")
        if self.delete_ok:
            self.deleted.append(ref)
        return bool(self.delete_ok)

    msg_ok = True
    msgs = None

    def notify_rt_return(self, text):
        self.calls.append("notify_rt")
        if self.msgs is None:
            self.msgs = []
        if not self.msg_ok:
            return False
        self.msgs.append(text)
        return True

    def eva_cancelled_live(self, o):
        return self.cancelled

    def prom_live_status(self, o):
        return self.prom_live

    def eva_accept_and_push_ttn(self, conn, o, ttn):
        self.calls.append("eva_push")

    def prom_accept_and_push_ttn(self, conn, o, ttn, accept=True):
        self.calls.append("prom_push")


def run(iid, d, apply=True):
    alerts.clear()
    with orders_db.get_connection() as c:
        return rr.process_order(c, get(iid), SUP, apply=apply, deps=d)


keys = lambda: [k for _o, k, _t in alerts]

# (1) код 1 → видалення + manual + алерт із текстом менеджеру
e1 = mk("R1", ttn="20450000000011", ref="ref-r1")
d = D()
rep = run(e1, d)
st = get(e1)
chk("(1) НП код 1: ТТН видалена (ref передано), rt_state→manual, rt_error позначено", d.deleted == ["ref-r1"] and st["rt_state"] == "manual" and st["rt_error"] == rr.CANCEL_REACT_NOTE)
chk("(1) алерт buyer_cancel_reacted один, без дубля «eva_cancelled»; текст містить RT-номер, ТТН, суму 123 і текст менеджеру", keys() == ["buyer_cancel_reacted"] and all(s in alerts[0][2] for s in ("RT000000001", "20450000000011", "123", "Добрий день")))
chk("(1) «З балансу»/ретрай ТТН у EVA не виконувались; у звіті дія про видалення", "eva_push" not in d.calls and any("видалено" in a for a in rep["actions"]))

# (6) повторний цикл: manual не в черзі, жодних видалень
with orders_db.get_connection() as c:
    pend = {o["internal_order_id"] for o in orders_db.get_rt_orders_pending(c)}
chk("(6) після manual замовлення не в черзі раннера (нових видалень не буде)", e1 not in pend)

# (2) код 2 — уже видалена
e2 = mk("R2", ttn="20450000000012", ref="ref-r2")
d = D(np_code="2", np_status="Видалено")
run(e2, d)
chk("(2) НП код 2: повторне видалення НЕ викликається, стан manual, алерт reacted", d.deleted == [] and "delete_ttn" not in d.calls and get(e2)["rt_state"] == "manual" and keys() == ["buyer_cancel_reacted"])

# (3)(4)(5) невдачі: перші 2 цикли — тихий ⚪ buyer_cancel_try, на 3-му — 🟠 з власним ключем; успіх — лише ⚪ buyer_cancel_reacted
def three_cycles(iid, d):
    out = []
    for _ in range(3):
        run(iid, d)
        out.append(keys())
    return out


e3 = mk("R3", ttn="20450000000013", ref="ref-r3")
d = D(np_code="5", np_status="Прибув на відділення")
c3 = three_cycles(e3, d)
chk("(3) посилка вже в НП (код 5): ТТН НЕ видаляється, стан rt_ordered; цикли 1-2 тихі ⚪, цикл 3 — 🟠 np_moving", d.deleted == [] and "delete_ttn" not in d.calls and get(e3)["rt_state"] == "rt_ordered"
    and c3 == [["buyer_cancel_try"], ["buyer_cancel_try"], ["buyer_cancel_np_moving"]])

e4 = mk("R4", ttn="20450000000014", ref="ref-r4")
d = D(np_boom=True)
c4 = three_cycles(e4, d)
chk("(4) НП недоступна: не видаляємо, стан rt_ordered; ⚪,⚪,🟠 np_unknown", d.deleted == [] and get(e4)["rt_state"] == "rt_ordered" and c4 == [["buyer_cancel_try"], ["buyer_cancel_try"], ["buyer_cancel_np_unknown"]])

for tag, mode in (("R5", False), ("R5B", "raise")):
    e5 = mk(tag, ttn="2045000000002" + ("5" if tag == "R5" else "6"), ref="ref-" + tag.lower())
    d = D(delete_ok=mode)
    c5 = three_cycles(e5, d)
    chk(f"(5) видалення не вдалось ({mode!r}): стан rt_ordered, manual не виставлено; ⚪,⚪,🟠 delete_failed", get(e5)["rt_state"] == "rt_ordered" and c5 == [["buyer_cancel_try"], ["buyer_cancel_try"], ["buyer_cancel_delete_failed"]])

# невдача → успіх на наступному циклі: лічильник не заважає, 🟠 не було, у кінці лише ⚪ reacted
e5c = mk("R5C", ttn="20450000000027", ref="ref-r5c")
d = D(delete_ok=False)
run(e5c, d)
d.delete_ok = True
run(e5c, d)
chk("(5c) перша спроба невдала, друга вдала: manual, ТТН видалена, 🟠 не було (лише ⚪ try, ⚪ reacted)", get(e5c)["rt_state"] == "manual" and d.deleted == ["ref-r5c"] and keys() == ["buyer_cancel_reacted"])

chk("маркер ⚪: buyer_cancel_reacted і buyer_cancel_try у INFO_ALERT_KEYS (у Telegram не йдуть); ключі 🟠-невдач — ні",
    "buyer_cancel_reacted" in rr.INFO_ALERT_KEYS and "buyer_cancel_try" in rr.INFO_ALERT_KEYS and not any(k in rr.INFO_ALERT_KEYS for k in ("buyer_cancel_np_moving", "buyer_cancel_np_unknown", "buyer_cancel_delete_failed")))

# лічильник не пишеться (БД locked) → fail-loud: 🟠 одразу, а не тиха нескінченна ⚪
e5d = mk("R5D", ttn="20450000000028", ref="ref-r5d")
_orig_set = orders_db.set_rt_state


def _boom(*a, **k):
    raise RuntimeError("database is locked")


orders_db.set_rt_state = _boom
d = D(np_boom=True)
run(e5d, d)
orders_db.set_rt_state = _orig_set
chk("(5d) лічильник спроб не записується (збій БД): 🟠 np_unknown одразу (fail-loud), не нескінченне тихе ⚪", keys() == ["buyer_cancel_np_unknown"])

# (7) вимкнено RT_CANCEL_REACT=0 → стара поведінка
os.environ["RT_CANCEL_REACT"] = "0"
e7 = mk("R7", ttn="20450000000017", ref="ref-r7")
d = D()
run(e7, d)
chk("(7) RT_CANCEL_REACT=0: ТТН не чіпаємо, стан rt_ordered, старий алерт eva_cancelled", d.deleted == [] and "tracking" not in d.calls and get(e7)["rt_state"] == "rt_ordered" and keys() == ["eva_cancelled"])
os.environ.pop("RT_CANCEL_REACT")

# (8) без rt_ttn_ref → стара поведінка
e8 = mk("R8", ttn="20450000000018", ref="")
d = D()
run(e8, d)
chk("(8) без rt_ttn_ref: автовидалення нема, старий алерт eva_cancelled", d.deleted == [] and keys() == ["eva_cancelled"] and get(e8)["rt_state"] == "rt_ordered")

# (9) Prom canceled
e9 = mk("R9", platform="prom", ttn="20450000000019", ref="ref-r9")
d = D()
run(e9, d)
chk("(9) Prom canceled: ТТН видалена, manual, один алерт reacted (без дубля prom_cancelled)", d.deleted == ["ref-r9"] and get(e9)["rt_state"] == "manual" and keys() == ["buyer_cancel_reacted"])

# (10) не скасовано — жодної реакції
e10 = mk("R10", ttn="20450000000020", ref="ref-r10")
d = D(cancelled=False)
run(e10, d)
chk("(10) EVA не скасоване: жодної реакції (ні tracking, ні delete, ні алерту cancel*)", d.deleted == [] and "delete_ttn" not in d.calls and not any(k.startswith("buyer_cancel") or k == "eva_cancelled" for k in keys()))

# dry-run (apply=False) — реакція не запускається
e11 = mk("R11", ttn="20450000000021", ref="ref-r11")
d = D()
run(e11, d, apply=False)
chk("(11) apply=False: ТТН НЕ видаляється", d.deleted == [] and "delete_ttn" not in d.calls)

# 24.12.2026: прохання менеджеру RoyalToys скасувати й повернути суму шлеться АВТОМАТИЧНО (раз), без ПІБ/телефонів
e12 = mk("R12", ttn="20450000000031", ref="ref-r12")
d = D()
run(e12, d)
chk("(12) успіх: менеджеру RT надіслано рівно одне прохання (№ RT, ТТН; без телефону); алерту збою нема", d.msgs is not None and len(d.msgs) == 1 and "20450000000031" in d.msgs[0] and "380" not in d.msgs[0] and "buyer_cancel_msg_failed" not in keys())
d2 = D()
run(e12, d2)
chk("(12б) повторний цикл: ще одного прохання нема (claim)", not d2.msgs)
e13 = mk("R13", ttn="20450000000032", ref="ref-r13")
d = D()
d.msg_ok = False
run(e13, d)
chk("(13) юзербот недоступний: ТТН видалено, 🟠 buyer_cancel_msg_failed, стан manual", d.deleted == ["ref-r13"] and "buyer_cancel_msg_failed" in keys() and get(e13)["rt_state"] == "manual")

print()
print("ALL OK" if not F else f"FAIL: {len(F)}")
sys.exit(0 if not F else 1)
