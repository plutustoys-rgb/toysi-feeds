#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_epicentr_client.py — тести epicentr_client.py. МЕРЕЖА НЕ ПОТРІБНА: requests.request і
паузи підмінені. Жодного живого виклику (токена нема). `python test_epicentr_client.py` → exit 0/1.

Фікстура замовлення зібрана СТРОГО за схемою swagger.yaml OmsOrderDetailsV7ResponseModel
(усі required-поля; значення — приклади зі swagger). Тест звіряє, що фікстура має всі
required-ключі (REQUIRED_* нижче скопійовано зі swagger) — щоб вона не «з'їхала».
"""
import copy
import io
import json
import os
import sys
import contextlib

import requests

import epicentr_client as ec

_FAILS = []
SECRET = "SECRET-TOKEN-do-not-leak-0123456789"


def _check(name, cond):
    print(f"[{'OK ' if cond else 'FAIL'}] {name}")
    if not cond:
        _FAILS.append(name)


# ----------------------------------------------------------------------------- підміна мережі

class FakeResp:
    def __init__(self, status=200, body=None, headers=None, text=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        if text is not None:
            self.text = text
            self.content = text.encode("utf-8")
        elif body is None:
            self.text, self.content = "", b""
        else:
            self.text = json.dumps(body)
            self.content = self.text.encode("utf-8")

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class Net:
    """Підміна requests.request: віддає заготовлені відповіді по черзі, пише виклики."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.sleeps = []

    def request(self, method, url, headers=None, params=None, data=None, timeout=None):
        self.calls.append({"method": method, "url": url, "headers": headers, "params": params,
                           "data": data, "timeout": timeout})
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, Exception):
            raise r
        return r


def install(net):
    ec.requests.request = net.request
    ec._sleep = lambda s: net.sleeps.append(s)
    ec._request_times.clear()


_REAL_REQUEST = requests.request
_REAL_SLEEP = ec._sleep
_REAL_REQUEST_FN = ec._request


def reset():
    ec.requests.request = _REAL_REQUEST
    ec._sleep = _REAL_SLEEP
    ec._request = _REAL_REQUEST_FN
    ec._monotonic = __import__("time").monotonic
    ec._request_times.clear()
    os.environ["EPICENTR_API_TOKEN"] = SECRET
    os.environ.pop("EPICENTR_API_BASE", None)


class Rec:
    """Підміна ec._request: пише (method, path, params, json_body, headers), віддає заготовки."""

    def __init__(self, responses=None):
        self.calls = []
        self.responses = list(responses or [None])

    def __call__(self, method, path, *, params=None, json_body=None, headers=None):
        self.calls.append({"method": method, "path": path, "params": params, "json": json_body, "headers": headers})
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


def raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return e
    except Exception as e:  # інший тип
        return None
    return None


def offer(i, **extra):
    d = {"sku": f"SKU-{i}", "availability": "in_stock", "prices": {"price": 100.5}}
    d.update(extra)
    return d


# ----------------------------------------------------------------------------- 1. чанкінг

def test_chunking():
    for n, expected in ((1000, [1000]), (1001, [1000, 1]), (2500, [1000, 1000, 500]), (1, [1])):
        reset()
        net = Net([FakeResp(201, {"total": 1, "items": [], "requestId": "rid"})])
        # кожен виклик → унікальний requestId
        net.responses = [FakeResp(201, {"total": 0, "items": [], "requestId": f"rid-{k}"}) for k in range(5)]
        install(net)
        ids = ec.push_offers([offer(i) for i in range(n)])
        sizes = [len(json.loads(c["data"])["items"]) for c in net.calls]
        _check(f"чанкінг {n} позицій → пачки {expected}", sizes == expected)
        _check(f"чанкінг {n}: requestId-ів {len(expected)} у порядку", ids == [f"rid-{k}" for k in range(len(expected))])
    reset()
    net = Net([FakeResp(201, {"total": 1, "items": [], "requestId": "r"})])
    install(net)
    ec.push_offers([offer(1)])
    c = net.calls[0]
    _check("push_offers: POST /v1/offers на дефолтну базу",
           c["method"] == "POST" and c["url"] == "https://merchant-api.epicentrm.com.ua/v1/offers")
    _check("push_offers: Bearer у заголовку, не в URL/params",
           c["headers"]["Authorization"] == f"Bearer {SECRET}" and SECRET not in c["url"] and not c["params"])
    _check("push_offers: таймаут задано", c["timeout"] == ec.REQUEST_TIMEOUT)
    reset()
    net = Net([FakeResp(201, {"total": 1, "items": [], "requestId": "r"}),
               FakeResp(500, text="boom")])
    net.responses = [FakeResp(201, {"requestId": "r0"}), FakeResp(500, text="boom")]
    install(net)
    e = raises(ec.EpicentrAPIError, ec.push_offers, [offer(i) for i in range(1001)])
    _check("друга пачка впала → помилка з partial_request_ids першої", e is not None and getattr(e, "partial_request_ids", None) == ["r0"])
    reset()
    net = Net([FakeResp(201, {"requestId": "r"})])
    install(net)
    bad = [offer(i) for i in range(1500)] + [{"sku": "X", "prices": {"price": 1.234}}]
    e = raises(ec.EpicentrValidationError, ec.push_offers, bad)
    _check("валідація ДО відправки: одна погана позиція → жодного запиту", e is not None and not net.calls and "#1500" in str(e))
    _check("порожній список → помилка без запиту", raises(ec.EpicentrValidationError, ec.push_offers, []) is not None and not net.calls)


