#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_bday_chip.py — SEO 17.12 (GIFT2): чип «День народження» веде на podarunok-na-den-narodzhennia.html, якщо її збудовано; стара podibrka-den-narodzhennia — canonical туди ж."""
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "site"))
import build_site as bs  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


old = bs.CHIP_PAGE_FILES["bday"]
saved = list(bs.GIFT_BUILT)
try:
    bs.GIFT_BUILT[:] = []
    chk("сторінки подарунків нема: чип веде на власну сторінку, canonical не міняється", bs._chip_href("bday") == old and bs._chip_canonical("bday") == "")
    bs.GIFT_BUILT[:] = [("podarunok-na-den-narodzhennia", "Подарунок на день народження дитині", "На день народження")]
    chk("сторінку збудовано: чип веде на неї", bs._chip_href("bday") == "podarunok-na-den-narodzhennia.html")
    chk("стара сторінка: canonical на нову", bs._chip_canonical("bday") == "podarunok-na-den-narodzhennia.html")
    chk("інші чипи не змінились", all(bs._chip_href(k) == v and bs._chip_canonical(k) == "" for k, v in bs.CHIP_PAGE_FILES.items() if k != "bday"))
finally:
    bs.GIFT_BUILT[:] = saved
src = open(os.path.join(HERE, "site", "build_site.py"), encoding="utf-8").read()
a = src.index("def write_catalog("); b = src.index("\ndef ", a + 10)
chk("write_catalog: усі 5 page(...) беруть canonical_to зі special", src[a:b].count('canonical=((special or {}).get("canonical_to") or cur)') == 5 and "canonical=cur," not in src[a:b])
print()
if F:
    print(f"❌ FAIL: {len(F)}"); sys.exit(1)
print("ALL OK")
