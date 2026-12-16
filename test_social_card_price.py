#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_social_card_price.py — підпис автопосту бере ціну картки з site/index.json (запит SMM 16.12.2026), а не з 6-годинного фіда. `python test_social_card_price.py` -> exit 0/1. Фікстури синтетичні."""
import json, os, sys, tempfile
import social_auto_poster as sp

fails = []
def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c: fails.append(n)

def with_index(items):
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "index.json"), "w", encoding="utf-8") as f:
        json.dump(items, f)
    os.environ["SITE_DIR"] = d
    return sp.load_card_prices()

big = [{"id": 100000 + i, "pr": 100 + i} for i in range(1200)]
cp = with_index(big + [{"id": 5, "pr": 681}])
chk("pr з індексу читається", cp.get("5") == 681.0)
p = {"sku": "5", "name": "Тест", "url": "https://x/p", "price": "679.00 UAH"}
q = sp.with_card_price(p, cp)
chk("ціна оновлена до ціни картки", sp._price_grn(q["price"]) == "681 грн.")
chk("оригінал не змінено", p["price"] == "679.00 UAH")
chk("підпис містить ціну сайту", "Ціна: 681 грн." in sp.build_caption(q, "fb"))
chk("товару нема в індексі -> ціна фіда", sp.with_card_price({**p, "sku": "9"}, cp)["price"] == "679.00 UAH")
chk("pr ≤0/нечислова ігнорується", with_index(big + [{"id": 6, "pr": 0}, {"id": 7, "pr": None}, {"id": 8, "pr": True}]).keys().isdisjoint({"6", "7", "8"}))
cp2 = with_index(big + [{"id": "rt-abc", "u": "y49640", "pr": 250}])
chk("RT: ціна за публічним slug u", cp2.get("y49640") == 250.0 and sp.with_card_price({"sku": "y49640", "price": "248.00 UAH"}, cp2)["price"] == "250.00 UAH")
chk("малий індекс -> {} (fail-open)", with_index([{"id": 5, "pr": 681}]) == {})
os.environ["SITE_DIR"] = tempfile.mkdtemp()
chk("нема index.json -> {}", sp.load_card_prices() == {})
print("ALL OK" if not fails else f"FAILED: {fails}")
sys.exit(1 if fails else 0)
