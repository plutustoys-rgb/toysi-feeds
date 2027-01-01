#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_eva_status_sync.py — регрес-тест вхідної синхронізації EVA-статусу (_maybe_sync_eva_status).

Закриває дві сліпі зони, знайдені живо 2026-09-17 на 15 EVA-COD:
  • статус 7 (Отримано) → payment_confirmed=1 + delivery_status='delivered' (COD-реалізація);
  • статус 9/10 (Скасовано) → mark_cancelled (раніше висіли активними 'forwarded_to_supplier').

ІНВАРІАНТИ:
  - лише platform=eva чіпається; інші — жодного EVA-виклику/запису;
  - 7 → оплачено+доставлено (лише якщо ще не так); 9/10 → cancelled;
  - 5 (в дорозі)/інші → нічого;
  - fail-open: EvaAPIError → жодного запису;
  - вже врегульоване (наш cancelled / delivered+оплачено) → EVA API НЕ смикаємо.

Мережа/БД замокані. `python test_eva_status_sync.py` → exit 0/1.
"""
import sys
import order_status_tracker as ost
import eva_orders_client as eva

_FAILS = []


def _check(name, cond):
    print(f"[{'OK ' if cond else 'FAIL'}] {name}")
    if not cond:
        _FAILS.append(name)


class _Cap:
    def __init__(self):
        self.paid = []
        self.cancelled = []
        self.delivery = []
        self.api_calls = 0


def _run(order, eva_status=None, raise_api=False):
    cap = _Cap()
    ost.mark_payment_confirmed = lambda conn, iid: cap.paid.append(iid)
    ost.mark_cancelled = lambda conn, iid, reason: cap.cancelled.append((iid, reason))
    ost.update_delivery_status = lambda conn, iid, **kw: cap.delivery.append((iid, kw.get("delivery_status")))

    def _get(oid):
        cap.api_calls += 1
        if raise_api:
            raise eva.EvaAPIError("boom")
        return {"status": eva_status}
    ost.eva_orders_client.get_order = _get
    ost._maybe_sync_eva_status(object(), order)
    return cap


def _order(**kw):
    base = dict(platform="eva", order_id="8-100", internal_order_id="eva_8-100",
                status="forwarded_to_supplier", delivery_status="shipped",
                payment_confirmed=0, payment_method="cod")
    base.update(kw)
    return base


# 7 (Отримано) → оплачено + доставлено
c = _run(_order(), eva_status=7)
_check("7→payment_confirmed", c.paid == ["eva_8-100"])
_check("7→delivery=delivered", c.delivery == [("eva_8-100", "delivered")])
_check("7→не cancelled", c.cancelled == [])

# 9 (скасовано покупцем) → cancelled, не оплата/доставка
c = _run(_order(), eva_status=9)
_check("9→cancelled", len(c.cancelled) == 1 and c.cancelled[0][0] == "eva_8-100")
_check("9→не payment/delivery", c.paid == [] and c.delivery == [])

# 10 (скасовано продавцем) → cancelled
c = _run(_order(), eva_status=10)
_check("10→cancelled", len(c.cancelled) == 1)

# 5 (в дорозі) → нічого
c = _run(_order(), eva_status=5)
_check("5→нічого", c.paid == [] and c.cancelled == [] and c.delivery == [])

# non-eva → жодного API-виклику/запису
c = _run(_order(platform="prom"), eva_status=7)
_check("non-eva→без API", c.api_calls == 0)
_check("non-eva→без записів", c.paid == [] and c.cancelled == [] and c.delivery == [])

# fail-open: EvaAPIError → нічого
c = _run(_order(), raise_api=True)
_check("EvaAPIError→fail-open (без записів)", c.paid == [] and c.cancelled == [] and c.delivery == [])
_check("EvaAPIError→API справді викликано", c.api_calls == 1)

# вже cancelled у нас → EVA API не смикаємо
c = _run(_order(status="cancelled"), eva_status=9)
_check("вже cancelled→без API", c.api_calls == 0 and c.cancelled == [])

# вже delivered+оплачено → EVA API не смикаємо
c = _run(_order(delivery_status="delivered", payment_confirmed=1), eva_status=7)
_check("delivered+оплачено→без API", c.api_calls == 0 and c.paid == [])

# 7, але вже оплачено (частковий стан) → не дублюємо оплату, лише доставку
c = _run(_order(payment_confirmed=1, delivery_status="shipped"), eva_status=7)
_check("7 при вже-оплаченому→без повторної оплати", c.paid == [])
_check("7 при вже-оплаченому→доставку все одно ставимо", c.delivery == [("eva_8-100", "delivered")])


# ── не відкочувати delivered Toysi-статусом «в дорозі» (09.12.2026: гойдалка delivered↔shipped кожні 30 хв)
_k = ost._keep_eva_delivered
_check("EVA delivered + Toysi shipped → лишається delivered", _k(_order(delivery_status="delivered"), "shipped") == "delivered")
_check("EVA delivered + Toysi packed/processing → лишається delivered", _k(_order(delivery_status="delivered"), "packed") == "delivered" and _k(_order(delivery_status="delivered"), "processing") == "delivered")
_check("EVA delivered + Toysi returned/cancelled → проходить", _k(_order(delivery_status="delivered"), "returned") == "returned" and _k(_order(delivery_status="delivered"), "cancelled") == "cancelled")
_check("EVA shipped + Toysi shipped → без змін", _k(_order(delivery_status="shipped"), "shipped") == "shipped")
_check("не-EVA (prom/rozetka/site) delivered + shipped → як було (не чіпаємо)", all(_k(_order(platform=p, delivery_status="delivered"), "shipped") == "shipped" for p in ("prom", "rozetka", "site")))

# ── EVA-замовлення RoyalToys (без toysi_order_id): справжня БД у пам'яті, мережа замокана (01.01.2027)
import sqlite3
import orders_db as _odb

ost.mark_cancelled, ost.update_delivery_status, ost.mark_payment_confirmed = _odb.mark_cancelled, _odb.update_delivery_status, _odb.mark_payment_confirmed
sent = []
ost.send_telegram_message = lambda text: sent.append(text)
db = sqlite3.connect(":memory:")
db.row_factory = sqlite3.Row
db.execute("CREATE TABLE orders (internal_order_id TEXT, order_id TEXT, platform TEXT, status TEXT, delivery_status TEXT, payment_confirmed INT, toysi_order_id TEXT, toysi_ttn TEXT, rt_state TEXT, cancelled_at TEXT, cancel_reason TEXT, items TEXT, rt_order_ref TEXT, rt_cabinet_status TEXT)")
for iid, plat, dstat, tid, rt in (("manual", "eva", None, None, "manual"), ("returned", "eva", "returned", None, "returned"), ("queue", "eva", None, None, "rt_ordered"),
                                  ("toysi", "eva", None, "100", "manual"), ("prom", "prom", None, None, "manual")):
    db.execute("INSERT INTO orders VALUES (?,?,?,'new',?,1,?,'1',?,NULL,NULL,'[]','RT1',NULL)", (iid, iid, plat, dstat, tid, rt))
asked = []
ost.eva_orders_client.get_order = lambda oid: asked.append(oid) or {"status": 9}
ost._sync_eva_rt_orders(db)
got = {r["internal_order_id"]: (r["status"], r["delivery_status"]) for r in db.execute("SELECT * FROM orders")}
_check("RT: питаємо EVA лише про manual/returned без Toysi", sorted(asked) == ["manual", "returned"])
_check("RT manual + 9 → cancelled", got["manual"] == ("cancelled", "cancelled"))
_check("RT returned + 9 → cancelled, але delivery лишається returned", got["returned"] == ("cancelled", "returned"))
_check("RT у черзі / Toysi / prom — не чіпаємо", all(got[k][0] == "new" for k in ("queue", "toysi", "prom")))
_check("алерт один — лише де RoyalToys ще не показав повернення", len(sent) == 1 and "manual" in sent[0])
_check("алерт 🚨 — health_check піднімає його Коду", sent[0].startswith("🚨"))

db.execute("UPDATE orders SET status='new', cancelled_at=NULL, delivery_status='returned' WHERE internal_order_id='returned'")
ost.eva_orders_client.get_order = lambda oid: {"status": 7}
ost._sync_eva_rt_orders(db)
_check("RT returned + 7 → лишається returned", db.execute("SELECT status, delivery_status FROM orders WHERE internal_order_id='returned'").fetchone()[:] == ("new", "returned"))


def _boom(oid):
    raise ConnectionError("x")


db.execute("UPDATE orders SET status='new', cancelled_at=NULL WHERE internal_order_id='manual'")
ost.eva_orders_client.get_order = _boom
ost._sync_eva_rt_orders(db)
_check("мережевий збій не валить трекер і нічого не пише", db.execute("SELECT status FROM orders WHERE internal_order_id='manual'").fetchone()[0] == "new")


if _FAILS:
    print(f"\n❌ ПРОВАЛЕНО: {len(_FAILS)} — {_FAILS}")
    sys.exit(1)
print("\n✅ Усі інваріанти EVA-синхронізації виконано")
sys.exit(0)