# ----------------------------------------------------------------------------- 2. валідація ціни

def test_price_validation():
    V = ec.validate_offer_item
    ok = V({"sku": "A", "prices": {"price": 1299.99, "oldPrice": 1499.99}})
    _check("валідна ціна+стара ціна проходить", ok["prices"] == {"price": 1299.99, "oldPrice": 1499.99})
    _check("ціле число ціни ок", V({"sku": "A", "prices": {"price": 100}})["prices"]["price"] == 100.0)
    _check("1 знак після коми ок", V({"sku": "A", "prices": {"price": 10.5}})["prices"]["price"] == 10.5)
    for label, item in [
        ("3 знаки після коми", {"sku": "A", "prices": {"price": 10.123}}),
        ("float-шум 0.1+0.2", {"sku": "A", "prices": {"price": 0.1 + 0.2}}),
        ("oldPrice з 3 знаками", {"sku": "A", "prices": {"price": 10, "oldPrice": 20.123}}),
        ("oldPrice == price", {"sku": "A", "prices": {"price": 10, "oldPrice": 10}}),
        ("oldPrice < price", {"sku": "A", "prices": {"price": 10, "oldPrice": 9.99}}),
        ("oldPrice без price", {"sku": "A", "prices": {"oldPrice": 20}}),
        ("price = 0", {"sku": "A", "prices": {"price": 0}}),
        ("price < 0", {"sku": "A", "prices": {"price": -5}}),
        ("price bool", {"sku": "A", "prices": {"price": True}}),
        ("price NaN", {"sku": "A", "prices": {"price": float("nan")}}),
        ("price рядок-сміття", {"sku": "A", "prices": {"price": "abc"}}),
        ("порожній prices", {"sku": "A", "prices": {}}),
        ("нема ідентифікатора", {"availability": "in_stock"}),
        ("порожній sku", {"sku": "  ", "availability": "in_stock"}),
        ("productId 0", {"productId": 0, "availability": "in_stock"}),
        ("productId рядок", {"productId": "5", "availability": "in_stock"}),
        ("availability чуже значення", {"sku": "A", "availability": "yes"}),
        ("нема ні availability ні price", {"sku": "A"}),
        ("не dict", "SKU"),
    ]:
        _check(f"відхилено: {label}", raises(ec.EpicentrValidationError, V, item) is not None)
    _check("sku не обрізається пробілами (має збігатися з «Артикул»)", V({"sku": " A ", "availability": "not_available"})["sku"] == " A ")
    _check("oldPrice=None прибирається", "oldPrice" not in V({"sku": "A", "prices": {"price": 5, "oldPrice": None}})["prices"])
    for a in ("in_stock", "under_the_order", "not_available"):
        _check(f"availability {a} ок", V({"sku": "A", "availability": a})["availability"] == a)
    _check("лише availability (без prices) ок", "prices" not in V({"productId": 7, "availability": "in_stock"}))


# ----------------------------------------------------------------------------- 3. токен

