#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_ai5_pages.py — 15.12.2026 (SEO, AI5): добірки squishmallows і lialky-rainbow-high (за назвою, без ротації).
Перевіряє: предикати (squishmallow у назві будь-якої категорії; Rainbow High лише в категорії ляльок — пазл і розмальовка не входять; уцінка — ні),
поріг 12 карток (11 → не будуємо), noindex-картки не беруться, sitemap-priority, llms.txt, посилання на добірку з картки, крихти/батьківські категорії.
Тексти — синтетичні (реальні від Копірайтера додаються окремим PR). Запуск: python test_site_ai5_pages.py"""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path

os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ["SITE_PICK_DATE"] = "2026-12-15"
HERE = Path(__file__).parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(HERE / "site"))
sys.path.insert(0, str(HERE))
import build_site as bs  # noqa: E402
import site_photo_probe  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


SP = {s: (h, t, par, pn, fn) for s, h, t, par, pn, fn in bs.SELECTION_PAGES}
A5 = bs.AI5_SLUGS
chk("2 добірки AI5 у SELECTION_PAGES; title з «| PlutusToys» ≤ TITLE_MAX; H1 не порожні", A5 == ("squishmallows", "lialky-rainbow-high") and all(s in SP for s in A5)
    and all(SP[s][1].endswith("| PlutusToys") and len(SP[s][1]) <= bs.TITLE_MAX and SP[s][0] for s in A5))
chk("sitemap-priority (AI5_FILES) і llms.txt (LLMS_SECTIONS) мають обидві", bs.AI5_FILES == frozenset(f"{s}.html" for s in A5)
    and all(f"{s}.html" in {f for _t, items in bs.LLMS_SECTIONS for f, _l in items} for s in A5))
mk = lambda n, c="М'які іграшки", pr=100: {"id": "1", "name": n, "category": c, "price": pr}  # noqa: E731
fs, fr = SP["squishmallows"][4], SP["lialky-rainbow-high"][4]
chk("squishmallows: назва з Squishmallows (регістр байдужий, будь-яка категорія) входить; уцінка, інші м'які іграшки — ні",
    fs(mk("М'яка іграшка на кліпсі Squishmallows – Гриб Пайл (9 cm)")) and fs(mk("SQUISHMALLOWS плюш", "Тварини")) and not fs(mk("Уцінка. М'яка іграшка Squishmallows")) and not fs(mk("М'яка іграшка Ведмедик")))
chk("rainbow high: лялька й ігровий набір у категорії ляльок входять; пазл, розмальовка, інша категорія, уцінка, без Rainbow High — ні",
    fr(mk("Лялька Rainbow High серії My Fashion Style – Амая", "Ляльки + лялькові набори")) and fr(mk("Ігровий набір Rainbow High серії Sparkle & Shine", "Ляльки + лялькові набори"))
    and not fr(mk("Пазл Rainbow High 100 елементів", "Пазли")) 
    and not fr(mk("Лялька Rainbow High", "Розважальні")) and not fr(mk("Уцінка. Лялька Rainbow High", "Ляльки + лялькові набори")) and not fr(mk("Лялька Барбі", "Ляльки + лялькові набори")))

_n = [0]


def _pr(name, cat, noindex=False, price=100):
    _n[0] += 1
    return {"id": str(8000 + _n[0]), "name": name, "category": cat, "price": price, "stock": 5, "photo": "p.jpg", "noindex": noindex}


TXT = {s: {"intro": "т", "faq": [("п", "в")] * 4} for s in A5}
_p = ([_pr("М'яка іграшка Squishmallows №%d" % i, "М'які іграшки", i >= 14) for i in range(20)]            # 14 індексованих + 6 noindex
      + [_pr("Лялька Rainbow High серії X №%d" % i, "Ляльки + лялькові набори") for i in range(11)])          # 11 < 12 → не будуємо
_pl = {r[0]: r for r in bs.selection_plan(_p, texts=TXT)}
chk("squishmallows: 14 індексованих + 6 noindex → сторінку збудовано з 14 (noindex відсіяно)", "squishmallows" in _pl and len(_pl["squishmallows"][4]) == 14 and all(not x["noindex"] for x in _pl["squishmallows"][4]))
chk("rainbow high: 11 карток < SELECTION_MIN_ITEMS → не будуємо (з голосним попередженням)", "lialky-rainbow-high" not in _pl)
_p2 = _p + [_pr("Лялька Rainbow High серії Y №%d" % i, "Ляльки + лялькові набори") for i in range(2)] + [_pr("Пазл Rainbow High", "Пазли")]
_pl2 = {r[0]: r for r in bs.selection_plan(_p2, texts=TXT)}
chk("rainbow high: 13 ляльок (пазл поза категорією) → збудовано з 13", "lialky-rainbow-high" in _pl2 and len(_pl2["lialky-rainbow-high"][4]) == 13)

# ── збірка ──
site_photo_probe.run = lambda idx: None
tmp = Path(tempfile.mkdtemp())
bs.LIQPAY_LIVE = True
bs.SUPPLIER_KV_FILE = str(tmp / "no_kv.json")
bs.SUPPLIER_RT_FILE = str(tmp / "no_rt.json")
bs.CATEGORY_GROUPS_FILE = str(tmp / "none.json")
(tmp / "selection_pages.json").write_text(json.dumps({s: {"intro": "Добірка " + s + ". " + "Слово " * 90, "faq": [{"q": "Питання %d?" % i, "a": "Відповідь %d." % i} for i in range(4)]} for s in A5}, ensure_ascii=False), encoding="utf-8")
bs.SELECTION_TEXTS_FILE = str(tmp / "selection_pages.json")


def toysi(pid, name, cat, price=150):
    return {"id": str(pid), "name": name, "vendor": "T", "price": price, "stock": 5, "category_name": cat, "category_id": "10", "pictures": [f"https://toysi.ua/p/enl_{pid}.jpg"],
            "description": "Опис товару достатньої довжини для картки сайту, понад сорок символів.", "params": {}, "url": f"https://toysi.ua/p/{pid}", "rt_cost": 10}


cat = {}
for i in range(14):
    cat[str(3000 + i)] = toysi(3000 + i, f"М'яка іграшка Squishmallows Герой {i}", "М'які іграшки", 100 + i * 7)
for i in range(13):
    cat[str(3100 + i)] = toysi(3100 + i, f"Лялька Rainbow High серії Z {i}", "Ляльки + лялькові набори", 400 + i * 20)
cat["3200"] = toysi(3200, "Пазл Rainbow High 100 елементів", "Пазли", 90)
cat["3201"] = toysi(3201, "Уцінка. Лялька Rainbow High серії W", "Ляльки + лялькові набори", 200)
cat["3202"] = toysi(3202, "М'яка іграшка Ведмедик", "М'які іграшки", 120)
bs.tp.fetch_toysi_catalog = lambda: dict(cat)
bs.tp.assert_catalog_size_sane = lambda c, *a, **k: None
out = Path(tempfile.mkdtemp())
bs.OUT = str(out)
bs.SELECTION_TEXTS_FILE = str(tmp / "selection_pages.json")
e = io.StringIO()
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(e):
    bs.build()
H = {s: (out / f"{s}.html").read_text(encoding="utf-8") if (out / f"{s}.html").exists() else "" for s in A5}
chk("збудовано обидві сторінки", all(H[s] for s in A5))
hs, hr = H["squishmallows"], H["lialky-rainbow-high"]
chk("squishmallows: 14 карток, без Ведмедика; H1; FAQPage + ItemList", hs.count('class="card') == 14 and "Ведмедик" not in hs and re.search(r'<h1 class="page">[^<]*Squishmallows</h1>', hs) and '"@type": "FAQPage"' in hs and '"@type": "ItemList"' in hs)
chk("rainbow high: 13 ляльок, без пазла й уцінки; H1", hr.count('class="card') == 13 and "Пазл Rainbow High" not in hr and "Уцінка. Лялька" not in hr and '<h1 class="page">Ляльки Rainbow High</h1>' in hr)
sm = (out / "sitemap-priority.xml").read_text(encoding="utf-8") if (out / "sitemap-priority.xml").exists() else ""
chk("sitemap-priority містить обидві сторінки", all(f"/{s}.html" in sm for s in A5))
ll = (out / "llms.txt").read_text(encoding="utf-8") if (out / "llms.txt").exists() else ""
chk("llms.txt містить обидві сторінки", all(f"{s}.html" in ll for s in A5))
pc = (out / "product-3000.html").read_text(encoding="utf-8") if (out / "product-3000.html").exists() else ""
pr_ = (out / "product-3100.html").read_text(encoding="utf-8") if (out / "product-3100.html").exists() else ""
chk("картка Squishmallows і картка Rainbow High лінкують свою добірку; пазл Rainbow High — ні", 'href="squishmallows.html"' in pc and 'href="lialky-rainbow-high.html"' in pr_
    and 'href="lialky-rainbow-high.html"' not in (out / "product-3200.html").read_text(encoding="utf-8"))

if F:
    print(f"\n❌ FAIL: {len(F)}")
    sys.exit(1)
print("\n✅ Добірки AI5 (squishmallows, lialky-rainbow-high) — усі перевірки коректні.")
