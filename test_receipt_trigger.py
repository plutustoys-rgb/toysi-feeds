# -*- coding: utf-8 -*-
"""
test_receipt_trigger.py — коли видається чек на передоплату (власник 01.01.2027): лише після передачі посилки
перевізнику. Створена, але не здана ТТН, «authorized»-холд і запланована передача чека НЕ запускають. Без мережі.
`python test_receipt_trigger.py` → exit 0/1.
"""
import os
import sys
import tempfile

os.environ["ORDERS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "orders.db")

import checkbox_client
import orders_db
import order_router as orr
import receipt_trigger as rt

F = []


def chk(name, cond):
    print(f"[{'OK ' if cond else 'FAIL'}] {name}")
    if not cond:
        F.append(name)


np_state = {}
rz_state = {}
eva_ttn = {}
receipts = []
rt.nova_poshta.get_tracking_status = lambda ttn: np_state.get(ttn)
rt.rozetka_client.get_order_status = lambda oid: rz_state.get(oid)
rt.eva_orders_client.get_order = lambda oid: {"tracking_number": eva_ttn.get(oid)}
checkbox_client.create_receipt = lambda **kw: (receipts.append(kw) or {"id": "rcpt-1"})
orr.send_throttled_alert = lambda *a, **k: True


def o(**kw):
    base = {"internal_order_id": "eva_1", "order_id": "1", "platform": "eva", "carrier": "nova_poshta", "toysi_ttn": "2040", "delivery_status": "packed"}
    base.update(kw)
    return base


np_state["2040"] = {"status_code": "1", "delivered": False}
chk("ТТН лише створена (код 1) → не передано", rt.parcel_handed_over(o()) is False)
for code in ("2", "3", "102", "103", "105"):
    np_state["2040"] = {"status_code": code, "delivered": False}
    chk(f"НП код {code} → не передано", rt.parcel_handed_over(o()) is False)
for code in ("4", "41", "5", "6", "7", "8", "101"):
    np_state["2040"] = {"status_code": code, "delivered": False}
    chk(f"НП код {code} (у перевізника) → передано", rt.parcel_handed_over(o()) is True)
np_state["2040"] = None
chk("НП не відповіла → не передано", rt.parcel_handed_over(o()) is False)
chk("delivery_status delivered → передано", rt.parcel_handed_over(o(delivery_status="delivered")) is True)
chk("нема ТТН ні в БД, ні на площадці → не передано", rt.parcel_handed_over(o(toysi_ttn=None)) is False)
eva_ttn["1"], np_state["2041"] = "2041", {"status_code": "5"}
chk("ТТН внесена лише на площадці (ручна відправка) → знайдена й перевірена", rt.parcel_handed_over(o(toysi_ttn=None)) is True)
rzo = o(platform="rozetka", carrier="rozetka_delivery", toysi_ttn=None)
for st in (1, 2, 26, 61, 80, None):
    rz_state["1"] = st
    chk(f"Rozetka Delivery, статус {st} → не передано", rt.parcel_handed_over(rzo) is False)
for st in (3, 4, 5, 6, 76, 82):
    rz_state["1"] = st
    chk(f"Rozetka Delivery, статус {st} → передано", rt.parcel_handed_over(rzo) is True)


def _boom(*a, **k):
    raise RuntimeError("мережа")


rt.nova_poshta.get_tracking_status = _boom
chk("виняток перевізника → False, не падає", rt.parcel_handed_over(o()) is False)
rt.nova_poshta.get_tracking_status = lambda ttn: np_state.get(ttn)

# ── наскрізно: холд/оплата без відправлення → без чека; після передачі → рівно один чек
orders_db.init_db()


def add(oid, platform="eva", **upd):
    with orders_db.get_connection() as c:
        orders_db.insert_order(c, {"order_id": oid, "platform": platform, "payment_method": "prepaid", "payment_confirmed": 0, "customer_name": "Іван Петренко",
                                   "phone": "380671112233", "carrier": "nova_poshta", "items": [{"toysi_code": "1", "name": "Т", "qty": 1, "price": 100}]})
        upd = {"payment_confirmed": 1, **upd}
        for k, v in upd.items():
            c.execute(f"UPDATE orders SET {k}=? WHERE internal_order_id=?", (v, f"{platform}_{oid}"))
        c.commit()


def run():
    with orders_db.get_connection() as c:
        rt.issue_due_prepaid_receipts(c)


add("8-1", toysi_ttn="3000")
np_state["3000"] = {"status_code": "1"}
run()
chk("оплата є, ТТН лише створена → чека нема", not receipts)
np_state["3000"] = {"status_code": "5"}
run()
run()
chk("перевізник прийняв → РІВНО один чек і після повторного проходу", len(receipts) == 1 and receipts[0]["payment_type"] == "CASHLESS" and "EVA замовлення 8-1" in receipts[0]["footer"])
receipts.clear()
add("8-2", toysi_ttn="3000", status="cancelled")
add("8-3", toysi_ttn="3000", status="eva_cancelled_before_forward")
add("8-4", toysi_ttn="3000", delivery_status="returned")
add("8-5", toysi_ttn="3000", payment_confirmed=0)
run()
chk("скасовані, повернені й неоплачені — без чека", not receipts)
add("9-1", platform="rozetka", carrier="rozetka_delivery")
rz_state["9-1"] = 61
run()
chk("Rozetka: запланована передача — чека нема", not receipts)
rz_state["9-1"] = 3
run()
chk("Rozetka: передано службі доставки — чек виданий", len(receipts) == 1 and "Rozetka замовлення 9-1" in receipts[0]["footer"])

print(f"\n{'❌ ПРОВАЛЕНО: ' + str(F) if F else '✅ тригер чека передоплати — усі перевірки коректні.'}")
sys.exit(1 if F else 0)