def test_token_handling():
    reset()
    os.environ.pop("EPICENTR_API_TOKEN", None)
    net = Net([FakeResp(201, {"requestId": "r"})])
    install(net)
    e = raises(ec.EpicentrAPIError, ec.push_offers, [offer(1)])
    _check("нема токена → EpicentrAPIError (не traceback чужого типу)", e is not None)
    _check("нема токена: текст називає EPICENTR_API_TOKEN", e is not None and "EPICENTR_API_TOKEN" in str(e))
    _check("нема токена: жодного мережевого виклику", not net.calls)
    for fn, args in ((ec.get_order, ("abc-1",)), (ec.list_orders, ()), (ec.get_offers_update_result, ("rid",)),
                     (ec.change_status, ("abc-1", "confirmed")), (ec.set_shipment_number, ("abc-1", "123"))):
        _check(f"нема токена: {fn.__name__} → EpicentrAPIError",
               raises(ec.EpicentrAPIError, fn, *args) is not None and not net.calls)
    os.environ["EPICENTR_API_TOKEN"] = "   "
    _check("порожній (пробіли) токен → помилка", raises(ec.EpicentrAPIError, ec.get_order, "abc") is not None)
    os.environ["EPICENTR_API_TOKEN"] = "tok\nX-Evil: 1"
    e = raises(ec.EpicentrAPIError, ec.get_order, "abc")
    _check("токен з переносом рядка відхилено, значення не в тексті", e is not None and "X-Evil" not in str(e) and not net.calls)

    # токен не потрапляє в помилки/вивід
    reset()
    leak_resp = [
        ("мережева помилка з токеном у тексті", requests.exceptions.ConnectionError(f"failed, headers Authorization: Bearer {SECRET}")),
        ("500 з токеном у тілі", FakeResp(500, text=f"upstream said token={SECRET} bad")),
        ("400 з токеном у тілі", FakeResp(400, text=f"bad request near {SECRET}")),
        ("401 з токеном у тілі", FakeResp(401, text=f"invalid token {SECRET}")),
        ("не-JSON 200 з токеном", FakeResp(200, text=f"<html>{SECRET}</html>")),
    ]
    buf = io.StringIO()
    for label, r in leak_resp:
        net = Net([r])
        install(net)
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            e = raises(ec.EpicentrAPIError, ec.get_order, "abc-1")
        _check(f"витік: {label} → помилка без токена", e is not None and SECRET not in str(e) and "Bearer " + SECRET not in str(e))
    _check("токен не потрапив у stdout/stderr", SECRET not in buf.getvalue())
    reset()
    ec.os.environ["EPICENTR_API_BASE"] = "http://insecure.test"
    net = Net([FakeResp(200, {})])
    install(net)
    _check("EPICENTR_API_BASE не-https відхилено (токен у відкритий канал не йде)",
           raises(ec.EpicentrAPIError, ec.get_order, "abc") is not None and not net.calls)
    os.environ["EPICENTR_API_BASE"] = "https://custom.example.test/"
    net = Net([FakeResp(200, {"id": "x"})])
    install(net)
    ec.get_order("abc-1")
    _check("EPICENTR_API_BASE з env, кінцевий / обрізається", net.calls[0]["url"] == "https://custom.example.test/v7/oms/orders/abc-1")


# ----------------------------------------------------------------------------- 4. ретраї

def test_retries():
    reset()
    net = Net([FakeResp(429, text="slow", headers={"Retry-After": "7"}), FakeResp(200, {"id": "ok"})])
    install(net)
    r = ec.get_order("abc-1")
    _check("429 → ретрай → успіх", r == {"id": "ok"} and len(net.calls) == 2)
    _check("429: поважає Retry-After", net.sleeps == [7.0])

    reset()
    net = Net([FakeResp(503, text="x"), FakeResp(502, text="x"), FakeResp(200, {"id": "ok"})])
    install(net)
    r = ec.get_order("abc-1")
    _check("5xx ×2 → успіх з 3-ї спроби", r == {"id": "ok"} and len(net.calls) == 3)
    _check("5xx: експоненційна пауза 1,2", net.sleeps == [1.0, 2.0])

    reset()
    net = Net([requests.exceptions.ConnectionError("down"), requests.exceptions.Timeout("slow"), FakeResp(200, {"id": "ok"})])
    install(net)
    _check("мережеві збої ретраяться", ec.get_order("abc-1") == {"id": "ok"} and len(net.calls) == 3)

    reset()
    net = Net([FakeResp(500, text="x")])
    install(net)
    e = raises(ec.EpicentrAPIError, ec.get_order, "abc-1")
    _check("постійний 5xx → помилка після MAX_ATTEMPTS", e is not None and len(net.calls) == ec.MAX_ATTEMPTS and e.status == 500)
    _check("постійний 5xx: пауз на одну менше за спроби", len(net.sleeps) == ec.MAX_ATTEMPTS - 1)

    reset()
    net = Net([FakeResp(429, text="x")])
    install(net)
    e = raises(ec.EpicentrAPIError, ec.get_order, "abc-1")
    _check("постійний 429 → помилка status=429", e is not None and e.status == 429 and len(net.calls) == ec.MAX_ATTEMPTS)

    reset()
    net = Net([FakeResp(429, text="x", headers={"Retry-After": "99999"}), FakeResp(200, {})])
    install(net)
    ec.get_order("abc-1")
    _check("Retry-After обмежено стелею", net.sleeps == [ec.RETRY_AFTER_MAX])

    for code in (401, 403):
        reset()
        net = Net([FakeResp(code, text="no")])
        install(net)
        e = raises(ec.EpicentrAuthError, ec.get_order, "abc-1")
        _check(f"{code} → EpicentrAuthError, БЕЗ ретраїв", e is not None and len(net.calls) == 1 and not net.sleeps and e.status == code)
    reset()
    net = Net([FakeResp(404, text="nf")])
    install(net)
    _check("404 → EpicentrNotFoundError без ретраїв",
           raises(ec.EpicentrNotFoundError, ec.get_offers_update_result, "rid-1") is not None and len(net.calls) == 1)
    reset()
    net = Net([FakeResp(400, {"code": 400, "message": "bad", "errors": {"x": ["y"]}})])
    install(net)
    e = raises(ec.EpicentrAPIError, ec.get_order, "abc-1")
    _check("400 → помилка без ретраїв, з телом", e is not None and len(net.calls) == 1 and "errors" in str(e))
    reset()
    net = Net([FakeResp(202)])
    install(net)
    _check("202 з порожнім тілом → None", ec._request("POST", "/x") is None)

    # ліміт 120/120 с: клієнтське вікно
    reset()
    clock = {"t": 1000.0}
    ec._monotonic = lambda: clock["t"]
    slept = []

    def fake_sleep(s):
        slept.append(s)
        clock["t"] += s
    ec._sleep = fake_sleep
    net = Net([FakeResp(200, {})])
    ec.requests.request = net.request
    for _ in range(ec.RATE_LIMIT_REQUESTS):
        ec._request("GET", "/x")
    _check("в межах ліміту пауз немає", not slept)
    ec._request("GET", "/x")
    _check("запит понад ліміт вікна чекає (~120 с від першого)", len(slept) >= 1 and sum(slept) >= ec.RATE_LIMIT_WINDOW - 1)
    _check("ліміт-вікно ніколи не містить більше RATE_LIMIT_REQUESTS", len(ec._request_times) <= ec.RATE_LIMIT_REQUESTS)


