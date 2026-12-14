#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_ai2_pages.py — 14.12.2026 (SEO, AI2): 3 нові добірки nastilna-hra-mafiia, nastilna-hra-krokodyl, pazly-z-tvarynamy.
Перевіряє: предикати (мафія без уцінки; крокодил лише гра — без кусачок/зубастих/«Погодуй мене»/іграшок/антистресу/фігурок; пазли про тварин без уцінки), збірку (≥12 карток, ≤48, пазли — квоти за категоріями),
посилання на добірку з КОЖНОЇ відповідної картки (не лише з тих, що на сторінці), sitemap-priority, llms.txt, категорії-батьки, реальні тексти з selection_pages.json (завантажувач без попереджень про гроші). exit 0/1."""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path

os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ["SITE_PICK_DATE"] = "2026-12-14"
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
AI2 = bs.AI2_SLUGS
chk("3 добірки AI2 у SELECTION_PAGES; title з «| PlutusToys» ≤ TITLE_MAX", all(s in SP for s in AI2) and len(AI2) == 3 and all(SP[s][1].endswith("| PlutusToys") and len(SP[s][1]) <= bs.TITLE_MAX for s in AI2))
chk("sitemap-priority (AI2_FILES) і llms.txt (LLMS_SECTIONS) мають усі 3", bs.AI2_FILES == frozenset(f"{s}.html" for s in AI2)
    and all(f"{s}.html" in {f for _t, items in bs.LLMS_SECTIONS for f, _l in items} for s in AI2))
mk = lambda n, c="Розважальні", pr=100: {"id": "1", "name": n, "category": c, "price": pr}  # noqa: E731
fm, fk, fp = SP["nastilna-hra-mafiia"][4], SP["nastilna-hra-krokodyl"][4], SP["pazly-z-tvarynamy"][4]
chk("мафія: «Мафія» і «Зоомафія» входять, уцінка — ні", fm(mk('Настільна гра "Мафія"')) and fm(mk("Настільна гра Зоомафія укр")) and not fm(mk("Уцінка. Настільна гра Мафія")) and not fm(mk("Настільна гра Ерудит")))
chk("крокодил: «Настільна гра», «Карткова гра», вікторина «Мега-крокодил» входять",
    fk(mk('Настільна гра "Крокодил №2" (укр)')) and fk(mk('Карткова гра "Крокодил"')) and fk(mk("Настільна гра вікторина Мега-крокодил укр")) and fk(mk('Дитяча настільна гра вікторина "Той самий крокодил"')))
chk("крокодил: кусючка/кусачка, зубастий, «Погодуй мене», антистрес, 3D-брелок, фігурка, термометр, уцінка — не входять",
    not any(fk(mk(n)) for n in ('Гра дитяча "Крокодил-кусючка", пластик', 'Дитяча гра "Крокодил-кусачка"', 'Дитяча настільна розважальна гра "Зубастий крокодил" Bambi', 'Настільна гра "Погодуй мене: Крокодил" (укр)',
                                 'Дитяча іграшка-антистрес "Крокодил" SQ-18', '3D іграшка-брелок "Крокодил довгохвіст"', 'Дитяча іграшкова фігурка "Карликовий крокодил"', 'Іграшка-термометр для ванни "Крокодил"',
                                 'Заводна іграшка "Крокодил"', "Уцінка. Настільна гра Крокодил №2 (укр)")))
chk("пазли: пазл + тварини/звірі/ферма/зоопарк/динозаври входять; «Хто де живе», пазл без теми тварин, уцінка — ні",
    all(fp(mk(n, "Пазли для малюків")) for n in ('Пазли "Зоопарк", 49 дет', "Дерев'яний пазл-вкладиш Звірі", 'Пазли "Динозаври" 12 елементів', 'Пазл "Тварини на фермі"'))
    and not any(fp(mk(n, "Пазли для малюків")) for n in ('Пазли "Хто де живе?"', 'Пазли "Космос" 60 елементів', 'Уцінка. Пазли "Зоопарк"', 'Іграшка Зоопарк')))
chk("пазли: батько — кортеж категорій, що лінкують добірку (пазли для малюків, G-Toys, вкладиші, інші, Trefl)", isinstance(SP["pazly-z-tvarynamy"][2], tuple) and len(SP["pazly-z-tvarynamy"][2]) == 5
    and SP["pazly-z-tvarynamy"][2][0] == "pazly-dlia-maliukiv" and SP["nastilna-hra-mafiia"][2] == "nastilni-ihry")

# ── SEO 14.12 (рішення A): мафія й крокодил беруть і noindex-картки, пазли — лише індексовані ──
chk("ALLOW_NOINDEX має mafiia і krokodyl, але не pazly", "nastilna-hra-mafiia" in bs.SELECTION_ALLOW_NOINDEX and "nastilna-hra-krokodyl" in bs.SELECTION_ALLOW_NOINDEX and "pazly-z-tvarynamy" not in bs.SELECTION_ALLOW_NOINDEX)
_n = [0]


def _pr(name, cat, noindex, price=100):
    _n[0] += 1
    return {"id": str(7000 + _n[0]), "name": name, "category": cat, "price": price, "stock": 5, "photo": "p.jpg", "noindex": noindex}


_prods = ([_pr('Настільна гра "Крокодил" вер. %d' % i, "Розважальні", i >= 6) for i in range(14)]
          + [_pr('Настільна гра "Мафія" вер. %d' % i, "Розважальні", i >= 8) for i in range(20)]
          + [_pr('Пазли "Зоопарк" %d' % i, "Пазли для малюків", i >= 20) for i in range(40)])
_pl = {r[0]: r for r in bs.selection_plan(_prods, texts={s: {"intro": "т", "faq": [("п", "в")] * 4} for s in AI2})}
chk("крокодил: 6 індексованих + 8 noindex = 14 карток → сторінку збудовано (раніше <12 → не будувалась)", "nastilna-hra-krokodyl" in _pl and len(_pl["nastilna-hra-krokodyl"][4]) == 14)
chk("мафія: 8 індексованих + 12 noindex → 20 карток", "nastilna-hra-mafiia" in _pl and len(_pl["nastilna-hra-mafiia"][4]) == 20)
chk("пазли: з 40 лише 20 індексованих (noindex відсіяно)", "pazly-z-tvarynamy" in _pl and len(_pl["pazly-z-tvarynamy"][4]) == 20 and all(not p["noindex"] for p in _pl["pazly-z-tvarynamy"][4]))

# ── реальні тексти з selection_pages.json ──
real = json.loads((HERE / "site" / "selection_pages.json").read_text(encoding="utf-8-sig"))
chk("тексти трьох сторінок є, intro 100–180 слів, FAQ 4–5, без ₴/грн/ціна/<>", all(s in real and 100 <= len(real[s]["intro"].split()) <= 180 and 4 <= len(real[s]["faq"]) <= 5 for s in AI2)
    and not any(x in json.dumps(real[s], ensure_ascii=False).lower() for s in AI2 for x in ("₴", "грн", "гривн", "ціна", "коштує", "<", ">")))
e = io.StringIO()
bs._MONEY_RENDER_SEEN.clear()
with contextlib.redirect_stderr(e):
    loaded = bs._load_selection_texts(str(HERE / "site" / "selection_pages.json"))
chk("завантажувач приймає всі 3 тексти без попереджень", all(s in loaded for s in AI2) and not e.getvalue().strip())

# ── збірка ──
site_photo_probe.run = lambda idx: None
tmp = Path(tempfile.mkdtemp())
bs.LIQPAY_LIVE = True
bs.SUPPLIER_KV_FILE = str(tmp / "no_kv.json")
bs.SUPPLIER_RT_FILE = str(tmp / "no_rt.json")
bs.CATEGORY_GROUPS_FILE = str(tmp / "none.json")
bs.SELECTION_TEXTS_FILE = str(HERE / "site" / "selection_pages.json")


def toysi(pid, name, cat, price=150, stock=5):
    return {"id": str(pid), "name": name, "vendor": "T", "price": price, "stock": stock, "category_name": cat, "category_id": "10", "pictures": [f"https://toysi.ua/p/enl_{pid}.jpg"],
            "description": "Опис товару достатньої довжини для картки сайту, понад сорок символів.", "params": {}, "url": f"https://toysi.ua/p/{pid}", "rt_cost": 10}


def build(cat):
    bs.tp.fetch_toysi_catalog = lambda: dict(cat)
    bs.tp.assert_catalog_size_sane = lambda c, *a, **k: None
    out = Path(tempfile.mkdtemp())
    bs.OUT = str(out)
    e = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(e):
        bs.build()
    return out, e.getvalue()


cat = {}
n = [2000]


def add(count, fmt, c, price=lambda i: 100 + i):
    for i in range(count):
        n[0] += 1
        cat[str(n[0])] = toysi(n[0], fmt.format(n=n[0]), c, price(i))


add(14, 'Настільна гра "Мафія" вер. {n}', "Настільні ігри")
add(2, "Уцінка. Настільна гра Мафія {n}", "Настільні ігри")
add(13, 'Настільна гра "Крокодил" вер. {n}', "Настільні ігри")      # 13 < 14 → разом із наступними 14
add(1, "Карткова гра Крокодил {n}", "Настільні ігри")
add(5, 'Гра "Крокодил-кусючка" {n}', "Настільні ігри")           # відсіюється
add(30, 'Пазли "Зоопарк" {n} елементів', "Пазли для малюків", lambda i: 50 + i * 3)
add(30, 'Пазли "Динозаври" {n}', "Пазли G-Toys", lambda i: 60 + i * 3)
add(20, "Дерев'яний пазл-вкладиш Звірі {n}", "Дерев'яні вкладиші", lambda i: 70 + i * 2)
add(5, "Пазли Космос {n}", "Пазли для малюків")                  # без теми — не входять
add(3, "Дитячий конструктор {n}", "Конструктори")
out, err = build(cat)
H = {s: (out / f"{s}.html").read_text(encoding="utf-8") if (out / f"{s}.html").exists() else "" for s in AI2}
chk("збудовано всі 3 файли без помилок збірки про відсутній текст добірки", all(H[s] for s in AI2) and not any(("nastilna-hra" in l or "pazly-z" in l) and ("текст" in l.lower() or "no text" in l.lower()) for l in err.splitlines()))
hm, hk, hp = (H[s] for s in AI2)
chk("мафія: 14 карток, без уцінки; H1 і FAQPage + ItemList", hm.count('class="card') == 14 and "Уцінка" not in hm and '<h1 class="page">Настільна гра Мафія</h1>' in hm and '"@type": "FAQPage"' in hm and '"@type": "ItemList"' in hm)
chk("крокодил: 14 ігор, без «кусючка»", hk.count('class="card') == 14 and "кусючк" not in hk and "Настільна гра Крокодил" in hk)
chk("пазли: ≤48 карток із 80 (квоти за категоріями, є всі три категорії), без «Космос»", 40 <= hp.count('class="card') <= 48 and "Космос" not in hp and "Зоопарк" in hp and "Динозаври" in hp and "вкладиш" in hp)
sm = (out / "sitemap-priority.xml").read_text(encoding="utf-8") if (out / "sitemap-priority.xml").exists() else ""
pz_ids = sorted((cat[i]["price"] for i in cat if "азл" in cat[i]["name"] and "Космос" not in cat[i]["name"]))
pz_page = sorted(int(re.sub(r"\D", "", v)) for v in re.findall(r'<span class="pr">([\d\s\xa0]+)', hp))
chk("пазли: на сторінці і найдешевший, і найдорожчий із пулу (розподіл за ціною, не лише найвигідніші)",
    len(pz_page) == 48 and abs(pz_page[0] / pz_ids[0] - pz_page[-1] / pz_ids[-1]) < 0.03)   # на сторінці ціна з націнкою → порівнюємо співвідношення мін/макс сторінки до мін/макс пулу
chk("sitemap-priority містить усі 3 сторінки", all(f"/{s}.html" in sm for s in AI2))
ll = (out / "llms.txt").read_text(encoding="utf-8") if (out / "llms.txt").exists() else ""
chk("llms.txt має секцію з усіма 3", all(f"{s}.html" in ll for s in AI2) and "Настільні ігри й пазли — добірки" in ll)
ids_m = [i for i, v in cat.items() if "Мафія" in v["name"] and "Уцінка" not in v["name"]]
cm = out / bs.product_file(ids_m[0])
chk("картка мафії: блок «Добірки» з посиланням на nastilna-hra-mafiia.html", cm.exists() and 'href="nastilna-hra-mafiia.html"' in cm.read_text(encoding="utf-8"))
# картки пазлів: 80 товарів, на сторінці ≤48 → посилання повинні бути на ВСІХ (ids=None)
ids_p = [i for i, v in cat.items() if "азл" in v["name"] and "Космос" not in v["name"]]
cnt = sum(1 for i in ids_p if (out / bs.product_file(i)).exists() and 'href="pazly-z-tvarynamy.html"' in (out / bs.product_file(i)).read_text(encoding="utf-8"))
chk(f"усі картки пазлів про тварин ({len(ids_p)}) мають посилання на добірку, а не лише 48 зі сторінки", len(ids_p) == 80 and cnt == 80)
cc = (out / "category-pazly-dlia-maliukiv.html").read_text(encoding="utf-8") if (out / "category-pazly-dlia-maliukiv.html").exists() else ""
chk("категорія «Пазли для малюків» лінкує добірку; «Настільні ігри» — мафію й крокодила", 'href="pazly-z-tvarynamy.html"' in cc
    and all(f'href="{s}.html"' in (out / "category-nastilni-ihry.html").read_text(encoding="utf-8") for s in ("nastilna-hra-mafiia", "nastilna-hra-krokodyl")))

print("\nALL OK" if not F else f"\nFAIL: {len(F)}")
sys.exit(1 if F else 0)
