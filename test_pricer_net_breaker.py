#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_pricer_net_breaker.py — мережевий запобіжник репрайсера (prom_competitor_pricer, 18.12.2026). Офлайн: requests.post підроблено.
Інваріанти: (1) NET_FAIL_ABORT збоїв з'єднання підряд -> _time_budget_exceeded()=True і далі запитів нема; (2) успіх обнуляє серію;
(3) GraphQL-помилка/порожня видача/битий JSON серію не збільшують; (4) HTTP-помилка (403/429) рахується; (5) fetch_recommended_products
рахується в ту саму серію."""
import os, sys
from pathlib import Path
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["AUDIT_NO_TELEGRAM"] = "1"
sys.path.insert(0, str(Path(__file__).parent))
import requests  # noqa: E402
import prom_competitor_pricer as pcp  # noqa: E402

FAILS = []
def check(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)

class Resp:
    def __init__(self, status=200, payload=None, bad_json=False):
        self.status_code, self._p, self._bad = status, payload, bad_json
    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code}")
    def json(self):
        if self._bad:
            raise requests.exceptions.JSONDecodeError("bad", "", 0)
        return self._p

calls = []
mode = {"v": "down"}
def fake_post(url, **kw):
    calls.append(url)
    v = mode["v"]
    if v == "down":
        raise requests.exceptions.ConnectTimeout("timeout")
    if v == "403":
        return Resp(403)
    if v == "ok":
        return Resp(200, {"data": {"listing": {"page": {"products": []}}, "recommended": []}})
    if v == "gqlerr":
        return Resp(200, {"errors": [{"m": "x"}]})
    if v == "badjson":
        return Resp(200, bad_json=True)
pcp.requests.post = fake_post

def reset(active=True):
    pcp._NET_BREAKER_ACTIVE = active; pcp._NET_FAIL_STREAK = 0; pcp._NET_ABORTED = False; pcp._RUN_DEADLINE = None; calls.clear()

N = pcp.NET_FAIL_ABORT
reset(); mode["v"] = "down"
for i in range(N - 1):
    pcp.search_prom_products("x")
check("1a: N-1 збоїв — ще не зупинено", not pcp._time_budget_exceeded())
pcp.search_prom_products("x")
check("1b: N збоїв — зупинено", pcp._time_budget_exceeded() and pcp._NET_ABORTED)
n = len(calls)
r = pcp.search_prom_products("x"); r2 = pcp.fetch_recommended_products(1)
check("1c: після зупинки запитів нема, повертає []", len(calls) == n and r == [] and r2 == [])

reset(); mode["v"] = "down"
for i in range(N - 1): pcp.search_prom_products("x")
mode["v"] = "ok"; pcp.search_prom_products("x")
mode["v"] = "down"
for i in range(N - 1): pcp.search_prom_products("x")
check("2: успіх обнуляє серію", not pcp._time_budget_exceeded())

reset(); mode["v"] = "gqlerr"
for i in range(N * 2): pcp.search_prom_products("x")
mode["v"] = "badjson"
for i in range(N * 2): pcp.search_prom_products("x")
mode["v"] = "ok"
for i in range(N * 2): pcp.search_prom_products("x")
check("3: GraphQL-помилка/битий JSON/порожня видача не зупиняють", not pcp._time_budget_exceeded() and pcp._NET_FAIL_STREAK == 0)

reset(); mode["v"] = "403"
for i in range(N): pcp.search_prom_products("x")
check("4: HTTP 403 рахується", pcp._NET_ABORTED)

reset(); mode["v"] = "down"
for i in range(N // 2): pcp.search_prom_products("x")
for i in range(N - N // 2): pcp.fetch_recommended_products(1)
check("5: пошук і «Дивись також» — одна серія", pcp._NET_ABORTED)

reset(); pcp._RUN_DEADLINE = 0.0
check("6: бюджет часу працює як раніше", pcp._time_budget_exceeded())
reset(active=False); mode["v"] = "down"
for i in range(N * 5): pcp.search_prom_products("x")
mode["v"] = "ok"; n0 = len(calls); pcp.search_prom_products("x")
check("8: імпорт-сценарій (скан/dumping-fix, main() не викликано): запобіжник вимкнено, запити тривають", not pcp._NET_ABORTED and not pcp._time_budget_exceeded() and len(calls) == n0 + 1)
reset()
check("7: без збоїв і дедлайну — не зупинено", not pcp._time_budget_exceeded())

print("ALL OK" if not FAILS else f"FAILED: {FAILS}")
sys.exit(1 if FAILS else 0)
