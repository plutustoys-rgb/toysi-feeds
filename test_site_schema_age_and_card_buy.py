#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_schema_age_and_card_buy.py — SEO 17.12 (план після GEO-аудиту).
(1) Product.audience.suggestedMinAge лише коли всі позначки віку в описі дають ОДНЕ число й є явне «від N років»; суперечність/місяці/стоп-id — нічого.
(2) tile(buy=True): кнопка «У кошик» (data-add) лише в наявності; за замовчуванням (головна, карусель, «схожі») кнопки нема; grid(buy=True) її несе."""
import json
import os
import sys
import html as _html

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


def age(desc, pid="1"):
    return bs._schema_min_age({"id": pid, "desc": desc})


chk("«Для дітей від 3 років» → 3", age("Для дітей від 3 років. Країна виробник — Китай.") == 3)
chk("«від 3 років» двічі + «3+» → усе одне число → 3", age("Рекомендовано від 3 років. Вік: 3 роки. Позначка 3+.") == 3)
chk("«від 3 років» в описі, «Вік: 10 років» у характеристиках → суперечність → None (306533-подібні)", age("Підходить від 3 років. <b>Вік:</b> 10 років") is None)
chk("пакування «14+» при «від 3 років» → None (309474-подібні)", age("Іграшка від 3 років. На упаковці 14+") is None)
chk("лише «Вік: 5 років» без «від N» → None (немає явного «від N років»)", age("Вік: 5 років") is None)
chk("місяці («від 18 міс») → None", age("Для малюків від 18 міс") is None)
chk("немає віку → None", age("Гарна іграшка") is None)
chk("вік > 18 → None", age("Для дорослих від 21 року") is None)
for sid in ("306533", "309415", "309827", "311989", "309474"):
    chk(f"стоп-id {sid} → None навіть із чистим «від 3 років»", age("Від 3 років.", sid) is None)

p_in = {"id": "10", "name": "Тест «А»", "price": 100, "photo": "https://x/y.jpg", "stock": 3}
p_out = dict(p_in, stock=0)
t0 = bs.tile(p_in)
chk("tile() за замовчуванням БЕЗ кнопки (головна, карусель, «схожі»)", "buy-mini" not in t0 and "data-add" not in t0)
t1 = bs.tile(p_in, buy=True)
chk("tile(buy=True) у наявності: кнопка з data-add і назвою", 'class="buy-mini"' in t1 and "data-add=" in t1 and "У кошик" in t1)
payload = t1.split("data-add='", 1)[1].split("'", 1)[0]
d = json.loads(_html.unescape(payload))
chk("data-add — JSON {id,name,price,photo} як на сторінці товару", d == {"id": "10", "name": "Тест «А»", "price": 100, "photo": "https://x/y.jpg"})
chk("кнопка — всередині <a class=card>, type=button (не відправляє форму)", t1.startswith('<a class="card"') and t1.rstrip().endswith("</a>") and 'type="button"' in t1)
chk("tile(buy=True) без залишку: кнопки нема", "buy-mini" not in bs.tile(p_out, buy=True))
chk("tile(buy=True) з апострофом у назві: атрибут не ламається", json.loads(_html.unescape(bs.tile(dict(p_in, name="М'яка іграшка"), buy=True).split("data-add='", 1)[1].split("'", 1)[0]))["name"] == "М'яка іграшка")
g = bs.grid([p_in, p_out], buy=True)
chk("grid(buy=True): кнопка лише в наявного (1 із 2)", g.count("buy-mini") == 1 and g.count('class="buy-mini"') == 1)
chk("grid() за замовчуванням: без кнопок", "buy-mini" not in bs.grid([p_in, p_out]))
_old_ids = bs._ADULT["ids"]; bs._ADULT["ids"] = frozenset(_old_ids | {"10"})
chk("18+ (id у adult_18.json): кнопки в списку нема (обхід оверлею віку)", "buy-mini" not in bs.tile(p_in, buy=True))
chk("index.json: запис 18+ має прапор ad=1, звичайний — без нього", bs.index_entries([p_in | {"category": "X", "rt": 0, "kv": 0}])[0].get("ad") == 1 and "ad" not in bs.index_entries([dict(p_in, id="11", category="X", rt=0, kv=0)])[0])
bs._ADULT["ids"] = _old_ids
app_js = open(os.path.join(HERE, "site", "assets", "app.js"), encoding="utf-8").read()
chk("app.js: select_item у списках пропускає клік по .buy-mini; OOS-оновлення прибирає кнопку; JS-каталог не малює кнопку для ad", 'if(e.target.closest(".buy-mini")) return;' in app_js and 'a.querySelector(".buy-mini")' in app_js and "!p.ad" in app_js)
print()
if F:
    print(f"FAILED ({len(F)}):")
    for n in F:
        print("  -", n)
    sys.exit(1)
print("ALL OK")
