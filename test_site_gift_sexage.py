#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_gift_sexage.py — 20.12.2026 (SEO, GIFT11): «Подарунок хлопчику/дівчинці на 3–5 років» — по одній сторінці на стать (окремі 3/4/5 давали дублі).
Інваріанти: правила в GIFT_PAGES (age 1–5, cats myk_boy/myk_girl + not_sex/not_name); у плані лише myk_*-категорії зі статті, вік у картці 1…5 (без віку/старше — ні),
дівчатам не потрапляють хлопчачі категорії й навпаки; сторінка з <12 товарів не будується. `python test_site_gift_sexage.py` → exit 0/1."""
import os
import sys
from pathlib import Path

os.environ["AUDIT_NO_TELEGRAM"] = "1"
HERE = Path(__file__).parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(HERE / "site"))
sys.path.insert(0, str(HERE))
import build_site as bs  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


B, G = "podarunok-khlopchyku-na-3-5-rokiv", "podarunok-divchynci-na-3-5-rokiv"
by = {s: r for s, _h, _l, r in bs.GIFT_PAGES}
h1 = {s: h for s, h, _l, _r in bs.GIFT_PAGES}
order = [s for s, _h, _l, _r in bs.GIFT_PAGES]
chk("GIFT_PAGES: H1 «Подарунок хлопчику/дівчинці на 3–5 років», після 12 років", h1.get(B) == "Подарунок хлопчику на 3–5 років" and h1.get(G) == "Подарунок дівчинці на 3–5 років" and order.index(B) > order.index("podarunok-na-12-rokiv") and order.index(G) > order.index(B))
chk("правила: age (1, 5), cats myk_boy/myk_girl, not_sex f/m, без distinct_from і sport_noage", by[B] == {"age": (1, 5), "cats": "myk_boy", "not_sex": "f", "not_name": "myk_not_f"} and by[G] == {"age": (1, 5), "cats": "myk_girl", "not_sex": "m"})


def P(i, name, cat, price, desc, contrib=100):
    return {"id": str(i), "name": name, "category": cat, "price": price, "desc": desc, "contribution": contrib, "stock": 5, "photo": "x", "rt": 0}


prods, n = [], 0
boy = ["Динозаври та дракони", "Роботи", "Герої Marvel і DC", "Пластикові машинки", "Металеві моделі", "Залізниці і треки", "Трансформери"]
girl = ["Пупси", "Ляльки + лялькові набори", "Кухні і посуд", "Меблі для ляльок", "Перукарські набори", "Поні та коні"]
for pref, cats, d in (("Б", boy, "Від 3 років."), ("Д", girl, "Від 3 років.")):
    for ci, c in enumerate(cats):
        for i in range(3):
            n += 1
            prods.append(P(n, f"«{pref}Мод{ci}в{i}» набір", c, 200 + 10 * i + ci, d, 500 - n))
for i in range(3):   # без віку / старше за вікно / хлопчачі в дівчачій добірці — не мають потрапити
    n += 1
    prods.append(P(n, f"«БезВіку{i}» робот", "Роботи", 300 + i, "", 400))
    n += 1
    prods.append(P(n, f"«Старший{i}» робот", "Роботи", 310 + i, "Від 8 років.", 400))
texts = {s: {"intro": "інтро " * 40, "faq": [("q?", "a.")] * 3} for s in (B, G)}
plan = {s: items for s, _h, _l, _r, items in bs.gift_plan(prods, texts) if s in texts}
chk("gift_plan будує обидві сторінки (≥12 товарів)", set(plan) == {B, G})
chk("хлопчику: лише myk_boy-категорії; без віку в картці і старше 5 років — ні", plan[B] and all(bs._cat_key(p["category"]) in bs.GIFT_SEX_CATS["myk_boy"] for p in plan[B]) and not any(p["name"].startswith(("«БезВіку", "«Старший")) for p in plan[B]))
chk("дівчинці: лише myk_girl-категорії (жодної хлопчачої)", plan[G] and all(bs._cat_key(p["category"]) in bs.GIFT_SEX_CATS["myk_girl"] for p in plan[G]))
chk("≤ 2 товари з категорії на сторінці", all(max(sum(1 for p in plan[s] if p["category"] == c) for c in {p["category"] for p in plan[s]}) <= 2 for s in plan))
_cfg = bs._load_gift_sex_cfg()
_fq = [("Що подарувати хлопчику на 5 років?", "Своя відповідь."), ("Що подарувати дівчинці на 5 років?", "Своя відповідь.")]
chk("gift_dynamic_faq НЕ перезаписує власні відповіді статевих сторінок (rule cats) і далі працює на звичайних вікових", bs.gift_dynamic_faq(by[B], plan[B], _fq, _cfg) == _fq and bs.gift_dynamic_faq(by[G], plan[G], _fq, _cfg) == _fq and bs.gift_dynamic_faq(by["podarunok-na-5-rokiv"], plan[B], _fq, _cfg) != _fq)
_pl = [(s, h1[s], "", by[s], plan[s]) for s in (B, G)] + [("podarunok-na-5-rokiv", "Подарунок дитині на 5 років", "", {"age": (3, 5)}, [])]
bs._set_collection_rules(_pl, [], [])
chk("блок «Добірки» картки: вікові правила містять лише звичайну вікову сторінку, статеві стать×вік — ні", [x[2] for x in bs.COLLECTION_RULES["age"]] == ["podarunok-na-5-rokiv"])
bs.COLLECTION_RULES.clear()
few = bs.gift_plan([p for p in prods if p["category"] in ("Пупси", "Роботи")][:6], texts)
chk("менше 12 товарів → сторінка не будується", not [x for x in few if x[0] in texts])
print()
if F:
    print(f"FAILED ({len(F)}):")
    sys.exit(1)
print("ALL OK")
