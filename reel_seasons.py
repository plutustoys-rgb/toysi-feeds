# -*- coding: utf-8 -*-
"""reel_seasons.py — сезонні вікна сцен Плутуса (легкий модуль без numpy/PIL: його читають і reel_build, і reel_batch/reel_weekly).

{файл: ((місяць, день) з, (місяць, день) до)} — вікна щорічні, рік не береться до уваги. SMM 21.10.2026: halloween — «до 31.10» (беремо жовтень: 01.10–31.10, щоб не було «хелловіну» в січні);
snowflake — «з 25.11» (до 31.12; 29.11.2026 SMM продовжила до 15.01 — вікно переходить через новий рік: lo > hi = «з lo поточного року до hi наступного»).
PUBLISH_WEEKDAYS — дні слотів автопублікації (0=пн): вт, чт, нд (SMM 29.11.2026: 3 рілси на тиждень). ЄДИНЕ місце: reel_weekly/reel_guard/health_check беруть звідси,
а reel-autopublish.timer на VPS мусить мати той самий OnCalendar (Tue,Thu,Sun)."""
from datetime import date

PUBLISH_WEEKDAYS = (1, 3, 6)

SEASONAL_SCENES = {
    "scene_halloween_RENDER_GREEN.mp4": ((10, 1), (10, 31)),
    "scene_snowflake_RENDER_GREEN.mp4": ((11, 25), (1, 15)),
}


def in_window(win, on_date):
    """Дата в щорічному вікні ((м,д) з, (м,д) до); lo > hi — вікно через новий рік (з lo до hi наступного року)."""
    md = (on_date.month, on_date.day)
    lo, hi = win
    if lo <= hi:
        return lo <= md <= hi
    return md >= lo or md <= hi


def window_end(win, on_date):
    """Кінець вікна, у якому лежить on_date (для вікна через новий рік — наступного року, якщо on_date ще до 31.12)."""
    lo, hi = win
    year = on_date.year + 1 if (lo > hi and (on_date.month, on_date.day) >= lo) else on_date.year
    return date(year, *hi)


def scene_season_ok(scene_file, on_date):
    """Сезонна сцена доступна лише у своєму вікні (on_date — дата ПУБЛІКАЦІЇ рілса, не рендера). Несезонна — завжди True."""
    win = SEASONAL_SCENES.get(scene_file)
    if not win:
        return True
    return in_window(win, on_date)


def season_not_after(scene_files, on_date):
    """Остання дата, коли рілс із цими сценами ще доречний (кінець сезонного вікна ЦЬОГО року публікації), або None, якщо всі сцени несезонні."""
    ends = [window_end(SEASONAL_SCENES[s], on_date) for s in scene_files if s in SEASONAL_SCENES]
    return min(ends) if ends else None
