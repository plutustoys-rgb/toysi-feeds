# -*- coding: utf-8 -*-
"""kodv_cancel_events.py — подія «покупець скасував замовлення ПІСЛЯ виданого фіскального чека SELL» для бухгалтера (запит 19.12.2026).

Навіщо: чек видається ДО відправки (на EVA — коли LiqPay-платіж лише «authorized», orders_watcher.py), тож скасування після чека лишає
в книзі фантомний дохід. Бухгалтер ловив це вручну (інцидент EVA 19.12.2026: чек видано на авторизованому платежі, покупець скасував, гроші не списані).
kodv_ledger.jsonl цього не показує: туди потрапляють лише замовлення з forwarded_to_toysi_at (RT-потік — ні).

Що робить: щодоби в daily_report (best-effort, у try) дописує в kodv_cancel_events.jsonl по одному рядку на замовлення з виданим чеком
(checkbox_receipt_id), яке скасоване (cancelled_at | delivery_status='cancelled' | rt_error 'buyer_cancelled…'), створене за останні
LOOKBACK_DAYS діб. Ідемпотентно: ключ internal_order_id вже є у файлі → пропуск. Файл копіює publish_kodv_ledger_private.sh у приватний репо
plutustoys-private-ledger, звідки kodv_cancel_events_to_channel.py (лаптоп) дописує рядок у КОДВ_CHANNEL.md.

Поля рядка: ts, platform, order_id, internal_order_id, receipt_id, receipt_total (за позиціями замовлення), payment (стан оплати від платформи),
payment_confirmed, refund_receipt_id (чек повернення вже є?), rt_ref, rt_total, note. Персональних даних (ПІБ, телефон) тут НЕМАЄ.
Стан оплати: EVA — живий GET замовлення (payment.status: authorized/paid/failed…), інші — те, що вже в БД (prom_payment_status; Rozetka/сайт — прапорець
payment_confirmed і liqpay_payment_id). Недоступно → "unknown", подію все одно пишемо (краще рядок із «unknown», ніж мовчання)."""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

EVENTS_FILE = Path(__file__).parent / "kodv_cancel_events.jsonl"
LOOKBACK_DAYS = 14
CANCEL_ERR_PREFIX = "buyer_cancelled"
CANCEL_TRY_PREFIX = "cancel_react_try:"      # rt_order_runner._cancel_react_failed: автореакція на скасування ще не вдалась (алерт приходить, чек лишається)


def _is_cancelled(row) -> bool:
    err = str(row["rt_error"] or "")
    return (bool(row["cancelled_at"]) or "cancel" in str(row["delivery_status"] or "") or "cancel" in str(row["status"] or "")      # cancelled / canceled / *_cancelled_before_forward
            or err.startswith(CANCEL_ERR_PREFIX) or err.startswith(CANCEL_TRY_PREFIX))                                                   # покупець скасував, а автовидалення ТТН ще не вдалось (посилка могла піти)


def _receipt_total(items_json) -> float:
    try:
        items = json.loads(items_json or "[]")
        return round(sum(float(i.get("price", 0) or 0) * float(i.get("qty", 1) or 1) for i in items), 2)
    except (ValueError, TypeError, AttributeError):
        return 0.0


def _eva_payment_state(order_id: str) -> str:
    try:
        import eva_orders_client
        p = (eva_orders_client.get_order(order_id) or {}).get("payment") or {}
        return f"{p.get('method') or '?'}:{p.get('status') or '?'}"
    except Exception as e:  # noqa: BLE001
        print(f"[kodv_cancel_events] EVA payment {order_id}: не прочитано ({type(e).__name__})", file=sys.stderr)
        return "unknown"


def _payment_state(row) -> str:
    plat = row["platform"]
    if plat == "eva":
        return _eva_payment_state(row["order_id"])
    if plat == "prom":
        return str(row["prom_payment_status"] or "unknown")
    if plat == "site":
        return "liqpay_id_є" if row["liqpay_payment_id"] else "liqpay_id_нема"
    return "paid" if row["payment_confirmed"] else "not_confirmed"


def _existing_keys(path: Path) -> set:
    keys = set()
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    keys.add(json.loads(line).get("internal_order_id"))
                except ValueError:
                    continue
    except OSError:
        pass
    return keys


def collect_events(conn, have: set, now: datetime) -> list:
    """Чиста частина (без запису): нові події для замовлень, яких ще нема в `have` (internal_order_id)."""
    since = (now - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    rows = conn.execute(
        """SELECT * FROM orders WHERE checkbox_receipt_id IS NOT NULL AND checkbox_receipt_id != '' AND created_at >= ?
           ORDER BY created_at""", (since,)).fetchall()
    out = []
    for r in rows:
        if r["internal_order_id"] in have or not _is_cancelled(r):
            continue
        note = "скасовано після чека SELL"
        if str(r["rt_error"] or "").startswith(CANCEL_TRY_PREFIX):
            note += "; ТТН ще НЕ вилучена (автореакція не вдалась) — посилка могла піти"
        if str(r["rt_error"] or "").startswith(CANCEL_ERR_PREFIX):
            note += "; RoyalToys-ТТН видалено, скасування в RT — менеджер"
        out.append({"ts": now.strftime("%Y-%m-%d %H:%M"), "platform": r["platform"], "order_id": r["order_id"], "internal_order_id": r["internal_order_id"],
                    "receipt_id": r["checkbox_receipt_id"], "receipt_total": _receipt_total(r["items"]), "payment": _payment_state(r),
                    "payment_confirmed": bool(r["payment_confirmed"]), "refund_receipt_id": r["refund_receipt_id"] or None,
                    "rt_ref": r["rt_order_ref"] or None, "rt_total": r["rt_total"], "note": note})
    return out


def append_events(conn, path: Path = None, now: datetime = None) -> int:
    """Дописує нові події; повертає кількість. Не кидає виняток назовні (best-effort) — ловить виклик у daily_report."""
    path = Path(path or EVENTS_FILE)
    out = collect_events(conn, _existing_keys(path), now or datetime.now())
    if out:
        with path.open("a", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(o, ensure_ascii=False) for o in out) + "\n")
    return len(out)


if __name__ == "__main__":
    from orders_db import get_connection
    with get_connection() as c:
        print(f"[kodv_cancel_events] нових подій: {append_events(c)}")
