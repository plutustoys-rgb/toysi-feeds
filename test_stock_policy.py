#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_stock_policy.py — політика залишку для фідів майданчиків. Без мережі. exit 0/1."""
import importlib
import os
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
F = []


def chk(n, c):
    print(("OK   " if c else "FAIL ") + n)
    if not c:
        F.append(n)


os.environ.pop("MARKETPLACE_MIN_STOCK", None)
import stock_policy as sp  # noqa: E402
chk("за замовчуванням поріг 2", sp.MARKETPLACE_MIN_STOCK == 2)
chk("залишок 0 не sellable", not sp.sellable(0))
chk("залишок 1 не sellable (поріг 2)", not sp.sellable(1))
chk("залишок 2 sellable", sp.sellable(2))
chk("залишок 10 sellable", sp.sellable(10))
chk("None/сміття не sellable", not sp.sellable(None) and not sp.sellable("abc"))
chk("published_qty: 1 → 0 (узгоджено з available=false)", sp.published_qty(1) == 0)
chk("published_qty: 5 → 5", sp.published_qty(5) == 5)
chk("published_qty: сміття → 0", sp.published_qty("x") == 0 and sp.published_qty(None) == 0)
os.environ["MARKETPLACE_MIN_STOCK"] = "1"
importlib.reload(sp)
chk("env=1 повертає стару поведінку: залишок 1 sellable", sp.sellable(1) and sp.published_qty(1) == 1)
chk("env=1: залишок 0 усе одно не sellable", not sp.sellable(0))
os.environ["MARKETPLACE_MIN_STOCK"] = "0"
importlib.reload(sp)
chk("env=0 → не нижче 1 (0 не робить 0 «наявним»)", sp.MARKETPLACE_MIN_STOCK == 1 and not sp.sellable(0))
os.environ["MARKETPLACE_MIN_STOCK"] = "abc"
importlib.reload(sp)
chk("env=сміття → безпечний дефолт 2", sp.MARKETPLACE_MIN_STOCK == 2)
os.environ.pop("MARKETPLACE_MIN_STOCK")
importlib.reload(sp)
# інтеграція: генератори використовують політику
src = {f: open(f, encoding="utf-8").read() for f in ("generate_prom_feed.py", "generate_rozetka_feed.py", "generate_prom_feed_top.py", "generate_eva_feed.py")}
chk("Prom-фід: published_qty(item.stock)", "published_qty(item.get(\"stock\", 0))" in src["generate_prom_feed.py"])
chk("Rozetka-фід: published_qty(item.stock)", "published_qty(item.get(\"stock\", 0))" in src["generate_rozetka_feed.py"])
chk("EVA-фід: published_qty(item.stock) для available", "published_qty(item.get(\"stock\", 0))" in src["generate_eva_feed.py"])
chk("Prom top-фід: відбір НЕ використовує політику (залишок 1 лишається в membership, інакше delist картки)", "sellable" not in src["generate_prom_feed_top.py"] and "stock\", 0) <= 0" in src["generate_prom_feed_top.py"])
print("\n" + ("ВСІ ТЕСТИ ПРОЙДЕНО" if not F else "ПРОВАЛЕНО: " + str(len(F))))
sys.exit(1 if F else 0)