# ----------------------------------------------------------------------------- 5. пагінація

def _page(ids, cur, nxt, last):
    return {"items": [{"id": i} for i in ids], "current": cur, "next": nxt, "prev": None, "last": last, "limit": 2}


def test_pagination():
    reset()
    ec._request = Rec([_page(["a", "b"], "c1", "c2", "c3"), _page(["c", "d"], "c2", "c3", "c3"),
                       _page(["e"], "c3", "c3", "c3")])
    r = ec.list_orders(["new"], limit=2, created_from="2026-12-01")
    calls = ec._request.calls
    _check("курсорна пагінація збирає всі сторінки", [o["id"] for o in r] == list("abcde"))
    _check("перша сторінка без cursor, далі cursor=next",
           "cursor" not in calls[0]["params"] and calls[1]["params"]["cursor"] == "c2" and calls[2]["params"]["cursor"] == "c3")
    _check("фільтри/ліміт у params", calls[0]["params"]["filter[statusCode][]"] == ["new"]
           and calls[0]["params"]["filter[createdAt][from]"] == "2026-12-01" and calls[0]["params"]["limit"] == 2
           and calls[0]["path"] == "/v4/oms/orders" and calls[0]["method"] == "GET")
    _check("зупинка на current==last (3 запити, не 4)", len(calls) == 3)

    reset()
    ec._request = Rec([_page(["a"], "c1", "c2", "c9"), _page([], "c2", "c3", "c9")])
    r = ec.list_orders()
    _check("порожня сторінка зупиняє", [o["id"] for o in r] == ["a"] and len(ec._request.calls) == 2)

    reset()
    ec._request = Rec([_page(["a"], "c1", "c2", "c9"), _page(["a"], "c2", "c3", "c9")])
    r = ec.list_orders()
    _check("сторінка з уже баченими id зупиняє (повтор)", [o["id"] for o in r] == ["a"] and len(ec._request.calls) == 2)

    reset()
    ec._request = Rec([_page(["a"], "c1", "c1", "c9")])
    r = ec.list_orders()
    _check("next == current зупиняє", len(r) == 1 and len(ec._request.calls) == 1)

    reset()
    ec._request = Rec([{"items": [{"id": "a"}], "current": "c1", "next": "", "last": "c1"}])
    _check("порожній next зупиняє", len(ec.list_orders()) == 1 and len(ec._request.calls) == 1)

    reset()
    # сервер крутить курсор по колу з новими id кожен раз → стеля сторінок
    counter = {"n": 0}

    def endless(method, path, *, params=None, json_body=None, headers=None):
        counter["n"] += 1
        n = counter["n"]
        return _page([f"o{n}"], f"c{n}", f"c{n + 1}", "never")
    ec._request = endless
    e = raises(ec.EpicentrAPIError, ec.list_orders, max_pages=5)
    _check("нескінченна пагінація → помилка на max_pages з partial_orders",
           e is not None and counter["n"] == 5 and len(e.partial_orders) == 5)

    reset()
    ec._request = Rec([_page([], None, None, None)])
    _check("невідомий фільтр → помилка", raises(ec.EpicentrValidationError, ec.list_orders, foo=1) is not None)
    _check("limit<1 → помилка", raises(ec.EpicentrValidationError, ec.list_orders, limit=0) is not None)
    _check("дефолтна стеля сторінок = 50 (як rozetka_client)", ec._MAX_ORDER_PAGES == 50)


