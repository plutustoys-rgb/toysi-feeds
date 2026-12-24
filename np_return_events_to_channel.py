# -*- coding: utf-8 -*-
"""np_return_events_to_channel.py — лаптоп-крок (у local_cabinet_audit.ps1): нові події np_return_events.jsonl з приватного репо
plutustoys-private-ledger → запис `## [Автомат → Аудитор]` угорі EXECUTOR_CHANNEL.md (слово власника 24.12.2026: після повернення товару —
сигнал Аудитору кабінетів, щоб повернути гроші покупцю). Повторює kodv_cancel_events_to_channel: токен через git credential (не друкується), newest-on-top,
.bak_*, запис через .tmp + os.replace, ідемпотентність за прихованим маркером `<!-- npr:<internal_order_id> -->` у каналі. Читає лише; в кабінети, на VPS
і в книгу нічого не пише; грошей не повертає. Без персональних даних."""
import os
import shutil
import sys
import time
from pathlib import Path

import kodv_cancel_events_to_channel as base

FILE = "np_return_events.jsonl"
CHANNEL = Path(os.environ.get("EXECUTOR_CHANNEL_FILE", r"C:\Users\smach\Claude\Projects\PlutusToys_avtonomiya\EXECUTOR_CHANNEL.md"))


def fetch_events_text() -> str:
    old = base.FILE
    base.FILE = FILE
    try:
        return base.fetch_events_text()
    finally:
        base.FILE = old


def _verdict(ev: dict) -> str:
    pay = str(ev.get("payment") or "unknown")
    if ev.get("platform") == "eva":
        return base._payment_verdict(ev)
    st = pay.split(":")[-1].lower()
    if st in ("not_confirmed", "liqpay_id_нема", "unpaid", "not_paid"):
        return f"оплату не підтверджено ({pay}) — ймовірно повертати нічого (післяплата/без оплати); звірте в кабінеті"
    if st in ("paid", "success", "captured", "completed", "liqpay_id_є"):
        return f"оплата є ({pay}) — потрібне повернення коштів покупцю"
    return f"стан оплати: {pay} — звірте в кабінеті"


def render_entry(ev: dict, now: str) -> str:
    refund = f"чек повернення вже є ({ev['refund_receipt_id']})" if ev.get("refund_receipt_id") else "чека повернення (RETURN) ще нема"
    why = "покупець скасував" if ev.get("reason") == "cancelled" else "покупець відмовився від отримання"
    return (f"## [Автомат → Аудитор] {now} — товар ПОВЕРНУТО: {ev.get('platform')} {ev.get('order_id')}, зворотна ТТН {ev.get('return_ttn')} отримана — поверніть гроші покупцю, якщо він платив\n"
            f"<!-- npr:{ev['internal_order_id']} -->\n"
            f"- Подія (VPS {ev.get('ts')}): {why}; ТТН відправлення {ev.get('toysi_ttn')}, зворотна ТТН {ev.get('return_ttn')} отримана {ev.get('received_at')}; сума позицій {ev.get('total')} грн.\n"
            f"- Оплата: {_verdict(ev)}.\n"
            f"- {refund[0].upper() + refund[1:]}; платіж у прапорці БД payment_confirmed={ev.get('payment_confirmed')}.\n"
            f"- Дія: перевірити в кабінеті платформи, чи повернено кошти покупцю; якщо ні — повернути (Аудитор кабінетів). Автоматика нічого не повертає.\n")


def sync(events: list, channel: Path = None, now: str = None) -> int:
    channel = Path(channel or CHANNEL)
    now = now or time.strftime("%d.%m.%Y %H:%M")
    raw = channel.read_bytes().decode("utf-8")
    crlf = "\r\n" in raw
    s = raw.replace("\r\n", "\n")
    new = [e for e in events if f"<!-- npr:{e['internal_order_id']} -->" not in s]
    if not new:
        return 0
    shutil.copy2(channel, str(channel) + ".bak_" + time.strftime("%Y%m%d_%H%M%S"))
    s = "\n".join(render_entry(e, now) for e in new) + "\n" + s
    tmp = str(channel) + ".tmp"
    Path(tmp).write_bytes((s.replace("\n", "\r\n") if crlf else s).encode("utf-8"))
    os.replace(tmp, channel)
    return len(new)


def main() -> int:
    try:
        events = base.parse_events(fetch_events_text())
        n = sync(events) if events else 0
    except Exception as e:  # noqa: BLE001
        print(f"[np_return_events_to_channel] збій: {type(e).__name__}: {str(e)[:160]}", file=sys.stderr)
        return 1
    print(f"[np_return_events_to_channel] подій у файлі: {len(events)}, дописано в канал: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
