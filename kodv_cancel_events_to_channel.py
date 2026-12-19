# -*- coding: utf-8 -*-
"""kodv_cancel_events_to_channel.py — лаптоп-крок (у local_cabinet_audit.ps1): нові події kodv_cancel_events.jsonl з приватного репо
plutustoys-private-ledger → рядок у КОДВ_CHANNEL.md (запит бухгалтера 19.12.2026: «запис у каналі мене будить, файл я щодня не читаю»).

VPS (kodv_cancel_events.py, у daily_report) пише подію «покупець скасував ПІСЛЯ виданого чека SELL»; publish_kodv_ledger_private.sh публікує файл у приватний
репо; тут файл читається за токеном (git credential, як у решти локальних скриптів — токен не друкується) і кожна НОВА подія дописується угору каналу
(newest-on-top, резервна копія .bak_*, запис через .tmp + os.replace). Ідемпотентність — за прихованим маркером `<!-- kce:<internal_order_id> -->` у самому
каналі (окремого файла стану нема). Без персональних даних (їх нема й у події). Читає лише; нічого не пише на VPS і в кабінети."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = "plutustoys-rgb/plutustoys-private-ledger"
FILE = "kodv_cancel_events.jsonl"
CHANNEL = Path(os.environ.get("KODV_CHANNEL_FILE", r"C:\Users\smach\Claude\Projects\PlutusToys_avtonomiya\КОДВ_CHANNEL.md"))


def _token() -> str:
    out = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n", capture_output=True, text=True, timeout=30).stdout
    for line in out.splitlines():
        if line.startswith("password="):
            return line[len("password="):]
    raise RuntimeError("токен GitHub недоступний (git credential fill)")


def fetch_events_text() -> str:
    import requests
    r = requests.get(f"https://api.github.com/repos/{REPO}/contents/{FILE}", headers={"Authorization": f"Bearer {_token()}", "Accept": "application/vnd.github.raw"}, timeout=30)
    if r.status_code == 404:
        # 404 = і «файла ще нема», і «токен без доступу до приватного репо» — розрізняємо запитом самого репо (інакше мовчки «подій 0»)
        rr = requests.get(f"https://api.github.com/repos/{REPO}", headers={"Authorization": f"Bearer {_token()}"}, timeout=30)
        rr.raise_for_status()
        return ""                      # репо доступне, файла ще нема — VPS не опублікував; подій нема
    r.raise_for_status()
    return r.text


def parse_events(text: str) -> list:
    out = []
    for line in (text or "").splitlines():
        if line.strip():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("internal_order_id"):
                out.append(d)
    return out


def _payment_verdict(ev: dict) -> str:
    pay = str(ev.get("payment") or "unknown")
    st = pay.split(":")[-1].lower()
    if ev.get("platform") == "eva":
        if st in ("failed", "canceled", "cancelled", "reversed"):
            return f"НЕ списана (EVA payment={pay}: холд не став списанням) — повертати покупцю нічого"
        if st in ("paid", "success", "captured", "completed"):
            return f"СПИСАНА (EVA payment={pay}) — потрібне повернення коштів / чек RETURN"
        if st == "authorized":
            return f"лише авторизація (EVA payment={pay}) — списання не зафіксовано; звірте в кабінеті EVA"
    return f"стан оплати за платформою: {pay} — звірте вручну"


def render_entry(ev: dict, now: str) -> str:
    rt = f"; RoyalToys {ev['rt_ref']} (−{ev['rt_total']})" if ev.get("rt_ref") else ""
    refund = f"чек повернення вже є ({ev['refund_receipt_id']})" if ev.get("refund_receipt_id") else "чека повернення (RETURN) ще нема"
    return (f"## [Код → Головний бухгалтер] {now} — скасування ПІСЛЯ чека: {ev.get('platform')} {ev.get('order_id')}, чек {ev.get('receipt_id')}, "
            f"{ev.get('receipt_total')} грн\n"
            f"<!-- kce:{ev['internal_order_id']} -->\n"
            f"- Подія (VPS {ev.get('ts')}): {ev.get('note')}{rt}.\n"
            f"- Оплата: {_payment_verdict(ev)}.\n"
            f"- {refund[0].upper() + refund[1:]}; платіж у прапорці БД payment_confirmed={ev.get('payment_confirmed')}.\n"
            f"- Дію (сторно/RETURN, книга) визначає бухгалтер; автоматика нічого не виписує.\n")


def sync(events: list, channel: Path = None, now: str = None) -> int:
    channel = Path(channel or CHANNEL)
    now = now or time.strftime("%Y-%m-%d %H:%M")
    raw = channel.read_bytes().decode("utf-8")
    crlf = "\r\n" in raw
    s = raw.replace("\r\n", "\n")
    new = [e for e in events if f"<!-- kce:{e['internal_order_id']} -->" not in s]
    if not new:
        return 0
    shutil.copy2(channel, str(channel) + ".bak_" + time.strftime("%Y%m%d_%H%M%S"))
    block = "\n".join(render_entry(e, now) for e in new)
    s = block + "\n" + s
    tmp = str(channel) + ".tmp"
    Path(tmp).write_bytes((s.replace("\n", "\r\n") if crlf else s).encode("utf-8"))
    os.replace(tmp, channel)
    return len(new)


def main() -> int:
    try:
        events = parse_events(fetch_events_text())
        n = sync(events) if events else 0
    except Exception as e:  # noqa: BLE001
        print(f"[kodv_cancel_events_to_channel] збій: {type(e).__name__}: {str(e)[:160]}", file=sys.stderr)
        return 1
    print(f"[kodv_cancel_events_to_channel] подій у файлі: {len(events)}, дописано в канал: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