# ----------------------------------------------------------------------------- 6. URL/метод/тіло

def test_order_calls():
    reset()
    ec._request = Rec([None])
    ec.change_status("11111111-2222-3333-4444-555555555555", "confirmed")
    c = ec._request.calls[0]
    _check("change_status: POST /v2/.../change-status/to/confirmed без тіла",
           c["method"] == "POST" and c["path"] == "/v2/oms/orders/11111111-2222-3333-4444-555555555555/change-status/to/confirmed"
           and c["json"] is None)
    ec._request = Rec([None])
    reason = ec.make_cancel_reason("order.merchant_cancel_reason.merchant_product_is_not_available", "product_not_available", "нема")
    ec.change_status("abc-1", "canceled", reason)
    c = ec._request.calls[0]
    _check("change_status canceled: тіло з reason_code/translationKey/comment",
           c["path"].endswith("/change-status/to/canceled") and c["json"] == {
               "reason_code": "product_not_available",
               "translationKey": "order.merchant_cancel_reason.merchant_product_is_not_available", "comment": "нема"})
    ec._request = Rec([None])
    for label, args in [
        ("скасування без причини", ("abc-1", "canceled")),
        ("статус не з enum", ("abc-1", "shipped")),
        ("sent вручну", ("abc-1", "sent")),
        ("canceled_by_merchant вручну", ("abc-1", "canceled_by_merchant")),
        ("причина для не-скасування", ("abc-1", "confirmed", reason)),
        ("порожній orderId", ("", "confirmed")),
        ("orderId зі слешем", ("a/../b", "confirmed")),
    ]:
        _check(f"change_status відхиляє: {label}", raises(ec.EpicentrValidationError, ec.change_status, *args) is not None)
    _check("відхилені change_status не робили запитів", not ec._request.calls)
    _check("make_cancel_reason: чужий translationKey відхилено",
           raises(ec.EpicentrValidationError, ec.make_cancel_reason, "nope", "x") is not None)
    _check("enum причин скасування = 40 значень (swagger)", len(ec.CANCEL_TRANSLATION_KEYS) == 40)
    _check("OrderStatus = 13 значень (без received)", len(ec.ORDER_STATUSES) == 13 and "received" not in ec.ORDER_STATUSES)

    ec._request = Rec([None])
    ec.set_shipment_number("abc-1", " 20450123456789 ")
    c = ec._request.calls[0]
    _check("set_shipment_number: PATCH /v1/.../shipment-number {number}",
           c["method"] == "PATCH" and c["path"] == "/v1/oms/orders/abc-1/shipment-number" and c["json"] == {"number": "20450123456789"})
    for bad in ("", "  ", None, "2045 0123"):
        _check(f"set_shipment_number відхиляє {bad!r}", raises(ec.EpicentrValidationError, ec.set_shipment_number, "abc-1", bad) is not None)

    ec._request = Rec([{"id": "x"}])
    ec.get_order("abc-1")
    c = ec._request.calls[0]
    _check("get_order: GET /v7/oms/orders/{id}, Accept-Language uk",
           c["method"] == "GET" and c["path"] == "/v7/oms/orders/abc-1" and c["headers"] == {"Accept-Language": "uk"} and c["params"] is None)
    ec._request = Rec([{"id": "x"}])
    ec.get_order("abc-1", with_products=True)
    _check("get_order(with_products): _enables[]=products", ec._request.calls[0]["params"] == {"_enables[]": "products"})
    _check("get_order: мова не з uk|ru|en → помилка", raises(ec.EpicentrValidationError, ec.get_order, "abc", lang="de") is not None)

    ec._request = Rec([{"total": 2, "items": [{"code": "confirmed", "title": "Підтверджено"}, {"code": "canceled", "title": "x"}]}])
    codes = ec.get_allowed_statuses("abc-1")
    _check("get_allowed_statuses: GET /v2/.../allowed-statuses, коди зі swagger-форми",
           codes == ["confirmed", "canceled"] and ec._request.calls[0]["path"] == "/v2/oms/orders/abc-1/allowed-statuses")
    ec._request = Rec([{"code": "sent", "title": "x"}])
    _check("get_allowed_statuses: одиночний об'єкт з довідки теж розбирається", ec.get_allowed_statuses("abc-1") == ["sent"])

    ec._request = Rec([{"total": 1, "items": [], "requestId": "r"}])
    ec.get_offers_update_result("01a0437e-ffac-70a8-8e40-904926a1123a")
    c = ec._request.calls[0]
    _check("get_offers_update_result: GET /v1/offers/update-results/{id}",
           c["method"] == "GET" and c["path"] == "/v1/offers/update-results/01a0437e-ffac-70a8-8e40-904926a1123a")
    reset()
    net = Net([FakeResp(202)])
    install(net)
    ec.change_status("abc-1", "confirmed")
    _check("change_status через справжній _request: POST без body",
           net.calls[0]["method"] == "POST" and net.calls[0]["data"] is None and "Content-Type" not in net.calls[0]["headers"])
    net = Net([FakeResp(202)])
    install(net)
    ec.set_shipment_number("abc-1", "123")
    _check("set_shipment_number через справжній _request: JSON body + Content-Type",
           json.loads(net.calls[0]["data"]) == {"number": "123"} and net.calls[0]["headers"]["Content-Type"] == "application/json")


