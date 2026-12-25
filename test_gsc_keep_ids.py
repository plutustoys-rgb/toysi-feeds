#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_gsc_keep_ids.py — gsc_report.part_keep_ids (запит Shopify-code/SEO 05.12.2026): gsc_keep_ids.json для збірки сайту.
Інваріанти: (1) береться НАЙНОВІШИЙ gsc_90d_query_page_*.csv, без запитів до API; (2) лише старі адреси Prom /p<id>-, /ua/p<id>- (інші сторінки ігноруються);
(3) у items лише toysi_id з impressions>0, суми по всіх адресах/запитах, prom_ids відсортовані, ключі за зростанням (рядок); (4) prom_id без запису в кеші — не в items, а числом unmapped_prom_ids;
(5) нема 90d-файлу / нема кешу → 0 рядків, нічого не пишемо і не падаємо; непарсовний кеш → виняток; (6) формат: generated, window_days 90, source, UTF-8, LF, без .tmp."""
import csv
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).parent))
import gsc_report as g  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


def write90(d, stamp, rows):
    with open(Path(d) / f"gsc_90d_query_page_{stamp}.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(g.QP90_FIELDS)
        for page, imp, clk in rows:
            w.writerow(["2026-09-01", "2026-11-29", "запит", page, clk, imp, 0, 5.0])


tmp = Path(tempfile.mkdtemp())
cache = tmp / "links.json"
cache.write_text(json.dumps({"200": {"prom_id": "1111", "url_text": "a"}, "100": {"prom_id": "2222", "url_text": "b"},
                             "300": {"prom_id": "3333", "url_text": "c"}, "301": {"prom_id": "3333", "url_text": "c2"},
                             "400": {"prom_id": "", "url_text": "d"}}), encoding="utf-8")
g.LINKS_CACHE = cache
NOW = datetime(2026, 12, 7)

d0 = tmp / "none"
d0.mkdir()
p, n = g.part_keep_ids(None, NOW, d0)
chk("нема 90d-файлу → 0 рядків, нічого не записано, без винятку", n == 0 and not list(d0.glob("*.json")))

d1 = tmp / "a"
d1.mkdir()
write90(d1, "2026-11-23", [("https://plutustoys.com.ua/p9999-old.html", 999, 99)])         # старіший файл — не береться
write90(d1, "2026-11-30", [
    ("https://plutustoys.com.ua/p1111-lyalka.html", 10, 1),
    ("https://plutustoys.com.ua/ua/p1111-lyalka.html", 5, 0),                               # та сама prom_id через /ua/
    ("https://plutustoys.com.ua/ua/p2222-mashynka.html", 3, 2),
    ("https://plutustoys.com.ua/p3333-set.html", 4, 0),                                      # prom_id у двох toysi_id
    ("https://plutustoys.com.ua/p5555-nema-v-keshi.html", 7, 0),                             # unmapped
    ("https://plutustoys.com.ua/p6666-nulі.html", 0, 0),                                     # impressions=0 — не рахується
    ("https://plutustoys.com.ua/product-12345.html", 100, 10),                               # нова адреса сайту → id 12345 (запит Shopify-code 25.12.2026)
    ("https://plutustoys.com.ua/product-rt-77.html", 50, 5),                                  # нечисловий id (rt-/kv-) — ігнорується
    ("https://plutustoys.com.ua/g777-category.html", 100, 10),
    ("https://plutustoys.com.ua/", 100, 10),
])
p, n = g.part_keep_ids(None, NOW, d1)
doc = json.loads(p.read_text(encoding="utf-8"))
chk("береться найновіший 90d-файл (source), generated = дата запуску, window_days 90", doc["source"] == "gsc_90d_query_page_2026-11-30.csv" and doc["generated"] == "2026-12-07" and doc["window_days"] == 90)
chk("items: toysi_id 100, 200, 300, 301 + id сайту 12345 (з /product-12345.html; rt-77 ні), ключі як рядки", sorted(doc["items"], key=int) == ["100", "200", "300", "301", "12345"] and n == 5)
chk("12345: покази 100, кліки 10, prom_ids порожні", doc["items"]["12345"] == {"prom_ids": [], "impressions": 100, "clicks": 10})
chk("суми по адресах /p і /ua/p однієї prom_id: 200 → 15 показів, 1 клік, prom_ids ['1111']", doc["items"]["200"] == {"prom_ids": ["1111"], "impressions": 15, "clicks": 1})
chk("100 → 3 покази, 2 кліки; prom_id в двох toysi_id → обидва в items з тими самими показами", doc["items"]["100"]["impressions"] == 3 and doc["items"]["100"]["clicks"] == 2 and doc["items"]["300"] == doc["items"]["301"] == {"prom_ids": ["3333"], "impressions": 4, "clicks": 0})
chk("prom_id без запису в кеші — не в items, лічиться в unmapped_prom_ids (1); impressions=0 не рахується ніде", doc["unmapped_prom_ids"] == 1 and "6666" not in json.dumps(doc) and "5555" not in json.dumps(doc["items"]))
raw = p.read_bytes()
chk("файл UTF-8, LF (без CR), закінчується переносом, без .tmp", b"\r" not in raw and raw.endswith(b"\n") and not list(d1.glob("*.tmp")))

g.LINKS_CACHE = tmp / "absent.json"
d2 = tmp / "b"
d2.mkdir()
write90(d2, "2026-11-30", [("https://plutustoys.com.ua/p1111-x.html", 1, 0)])
p2, n2 = g.part_keep_ids(None, NOW, d2)
chk("нема кешу посилань → 0 рядків, файл не створено, без винятку", n2 == 0 and not (d2 / "gsc_keep_ids.json").exists())

bad = tmp / "bad.json"
bad.write_text("{не json", encoding="utf-8")
g.LINKS_CACHE = bad
try:
    g.part_keep_ids(None, NOW, d2)
    raised = False
except ValueError:
    raised = True
chk("непарсовний кеш → виняток (run() позначить частину збійною й алертує), наявний файл не затирається", raised and not (d2 / "gsc_keep_ids.json").exists())

# --- запити ШІ-ботів у keep_ids (Shopify-code 25.12.2026): (id, запитів) додаються до items; мінімум 1; без GSC-даних нічого не пишемо
g.LINKS_CACHE = cache
d_ai = tmp / "ai"
d_ai.mkdir()
write90(d_ai, "2026-11-30", [("https://plutustoys.com.ua/p1111-x.html", 10, 1), ("https://plutustoys.com.ua/product-777.html", 5, 0)])
_orig_ai = g._ai_product_hits
g._ai_product_hits = lambda today: {777: 3, 888: 0, 999: 2}
p_ai, n_ai = g.part_keep_ids(None, NOW, d_ai)
doc_ai = json.loads(p_ai.read_text(encoding="utf-8"))
chk("ШІ: 777 = GSC 5 + ШІ 3 = 8 показів; 888 (0 → мінімум 1) і 999 (2) додані з clicks 0, prom_ids []", doc_ai["items"]["777"]["impressions"] == 8 and doc_ai["items"]["888"] == {"prom_ids": [], "impressions": 1, "clicks": 0} and doc_ai["items"]["999"]["impressions"] == 2 and doc_ai["items"]["200"]["impressions"] == 10 and n_ai == 4)
d_ai2 = tmp / "ai2"
d_ai2.mkdir()
write90(d_ai2, "2026-11-30", [("https://plutustoys.com.ua/p5555-nema-v-keshi.html", 7, 0)])     # GSC нічого не зіставив → ШІ не маскує
p_ai2, n_ai2 = g.part_keep_ids(None, NOW, d_ai2)
chk("ШІ-запити НЕ маскують порожній GSC-результат: 0 рядків, файл не створено", n_ai2 == 0 and not (d_ai2 / "gsc_keep_ids.json").exists())
g._ai_product_hits = _orig_ai
d_ai3 = tmp / "ai3"
d_ai3.mkdir()
(d_ai3 / "gsc_keep_ids.json").write_text(json.dumps({"items": {"1": {"impressions": 4}}}), encoding="utf-8")
write90(d_ai3, "2026-11-30", [("https://plutustoys.com.ua/p5555-nema-v-keshi.html", 7, 0), ("https://plutustoys.com.ua/product-777.html", 5, 0)])
alerts_ai = []
g._alert = lambda key, text: alerts_ai.append(key)
p_ai3, n_ai3 = g.part_keep_ids(None, NOW, d_ai3)
chk("аудит #3009: стара адреса Prom є, жодна не зіставилась, а нова адреса сайту є → як раніше: 0, наявний файл НЕ затертий, алерт gsc_report_keep_ids", n_ai3 == 0 and json.loads((d_ai3 / "gsc_keep_ids.json").read_text(encoding="utf-8")) == {"items": {"1": {"impressions": 4}}} and "gsc_report_keep_ids" in alerts_ai)
def _boom(*a, **k):
    raise OSError("log")
import ai_bots_log_report as _abm
_orig_ph, _orig_ld = _abm.product_hits, _abm.LOGDIR
_abm.LOGDIR = str(tmp)
_abm.product_hits = _boom
chk("збій читання логів → {} (keep_ids не падає)", g._ai_product_hits(NOW) == {})
_abm.product_hits, _abm.LOGDIR = _orig_ph, _orig_ld
_abm.LOGDIR = str(tmp / "no-such-dir")
chk("нема теки логів (ноутбук) → {}", g._ai_product_hits(NOW) == {})
_abm.LOGDIR = _orig_ld

# --- аудит #2557: джерело by_page, захист від порожнього, window_end, /ru/, регістр
g.LINKS_CACHE = cache
d3 = tmp / "c"
d3.mkdir()
write90(d3, "2026-11-30", [("https://plutustoys.com.ua/p1111-x.html", 10, 1)])
with open(d3 / "gsc_90d_by_page_2026-11-30.csv", "w", encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(g.PG90_FIELDS)
    w.writerow(["2026-09-01", "2026-11-27", "https://plutustoys.com.ua/p1111-x.html", 1, 10, 0, 5.0])
    w.writerow(["2026-09-01", "2026-11-27", "https://plutustoys.com.ua/ru/p2222-y.html", 0, 6, 0, 5.0])        # /ru/ як в Apache
    w.writerow(["2026-09-01", "2026-11-27", "https://plutustoys.com.ua/P3333-upper.html", 0, 9, 0, 5.0])      # регістр: Apache не віддасть — не рахуємо
    w.writerow(["2026-09-01", "2026-11-27", "https://plutustoys.com.ua/p300-z.html", 0, "inf", 0, 5.0])        # inf не валить частину
p3, n3 = g.part_keep_ids(None, NOW, d3)
doc3 = json.loads(p3.read_text(encoding="utf-8"))
chk("by_page має перевагу над query_page тієї самої дати; dimensions ['page']; window_end з колонки end", doc3["source"] == "gsc_90d_by_page_2026-11-30.csv" and doc3["dimensions"] == ["page"] and doc3["window_end"] == "2026-11-27")
chk("/ru/p<id>- ловиться, /P<id>- (інший регістр) ні, 'inf' пропускається без винятку", set(doc3["items"]) == {"200", "100"} and "300" not in doc3["items"] and "3333" not in json.dumps(doc3))
doc1b = json.loads((d1 / "gsc_keep_ids.json").read_text(encoding="utf-8"))
chk("лише query_page → dimensions ['query','page'] (список вужчий, і це видно)", doc1b["dimensions"] == ["query", "page"])

before = (d3 / "gsc_keep_ids.json").read_text(encoding="utf-8")
with open(d3 / "gsc_90d_by_page_2026-12-07.csv", "w", encoding="utf-8-sig", newline="") as f:     # GSC повернув 0 рядків: лише заголовок
    csv.writer(f).writerow(g.PG90_FIELDS)
p4, n4 = g.part_keep_ids(None, NOW, d3)
chk("порожнє джерело (лише заголовок) → наявний keep_ids НЕ затирається, 0 рядків", n4 == 0 and (d3 / "gsc_keep_ids.json").read_text(encoding="utf-8") == before)
with open(d3 / "gsc_90d_by_page_2026-12-08.csv", "w", encoding="utf-8-sig", newline="") as f:     # адреси є, але жодна не зіставилась з кешем
    w = csv.writer(f)
    w.writerow(g.PG90_FIELDS)
    w.writerow(["2026-09-01", "2026-12-04", "https://plutustoys.com.ua/p987654-nope.html", 0, 5, 0, 5.0])
p5, n5 = g.part_keep_ids(None, NOW, d3)
chk("жодну адресу не зіставлено з кешем → наявний keep_ids не затирається", n5 == 0 and (d3 / "gsc_keep_ids.json").read_text(encoding="utf-8") == before)
with open(d3 / "gsc_90d_by_page_2026-12-09.csv", "w", encoding="utf-8-sig", newline="") as f:
    csv.writer(f).writerow(["url", "shows"])
try:
    g.part_keep_ids(None, NOW, d3)
    raised2 = False
except RuntimeError:
    raised2 = True
chk("змінився заголовок джерела (нема page/impressions) → виняток, а не мовчазне порожнє", raised2)

# --- аудит #2557 (2-й раунд): by_page-запит ізольовано, вужче джерело не затирає by_page-файл, алерти на мовчазні пропуски
alerts = []
g._alert = lambda key, text: alerts.append(key)
d4 = tmp / "d"
d4.mkdir()
write90(d4, "2026-11-30", [("https://plutustoys.com.ua/p1111-x.html", 10, 1)])
with open(d4 / "gsc_90d_by_page_2026-11-30.csv", "w", encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(g.PG90_FIELDS)
    w.writerow(["2026-09-01", "2026-11-27", "https://plutustoys.com.ua/p1111-x.html", 1, 10, 0, 5.0])
    w.writerow(["2026-09-01", "2026-11-27", "https://plutustoys.com.ua/p2222-y.html", 0, 6, 0, 5.0])
g.part_keep_ids(None, NOW, d4)
good = (d4 / "gsc_keep_ids.json").read_text(encoding="utf-8")
(d4 / "gsc_90d_by_page_2026-11-30.csv").unlink()
write90(d4, "2026-12-07", [("https://plutustoys.com.ua/p1111-x.html", 10, 1)])                 # новіший лише query_page (by_page не зібрано)
alerts.clear()
p6, n6 = g.part_keep_ids(None, NOW, d4)
chk("новіше джерело лише query_page (вужче) НЕ затирає наявний by_page-файл; алерт gsc_report_keep_ids", n6 == 0 and (d4 / "gsc_keep_ids.json").read_text(encoding="utf-8") == good and alerts == ["gsc_report_keep_ids"])
alerts.clear()
d5 = tmp / "e"
d5.mkdir()
with open(d5 / "gsc_90d_by_page_2026-12-07.csv", "w", encoding="utf-8-sig", newline="") as f:
    csv.writer(f).writerow(g.PG90_FIELDS)
g.part_keep_ids(None, NOW, d5)
chk("порожнє джерело → алерт gsc_report_keep_ids (не мовчазний пропуск)", alerts == ["gsc_report_keep_ids"])
(d5 / "gsc_keep_ids.json").write_text("[1]", encoding="utf-8")                                      # валідний JSON не-словник не валить і не блокує
write90(d5, "2026-12-07", [("https://plutustoys.com.ua/p1111-x.html", 4, 0)])
(d5 / "gsc_90d_by_page_2026-12-07.csv").unlink()
with open(d5 / "gsc_90d_by_page_2026-12-07.csv", "w", encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(g.PG90_FIELDS)
    w.writerow(["2026-09-01", "2026-12-04", "https://plutustoys.com.ua/p1111-x.html", 0, 4, 0, 5.0])
p8, n8 = g.part_keep_ids(None, NOW, d5)
chk("попередній gsc_keep_ids.json = валідний JSON не-словник → записується новий (без AttributeError)", n8 == 1 and json.loads(p8.read_text(encoding="utf-8"))["items"]["200"]["impressions"] == 4)

class Sess90:
    """Мок GSC: дати є, запит ['page'] падає 500, інші віддають по рядку."""
    def post(self, url, json=None, timeout=0):
        class R:
            def __init__(s, b, c=200): s._b, s.status_code, s.text = b, c, str(b)
            def json(s): return s._b
        dims = json["dimensions"]
        if dims == ["page"]:
            return R({"error": {"code": 500, "message": "boom"}}, 500)
        if dims == ["date"]:
            return R({"rows": [{"keys": ["2026-11-27"], "clicks": 1, "impressions": 1, "ctr": 0.1, "position": 1.0}]})
        if dims == ["query"]:
            return R({"rows": [{"keys": ["q"], "clicks": 1, "impressions": 2, "ctr": 0.5, "position": 3.0}]})
        return R({"rows": [{"keys": ["q", "https://plutustoys.com.ua/p1111-x.html"], "clicks": 1, "impressions": 2, "ctr": 0.5, "position": 3.0}]})

d6 = tmp / "f"
d6.mkdir()
alerts.clear()
p7, n7 = g.part_90d(Sess90(), datetime(2026, 11, 30), d6)
d7 = tmp / "g"
d7.mkdir()
class SessOk(Sess90):
    def post(self, url, json=None, timeout=0):
        if json["dimensions"] == ["page"]:
            r = super().post(url, json={"dimensions": ["query"]}, timeout=timeout)
            return type(r)({"rows": [{"keys": ["https://plutustoys.com.ua/p4444-old.html"], "clicks": 0, "impressions": 7, "ctr": 0.0, "position": 30.5}]})
        return super().post(url, json=json, timeout=timeout)
g.part_90d(SessOk(), datetime(2026, 11, 30), d7)
bp = list(csv.DictReader(open(d7 / "gsc_90d_by_page_2026-11-30.csv", encoding="utf-8-sig")))
chk("part_90d пише gsc_90d_by_page_<дата>.csv з ВМІСТОМ (сторінка, покази 7, колонки start,end,page,…)", len(bp) == 1 and bp[0]["page"].endswith("/p4444-old.html") and bp[0]["impressions"] == "7" and list(bp[0].keys()) == g.PG90_FIELDS)
chk("збій запиту ['page']: queries і query_page ЗАПИСАНІ, by_page нема, частина не падає, алерт gsc_report_by_page", n7 == 1 and (d6 / "gsc_90d_queries_2026-11-30.csv").exists() and (d6 / "gsc_90d_query_page_2026-11-30.csv").exists() and not list(d6.glob("gsc_90d_by_page_*")) and alerts == ["gsc_report_by_page"])

chk("частина зареєстрована в PARTS одразу після 90d (щопонеділка свіжий файл, далі щодоби перераховується з нього)", [x[0] for x in g.PARTS][3:5] == ["90d", "keep_ids"])

print("\nFAIL:" if F else "\nOK: усі перевірки пройдені", *F, sep="\n")
sys.exit(1 if F else 0)
