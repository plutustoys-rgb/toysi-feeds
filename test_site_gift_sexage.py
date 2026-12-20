#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_gift_sexage.py — 20.12.2026 (SEO, GIFT11/GIFT12): 6 сторінок «Подарунок хлопчику/дівчинці на 3–5, 6–7, 8–10 років».
Інваріанти: правила в GIFT_PAGES (age, cats, distinct_from-ланцюжок 3–5 → 6–7 → 8–10, sport_noage лише в хлопчачих смугах 6–10); білі списки band_boy/band_girl;
спорт без віку лише в хлопчачих смугах, ≤1 з категорії, ≤ ⅓ сторінки; біговели/чотириколісні самокати поза списком; дівчата без спорту й без карток без віку;
3–5: лише myk_*-категорії, вік 1–5; сторінки в плані не перетинаються за товарами. `python test_site_gift_sexage.py` → exit 0/1."""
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


SLUGS = {sx: {b: f"podarunok-{sx}-na-{b}-rokiv" for b in ("3-5", "6-7", "8-10")} for sx in ("khlopchyku", "divchynci")}
by = {s: r for s, _h, _l, r in bs.GIFT_PAGES}
h1 = {s: h for s, h, _l, _r in bs.GIFT_PAGES}
order = [s for s, _h, _l, _r in bs.GIFT_PAGES]
chk("GIFT_PAGES: 6 сторінок, H1 «Подарунок хлопчику/дівчинці на N–M років», після 12 років", all(s in by for sx in SLUGS.values() for s in sx.values()) and h1[SLUGS["khlopchyku"]["6-7"]] == "Подарунок хлопчику на 6–7 років" and h1[SLUGS["divchynci"]["8-10"]] == "Подарунок дівчинці на 8–10 років" and h1[SLUGS["khlopchyku"]["3-5"]] == "Подарунок хлопчику на 3–5 років" and all(order.index(s) > order.index("podarunok-na-12-rokiv") for sx in SLUGS.values() for s in sx.values()))
chk("правила: вікові вікна 1–5 / 3–7 / 3–10; 3–5 — cats myk_*; смуги — band_*; distinct_from-ланцюжок 3–5 → 6–7 → 8–10",
    all(by[SLUGS[sx]["3-5"]]["age"] == (1, 5) and by[SLUGS[sx]["6-7"]]["age"] == (3, 7) and by[SLUGS[sx]["8-10"]]["age"] == (3, 10) for sx in SLUGS)
    and by[SLUGS["khlopchyku"]["3-5"]]["cats"] == "myk_boy" and by[SLUGS["divchynci"]["3-5"]]["cats"] == "myk_girl" and by[SLUGS["khlopchyku"]["6-7"]]["cats"] == "band_boy" and by[SLUGS["divchynci"]["8-10"]]["cats"] == "band_girl"
    and all(by[SLUGS[sx]["6-7"]]["distinct_from"] == (SLUGS[sx]["3-5"],) and by[SLUGS[sx]["8-10"]]["distinct_from"] == (SLUGS[sx]["6-7"], SLUGS[sx]["3-5"]) and "distinct_from" not in by[SLUGS[sx]["3-5"]] for sx in SLUGS))
chk("sport_noage лише в хлопчачих смугах 6–7 і 8–10", by[SLUGS["khlopchyku"]["6-7"]].get("sport_noage") and by[SLUGS["khlopchyku"]["8-10"]].get("sport_noage") and not by[SLUGS["khlopchyku"]["3-5"]].get("sport_noage") and not any(by[s].get("sport_noage") for s in SLUGS["divchynci"].values()))
SP = bs.GIFT_BAND_SPORT_CATS
chk("білі списки: спорт — 10 категорій без біговелів і чотириколісних самокатів; band_boy ⊇ спорт, band_girl без спорту й без «пупсів»/ляльок/сортерів",
    len(SP) == 10 and bs._cat_key("Біговели") not in SP and bs._cat_key("Самокати чотириколісні") not in SP and bs._cat_key("Футбол") in SP and SP <= bs.GIFT_SEX_CATS["band_boy"] and bs.GIFT_BAND_SPORT_PER_CAT == 1
    and not (bs.GIFT_SEX_CATS["band_girl"] & SP) and not any(bs._cat_key(c) in bs.GIFT_SEX_CATS["band_girl"] for c in ("Пупси", "Ляльки + лялькові набори", "Сортери", "Брязкальця", "Біговели")) and not any(bs._cat_key(c) in bs.GIFT_SEX_CATS["band_boy"] for c in ("Біговели", "Самокати чотириколісні", "Пупси", "Сортери")))


def P(i, name, cat, price, contrib, desc=""):
    return {"id": str(i), "name": name, "category": cat, "price": price, "desc": desc, "contribution": contrib, "stock": 5, "photo": "x", "rt": 0}


prods, n = [], 0
# хлопчачі: 9 категорій × 10 моделей (з віком «від 6 років»), спорт 10 категорій × 4 моделі БЕЗ віку (+ 1 біговел без віку)
boy_cats = ["Пластикові конструктори", "Машинки РУ", "Машинки на батарейках", "Трансформери", "Наукові ігри", "Набори для навчання", "Настільні ігри", "Незвичайні конструктори", "Дерев'яні конструктори"]
for ci, c in enumerate(boy_cats):
    for i in range(10):
        n += 1
        prods.append(P(n, f"«Хлоп{ci}ч{i}» набір", c, 150 + 10 * i + ci, 500 - n, "Від 6 років."))
sport_cats = ["Футбол", "Теніс і бадмінтон", "Баскетбол і волейбол", "Дартс", "Кетчболи", "Спортивні аксесуари", "Скейти і пеніборди", "Ролики", "Хокей", "М'ячики і стрибунці"]
for ci, c in enumerate(sport_cats):
    for i in range(4):
        n += 1
        prods.append(P(n, f"«Спорт{ci}т{i}» набір", c, 200 + 10 * i + ci, 900 - n, ""))
for c in ("Біговели", "Самокати чотириколісні"):
    n += 1
    prods.append(P(n, f"«Мала{n}» набір", c, 300, 5000, ""))
girl_cats = ["Інша творчість", "Алмазна мозаїка", "Прикраси", "Бісер і намистини", "Тісто для ліплення і пластилін", "Розмальовки та розпис", "Настільні ігри", "Наукові ігри", "Набори для навчання", "Пластикові конструктори"]
for ci, c in enumerate(girl_cats):
    for i in range(8):
        n += 1
        prods.append(P(n, f"«Дівч{ci}н{i}» набір", c, 120 + 10 * i + ci, 400 - n, "Від 6 років."))
for i in range(4):   # дівчата: спорт без віку НЕ береться
    n += 1
    prods.append(P(n, f"«Футд{i}» набір", "Футбол", 200 + i, 800, ""))
my_boy = ["Динозаври та дракони", "Роботи", "Герої Marvel і DC", "Пластикові машинки", "Металеві моделі", "Залізниці і треки"]
for ci, c in enumerate(my_boy):   # 3–5: myk_boy, вік «від 3 років»
    for i in range(3):
        n += 1
        prods.append(P(n, f"«Мик{ci}б{i}» набір", c, 250 + 10 * i + ci, 300 - n, "Від 3 років."))
my_girl = ["Пупси", "Ляльки + лялькові набори", "Кухні і посуд", "Меблі для ляльок", "Перукарські набори", "Поні та коні"]
for ci, c in enumerate(my_girl):
    for i in range(3):
        n += 1
        prods.append(P(n, f"«Миг{ci}д{i}» набір", c, 250 + 10 * i + ci, 300 - n, "Від 3 років."))
texts = {s: {"intro": "інтро " * 40, "faq": [("q?", "a.")] * 3} for sx in SLUGS.values() for s in sx.values()}
plan = {s: items for s, _h, _l, _r, items in bs.gift_plan(prods, texts) if s in texts}
chk("gift_plan будує всі 6 сторінок (≥12 товарів)", len(plan) == 6)
sports = lambda items: [p for p in items if bs._cat_key(p["category"]) in SP]
for b in ("6-7", "8-10"):
    it = plan.get(SLUGS["khlopchyku"][b], [])
    sp = sports(it)
    cats = [bs._cat_key(p["category"]) for p in sp]
    chk(f"хлопчику {b}: спорт без віку є, ≤1 з категорії, ≤ ⅓ сторінки; біговелів і чотириколісних самокатів нема", bool(sp) and len(cats) == len(set(cats)) and 3 * len(sp) <= len(it) and not any(bs._cat_key(p["category"]) in (bs._cat_key("Біговели"), bs._cat_key("Самокати чотириколісні")) for p in it))
chk("хлопчику 3–5: лише myk_boy-категорії, спорту нема", plan[SLUGS["khlopchyku"]["3-5"]] and all(bs._cat_key(p["category"]) in bs.GIFT_SEX_CATS["myk_boy"] for p in plan[SLUGS["khlopchyku"]["3-5"]]) and not sports(plan[SLUGS["khlopchyku"]["3-5"]]))
chk("дівчатам: жодного спорту (навіть без віку) на жодній сторінці", not any(sports(plan[s]) for s in SLUGS["divchynci"].values()))
chk("дівчинці 6–7/8–10: лише band_girl-категорії і вік у картці", all(bs._cat_key(p["category"]) in bs.GIFT_SEX_CATS["band_girl"] for b in ("6-7", "8-10") for p in plan[SLUGS["divchynci"][b]]))
chk("3–5 → 6–7 → 8–10: жоден товар не повторюється між сторінками однієї статі", all(not (set(p["id"] for p in plan[SLUGS[sx][a]]) & set(p["id"] for p in plan[SLUGS[sx][b]])) for sx in SLUGS for a, b in (("3-5", "6-7"), ("3-5", "8-10"), ("6-7", "8-10"))))
B, G = SLUGS["khlopchyku"]["3-5"], SLUGS["divchynci"]["3-5"]
_cfg = bs._load_gift_sex_cfg()
_fq = [("Що подарувати хлопчику на 5 років?", "Своя відповідь."), ("Що подарувати дівчинці на 5 років?", "Своя відповідь.")]
chk("gift_dynamic_faq НЕ перезаписує власні відповіді статевих сторінок (rule cats) і далі працює на звичайних вікових", all(bs.gift_dynamic_faq(by[s], plan[s], _fq, _cfg) == _fq for sx in SLUGS for s in SLUGS[sx].values()) and bs.gift_dynamic_faq(by["podarunok-na-5-rokiv"], plan[B], _fq, _cfg) != _fq)
_pl = [(s, h1[s], "", by[s], plan[s]) for sx in SLUGS for s in SLUGS[sx].values()] + [("podarunok-na-5-rokiv", "Подарунок дитині на 5 років", "", {"age": (3, 5)}, [])]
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
