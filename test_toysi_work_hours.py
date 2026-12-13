"""Тест робочих хвилин Toysi (пн–пт 09:00–17:00) для звірки service_watchdog.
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
check("пт 16:00 → пн 10:00", sw.toysi_working_minutes(D(2026, 12, 11, 16, 0), D(2026, 12, 14, 10, 0)), 120.0)
check("пт 08:00 → пт 18:00 (вікно 9–17)", sw.toysi_working_minutes(D(2026, 12, 11, 8, 0), D(2026, 12, 11, 18, 0)), 480.0)
check("пн 09:00 → пт 17:00 (5 повних днів)", sw.toysi_working_minutes(D(2026, 12, 14, 9, 0), D(2026, 12, 18, 17, 0)), 2400.0)
check("end<=start", sw.toysi_working_minutes(D(2026, 12, 11, 12, 0), D(2026, 12, 11, 11, 0)), 0.0)
check("поріг 120 не досягнуто вихідними", float(sw.toysi_working_minutes(D(2026, 12, 11, 19, 39), D(2026, 12, 13, 12, 0)) >= sw.TOYSI_RECONCILE_THRESHOLD_MINUTES), 0.0)

print(f"\n{'ВСІ OK' if not fails else f'ПРОВАЛІВ: {fails}'}")
sys.exit(1 if fails else 0)