# ----------------------------------------------------------------------------- 7. convert

# required-поля зі swagger.yaml (OmsOrderDetailsV7ResponseModel та вкладені) — скопійовано.
REQUIRED_ORDER = ["id", "companyId", "customerId", "commentsCount", "comment", "number", "createdAt", "statusCode",
                  "subtotal", "payed", "skipCustomerContact", "items", "address", "assignee", "cancel",
                  "legalEntityId", "hasFeedback", "callStatus", "externalId", "trustedCompany", "updatedAt",
                  "hasPreOrderItems", "contractor"]
REQUIRED_ADDRESS = ["firstName", "lastName", "email", "phone", "shipment", "isAlternateRecipient", "recipient",
                    "payerName", "govNumber"]
REQUIRED_SHIPMENT = ["provider", "settlementId", "officeId", "number", "isFree", "autogenerated", "paymentPartsCount"]
REQUIRED_ITEM = ["price", "quantity", "title", "sku", "productId", "offerId", "ratio", "measure"]
REQUIRED_RECIPIENT = ["firstName", "lastName", "phone"]
REQUIRED_CONTRACTOR = ["iban", "govNumber", "isVatpayer", "name"]


def order_fixture():
    return {
        "id": "dec9761c-9ed0-403f-a01a-5e25154ebcab",
        "externalId": None,
        "companyId": "1e0ca935-a61d-41bc-9bd3-8c2833b72f6d",
        "legalEntityId": 2,
        "trustedCompany": True,
        "customerId": "6d9244a1-3c41-4568-acf9-144ebf634705",
        "assignee": None,
        "comment": "",
        "commentsCount": 0,
        "number": "1000000373",
        "createdAt": "2026-12-12T05:35:11+00:00",
        "updatedAt": None,
        "statusCode": "new",
        "callStatus": None,
        "subtotal": 1201.5,
        "payed": False,
        "skipCustomerContact": False,
        "items": [
            {"offerId": "42404049-cc5a-4da9-ad4c-9b9096c2bed1", "productId": "16", "sku": "160515",
             "title": "Конструктор Test 100 деталей", "price": 400.5, "quantity": 3, "subtotal": 1201.5,
             "measure": "шт.", "ratio": 1},
        ],
        "address": {
            "firstName": "Іван", "lastName": "Петренко", "patronymic": "Олексійович",
            "email": "test@test.com", "phone": "380661112233",
            "shipment": {"provider": "nova_poshta", "paymentProvider": "pay_on_delivery", "paymentStatus": "none",
                         "settlementId": "42404049-cc5a-4da9-ad4c-9b9096c2bed1",
                         "officeId": "52404049-cc5a-4da9-ad4c-9b9096c2bed1", "number": None,
                         "isFree": True, "autogenerated": False, "deliveryPrice": None, "paymentPartsCount": None},
            "isAlternateRecipient": False,
            "recipient": {"firstName": "Іван", "lastName": "Петренко", "patronymic": "Олексійович", "phone": "380661112233"},
            "payerName": None, "govNumber": None,
        },
        "cancel": None,
        "settlement": {"id": "42404049-cc5a-4da9-ad4c-9b9096c2bed1", "type": "village", "title": "Троїцьке",
                       "district": "Біляївський", "region": "Одеська", "isActive": True},
        "office": {"id": "52404049-cc5a-4da9-ad4c-9b9096c2bed1", "settlementId": "42404049-cc5a-4da9-ad4c-9b9096c2bed1",
                   "type": 0, "number": "5", "isActive": True, "title": "Відділення №5", "dimensions": None},
        "hasFeedback": False,
        "hasPreOrderItems": False,
        "contractor": {"iban": None, "govNumber": None, "isVatpayer": False, "name": None},
    }


