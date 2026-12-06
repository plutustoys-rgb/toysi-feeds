#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_prom_redirects_oos_category.py — 06.12.2026 (SEO аудит сайту, п.2; умови Коду): стара Prom-адреса, чия картка вже БЕЗ залишку (є product-<id>.html, але id нема в index.json),
веде 301 не на картку, а на категорію цієї картки (перша category-<slug>.html у крихтах). Інваріанти:
(1) OOS + крихта + існуюча категорія → «prom_id /category-<slug>.html»; (2) OOS без крихти / без файлу категорії / поганий slug / категорія — ключ category_moves → лишається на картці;
(3) картка в наявності → картка; (4) ручне перекриття має пріоритет над правилом; (5) кількість рядків мапи не змінюється; лічильник oos_stats; (6) нема index.json → правило не діє."""
import json
import sys
import tempfile
import types
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).parent
F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


def load_gen():
    m = types.ModuleType("gpr_oos")
    m.__file__ = str(HERE / "generate_prom_redirects.py")
    exec(compile((HERE / "generate_prom_redirects.py").read_text(encoding="utf-8"), "generate_prom_redirects.py", "exec"), m.__dict__)
    return m


def crumbs(cat):
    mid = f'<a href="category-{cat}.html">К</a> <span class="sep">›</span> ' if cat else ""
    return f'<nav class="crumbs" aria-label="Хлібні крихти"><a href="/">Головна</a> <span class="sep">›</span> {mid}<span aria-current="page">Назва</span></nav>'


def setup(overrides=None, moves=None, with_index=True):
    td = Path(tempfile.mkdtemp())
    site = td / "site"
    site.mkdir()
    if with_index:
        (site / "index.json").write_text(json.dumps([{"id": "1"}]), encoding="utf-8")
    for c in ("insha-tvorchist", "skvishi", "moved-old"):
        (site / f"category-{c}.html").write_text("x", encoding="utf-8")
    # 1: у наявності; 2: OOS + крихта; 3: OOS без крихти; 4: OOS, категорії-файлу нема; 5: OOS, категорія — ключ переїздів; 6: OOS + перекриття; 7: OOS без файлу картки (не valid); 8: OOS, поганий slug
    (site / "product-2.html").write_text(crumbs("insha-tvorchist"), encoding="utf-8")
    (site / "product-3.html").write_text(crumbs(None), encoding="utf-8")
    (site / "product-4.html").write_text(crumbs("nema-takoi"), encoding="utf-8")
    (site / "product-5.html").write_text(crumbs("moved-old"), encoding="utf-8")
    (site / "product-6.html").write_text(crumbs("insha-tvorchist"), encoding="utf-8")
    (site / "product-8.html").write_text(crumbs("Bad_Slug"), encoding="utf-8")
    cache = {str(i): {"prom_id": 1000 + i, "url_text": "a"} for i in range(1, 9)}
    (td / "cache.json").write_text(json.dumps(cache), encoding="utf-8")
    ov = td / "ov.json"
    ov.write_text(json.dumps(overrides if overrides is not None else {}), encoding="utf-8")
    mv = td / "moves.json"
    mv.write_text(json.dumps(moves if moves is not None else {"_що це": "x", "moved-old": "skvishi"}), encoding="utf-8")
    g = load_gen()
    g.INDEX_FILE = site / "index.json"
    g.CACHE_FILE = td / "cache.json"
    g.OVERRIDES_JSON = ov
    g.CATMOVES_JSON = mv
    return g


def lines(g):
    g.build_map()
    return dict(l.split(" ", 1) for l in g.build_map.apache_lines)


g = setup(overrides={"1006": {"target": "/category-skvishi.html"}})
L = lines(g)
chk("OOS + крихта + існуюча категорія → категорія (1002)", L["1002"] == "/category-insha-tvorchist.html")
chk("OOS без крихти категорії → лишається на картці (1003)", L["1003"] == "/product-3.html")
chk("OOS, сторінки категорії нема → картка (1004)", L["1004"] == "/product-4.html")
chk("OOS, категорія є ключем category_moves (ланцюжок 301) → картка (1005)", L["1005"] == "/product-5.html")
chk("OOS, але є ручне перекриття → воно вище за правило (1006 → skvishi, не insha-tvorchist)", L["1006"] == "/category-skvishi.html")
chk("у наявності → картка (1001)", L["1001"] == "/product-1.html")
chk("нема файлу картки → не в мапі (1007 → 410)", "1007" not in L)
chk("поганий slug у крихті (великі літери/підкреслення) → картка (1008)", L["1008"] == "/product-8.html")
chk("кількість рядків мапи не змінилась (7 з 8: 1007 без сторінки)", len(L) == 7)
o = g.build_map.oos_stats
chk("лічильник: OOS→категорія 1, перекриття 1, без крихти/категорії 4", o["category"] == 1 and o["override"] == 1 and sorted(o["no_crumb"]) == ["3", "4", "5", "8"])
chk("override_stats: перекриття, застосоване до OOS-картки, враховано як ok, а не has_card", g.build_map.override_stats["ok"] == 1 and g.build_map.override_stats["has_card"] == 0)
g = setup(moves={})
chk("без category_moves: категорія moved-old (є файл) стає ціллю (1005)", lines(g)["1005"] == "/category-moved-old.html")
g = setup(with_index=False)
chk("нема index.json → правило не діє, нічого не ламається", all(v.startswith("/product-") for v in lines(g).values()) or len(lines(g)) == 0)
print("\nALL OK" if not F else f"\nFAIL: {len(F)}")
sys.exit(1 if F else 0)
