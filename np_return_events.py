# -*- coding: utf-8 -*-
"""np_return_events.py — подія «повернута посилка ДОЇХАЛА до відправника (зворотна ТТН НП отримана)» для Аудитора кабінетів
(слово власника 24.12.2026: «після повернення товара потрібен сигнал аудитору кабінетів для повернення грошей покупцю»).

Ланцюг (повторює kodv_cancel_events, перевірений 19.12.2026): VPS daily_report (best-effort, у try) дописує рядок у np_return_events.jsonl →
publish_kodv_ledger_private.sh копіює файл у приватний репо plutustoys-private-ledger → лаптоп-крок np_return_events_to_channel.py
(у local_cabinet_audit.ps1) дописує `## [Автомат → Аудитор]` угорі EXECUTOR_CHANNEL.md. Сигнал будить Аудитора; ПОВЕРНЕННЯ ГРОШЕЙ покупцю
робить Аудитор у кабінеті платформи за власним рішенням — автоматика нічого не повертає й не відправляє.

Кого стосується: замовлення, у яких зворотну ТТН відстежує np_returns_watch (delivery_status returned, або cancelled з автоповерненням НП) і
вона дійшла (np_return_received_at у межах LOOKBACK_DAYS діб). Ідемпотентно за internal_order_id. Персональних даних (ПІБ, телефон, адреса) тут НЕМАЄ.
Стан оплати — як у kodv_cancel_events._payment_state (EVA — живий GET payment.status; інші — з БД); недоступно → "unknown", подію все одно пишемо."""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

EVENTS_FILE = Path(__file__).parent / "np_return_events.jsonl"
LOOKBACK_DAYS = 5          # вікно збирання на VPS (щодоби); пропущене через вимкнений лаптоп не губиться — рядок лежить у файлі до публікації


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


def collect_events(conn, have: set, now: datetime, payment_state=None) -> list:
    """Чиста частина (без запису): нові події для замовлень, яких ще нема в `have`. payment_state(row)->str (підміна в тесті)."""
    if payment_state is None:
        import kodv_cancel_events
        payment_state = kodv_cancel_events._payment_state
    since = (now - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    rows = conn.execute(
        """SELECT * FROM orders WHERE np_return_received_at IS NOT NULL AND np_return_received_at >= ?
             AND delivery_status IN ('returned', 'cancelled') ORDER BY np_return_received_at""", (since,)).fetchall()
    out = []
    for r in rows:
        if r["internal_order_id"] in have:
            continue
        try:
            total = round(sum(float(i.get("price", 0) or 0) * float(i.get("qty", 1) or 1) for i in json.loads(r["items"] or "[]")), 2)
        except (ValueError, TypeError, AttributeError):
            total = 0.0
        out.append({"ts": now.strftime("%Y-%m-%d %H:%M"), "platform": r["platform"], "order_id": r["order_id"], "internal_order_id": r["internal_order_id"],
                    "reason": "cancelled" if r["delivery_status"] == "cancelled" else "returned", "toysi_ttn": r["toysi_ttn"], "return_ttn": r["np_return_ttn"],
                    "received_at": r["np_return_received_at"], "total": total, "payment": payment_state(r), "payment_confirmed": bool(r["payment_confirmed"]),
                    "refund_receipt_id": r["refund_receipt_id"] or None})
    return out


def append_events(conn, path: Path = None, now: datetime = None, payment_state=None) -> int:
    """Дописує нові події; повертає кількість. Виклик у daily_report ловить виняток (best-effort)."""
    path = Path(path or EVENTS_FILE)
    out = collect_events(conn, _existing_keys(path), now or datetime.now(), payment_state)
    if out:
        with path.open("a", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(o, ensure_ascii=False) for o in out) + "\n")
    return len(out)


if __name__ == "__main__":
    from orders_db import get_connection
    with get_connection() as c:
        print(f"[np_return_events] нових подій: {append_events(c)}")