def test_convert():
    o = order_fixture()
    _check("фікстура має всі required верхнього рівня (swagger)", all(k in o for k in REQUIRED_ORDER))
    _check("фікстура: required address", all(k in o["address"] for k in REQUIRED_ADDRESS))
    _check("фікстура: required shipment", all(k in o["address"]["shipment"] for k in REQUIRED_SHIPMENT))
    _check("фікстура: required item", all(k in o["items"][0] for k in REQUIRED_ITEM))
    _check("фікстура: required recipient", all(k in o["address"]["recipient"] for k in REQUIRED_RECIPIENT))
    _check("фікстура: required contractor", all(k in o["contractor"] for k in REQUIRED_CONTRACTOR))

    snapshot = copy.deepcopy(o)
    r = ec.convert_epicentr_order(o)
    _check("convert чиста: вхід не змінено", o == snapshot)
    _check("platform=epicentr, order_id=uuid, status=new",
           r["platform"] == "epicentr" and r["order_id"] == o["id"] and r["status"] == "new")
    _check("pay_on_delivery → cod", r["payment_method"] == "cod")
    _check("payment_confirmed завжди False", r["payment_confirmed"] is False)
    _check("ПІБ: Прізвище Ім'я По-батькові", r["customer_name"] == "Петренко Іван Олексійович")
    _check("телефон", r["phone"] == "380661112233")
    _check("carrier nova_poshta", r["carrier"] == "nova_poshta")
    _check("np_branch у форматі EVA: Місто (обл., р-н), Відділення №N",
           r["np_branch"] == "Троїцьке (Одеська обл., Біляївський р-н), Відділення №5")
    _check("NP-реф-поля НЕ вгадуються (None)", r["np_city_ref"] is None and r["np_warehouse_number"] is None and r["np_ref_id"] is None)
    _check("items: toysi_code=sku, name, qty, price",
           r["items"] == [{"toysi_code": "160515", "name": "Конструктор Test 100 деталей", "qty": 3, "price": 400.5}])
    _check("повне замовлення НП+COD → manual_reason порожній", r["manual_reason"] is None)
    _check("людський номер/status/cancel у додаткових ключах",
           r["epicentr_order_number"] == "1000000373" and r["epicentr_status"] == "new" and r["epicentr_cancelled"] is False)
    # сумісність з форматом _convert_eva_order: усі ключі normalize_order
    for k in ("order_id", "platform", "status", "payment_method", "payment_confirmed", "customer_name", "phone",
              "np_branch", "np_city_ref", "np_warehouse_number", "np_ref_id", "carrier", "items"):
        _check(f"ключ формату EVA є: {k}", k in r)

    # передоплата
    p = order_fixture()
    p["address"]["shipment"]["paymentProvider"] = "monobank"
    p["address"]["shipment"]["paymentStatus"] = "hold_set"
    p["payed"] = True
    r = ec.convert_epicentr_order(p)
    _check("monobank+hold_set+payed → prepaid, НЕ підтверджено", r["payment_method"] == "prepaid" and r["payment_confirmed"] is False)
    _check("сирі платіжні значення збережено", r["epicentr_payment"] == {"provider": "monobank", "status": "hold_set", "payed": True})
    p["address"]["shipment"].pop("paymentProvider")
    _check("невідомий paymentProvider → prepaid (безпечний дефолт)", ec.convert_epicentr_order(p)["payment_method"] == "prepaid")
    p["address"]["shipment"]["paymentProvider"] = "pay_on_pickup"
    _check("pay_on_pickup → prepaid (не вгадуємо COD)", ec.convert_epicentr_order(p)["payment_method"] == "prepaid")

    # Укрпошта
    u = order_fixture()
    u["address"]["shipment"]["provider"] = "ukrposhta"
    _check("ukrposhta мапиться", ec.convert_epicentr_order(u)["carrier"] == "ukrposhta")

    # непідтримувані перевізники
    for prov in ("meest", "cvz_epicentr", "parcel_box_epicentr", "pickup", "courier_delivery", "mwl", None):
        m = order_fixture()
        m["address"]["shipment"]["provider"] = prov
        r = ec.convert_epicentr_order(m)
        _check(f"перевізник {prov!r}: НЕ nova_poshta/ukrposhta + manual_reason",
               r["carrier"] not in ("nova_poshta", "ukrposhta") and r["manual_reason"] and "перевізник" in r["manual_reason"])

    # поштомат
    pm = order_fixture()
    pm["office"]["type"] = 1
    pm["office"]["number"] = "1234"
    _check("поштомат: ярлик «Поштомат №N», не «Відділення»",
           ec.convert_epicentr_order(pm)["np_branch"].endswith("Поштомат №1234"))

    # регіон/район вже з суфіксами не дублюються
    s = order_fixture()
    s["settlement"]["region"] = "Одеська область"
    s["settlement"]["district"] = "Біляївський район"
    _check("суфікси область/район не дублюються",
           ec.convert_epicentr_order(s)["np_branch"] == "Троїцьке (Одеська обл., Біляївський р-н), Відділення №5")

    # без settlement/office
    n = order_fixture()
    n.pop("settlement")
    n.pop("office")
    r = ec.convert_epicentr_order(n)
    _check("без settlement/office: np_branch порожній + manual_reason", r["np_branch"] == "" and "адресу" in r["manual_reason"])
    _check("uuid settlement/office збережено для звірки", r["epicentr_office_id"] == o["address"]["shipment"]["officeId"])

    # інший отримувач
    a = order_fixture()
    a["address"]["isAlternateRecipient"] = True
    a["address"]["recipient"] = {"firstName": "Марія", "lastName": "Коваль", "phone": "380500000001"}
    r = ec.convert_epicentr_order(a)
    _check("isAlternateRecipient → ім'я/телефон отримувача", r["customer_name"] == "Коваль Марія" and r["phone"] == "380500000001")
    a["address"]["recipient"] = {"firstName": "", "lastName": "", "phone": ""}
    r = ec.convert_epicentr_order(a)
    _check("порожній recipient → фолбек на покупця", r["customer_name"] == "Петренко Іван Олексійович" and r["phone"] == "380661112233")

    # ratio / quantity
    q = order_fixture()
    q["items"][0]["ratio"] = 2
    _check("ratio≠1 → manual_reason", "ratio" in (ec.convert_epicentr_order(q)["manual_reason"] or ""))
    q = order_fixture()
    q["items"][0]["quantity"] = 1.5
    _check("нецілий quantity → manual_reason", ec.convert_epicentr_order(q)["manual_reason"] is not None)

    # аудит PR #2759: ціна ≤0/відсутня, порожній sku, не-нове/скасоване замовлення
    base = ec.convert_epicentr_order(order_fixture())
    _check("еталонне замовлення без manual_reason (контроль)", base["manual_reason"] is None)
    for bad in (None, 0, -5, "abc"):
        q = order_fixture()
        q["items"][0]["price"] = bad
        r = ec.convert_epicentr_order(q)
        _check(f"ціна {bad!r} → manual_reason", "ціна" in (r["manual_reason"] or ""))
    q = order_fixture()
    q["items"][0]["sku"] = ""
    _check("порожній sku → manual_reason", "sku" in (ec.convert_epicentr_order(q)["manual_reason"] or ""))
    q = order_fixture()
    q["statusCode"] = "canceled"
    _check("statusCode=canceled → manual_reason", "не нове" in (ec.convert_epicentr_order(q)["manual_reason"] or ""))
    q = order_fixture()
    q["statusCode"] = "confirmed"
    _check("statusCode=confirmed (не new) → manual_reason", "не нове" in (ec.convert_epicentr_order(q)["manual_reason"] or ""))
    q = order_fixture()
    q["cancel"] = {"reason": "x"}
    _check("cancel заповнене → manual_reason", "не нове" in (ec.convert_epicentr_order(q)["manual_reason"] or ""))
    q = order_fixture()
    del q["statusCode"]
    _check("statusCode відсутній → manual_reason", "не нове" in (ec.convert_epicentr_order(q)["manual_reason"] or ""))

    # порожні items
    e = order_fixture()
    e["items"] = []
    r = ec.convert_epicentr_order(e)
    _check("порожні items → заглушка як у EVA + manual_reason", r["items"][0]["toysi_code"] == "" and r["manual_reason"])

    # скасоване / під замовлення
    c = order_fixture()
    c["cancel"] = {"previousStatusCode": "new", "initiatorCode": "customer", "reasonCode": "order_not_actual",
                   "comment": "", "reasonTranslationKey": "order.customer_cancel_reason.customer_changed_mind",
                   "createdAt": "2026-12-12T06:00:00+00:00"}
    c["statusCode"] = "canceled"
    c["hasPreOrderItems"] = True
    r = ec.convert_epicentr_order(c)
    _check("cancel/statusCode/hasPreOrderItems прокинуто", r["epicentr_cancelled"] is True and r["epicentr_status"] == "canceled" and r["has_preorder_items"] is True)

    # виходить у normalize_order-сумісний формат (без імпорту orders_watcher — лише ключі)
    _check("результат серіалізується в JSON", bool(json.dumps(ec.convert_epicentr_order(order_fixture()), ensure_ascii=False)))


def main():
    for t in (test_chunking, test_price_validation, test_token_handling, test_retries, test_pagination,
              test_order_calls, test_convert):
        try:
            t()
        except Exception as e:  # тест не повинен падати трейсбеком
            import traceback
            traceback.print_exc()
            _check(f"{t.__name__} без винятків", False)
        finally:
            reset()
    print(f"\n{'ПРОЙДЕНО' if not _FAILS else 'ПРОВАЛЕНО'}: {len(_FAILS)} збоїв")
    for f in _FAILS:
        print("  FAIL:", f)
    sys.exit(1 if _FAILS else 0)


if __name__ == "__main__":
    main()
