#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_tracker_lock_release.py — 17.12.2026: order_status_tracker не тримає блокування запису orders.db під час мережевих викликів,
а order_pipeline не зупиняє роутинг, якщо bank_check впав.
Живий збій: Prom з VPS недоступний → прогін трекера тривав хвилини з відкритою транзакцією → order-pipeline падав «database is locked» у bank_check (журнал VPS 09:26/09:56/10:26).
Інваріанти: (1) поки трекер «у мережевому виклику» (підміна _maybe_push_ttn_to_prom), ІНШЕ з'єднання може записати в orders.db (інакше було б locked);
(2) оновлення delivery_status трекера збережені; (3) bank_check кинув виняток → route_pending_orders усе одно викликано, а run_once після цього піднімає той самий виняток;
(4) без збою bank_check run_once нічого не піднімає. Фікстури синтетичні. `python test_tracker_lock_release.py` → exit 0/1."""
import os
import sqlite3
import sys
import tempfile

DB = os.path.join(tempfile.mkdtemp(), "orders.db")
os.environ["ORDERS_DB_PATH"] = DB
os.environ["ORDERS_DB_BUSY_TIMEOUT_S"] = "1"

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import orders_db  # noqa: E402
import order_status_tracker as ost  # noqa: E402
import order_pipeline as op  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


orders_db.init_db()
with orders_db.get_connection() as c:
    for oid, tid in (("T1", "11"), ("T2", "12")):
        orders_db.insert_order(c, {"order_id": oid, "platform": "prom", "payment_method": "cod", "payment_confirmed": 0, "customer_name": "Тест Тестович", "phone": "380000000000",
                                   "email": "", "np_branch": "Київ, №1", "np_city_ref": "C", "np_warehouse_number": "1", "carrier": "nova_poshta",
                                   "items": [{"toysi_code": "100", "name": "x", "qty": 1, "price": 100}]})
        c.execute("UPDATE orders SET forwarded_to_toysi_at='2026-12-01T10:00:00', toysi_order_id=?, toysi_ttn=?, delivery_status='processing' WHERE internal_order_id=?", (tid, "2045150000000" + tid[-1], f"prom_{oid}"))
        c.commit()

ost.send_telegram_message = lambda t: True
ost.fetch_order_statuses = lambda ids: {"11": {"status": 60, "TTN": "20451500000001"}, "12": {"status": 60, "TTN": "20451500000002"}}
import nova_poshta  # noqa: E402
nova_poshta.get_tracking_batch = lambda ttns: {}
for fn in ("_maybe_issue_receipt", "_maybe_advance_rozetka_processing", "_maybe_push_ttn_to_rozetka", "_maybe_push_ttn_to_eva", "_maybe_push_delivered_to_prom",
           "_maybe_ticket_rozetka_cancelled", "_maybe_create_np_return", "_maybe_sync_eva_status", "_maybe_return_prom_eva_cancelled", "_maybe_record_observed_discount"):
    setattr(ost, fn, lambda *a, **k: None)

probe = []


def fake_network_call(conn, order, ttn):
    """«Prom не відповідає»: у цей момент ІНШИЙ процес (order-pipeline) намагається записати в БД."""
    other = sqlite3.connect(DB, timeout=1)
    try:
        other.execute("UPDATE orders SET payment_confirmed = payment_confirmed WHERE internal_order_id = 'prom_T2'")
        other.commit()
        probe.append("ok")
    except sqlite3.OperationalError as e:
        probe.append(str(e))
    finally:
        other.close()


ost._maybe_push_ttn_to_prom = fake_network_call
ost.track_orders()
chk("під час мережевого виклику трекера інше з'єднання записує в orders.db без «database is locked»", probe and all(x == "ok" for x in probe))
chk("трекер відпрацював обидва замовлення (мережевий виклик кликано двічі)", len(probe) == 2)
with orders_db.get_connection() as c:
    st = {r["internal_order_id"]: r["delivery_status"] for r in c.execute("SELECT internal_order_id, delivery_status FROM orders")}
chk("оновлення delivery_status трекера збережені (shipped для обох)", st.get("prom_T1") == "shipped" and st.get("prom_T2") == "shipped")

# order_pipeline: збій bank_check не зупиняє роутинг, але піднімається в кінці
calls = []
op.orders_watcher.poll_once = lambda: calls.append("watch")
op.order_router.route_pending_orders = lambda: calls.append("route")
op.site_refund_receipts.run_once = lambda: calls.append("site_refund")
op.rozetka_refund_receipts.run_once = lambda: calls.append("rz_refund")


def bank_boom():
    raise sqlite3.OperationalError("database is locked")


op.bank_check.check_pending_prepayments = bank_boom
raised = None
try:
    op.run_once()
except sqlite3.OperationalError as e:
    raised = str(e)
chk("bank_check впав → route_pending_orders все одно викликано (і refund-кроки теж)", "route" in calls and "site_refund" in calls and "rz_refund" in calls)
chk("збій bank_check піднято наприкінці (служба лишається failed, видно в health_check)", raised == "database is locked")
calls.clear()
op.bank_check.check_pending_prepayments = lambda: calls.append("bank")
op.run_once()
chk("без збою bank_check: порядок watch → bank → route, винятку нема", calls[:3] == ["watch", "bank", "route"])

print("\nFAIL:" if F else "\nOK: усі перевірки пройдені", *F, sep="\n")
sys.exit(1 if F else 0)
