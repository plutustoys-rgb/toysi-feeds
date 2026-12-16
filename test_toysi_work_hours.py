"""Тест робочих хвилин Toysi (пн–пт 09:00–18:00) для звірки service_watchdog.
Графік — слово власника 13.12.2026. Без мережі."""
import sys
from datetime import datetime

import service_watchdog as sw

fails = 0


def check(name, got, want):
    global fails
    ok = abs(got - want) < 1e-6
    print(("OK   " if ok else "FAIL ") + f"{name}: {got} (очікувано {want})")
    if not ok:
        fails += 1


D = datetime
# 11.12.2026 — п'ятниця, 12-13 — вихідні, 14.12 — понеділок
check("sanity weekday пт", float(D(2026, 12, 11).weekday()), 4.0)
check("всередині дня 10:00→11:30", sw.toysi_working_minutes(D(2026, 12, 11, 10, 0), D(2026, 12, 11, 11, 30)), 90.0)
check("пт 19:39 → сб 12:09 (реальне #100463907-подібне)", sw.toysi_working_minutes(D(2026, 12, 11, 19, 39), D(2026, 12, 12, 12, 9)), 0.0)
check("пт 19:39 → нд 23:00", sw.toysi_working_minutes(D(2026, 12, 11, 19, 39), D(2026, 12, 13, 23, 0)), 0.0)
check("сб 19:24 → пн 08:59", sw.toysi_working_minutes(D(2026, 12, 12, 19, 24), D(2026, 12, 14, 8, 59)), 0.0)
check("сб 19:24 → пн 11:00", sw.toysi_working_minutes(D(2026, 12, 12, 19, 24), D(2026, 12, 14, 11, 0)), 120.0)
check("пт 16:00 → пн 10:00", sw.toysi_working_minutes(D(2026, 12, 11, 16, 0), D(2026, 12, 14, 10, 0)), 180.0)
check("пт 08:00 → пт 19:00 (вікно 9–18)", sw.toysi_working_minutes(D(2026, 12, 11, 8, 0), D(2026, 12, 11, 19, 0)), 540.0)
check("межа 18:00: пт 17:30 → пт 18:30", sw.toysi_working_minutes(D(2026, 12, 11, 17, 30), D(2026, 12, 11, 18, 30)), 30.0)
check("пн 09:00 → пт 18:00 (5 повних днів)", sw.toysi_working_minutes(D(2026, 12, 14, 9, 0), D(2026, 12, 18, 18, 0)), 2700.0)
check("end<=start", sw.toysi_working_minutes(D(2026, 12, 11, 12, 0), D(2026, 12, 11, 11, 0)), 0.0)
check("поріг 120 не досягнуто вихідними", float(sw.toysi_working_minutes(D(2026, 12, 11, 19, 39), D(2026, 12, 13, 12, 0)) >= sw.TOYSI_RECONCILE_THRESHOLD_MINUTES), 0.0)

# --- підключення в check_toysi_reconciliation (ретро-аудит #2766): мутація age_minutes=calendar_minutes має ловитись ---
import contextlib

def _run_reconcile(now_dt, forwarded_iso):
    calls = {"fetch": 0}

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return now_dt

    saved = (sw.datetime, sw.get_connection, sw.get_active_toysi_orders, sw.fetch_order_statuses, sw._load_state, sw._save_state, sw.send_telegram_message)
    try:
        sw.datetime = FakeDT
        sw.get_connection = lambda: contextlib.nullcontext(object())
        sw.get_active_toysi_orders = lambda conn: [{"internal_order_id": "T1", "toysi_order_id": "1", "forwarded_to_toysi_at": forwarded_iso}]
        def fake_fetch(ids):
            calls["fetch"] += 1
            return {}
        sw.fetch_order_statuses = fake_fetch
        sw._load_state = lambda: {}
        sw._save_state = lambda st: None
        sw.send_telegram_message = lambda m: True
        with contextlib.redirect_stdout(io.StringIO()):
            sw.check_toysi_reconciliation()
    finally:
        (sw.datetime, sw.get_connection, sw.get_active_toysi_orders, sw.fetch_order_statuses, sw._load_state, sw._save_state, sw.send_telegram_message) = saved
    return calls["fetch"]

import io
check("звірка: пт 19:39 → нд 12:00 (>120 календарних, 0 робочих) → Toysi не опитуємо, алерту нема", float(_run_reconcile(D(2026, 12, 13, 12, 0), "2026-12-11T19:39:00")), 0.0)
check("звірка: пт 19:39 → пн 11:00 (120 робочих) → опитуємо Toysi", float(_run_reconcile(D(2026, 12, 14, 11, 0), "2026-12-11T19:39:00")), 1.0)

print(f"\n{'ВСІ OK' if not fails else f'ПРОВАЛІВ: {fails}'}")
sys.exit(1 if fails else 0)
