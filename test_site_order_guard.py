#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_order_guard.py — захист замовлень сайту від ботів і шахраїв (09.12.2026, site_order_guard.py).
Інваріанти: (1) блок IP для /api/*; (2) POST /api/order лише з Origin/Referer нашого сайту й браузерним UA (curl → 403), режим log не блокує; (3) підозріле замовлення зберігається зі статусом held_review і НЕ потрапляє в
get_orders_ready_to_forward / черги RT / KV; (4) скасоване (cancelled_at/status) теж не форвардиться; (5) звичайне COD-замовлення з правдоподібними даними форвардиться як раніше."""
import json
import os
import sqlite3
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
import site_order_guard as g  # noqa: E402
import site_order_api as api  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


BROWSER = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15", "Origin": "https://plutustoys.com.ua", "Referer": "https://plutustoys.com.ua/cart.html"}
# ── request_block_reason
chk("браузер з Origin+Referer → пропустити", g.request_block_reason(BROWSER) == "")
chk("лише Referer нашого сайту → пропустити", g.request_block_reason({"User-Agent": "Mozilla/5.0", "Referer": "https://www.plutustoys.com.ua/x"}) == "")
chk("лише Origin нашого сайту → пропустити", g.request_block_reason({"User-Agent": "Mozilla/5.0", "Origin": "https://plutustoys.com.ua"}) == "")
chk("curl без Referer → блок", g.request_block_reason({"User-Agent": "curl/8.14.1"}) != "")
chk("curl із підробленим Referer → блок за UA", g.request_block_reason({"User-Agent": "curl/8.14.1", "Referer": "https://plutustoys.com.ua/"}) != "")
chk("python-requests, Go, wget, Postman → блок", all(g.request_block_reason({"User-Agent": u, "Origin": "https://plutustoys.com.ua"}) for u in ("python-requests/2.31", "Go-http-client/1.1", "Wget/1.21", "PostmanRuntime/7.36")))
chk("порожній UA → блок", g.request_block_reason({"Origin": "https://plutustoys.com.ua"}) != "")
chk("браузерний UA без Origin/Referer → блок", g.request_block_reason({"User-Agent": "Mozilla/5.0"}) != "")
chk("чужий Referer (plutustoys.com.ua.evil.com) → блок", g.request_block_reason({"User-Agent": "Mozilla/5.0", "Referer": "https://plutustoys.com.ua.evil.com/"}) != "")
chk("Telegram-бот / краулер за UA → блок", g.request_block_reason({"User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1)", "Origin": "https://plutustoys.com.ua"}) != "")

chk("Android Cubot (UA містить «bot» у кінці слова) НЕ блокується; Googlebot/Telegrambot — так", g.request_block_reason({"User-Agent": "Mozilla/5.0 (Linux; Android 10; Cubot X30) AppleWebKit/537.36", "Origin": "https://plutustoys.com.ua"}) == ""
    and g.request_block_reason({"User-Agent": "Mozilla/5.0 (compatible; TelegramBot/1.0)", "Origin": "https://plutustoys.com.ua"}) != "")

# ── блок IP
chk("176.111.37.5 заблоковано за замовчуванням", g.is_blocked_ip("176.111.37.5") and not g.is_blocked_ip("1.2.3.4") and not g.is_blocked_ip(""))
os.environ["SITE_BLOCKED_IPS"] = "7.7.7.7, 8.8.8.8"
chk("SITE_BLOCKED_IPS доповнює список", g.is_blocked_ip("7.7.7.7") and g.is_blocked_ip("8.8.8.8") and g.is_blocked_ip("176.111.37.5"))
os.environ.pop("SITE_BLOCKED_IPS")

# ── suspicious_order_reason (контрприклади — реальні дані з orders.db: 0 хибних на 366 замовленнях Prom/EVA/Rozetka і 17 справжніх сайту)
S = g.suspicious_order_reason
chk("Ivan Test / 380731112233 → підозріле", bool(S({"customer_name": "Ivan Test", "phone": "380731112233"})))
chk("Test Buyer + test@example.com → підозріле", bool(S({"customer_name": "Test Buyer", "email": "test@example.com", "phone": "380730150815"})))
chk("T U + a@b.co → підозріле (одиночні літери)", bool(S({"customer_name": "T U", "email": "a@b.co", "phone": "380501234890"})))
chk("Тест Тестович → підозріле", bool(S({"customer_name": "Тест Тестович", "phone": "380671234890"})))
chk("телефон 380500000000 / 380677777777 / 380671234567 → підозріле", all(S({"customer_name": "Олена Коваленко", "phone": p}) for p in ("380500000000", "380677777777", "380671234567")))
chk("справжні: Пустовіт Тетяна Влад…/Дуднік Софія/Тетяна Кириєнко → не підозріле", not any(S({"customer_name": n, "phone": "380661234890", "email": "tan@gmail.com"}) for n in ("Пустовіт Тетяна Владиславівна", "Дуднік Софія", "Тетяна Кириєнко", "світлана черепан", "Стратіла валентина", "Олександр Юрійович Чечетенко")))
chk("справжній телефон 380978241957 / 380504129033 → не підозріле", not any(S({"customer_name": "Софія Дуднік", "phone": p}) for p in ("380978241957", "380504129033", "380939402718")))
chk("імʼя з апострофом (Мар'яна, Дар'я) не плутається", not S({"customer_name": "Мар'яна Дар'їна", "phone": "380931234890"}))

# ── БД: held_review / cancelled не форвардяться
orders_db.init_db()
_cm = orders_db.get_connection()
conn = _cm.__enter__()
base = {"platform": "site", "payment_method": "cod", "payment_confirmed": 0, "customer_name": "Олена Коваленко", "phone": "380671234890", "np_branch": "Київ, Відділення №1", "items": [{"toysi_code": "100", "name": "x", "qty": 1, "price": 50}], "carrier": "nova_poshta"}
for oid, st in (("A", "new"), ("B", g.HOLD_STATUS), ("C", "new")):
    orders_db.insert_order(conn, dict(base, order_id="PT-" + oid, status=st))
conn.execute("UPDATE orders SET status='cancelled', cancelled_at='2026-12-09T10:00:00' WHERE order_id='PT-C'")
conn.commit()
ready = [r["internal_order_id"] for r in orders_db.get_orders_ready_to_forward(conn)]
chk("звичайне COD форвардиться (A), утримане (B) і скасоване (C) — ні", ready == ["site_PT-A"])
conn.execute("UPDATE orders SET cancelled_at='2026-12-09T10:00:00' WHERE order_id='PT-A'")
conn.commit()
chk("лише cancelled_at (без статусу) теж зупиняє форвард", [r["internal_order_id"] for r in orders_db.get_orders_ready_to_forward(conn)] == [])
_cm.__exit__(None, None, None)

# ── HTTP: curl → 403, браузер → до валідації (400 для порожнього тіла), заблокований IP → 403 на /api/np, режим log не блокує
api._ORDER_LIMITER = api.RateLimiter(1000, 60)
api._ORDER_HOUR_LIMITER = api.RateLimiter(1000, 3600)
api.nova_poshta.search_cities = lambda q, limit=50: []
srv = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


def call(method, path, headers=None, xff=None, body=b"{}"):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    if xff:
        h["X-Forwarded-For"] = xff
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body if method == "POST" else None, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


chk("POST /api/order як curl → 403", call("POST", "/api/order", {"User-Agent": "curl/8.14.1"}) == 403)
chk("POST /api/order з браузера → доходить до валідації (400)", call("POST", "/api/order", BROWSER) == 400)
chk("POST з заблокованого IP (навіть браузерні заголовки) → 403", call("POST", "/api/order", BROWSER, xff="176.111.37.5") == 403)
chk("GET /api/np/city з заблокованого IP → 403, з чистого → 200", call("GET", "/api/np/city?q=Kyiv", xff="176.111.37.5") == 403 and call("GET", "/api/np/city?q=Kyiv", xff="5.5.5.5") == 200)
chk("GET /api/order/paid з заблокованого IP → 403", call("GET", "/api/order/paid?o=1", xff="176.111.37.5") == 403)
os.environ["SITE_ORDER_GUARD"] = "log"
chk("режим log: curl не блокується (400 валідації), лише лог", call("POST", "/api/order", {"User-Agent": "curl/8.14.1"}) == 400)
os.environ.pop("SITE_ORDER_GUARD")

# ── утримання в _handle_order: підозріле замовлення створюється зі статусом held_review й сповіщає
api.build_order  # існує
captured = {}
orig_build = api.build_order


def fake_build(payload):
    o = {"order_id": "PT-HOLD1", "platform": "site", "status": "new", "payment_method": "cod", "payment_confirmed": 0, "customer_name": "Ivan Test", "phone": "380731112233", "email": None,
         "np_branch": "Київ, Відділення №1", "np_city_ref": None, "np_warehouse_number": "1", "items": [{"toysi_code": "100", "name": "x", "qty": 1, "price": 50}], "carrier": "nova_poshta", "customer_comment": None, "attribution": None}
    return o, 50


api.build_order = fake_build
msgs = []
api._notify = lambda m: msgs.append(m)
api._notify_new_order = lambda *a, **k: msgs.append("NEW_ORDER")
chk("POST з браузера з тестовим імʼям → 200 (покупцю не видно утримання)", call("POST", "/api/order", BROWSER, body=json.dumps({"payment_method": "cod"}).encode()) == 200)
_cm2 = orders_db.get_connection()
c2 = _cm2.__enter__()
row = c2.execute("SELECT status, forwarded_to_toysi_at FROM orders WHERE order_id='PT-HOLD1'").fetchone()
chk("збережено зі статусом held_review, не передано", row is not None and row[0] == g.HOLD_STATUS and row[1] is None)
chk("у Telegram — сповіщення про утримання, а не «Нове замовлення»", any("УТРИМАНО" in m for m in msgs) and "NEW_ORDER" not in msgs)
chk("order_router (get_orders_ready_to_forward) його не бачить", "site_PT-HOLD1" not in [r["internal_order_id"] for r in orders_db.get_orders_ready_to_forward(c2)])
_cm2.__exit__(None, None, None)
api.build_order = orig_build
# ── order_router: перечитування перед передачею (аудит #2716 п.2)
import order_router  # noqa: E402
with orders_db.get_connection() as _c3:
    for oid, st in (("PT-R1", "new"), ("PT-R2", g.HOLD_STATUS), ("PT-R3", "cancelled"), ("PT-R4", "new")):
        orders_db.insert_order(_c3, dict(base, order_id=oid, status=st))
    _c3.execute("UPDATE orders SET cancelled_at='2026-12-09T10:00:00' WHERE order_id='PT-R4'")
    _c3.commit()
    chk("_site_still_routable: new → так; held_review, cancelled, cancelled_at → ні; не-site і невідомий id → так",
        order_router._site_still_routable(_c3, {"platform": "site", "internal_order_id": "site_PT-R1"})
        and not order_router._site_still_routable(_c3, {"platform": "site", "internal_order_id": "site_PT-R2"})
        and not order_router._site_still_routable(_c3, {"platform": "site", "internal_order_id": "site_PT-R3"})
        and not order_router._site_still_routable(_c3, {"platform": "site", "internal_order_id": "site_PT-R4"})
        and order_router._site_still_routable(_c3, {"platform": "prom", "internal_order_id": "prom_X"})
        and order_router._site_still_routable(_c3, {"platform": "site", "internal_order_id": "site_NOPE"}))
    chk("route_order для утриманого/скасованого повертається ДО будь-яких зовнішніх викликів і нічого не змінює",
        order_router.route_order(_c3, {"platform": "site", "internal_order_id": "site_PT-R2", "payment_method": "cod", "items": []}) is None
        and _c3.execute("SELECT forwarded_to_toysi_at FROM orders WHERE order_id='PT-R2'").fetchone()[0] is None)
chk("paid_purchase_payload: утримане prepaid-замовлення НЕ дає paid=true (GA4 purchase не шлемо)",
    api.paid_purchase_payload({"platform": "site", "payment_method": "prepaid", "payment_confirmed": 1, "status": g.HOLD_STATUS, "items": [{"toysi_code": "100", "qty": 1, "price": 50}]}) == {"paid": False})
# ── змішаний колбек для утриманого замовлення: окреме сповіщення, не «Нове замовлення»
_n2 = []
api._notify = lambda m: _n2.append(("alert", m))
api._notify_new_order = lambda *x, **k: _n2.append(("new", x))


class _H(api.Handler):
    def __init__(self):
        pass


_h = _H()
_h._text = lambda code, text: (code, text)
_kids = [{"order_id": "PT-M1-t", "status": g.HOLD_STATUS, "items": [{"toysi_code": "100", "qty": 1, "price": 50}], "site_charged_total": 50},
         {"order_id": "PT-M1-r", "status": g.HOLD_STATUS, "items": [{"toysi_code": "rt-101", "qty": 1, "price": 40}], "site_charged_total": 40}]
with orders_db.get_connection() as _c4:
    for _k in _kids:
        orders_db.insert_order(_c4, dict(base, order_id=_k["order_id"], status=g.HOLD_STATUS, payment_method="prepaid", items=_k["items"]))
        _c4.execute("UPDATE orders SET site_charged_total=? WHERE order_id=?", (_k["site_charged_total"], _k["order_id"]))
    _c4.commit()
    _rows = [orders_db.get_order(_c4, "site_" + k["order_id"]) for k in _kids]
    _r = _h._confirm_mixed_group(_c4, {"status": "success", "amount": 90, "data": {"payment_id": "1"}}, _rows)
chk("змішаний колбек утриманого: 200, одне сповіщення «ОПЛАЧЕНО, але УТРИМАНЕ», жодного «Нове замовлення»", _r == (200, "ok") and [x[0] for x in _n2] == ["alert"] and "УТРИМАНЕ" in _n2[0][1])
srv.shutdown()
print("FAILED:", F if F else "none")
sys.exit(1 if F else 0)
