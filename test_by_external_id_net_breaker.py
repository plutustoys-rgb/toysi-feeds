#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_by_external_id_net_breaker.py — запобіжник у prom_catalog_sync.fetch_prom_products_by_external_ids (19.12.2026). Офлайн: requests.get підроблено.
Інваріанти: (1) N збоїв з'єднання підряд -> решта id = indeterminate БЕЗ запитів (кількість запитів обмежена, не по всіх id); (2) 404 лишається «відсутній»
(не found/не indeterminate), успіх лишається found; (3) відповідь HTTP (404/500) обнуляє серію — розрізнені збої не зупиняють; (4) нормальний режим без змін."""
import os, sys
from pathlib import Path
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ.setdefault("PROM_API_KEY", "test")
sys.path.insert(0, str(Path(__file__).parent))
import requests  # noqa: E402
import prom_catalog_sync as pcs  # noqa: E402

pcs.PROM_API_MIN_INTERVAL_SECONDS = 0
FAILS = []
def check(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)

class Resp:
    def __init__(self, status, product=None):
        self.status_code, self._p = status, product
    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(str(self.status_code))
    def json(self):
        return {"product": self._p}

calls = []
def make(behavior):
    def fake_get(url, **kw):
        ext = url.rsplit("/", 1)[1]
        calls.append(ext)
        return behavior(ext)
    return fake_get

N = pcs.BY_EXTERNAL_ID_NET_FAIL_ABORT
ids = {f"id{i}" for i in range(200)}

def down(ext): raise requests.exceptions.ConnectTimeout("t")
calls.clear(); pcs.requests.get = make(down)
found, ind = pcs.fetch_prom_products_by_external_ids(ids)
check("1a: Prom лежить — запитів небагато (≤ N + кількість потоків)", len(calls) <= N + pcs.PROM_FETCH_MAX_WORKERS)
check("1b: усі 200 id = indeterminate, found порожній", len(ind) == 200 and not found)

def mixed(ext):
    n = int(ext[2:])
    if n % 5 == 0: return Resp(404)
    if n % 5 == 1: return Resp(500)
    if n % 5 == 2: raise requests.exceptions.ConnectTimeout("t")
    return Resp(200, {"id": n})
calls.clear(); pcs.requests.get = make(mixed)
found, ind = pcs.fetch_prom_products_by_external_ids(ids)
check("3: розрізнені збої з відповідями HTTP не зупиняють (усі 200 запитано)", len(calls) == 200)
check("2: 404 = відсутній (ні found, ні indeterminate); 200 = found", all(f"id{i}" not in found and f"id{i}" not in ind for i in range(0, 200, 5)) and "id3" in found)

calls.clear(); pcs.requests.get = make(lambda ext: Resp(200, {"id": ext}))
found, ind = pcs.fetch_prom_products_by_external_ids(ids)
check("4: нормальний режим — усі found, indeterminate порожній", len(found) == 200 and not ind and len(calls) == 200)

# 404 обнуляє серію: 404 чергується з таймаутами -> запобіжник НЕ спрацьовує (усі 200 запитано)
def alt404(ext):
    n = int(ext[2:])
    if n % 2 == 0: return Resp(404)
    raise requests.exceptions.ConnectTimeout("t")
calls.clear(); pcs.requests.get = make(alt404)
found, ind = pcs.fetch_prom_products_by_external_ids(ids)
check("5: 404 обнуляє серію (чергування 404/таймаут не зупиняє)", len(calls) == 200)

print("ALL OK" if not FAILS else f"FAILED: {FAILS}")
sys.exit(1 if FAILS else 0)
