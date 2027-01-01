# -*- coding: utf-8 -*-
"""receipt_trigger.py — КОЛИ видавати фіскальний чек на ПЕРЕДОПЛАТУ (рішення власника 01.01.2027: «видачі чека лише коли
ми побачим гроші у виписці, або вже товар відправимо»).

Сигнал, який тут реалізовано, — ВІДПРАВЛЕННЯ: посилку прийняв перевізник (ТТН не лише створена). Заморожена на
картці сума («authorized», «paid», hold) чека більше не запускає. Зарахування у виписці як окремий тригер на VPS
НЕ реалізоване: доступу до банку там нема; чек видається не пізніше відправлення.

Прохід issue_due_prepaid_receipts викликає order_status_tracker (кожні 30 хв) для всіх передоплат без чека, хоч би
хто їх виконував (Toysi, RoyalToys, KIDDISVIT). Сам чек — order_router._ensure_site_prepaid_receipt (claim, захист
від дубля).
"""
import sys

import requests

import eva_orders_client
import nova_poshta
import rozetka_client

# Коди статусу НП «посилка в перевізника». НЕ входять: 1 (ТТН створена, не здана), 2 (видалена), 3 (не знайдена),
# 102/103/105 (відмова/припинене зберігання — грошей за відмову не чекаємо).
SHIPPED_NP_CODES = frozenset("4 41 5 6 7 8 9 10 11 12 101 104 106 111 112".split())
# Статуси замовлення Rozetka (назви звірено 01.01.2027, GET /order-statuses/search): 3/58/60 передано службі доставки,
# 4/64 доставляється, 5/76 на пункті, 6 виконано, 81 прийнято від продавця, 82 у РЦ. 61 «Заплановано передачу» і
# 80 «Очікує отримання від продавця» — ще НЕ передано.
SHIPPED_RZ_STATUSES = frozenset({3, 4, 5, 6, 58, 60, 64, 76, 81, 82})


def _ttn(order: dict) -> str:
    """ТТН НП замовлення: з нашої БД, а якщо там нема (ручна відправка, напр. склад RT «Одеса») — з площадки."""
    ttn = str(order.get("toysi_ttn") or "").strip()
    if ttn:
        return ttn
    if order.get("platform") == "eva":
        return str((eva_orders_client.get_order(order["order_id"]) or {}).get("tracking_number") or "").strip()
    if order.get("platform") == "prom":
        import orders_watcher
        if not orders_watcher.PROM_API_KEY:
            return ""
        resp = requests.get(f"{orders_watcher.PROM_API_URL}/orders/{order['order_id']}",
                            headers={"Authorization": f"Bearer {orders_watcher.PROM_API_KEY}"}, timeout=20)
        resp.raise_for_status()
        dpd = ((resp.json() or {}).get("order") or {}).get("delivery_provider_data") or {}
        return str(dpd.get("declaration_number") or "").strip()
    return ""


def parcel_handed_over(order: dict) -> bool:
    """True лише коли є доказ, що посилка в перевізника або вже отримана. Невідомо чи збій → False (чек не поспішає)."""
    status = str(order.get("delivery_status") or "")
    if status == "delivered":
        return True
    carrier = order.get("carrier") or "nova_poshta"
    try:
        if order.get("platform") == "rozetka" and rozetka_client.get_order_status(order["order_id"]) in SHIPPED_RZ_STATUSES:
            return True
        if carrier == "rozetka_delivery":
            return False
        if carrier == "nova_poshta":
            ttn = _ttn(order)
            if not ttn:
                return False
            info = nova_poshta.get_tracking_status(ttn)
            return bool(info) and (bool(info.get("delivered")) or str(info.get("status_code") or "") in SHIPPED_NP_CODES)
        return status == "shipped"
    except Exception as e:  # noqa: BLE001
        print(f"[receipt_trigger] {order.get('internal_order_id')}: статус перевізника не отримано ({type(e).__name__}: {str(e)[:160]})", file=sys.stderr)
        return False


def issue_due_prepaid_receipts(conn) -> None:
    """Для кожної передоплати без чека — спробувати видати (чек з'явиться, лише якщо посилку вже передано). Збій одного
    замовлення не зупиняє решту."""
    from order_router import _ensure_site_prepaid_receipt
    from orders_db import get_prepaid_orders_needing_receipt
    for order in get_prepaid_orders_needing_receipt(conn):
        try:
            _ensure_site_prepaid_receipt(conn, order, include_all=True)
            conn.commit()
        except Exception as e:  # noqa: BLE001
            print(f"[receipt_trigger] чек {order.get('internal_order_id')}: збій {type(e).__name__}: {str(e)[:160]}", file=sys.stderr)
