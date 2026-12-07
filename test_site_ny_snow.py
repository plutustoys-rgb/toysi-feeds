#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_ny_snow.py — 07.12.2026, власник: новорічний сніг у герої головної. Перевіряє:
  • сезон 1.12–10.01 (вікно на межах), поза ним розмітки нема;
  • розмітка: aria-hidden, лише <i> зі style, без скриптів/зображень/зовнішніх URL, без символів < > у вмісті;
  • CSS: pointer-events:none, prefers-reduced-motion ховає сніг, анімація лише transform (без top/left)."""
import os
import re
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ.setdefault("AUDIT_NO_TELEGRAM", "1")
sys.path.insert(0, str(HERE / "site"))
sys.path.insert(0, str(HERE))
import build_site as bs  # noqa: E402

fails = []


def check(ok, msg):
    if not ok:
        fails.append(msg)


def with_date(d, fn):
    old = bs._today
    bs._today = lambda: d
    try:
        return fn()
    finally:
        bs._today = old


for d, want in [(date(2026, 11, 30), False), (date(2026, 12, 1), True), (date(2026, 12, 31), True),
                (date(2027, 1, 1), True), (date(2027, 1, 10), True), (date(2027, 1, 11), False), (date(2026, 7, 1), False)]:
    h = with_date(d, bs.ny_snow_html)
    check(bool(h) == want, f"{d}: сніг {'має' if want else 'не має'} бути, а є={bool(h)}")

h = with_date(date(2026, 12, 7), bs.ny_snow_html)
check('aria-hidden="true"' in h and 'class="ny-snow"' in h, "нема aria-hidden/класу")
inner = re.sub(r'^<div class="ny-snow" aria-hidden="true">|</div>$', "", h)
check(all(t.startswith("<i") and t.endswith("></i>") for t in re.findall(r"<i[^>]*></i>", inner)) and re.sub(r"<i[^>]*></i>", "", inner) == "", "у снігу лише порожні <i>")
check(not re.search(r"<(script|img|a|link)\b|https?:|on\w+=", h, re.I), "у снігу скрипт/зображення/посилання")
check(14 <= h.count("<i") <= 24, f"кількість сніжинок {h.count('<i')}")

css = (HERE / "site" / "assets" / "styles.css").read_text(encoding="utf-8")
m = re.search(r"\.ny-snow\{[^}]*\}", css)
check(bool(m) and "pointer-events:none" in m.group(0), "ny-snow без pointer-events:none")
check(re.search(r"prefers-reduced-motion:reduce\)\{\.ny-snow\{display:none\}", css) is not None, "reduced-motion не ховає сніг")
check(re.search(r"\.ny-snow i\.f::before\{content:\"\\2744\"\}", css) is not None, "сніжинка ❄: content має бути \2744")
k = re.search(r"@keyframes ny-fall\{(.*?)\}\s*(?:@|\r?\n)", css, re.S)
check(bool(k) and not re.search(r"\b(top|left|margin)\s*:", k.group(1)), "анімація чіпляє top/left/margin")

if fails:
    print("FAIL:\n  " + "\n  ".join(fails))
    sys.exit(1)
print("ALL OK")
