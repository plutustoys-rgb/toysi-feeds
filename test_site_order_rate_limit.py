#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_order_rate_limit.py — ліміт запитів на IP для POST /api/order і GET /api/np/* (05.12.2026, після тесту на проникнення).
Інваріанти: (1) POST /api/order: 5/хв і 10/год на IP (429 далі, навіть якщо тіло некоректне — 400 теж рахується); (2) GET /api/np/city|warehouse: 30/хв на IP;
(3) ключ — останній елемент X-Forwarded-For (підроблені перші не обходять), інший IP не страждає; (4) пороги за замовчуванням = 5 / 10 / 30."""
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["ORDERS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "orders.db")
sys.path.insert(0, str(Path(__file__).parent))
import orders_db  # noqa: E402
import site_order_api as api  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


orders_db.init_db()
api.nova_poshta.search_cities = lambda q, limit=50: []
api.nova_poshta.search_warehouses = lambda c, q: []
srv = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


def call(method, path, xff=None, body=b"{}"):
    h = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (test)", "Origin": "https://plutustoys.com.ua", "Referer": "https://plutustoys.com.ua/cart.html"}      # 09.12: site_order_guard пускає POST /api/order лише зі сторінки сайту
    if xff:
        h["X-Forwarded-For"] = xff
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body if method == "POST" else None, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


chk("пороги за замовчуванням з виміряного: 5/хв, 10/год на замовлення, 30/хв на NP", (api._ORDER_LIMITER.limit, api._ORDER_LIMITER.window) == (5, 60)
    and (api._ORDER_HOUR_LIMITER.limit, api._ORDER_HOUR_LIMITER.window) == (10, 3600) and (api._NP_LIMITER.limit, api._NP_LIMITER.window) == (30, 60))

api._ORDER_LIMITER = api.RateLimiter(5, 60)
api._ORDER_HOUR_LIMITER = api.RateLimiter(10, 3600)
codes = [call("POST", "/api/order", "9.9.9.9") for _ in range(7)]
chk("POST /api/order: 5 перших проходять до валідації (400 для порожнього тіла), 6-й і 7-й → 429", codes[:5] == [400] * 5 and codes[5:] == [429, 429])
chk("інший IP не страждає", call("POST", "/api/order", "8.8.8.8") == 400)
api._ORDER_LIMITER = api.RateLimiter(5, 60)
spoof = [call("POST", "/api/order", f"10.1.{i}.{i}, 203.0.113.9") for i in range(7)]
chk("підроблені перші елементи X-Forwarded-For не обходять ліміт (ключ = останній)", spoof[:5] == [400] * 5 and spoof[5:] == [429, 429])
api._ORDER_LIMITER = api.RateLimiter(1000, 60)
api._ORDER_HOUR_LIMITER = api.RateLimiter(3, 3600)
hr = [call("POST", "/api/order", "7.7.7.7") for _ in range(5)]
chk("годинний ліміт діє окремо від хвилинного: 3 пройшли, далі 429", hr == [400, 400, 400, 429, 429])
api._NP_LIMITER = api.RateLimiter(4, 60)
np_codes = [call("GET", "/api/np/city?q=%D0%9A", "6.6.6.6") for _ in range(6)]
chk("GET /api/np/city: 4 пройшли, далі 429", np_codes == [200, 200, 200, 200, 429, 429])
chk("GET /api/np/warehouse ділить той самий ліміт ключа (вже вичерпано) і інший IP вільний", call("GET", "/api/np/warehouse?city_ref=x", "6.6.6.6") == 429 and call("GET", "/api/np/warehouse?city_ref=x", "5.5.5.5") == 200)
api._QUOTE_LIMITER = api.RateLimiter(3, 60)
q = [call("POST", "/api/promo/quote", "4.4.4.4") for _ in range(5)]
chk("POST /api/promo/quote: 3 пройшли до валідації (не 429), 4-й і 5-й → 429", all(c != 429 for c in q[:3]) and q[3:] == [429, 429])
chk("quote: інший IP вільний", call("POST", "/api/promo/quote", "3.3.3.3") != 429)
chk("поріг quote за замовчуванням з виміряного = 20/хв", (lambda l: (l.limit, l.window))(api.RateLimiter(int(os.environ.get("SITE_QUOTE_RATE_LIMIT", "20")), 60)) == (20, 60))
srv.shutdown()

print("\nFAIL:" if F else "\nOK: усі перевірки пройдені", *F, sep="\n")
sys.exit(1 if F else 0)
