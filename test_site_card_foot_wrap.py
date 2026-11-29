#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_card_foot_wrap.py — 29.11.2026: на телефоні в картці з акційною ціною рядок «ціна + стара ціна + У наявності» не влазив у ширину картки (127 px проти 148 px вмісту) і
«У наявності» обрізалось («у наявнос…») — виміряно на головній, 40 карток .card .foot. Виправлення: .card .foot може переносити «У наявності» на другий рядок (flex-wrap), а .av не ламається всередині (nowrap)."""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


css = open(os.path.join(HERE, "site", "assets", "styles.css"), encoding="utf-8").read().replace("\r\n", "\n")
foot = re.search(r"\.card \.foot\{([^}]*)\}", css)
av = re.search(r"\.card \.av\{([^}]*)\}", css)
chk("правило .card .foot є", foot is not None)
chk(".card .foot переносить вміст (flex-wrap:wrap) — «У наявності» не обрізається в вузькій картці", foot is not None and "flex-wrap:wrap" in foot.group(1))
chk(".card .foot зберігає flex-розкладку (space-between, margin-top:auto)", foot is not None and "justify-content:space-between" in foot.group(1) and "margin-top:auto" in foot.group(1))
chk(".card .av не ламається всередині (white-space:nowrap)", av is not None and "white-space:nowrap" in av.group(1))
print()
if F:
    print(f"FAILED ({len(F)}):")
    for n in F:
        print("  -", n)
    sys.exit(1)
print("ALL OK")
