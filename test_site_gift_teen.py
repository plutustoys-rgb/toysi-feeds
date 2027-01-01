#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_gift_teen.py — 18.12.2026 (SEO, слово власника: вікові добірки за власним знанням): _gift_teen_ok і rule teen для «на 11/12 років»."""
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


def ok(name, cat, desc="", a=None):
    return bs._gift_teen_ok({"name": name, "category": cat, "desc": desc}, a)


chk("вік ≤ 3 («0+»…«3+», від N міс) відсікається, 4+ і невідомий — ні", not ok("Гра", "Логічні", "", 3) and not ok("Гра", "Логічні", "", 0.5) and ok("Гра", "Логічні", "", 4) and ok("Гра", "Логічні", "", None))
chk("«для малюків» / «малюкам» відсікається", not ok("Пазл для малюків", "Логічні") and not ok("Гра", "Логічні", "Підходить малюкам"))
chk("явна верхня межа віку < 10 («3–5 років», «до 6 років») відсікається, «до 12 років» — ні", not ok("Гра", "Логічні", "Для дітей 3–5 років") and not ok("Гра", "Логічні", "Для дітей до 6 років") and ok("Гра", "Логічні", "Для дітей до 12 років") and ok("Гра", "Логічні", "Для дітей 8–12 років"))
chk("пазли: без числа елементів у назві або < 300 відсікаються; 500 і 2000 — ні", not ok("Пазл", "Інші пазли") and not ok("Пазл, 200 елем.", "Інші пазли") and ok("Пазл, 500 елем.", "Інші пазли") and ok("Пазли 2000 ел", "Пазли Trefl") and ok("Гра, 100 карток", "Логічні"))
chk("«освіжувач повітря» не подарунок-іграшка", not ok("Освіжувач повітря «Літак»", "Іграшки антистрес"))
chk("білий список GIFT_TEEN_CATS: 36 категорій, ключі нормалізовані, «Настільні ігри» і «Пазли Trefl» є, «Плюшеві іграшки»/«Брелоки» — ні",
    len(bs.GIFT_TEEN_CATS) == 36 and bs._cat_key("Настільні ігри") in bs.GIFT_TEEN_CATS and bs._cat_key("Пазли Trefl") in bs.GIFT_TEEN_CATS and bs._cat_key("Брелоки") not in bs.GIFT_TEEN_CATS and bs._cat_key("М'які іграшки") not in bs.GIFT_TEEN_CATS)
by = {s: r for s, _h, _l, r in bs.GIFT_PAGES}
chk("GIFT_PAGES: 11 і 12 років після 10, rule {teen} без age/pmax, distinct_from", [s for s, _h, _l, _r in bs.GIFT_PAGES].index("podarunok-na-11-rokiv") == [s for s, _h, _l, _r in bs.GIFT_PAGES].index("podarunok-na-10-rokiv") + 1 and by["podarunok-na-11-rokiv"]["teen"] is True and "age" not in by["podarunok-na-11-rokiv"] and "pmax" not in by["podarunok-na-12-rokiv"])


def P(i, name, cat, price, a=None, contrib=100, desc=""):
    return {"id": str(i), "name": name, "category": cat, "price": price, "desc": desc, "contribution": contrib, "stock": 5, "photo": "x", "rt": 0}


prods = [P(i, f"Настільна гра {chr(65 + i)}{i}", "Настільні ігри", 200 + i, contrib=300 - i) for i in range(6)] + [P(100 + i, f"М'яка іграшка {chr(65 + i)}{i}", "М'які іграшки", 150 + i, contrib=999) for i in range(4)]
pool = bs.gift_pool(prods)
pick = bs.gift_pick(prods, {"teen": True}, pool)
chk("gift_pick teen: лише категорії зі списку (м'які іграшки не беруться), ≤ 2 з категорії", pick and all(bs._cat_key(p["category"]) == bs._cat_key("Настільні ігри") for p in pick) and len(pick) <= bs.GIFT_PER_CAT)

# SEO 23.12: вік > 12 з НАШОГО тексту картки (product_texts.json), коли в описі постачальника віку нема (314131 «підліткові від 14 років») — картка не потрапляє на «на 11/12 років»
_old_pt = dict(bs._PRODUCT_TEXTS)
bs._PRODUCT_TEXTS.update({"900": "Квадрокоптер. Підійде як подарунок підліткові від 14 років, якого цікавить техніка.", "901": "Гра. Підійде від 8 років.", "902": "Гра. Підійде від 14 років."})
chk("gift_card_age: вік >12 з тексту картки береться, якщо в описі віку нема; ≤12 з тексту ігнорується; вік в описі має пріоритет",
    bs.gift_card_age({"id": "900", "desc": "Дрон"}) == 14.0 and bs.gift_card_age({"id": "901", "desc": "Гра"}) is None and bs.gift_card_age({"id": "902", "desc": "Гра від 6 років"}) == 6.0 and bs.gift_card_age({"id": "903", "desc": ""}) is None)
tprods = [P(900, "Квадрокоптер", "Настільні ігри", 300, contrib=999, desc="Дрон")] + [P(i, f"Настільна гра {chr(65 + i)}{i}", "Настільні ігри", 200 + i, contrib=300 - i) for i in range(6)]
tpick = bs.gift_pick(tprods, {"teen": True}, bs.gift_pool(tprods))
chk("gift_pick teen: картка з віком 14 лише в тексті картки не береться", tpick and "900" not in {str(p["id"]) for p in tpick})
bs._PRODUCT_TEXTS.clear()
bs._PRODUCT_TEXTS.update(_old_pt)
# SEO 01.01.2027: вік з упаковки (GIFT_BOX_MIN_AGE) — 307120 «14+» на коробці, в описі віку нема → не потрапляє на «11 років» і бюджетні добірки
chk("gift_card_age: вік з упаковки 307120 = 14 (і коли в описі менший вік); інші id не зачеплені",
    bs.gift_card_age({"id": "307120", "desc": "Квадрокоптер"}) == 14.0 and bs.gift_card_age({"id": "307120", "desc": "від 8 років"}) == 14.0 and bs.gift_card_age({"id": "307121", "desc": "Квадрокоптер"}) is None)
bprods = [P(307120, "Квадрокоптер", "Настільні ігри", 300, contrib=999, desc="Дрон")] + [P(i, f"Настільна гра {chr(65 + i)}{i}", "Настільні ігри", 200 + i, contrib=300 - i) for i in range(6)]
bpick = bs.gift_pick(bprods, {"teen": True}, bs.gift_pool(bprods))
chk("gift_pick teen: картка з віком з упаковки 14 не береться", bpick and "307120" not in {str(p["id"]) for p in bpick})

print()
if F:
    print(f"FAILED ({len(F)}):")
    sys.exit(1)
print("ALL OK")
