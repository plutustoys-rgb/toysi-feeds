#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_feed_price_sync.py — тести feed_price_sync.py. Синтетичні дані; мережі нема. `python test_feed_price_sync.py`."""
import json
import os
import sys
import tempfile

import feed_price_sync as fp

_FAILS = []


def chk(name, cond):
    print(f"[{'OK ' if cond else 'FAIL'}] {name}")
    if not cond:
        _FAILS.append(name)


def item(i, price, av):
    return (f"    <item>\n      <g:id>{i}</g:id>\n      <title>Т {i}</title>\n      <g:price>{price}</g:price>\n"
            f"      <g:availability>{av}</g:availability>\n    </item>\n")


def feed(*items):
    return '<?xml version="1.0"?>\n<rss xmlns:g="http://base.google.com/ns/1.0"><channel>\n' + "".join(items) + "</channel></rss>\n"


IDX = {str(n): {"pr": float(n % 7 * 10 + 100), "s": 1} for n in range(20000, 30000)}
IDX.update({"rt-501": {"pr": 250.0, "s": 1}, "kv-77": {"pr": 99.0, "s": 1}, "20001": {"pr": 215.0, "s": 1}})

# 1. ціна, префікси, наявність
text = feed(item("20001", "230.00 UAH", "in_stock"),          # сайт 215 → виправити
            item("20002", "%.2f UAH" % IDX["20002"]["pr"], "in_stock"),   # збіг → не чіпати
            item("y501", "300.00 UAH", "in_stock"),            # rt-501 → 250
            item("k77", "99.00 UAH", "in_stock"),              # kv-77 → збіг
            item("999999", "10.00 UAH", "in_stock"))           # нема на сайті → out_of_stock
new, st = fp.sync_text(text, IDX)
chk("ціна виправлена до сайту", "<g:id>20001</g:id>" in new and "215.00 UAH" in new and "230.00 UAH" not in new)
chk("префікс y→rt-: ціна з rt-501", "250.00 UAH" in new and "300.00 UAH" not in new)
chk("префікс k→kv-: збіг не чіпається", "<g:price>99.00 UAH</g:price>" in new)
chk("нема на сайті → out_of_stock (Google-написання)", "<g:availability>out_of_stock</g:availability>" in new and new.count("out_of_stock") == 1)
chk("статистика: розбіжностей ціни 2, нема 1, наявність 1", (st["price_diff"], st["missing"], st["avail_diff"], st["items"]) == (2, 1, 1, 5))
chk("збіжний товар не змінений байт-в-байт", item("20002", "%.2f UAH" % IDX["20002"]["pr"], "in_stock") in new)

# 2. Meta-написання «in stock»; повернення в наявність
text2 = feed(item("999999", "10.00 UAH", "in stock"), item("20002", "%.2f UAH" % IDX["20002"]["pr"], "out of stock"))
new2, _ = fp.sync_text(text2, IDX)
chk("Meta: «out of stock» (з пробілом)", "<g:availability>out of stock</g:availability>" in new2)
chk("повернувся в індекс → «in stock»", new2.count("<g:availability>in stock</g:availability>") == 1)

# 3. ідемпотентність
chk("повторний прогін — без змін", fp.sync_text(new, IDX)[0] == new)

# 4. запобіжники
many_missing = feed(*[item(str(900000 + k), "10.00 UAH", "in_stock") for k in range(20)])
_, stm = fp.sync_text(many_missing, IDX)
chk("запобіжник: усе відсутнє в індексі → відмова", bool(fp.guard_reason(stm)))
many_changed = feed(*[item(str(20000 + k), "1.00 UAH", "in_stock") for k in range(40)])
_, stc = fp.sync_text(many_changed, IDX)
chk("запобіжник: змінилась би ціна майже всюди → відмова", bool(fp.guard_reason(stc)))
_, ste = fp.sync_text(feed(), IDX)
chk("порожній фід → відмова", bool(fp.guard_reason(ste)))

# 4b. усе s=0 в індексі (баг у s) → запобіжник
idx0 = {k: {"pr": v["pr"], "s": 0} for k, v in IDX.items()}
_, st0 = fp.sync_text(feed(*[item(str(20000 + k), "%.2f UAH" % IDX[str(20000 + k)]["pr"], "in_stock") for k in range(40)]), idx0)
chk("запобіжник: масове s=0 в індексі → відмова", bool(fp.guard_reason(st0)))

# 5. файл: запис, без змін, запобіжник не пише
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "meta_feed.xml")
    good = feed(*[item(str(20000 + k), "%.2f UAH" % (IDX[str(20000 + k)]["pr"] + (5 if k == 0 else 0)), "in stock") for k in range(60)])
    open(p, "w", encoding="utf-8", newline="").write(good)
    r = fp.sync_file(p, IDX)
    chk("sync_file: written, 1 ціна", r["status"] == "written" and r["price_diff"] == 1)
    mt = os.path.getmtime(p)
    chk("sync_file: другий прогін unchanged", fp.sync_file(p, IDX)["status"] == "unchanged")
    chk("sync_file: tmp не лишився", not os.path.exists(p + ".sync_tmp"))
    bad = os.path.join(d, "bad.xml")
    open(bad, "w", encoding="utf-8").write(many_changed)
    before = open(bad, encoding="utf-8").read()
    rb = fp.sync_file(bad, IDX)
    chk("sync_file: запобіжник → guard і файл НЕ змінений", rb["status"] == "guard" and open(bad, encoding="utf-8").read() == before)
    brk = os.path.join(d, "broken.xml")
    open(brk, "w", encoding="utf-8").write(good.replace("</channel></rss>", "") )
    rbk = fp.sync_file(brk, {**IDX, "20000": {"pr": 1.0, "s": 1}})
    chk("невалідний XML не перезаписується (guard) і tmp не лишається", rbk["status"] in ("guard",) and not os.path.exists(brk + ".sync_tmp"))
    dr = os.path.join(d, "dry.xml")
    open(dr, "w", encoding="utf-8").write(good)
    chk("dry-run: would_write і файл не змінений", fp.sync_file(dr, IDX, dry_run=True)["status"] == "would_write" and open(dr, encoding="utf-8").read() == good)

    # 6. CLI: малий індекс → код 2, фіди не чіпає; нормальний → 0 + журнал
    small = os.path.join(d, "idx_small.json")
    json.dump([{"id": "1", "pr": 5, "s": 1}], open(small, "w"))
    fp._alert = lambda t: None
    chk("CLI: малий індекс → код 2", fp.main(["--feeds-dir", d, "--index", small, "--files", "meta_feed.xml"]) == 2)
    full = os.path.join(d, "idx.json")
    json.dump([{"id": k, "pr": v["pr"], "s": 1} for k, v in IDX.items()], open(full, "w"))
    log = os.path.join(d, "log.jsonl")
    chk("CLI: нормальний індекс → код 0", fp.main(["--feeds-dir", d, "--index", full, "--files", "meta_feed.xml", "--log", log]) == 0)
    chk("CLI: журнал записано", os.path.exists(log) and json.loads(open(log, encoding="utf-8").readline())["feeds"][0]["file"] == "meta_feed.xml")
    chk("CLI: відсутній файл пропускається без помилки", fp.main(["--feeds-dir", d, "--index", full, "--files", "nope.xml"]) == 0)

if _FAILS:
    print("\nПРОВАЛЕНО:", *_FAILS, sep="\n  ")
    sys.exit(1)
print("\nOK: усі перевірки пройдені")
