#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_epicentr_orders.py — epicentr_orders.py (прийом/підтвердження/ТТН/сторож замовлень Епіцентру) + зміни orders_db/order_router/telegram_triage. Офлайн: API Епіцентру й Toysi — Fake,
Telegram — захоплення. Дані СИНТЕТИЧНІ (публічний репо: жодних реальних номерів/телефонів).

Інваріанти: (1) міграція CHECK platform/carrier на ЖИВІЙ (старій) схемі зберігає дані, ідемпотентна; (2) get_orders_ready_to_forward: Епіцентр лише після підтвердження наявності, manual/other-перевізник — ніколи,
решта платформ не змінилась; (3) політика оплати/перевізника; (4) прийом ідемпотентний, збій одного замовлення не валить решту; (5) DRY-RUN (без воріт) НІЧОГО не пише в Епіцентр;
(6) live: підтвердження лише за повного набору перевірок, fail-closed; (7) автоскасування лише за окремою воротою й ≥75 хв; (8) передоплата → hold_set; (9) ТТН: confirmed → PATCH → перевірка, помилки, ліміт спроб;
(10) скасовано/повернено після передачі → алерт; (11) order_router._check_epicentr_not_cancelled fail-closed."""
import copy
import os
import re
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ["ORDERS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "orders.db")
os.environ.setdefault("EPICENTR_API_TOKEN", "test-token-not-real")
for _k in ("EPICENTR_ORDERS_AUTO", "EPICENTR_AUTOCANCEL_OOS"):
    os.environ.pop(_k, None)
sys.path.insert(0, str(Path(__file__).parent))

import epicentr_client as ec  # noqa: E402
import epicentr_orders as eo  # noqa: E402
import order_router  # noqa: E402
import orders_db  # noqa: E402
import telegram_triage  # noqa: E402

F = []


def chk(name, cond):
    print(f"[{'OK ' if cond else 'FAIL'}] {name}")
    if not cond:
        F.append(name)


ALERTS, NOTES, ROUTER_MSGS = [], [], []
eo.send_throttled_alert = lambda key, text, cooldown_sec=0: (ALERTS.append((key, text)) or True)
eo.notify_new_order = lambda *a, **k: NOTES.append((a, k))
order_router.send_telegram_message = lambda text, *a, **k: (ROUTER_MSGS.append(text) or True)
order_router.send_throttled_alert = lambda key, text, cooldown_sec=0: (ROUTER_MSGS.append(text) or True)

CATALOG = {"1001": {"stock": 5, "name": "Тестова іграшка"}, "1002": {"stock": 0, "name": "Немає"}}
CATALOG_STATE = {"value": CATALOG}
eo.Ctx.catalog = lambda self: CATALOG_STATE["value"]


class Fake:
    def __init__(self):
        self.orders, self.calls = {}, []
        self.allowed = None          # None = за статусом (як сервер); список = примусово
        self.fail_get, self.list_error = set(), None
        self.ttn_error = None

    def list_orders(self, status_codes=None, **kw):
        if self.list_error:
            raise self.list_error
        return [{"id": i, "statusCode": d["statusCode"], "number": d["number"]} for i, d in self.orders.items() if not status_codes or d["statusCode"] in status_codes]

    def get_order(self, oid, lang="uk", with_products=False):
        self.calls.append(("get_order", oid))
        if oid in self.fail_get:
            raise ec.EpicentrAPIError("boom")
        return copy.deepcopy(self.orders[oid])

    def get_allowed_statuses(self, oid):
        self.calls.append(("allowed", oid))
        if self.allowed is not None:
            return list(self.allowed)
        return {"new": ["confirmed_by_merchant", "canceled"], "confirmed_by_merchant": ["confirmed", "canceled"], "confirmed": ["canceled"]}.get(self.orders[oid]["statusCode"], [])

    def change_status(self, oid, status, reason=None):
        self.calls.append(("change_status", oid, status, reason))
        if status in ("confirmed_by_merchant", "confirmed", "canceled"):
            self.orders[oid]["statusCode"] = status
            if status == "canceled":
                self.orders[oid]["cancel"] = {"reasonCode": "product_not_available"}

    def set_shipment_number(self, oid, ttn):
        self.calls.append(("set_shipment_number", oid, ttn))
        if self.ttn_error:
            raise self.ttn_error
        self.orders[oid]["address"]["shipment"]["number"] = ttn

    def writes(self):
        return [c for c in self.calls if c[0] in ("change_status", "set_shipment_number")]


FAKE = Fake()
for _n in ("list_orders", "get_order", "get_allowed_statuses", "change_status", "set_shipment_number"):
    setattr(ec, _n, getattr(FAKE, _n))

NOW = datetime(2026, 12, 26, 12, 0, 0)


def detail(oid, number="1000000001", age_min=5, provider="pay_on_delivery", pay_status="none", carrier="nova_poshta", sku="1001", qty=1, price=100.0, status="new"):
    created = (NOW - timedelta(minutes=age_min)).astimezone().isoformat()     # NOW трактуємо як локальний час; createdAt з офсетом (як API)
    return {
        "id": oid, "number": number, "createdAt": created, "statusCode": status, "subtotal": price * qty, "payed": False, "hasPreOrderItems": False, "cancel": None,
        "items": [{"sku": sku, "title": "Тестова іграшка", "price": price, "quantity": qty, "ratio": 1}],
        "address": {"firstName": "Тест", "lastName": "Тестовий", "patronymic": "Тестович", "phone": "380000000001", "isAlternateRecipient": False,
                    "recipient": {"firstName": "Тест", "lastName": "Тестовий", "phone": "380000000001"},
                    "shipment": {"provider": carrier, "paymentProvider": provider, "paymentStatus": pay_status, "number": None, "settlementId": None, "officeId": None}},
        "settlement": {"title": "Тестове", "region": "Київська", "district": "Тестовий"},
        "office": {"type": 0, "number": "7"},
    }


def reset():
    FAKE.__init__()
    for _n in ("list_orders", "get_order", "get_allowed_statuses", "change_status", "set_shipment_number"):
        setattr(ec, _n, getattr(FAKE, _n))
    ALERTS.clear(); NOTES.clear(); ROUTER_MSGS.clear()
    CATALOG_STATE["value"] = CATALOG
    for k in ("EPICENTR_ORDERS_AUTO", "EPICENTR_AUTOCANCEL_OOS"):
        os.environ.pop(k, None)
    orders_db.init_db()
    with orders_db.get_connection() as c:
        c.execute("DELETE FROM orders")


def go(now=NOW):
    return eo.run_once(now)


def row(oid):
    with orders_db.get_connection() as c:
        return orders_db.get_order(c, f"epicentr_{oid}")


def set_row(oid, **f):
    with orders_db.get_connection() as c:
        sets = ", ".join(f"{k} = ?" for k in f)
        c.execute(f"UPDATE orders SET {sets} WHERE internal_order_id = ?", (*f.values(), f"epicentr_{oid}"))


def ready_ids():
    with orders_db.get_connection() as c:
        return {o["internal_order_id"] for o in orders_db.get_orders_ready_to_forward(c)}


# ---------------------------------------------------------------- 1. міграція живої (старої) схеми
def test_migration():
    legacy = orders_db.SCHEMA.replace("'site', 'epicentr'", "'site'").replace("'rozetka_delivery', 'other'", "'rozetka_delivery'")
    chk("1: тест-схема справді «стара»", "'epicentr'" not in legacy and "'other'" not in legacy)
    path = os.path.join(tempfile.mkdtemp(), "legacy.db")
    con = sqlite3.connect(path)
    con.executescript(legacy)
    con.execute("INSERT INTO orders (internal_order_id, order_id, platform, payment_method, items, created_at, carrier) VALUES ('prom_1','1','prom','cod','[]','2026-12-01T10:00:00','ukrposhta')")
    con.execute("INSERT INTO orders (internal_order_id, order_id, platform, payment_method, items, created_at, customer_name) VALUES ('eva_2','2','eva','prepaid','[]','2026-12-02T10:00:00','Тест')")
    con.commit(); con.close()
    orders_db.init_db(path)
    con = sqlite3.connect(path); con.row_factory = sqlite3.Row
    chk("1: старі рядки збережені", {r["internal_order_id"] for r in con.execute("SELECT internal_order_id FROM orders")} == {"prom_1", "eva_2"})
    chk("1: дані колонок збережені (carrier/customer_name)", con.execute("SELECT carrier FROM orders WHERE internal_order_id='prom_1'").fetchone()[0] == "ukrposhta"
        and con.execute("SELECT customer_name FROM orders WHERE internal_order_id='eva_2'").fetchone()[0] == "Тест")
    cols = {r[1] for r in con.execute("PRAGMA table_info(orders)")}
    chk("1: нові колонки є", {"platform_order_number", "epicentr_state", "epicentr_status", "epicentr_pay_status", "epicentr_confirmed_at", "epicentr_ttn_pushed_at", "epicentr_error", "epicentr_ttn_tries"} <= cols)
    ok = True
    try:
        con.execute("INSERT INTO orders (internal_order_id, order_id, platform, payment_method, items, created_at, carrier) VALUES ('epicentr_x','x','epicentr','cod','[]','2026-12-26T10:00:00','other')")
        con.commit()
    except sqlite3.IntegrityError:
        ok = False
    chk("1: platform='epicentr' і carrier='other' тепер дозволені", ok)
    bad = False
    try:
        con.execute("INSERT INTO orders (internal_order_id, order_id, platform, payment_method, items, created_at) VALUES ('z_1','1','zzz','cod','[]','x')")
    except sqlite3.IntegrityError:
        bad = True
    chk("1: чужа платформа лишається забороненою (CHECK не зняли)", bad)
    idx = {r[1] for r in con.execute("PRAGMA index_list(orders)")}
    chk("1: індекси відновлено", "idx_orders_status" in idx and "idx_orders_payment_confirmed" in idx)
    con.close()
    before = sqlite3.connect(path).execute("SELECT sql FROM sqlite_master WHERE name='orders'").fetchone()[0]
    orders_db.init_db(path)       # ідемпотентність
    after = sqlite3.connect(path).execute("SELECT sql FROM sqlite_master WHERE name='orders'").fetchone()[0]
    chk("1: повторний init_db нічого не міняє", before == after)
    fresh = os.path.join(tempfile.mkdtemp(), "fresh.db"); orders_db.init_db(fresh)
    chk("1: свіжа БД одразу з epicentr/other", "'epicentr'" in sqlite3.connect(fresh).execute("SELECT sql FROM sqlite_master WHERE name='orders'").fetchone()[0])


# ---------------------------------------------------------------- 2. брама форварду
def test_forward_gate():
    reset()
    def ins(oid, platform="epicentr", pay="cod", confirmed=0, state=None, carrier="nova_poshta"):
        with orders_db.get_connection() as c:
            orders_db.insert_order(c, {"order_id": oid, "platform": platform, "payment_method": pay, "payment_confirmed": bool(confirmed), "items": [{"toysi_code": "1001", "name": "x", "qty": 1, "price": 10}],
                                       "carrier": carrier, "epicentr_state": state, "platform_order_number": "N" + oid if platform == "epicentr" else None})
    ins("a", state="new"); ins("b", state="manual"); ins("c", state="confirmed_by_merchant"); ins("d", state="confirmed_by_merchant", pay="prepaid")
    ins("e", state="confirmed_by_merchant", pay="prepaid", confirmed=1); ins("f", state="confirmed_by_merchant", carrier="other"); ins("g", state="ttn_set"); ins("h", state="cancelled")
    ins("p", platform="prom")
    r = ready_ids()
    chk("2: new/manual не форвардяться", "epicentr_a" not in r and "epicentr_b" not in r)
    chk("2: підтверджений COD — так", "epicentr_c" in r)
    chk("2: передоплата без hold_set — ні; з підтвердженою оплатою — так", "epicentr_d" not in r and "epicentr_e" in r)
    chk("2: carrier='other' — ніколи", "epicentr_f" not in r)
    chk("2: ttn_set форвардиться (ще не в Toysi), cancelled — ні", "epicentr_g" in r and "epicentr_h" not in r)
    chk("2: Prom не змінився", "prom_p" in r)
    with orders_db.get_connection() as c:
        aw = {o["internal_order_id"] for o in orders_db.get_orders_awaiting_payment(c)}
    chk("2: bank_check не чекає оплату Епіцентру", "epicentr_d" not in aw)
    chk("2: ім'я-перше порядок ПІБ (Прізвище Ім'я По-батькові)", order_router._split_recipient_name("Тестовий Тест Тестович", "epicentr") == ("Тест", "Тестовий", "Тестович"))


# ---------------------------------------------------------------- 3. політика
def test_prepare():
    p = eo.prepare_order(detail("u1"))
    chk("3: НП + післяплата → new, cod, без manual", p["epicentr_state"] == "new" and p["payment_method"] == "cod" and not p["manual_reason"] and p["platform_order_number"] == "1000000001")
    p = eo.prepare_order(detail("u2", provider="easypay", pay_status="hold_set"))
    chk("3: easypay+hold_set → prepaid, оплату підтверджено", p["payment_method"] == "prepaid" and p["payment_confirmed"] is True and p["epicentr_state"] == "new")
    p = eo.prepare_order(detail("u3", provider="monobank", pay_status="payment_waiting"))
    chk("3: monobank+payment_waiting → prepaid, НЕ підтверджено", p["payment_method"] == "prepaid" and p["payment_confirmed"] is False)
    for prov in ("invoice", "prepayment", "pay_on_pickup", "installment_abank", None):
        p = eo.prepare_order(detail("u4", provider=prov))
        chk(f"3: спосіб оплати {prov!r} → manual", p["epicentr_state"] == "manual" and "оплат" in p["manual_reason"])
    p = eo.prepare_order(detail("u5", carrier="meest"))
    chk("3: Meest → carrier='other' + manual", p["carrier"] == "other" and p["epicentr_state"] == "manual" and "meest" in p["manual_reason"])
    p = eo.prepare_order(detail("u6", carrier="ukrposhta"))
    chk("3: Укрпошта підтримується", p["carrier"] == "ukrposhta" and p["epicentr_state"] == "new")
    for sku in ("rt-123", "kv-55"):
        chk(f"3: позиція {sku} → manual", eo.prepare_order(detail("u7", sku=sku))["epicentr_state"] == "manual")
    d = detail("u8"); d["hasPreOrderItems"] = True
    chk("3: під замовлення → manual", eo.prepare_order(d)["epicentr_state"] == "manual")
    chk("3: createdAt з офсетом → локальний наївний ISO", re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", eo.prepare_order(detail("u9"))["created_at"]) is not None)
    chk("3: ворота: нема/0/зона/сміття", all([(os.environ.pop("EPICENTR_ORDERS_AUTO", None) or True) and eo.gate_since() is None]))
    for val, exp in (("0", None), ("2026-12-26T09:00", "2026-12-26T09:00:00"), ("2026-12-26T09:00+02:00", "INVALID"), ("сміття", "INVALID")):
        os.environ["EPICENTR_ORDERS_AUTO"] = val
        chk(f"3: EPICENTR_ORDERS_AUTO={val!r} → {exp}", eo.gate_since() == exp)
    os.environ.pop("EPICENTR_ORDERS_AUTO")


# ---------------------------------------------------------------- 4. прийом
def test_ingest():
    reset()
    FAKE.orders["o1"] = detail("o1", number="1000000011")
    FAKE.orders["o2"] = detail("o2", number="1000000012")
    FAKE.fail_get.add("o1")
    st = go()
    chk("4: збій get_order одного замовлення не валить друге", st["ingested"] == 1 and st["errors"] >= 1 and row("o2") is not None and row("o1") is None)
    chk("4: алерт про НЕзбережене", any("НЕ збережено" in t for _k, t in ALERTS))
    FAKE.fail_get.clear(); ALERTS.clear(); NOTES.clear()
    st = go()
    chk("4: наступний прогін підхоплює o1, o2 вдруге не дублюється", st["ingested"] == 1 and len(NOTES) == 1)
    with orders_db.get_connection() as c:
        n = c.execute("SELECT COUNT(*) FROM orders WHERE platform='epicentr'").fetchone()[0]
    chk("4: рівно 2 рядки", n == 2)
    r = row("o1")
    chk("4: людський номер і uuid", r["platform_order_number"] == "1000000011" and r["order_id"] == "o1")
    chk("4: Telegram «Нове замовлення» з людським номером, DRY-RUN у примітці", NOTES and NOTES[0][0][0] == "epicentr" and NOTES[0][0][1] == "1000000011" and "DRY-RUN" in NOTES[0][1]["note"])
    reset()
    FAKE.list_error = ec.EpicentrAuthError("401", status=401)
    st = go()
    chk("4: 401 → алерт про токен, прогін не падає", st["errors"] == 1 and any("токен" in t for _k, t in ALERTS))
    reset()
    FAKE.orders["m1"] = detail("m1", carrier="meest")
    go()
    chk("4: manual-замовлення збережене (carrier=other) і сповіщене «ВРУЧНУ»", row("m1")["carrier"] == "other" and row("m1")["epicentr_state"] == "manual" and "ВРУЧНУ" in NOTES[0][1]["note"])


# ---------------------------------------------------------------- 5. DRY-RUN
def test_dry_run():
    reset()
    FAKE.orders["d1"] = detail("d1", age_min=20)
    go()
    r = row("d1")
    chk("5: DRY-RUN: жодного запису в Епіцентр (change_status/ТТН)", FAKE.writes() == [])
    chk("5: вердикт «підтвердив би» збережено", str(r["epicentr_error"]).startswith("DRY-RUN") and r["epicentr_state"] == "new")
    chk("5: у Toysi не форвардиться", "epicentr_d1" not in ready_ids())
    calls_before = len(FAKE.calls)
    cat_calls = {"n": 0}
    orig = eo.Ctx.catalog
    eo.Ctx.catalog = lambda self: (cat_calls.__setitem__("n", cat_calls["n"] + 1) or CATALOG)
    go()
    eo.Ctx.catalog = orig
    chk("5: повторний прогін не качає каталог ще раз", cat_calls["n"] == 0)
    chk("5: сторож: ≥15 хв → алерт «НЕ підтверджено», режим DRY-RUN", any("НЕ підтверджено" in t and "DRY-RUN" in t for _k, t in ALERTS))
    # власник підтвердив у кабінеті → сторож замовкає
    ALERTS.clear(); FAKE.orders["d1"]["statusCode"] = "confirmed_by_merchant"
    go(NOW + timedelta(minutes=60))
    chk("5: підтверджено вручну → сторож мовчить, запису в Епіцентр нема", not [a for a in ALERTS if "НЕ підтверджено" in a[1]] and FAKE.writes() == [])
    reset()
    FAKE.orders["d2"] = detail("d2", age_min=95)
    go()
    stages = [k for k, _ in ALERTS if k.startswith("epicentr_unconfirmed")]
    chk("5: вік 95 хв → відмітка 90", any(k.endswith(":90") for k in stages))
    reset()
    os.environ["EPICENTR_ORDERS_AUTO"] = "сміття"
    FAKE.orders["d3"] = detail("d3")
    go()
    chk("5: некоректна ворота → DRY-RUN + алерт", FAKE.writes() == [] and any("некоректно" in t for _k, t in ALERTS))


# ---------------------------------------------------------------- 6. live-підтвердження
def live(since="2026-12-26T00:00"):
    os.environ["EPICENTR_ORDERS_AUTO"] = since


def test_confirm_live():
    reset(); live()
    FAKE.orders["l1"] = detail("l1", age_min=10)
    go()
    r = row("l1")
    chk("6: live: change_status(confirmed_by_merchant) викликано рівно раз", [c[2] for c in FAKE.calls if c[0] == "change_status"] == ["confirmed_by_merchant"])
    chk("6: стан confirmed_by_merchant + час підтвердження", r["epicentr_state"] == "confirmed_by_merchant" and r["epicentr_confirmed_at"])
    chk("6: COD тепер у черзі форварду", "epicentr_l1" in ready_ids())
    FAKE.calls.clear(); go()
    chk("6: повторний прогін НЕ дублює change_status", not [c for c in FAKE.calls if c[0] == "change_status"])
    # замовлення раніше за ворота
    reset(); live("2026-12-27T00:00")
    FAKE.orders["l2"] = detail("l2")
    go()
    chk("6: створене РАНІШЕ воріт → без запису", FAKE.writes() == [])
    # немає в Toysi
    reset(); live()
    FAKE.orders["l3"] = detail("l3", sku="1002", age_min=20)
    go()
    chk("6: немає в Toysi → НЕ підтверджено + алерт", FAKE.writes() == [] and any("немає в Toysi" in t for _k, t in ALERTS) and row("l3")["epicentr_state"] == "new")
    reset(); live()
    FAKE.orders["l4"] = detail("l4", sku="9999")
    go()
    chk("6: позиції нема в каталозі взагалі → НЕ підтверджено", FAKE.writes() == [])
    reset(); live()
    CATALOG_STATE["value"] = {}
    FAKE.orders["l5"] = detail("l5")
    go()
    chk("6: каталог Toysi недоступний → fail-closed (не підтверджено)", FAKE.writes() == [] and "каталог" in str(row("l5")["epicentr_error"]))
    reset(); live()
    FAKE.allowed = ["canceled"]
    FAKE.orders["l6"] = detail("l6")
    go()
    chk("6: перехід недоступний → без запису + алерт", FAKE.writes() == [] and any("недоступний" in t for _k, t in ALERTS))
    reset(); live()
    FAKE.orders["l7"] = detail("l7", provider="monobank", pay_status="payment_canceled")
    go()
    chk("6: оплата скасована → manual + алерт, без запису", FAKE.writes() == [] and row("l7")["epicentr_state"] == "manual")
    reset(); live()
    FAKE.orders["l8"] = detail("l8")
    go()  # вставили (і підтвердили)
    reset(); live()
    FAKE.orders["l9"] = detail("l9")
    FAKE.orders["l9"]["statusCode"] = "new"
    orig_ch = FAKE.change_status
    FAKE.change_status = lambda oid, status, reason=None: FAKE.calls.append(("change_status", oid, status, reason))     # сервер «проковтнув», але статус не змінився
    ec.change_status = FAKE.change_status
    go()
    chk("6: статус після зміни не підтвердився → state лишається new + алерт", row("l9")["epicentr_state"] == "new" and any("перевірте вручну" in t for _k, t in ALERTS))
    FAKE.change_status = orig_ch; ec.change_status = orig_ch
    # власник підтвердив сам у кабінеті → підхоплюємо без запису
    reset(); live()
    FAKE.orders["l10"] = detail("l10", age_min=3)
    go()   # → confirmed_by_merchant сам
    reset(); live()
    FAKE.orders["l11"] = detail("l11")
    with orders_db.get_connection() as c:
        orders_db.insert_order(c, eo.prepare_order(FAKE.orders["l11"]))
    FAKE.orders["l11"]["statusCode"] = "confirmed_by_merchant"
    FAKE.calls.clear(); go()
    chk("6: підтверджено в кабінеті вручну → підхоплено без нашого запису", row("l11")["epicentr_state"] == "confirmed_by_merchant" and not FAKE.writes())
    # скасовано покупцем до підтвердження
    reset(); live()
    FAKE.orders["l12"] = detail("l12")
    with orders_db.get_connection() as c:
        orders_db.insert_order(c, eo.prepare_order(FAKE.orders["l12"]))
    FAKE.orders["l12"]["statusCode"] = "canceled"; FAKE.orders["l12"]["cancel"] = {"reasonCode": "order_not_actual"}
    go()
    chk("6: скасовано покупцем до підтвердження → cancelled локально, без запису", row("l12")["epicentr_state"] == "cancelled" and row("l12")["status"] == "cancelled" and not FAKE.writes())


# ---------------------------------------------------------------- 7. автоскасування
def test_autocancel():
    for gate, age, expect in ((False, 90, False), (True, 60, False), (True, 80, True)):
        reset(); live()
        if gate:
            os.environ["EPICENTR_AUTOCANCEL_OOS"] = "1"
        FAKE.orders["x1"] = detail("x1", sku="1002", age_min=age)
        go()
        cancelled = [c for c in FAKE.calls if c[0] == "change_status" and c[2] == "canceled"]
        chk(f"7: autocancel gate={gate} age={age} → {expect}", bool(cancelled) == expect)
        if expect:
            chk("7: причина product_not_available / ключ order.cancel_reason", cancelled[0][3]["reason_code"] == "product_not_available" and cancelled[0][3]["translationKey"] == "order.cancel_reason.product_not_available")
            chk("7: локально скасовано", row("x1")["status"] == "cancelled" and row("x1")["epicentr_state"] == "cancelled")
    os.environ.pop("EPICENTR_AUTOCANCEL_OOS", None)


# ---------------------------------------------------------------- 8. передоплата
def test_prepaid():
    reset(); live()
    FAKE.orders["p1"] = detail("p1", provider="easypay", pay_status="payment_waiting")
    go()
    chk("8: передоплата: наявність підтверджено, але у Toysi НЕ йде (оплата очікується)", row("p1")["epicentr_state"] == "confirmed_by_merchant" and "epicentr_p1" not in ready_ids())
    FAKE.orders["p1"]["address"]["shipment"]["paymentStatus"] = "hold_set"
    go()
    chk("8: hold_set → payment_confirmed → форвард дозволено", row("p1")["payment_confirmed"] == 1 and "epicentr_p1" in ready_ids())
    reset(); live()
    FAKE.orders["p2"] = detail("p2", provider="monobank", pay_status="payment_waiting")
    go()
    FAKE.orders["p2"]["address"]["shipment"]["paymentStatus"] = "payment_canceled"
    go()
    chk("8: оплата скасована після підтвердження → manual + алерт, не форвардиться", row("p2")["epicentr_state"] == "manual" and "epicentr_p2" not in ready_ids() and any("оплата" in t for _k, t in ALERTS))
    reset(); live()
    FAKE.orders["p3"] = detail("p3", provider="easypay", pay_status="payment_waiting")
    go()
    ALERTS.clear(); go(NOW + timedelta(minutes=eo.PAYMENT_WAIT_ALERT_MIN + 10))
    chk("8: оплата очікується > 200 хв → алерт", any("оплата карткою все ще" in t for _k, t in ALERTS))


# ---------------------------------------------------------------- 9. ТТН
def forwarded(oid, **f):
    set_row(oid, forwarded_to_toysi_at="2026-12-26T12:01:00", toysi_order_id="T1", **f)


def test_ttn():
    reset(); live()
    FAKE.orders["t1"] = detail("t1")
    go(); forwarded("t1", toysi_ttn="20400000000001")
    FAKE.calls.clear(); go()
    seq = [c[2] if c[0] == "change_status" else c[0] for c in FAKE.calls if c[0] in ("change_status", "set_shipment_number")]
    chk("9: послідовність: confirmed → PATCH ТТН", seq == ["confirmed", "set_shipment_number"])
    r = row("t1")
    chk("9: стан ttn_set, ТТН на Епіцентрі, час записано", r["epicentr_state"] == "ttn_set" and FAKE.orders["t1"]["address"]["shipment"]["number"] == "20400000000001" and r["epicentr_ttn_pushed_at"])
    FAKE.calls.clear(); go()
    chk("9: повторно нічого не пише", not FAKE.writes())
    # без ТТН
    reset(); live()
    FAKE.orders["t2"] = detail("t2"); go(); forwarded("t2"); FAKE.calls.clear(); go()
    chk("9: ТТН ще нема → без запису", not FAKE.writes())
    # погана ТТН
    reset(); live()
    FAKE.orders["t3"] = detail("t3"); go(); forwarded("t3", toysi_ttn="abc"); FAKE.calls.clear(); go()
    chk("9: ТТН неочікуваного формату → не передаємо", not FAKE.writes())
    # PATCH відхилив (телефон) → спроби, ліміт
    reset(); live()
    FAKE.orders["t4"] = detail("t4"); go(); forwarded("t4", toysi_ttn="20400000000004"); FAKE.calls.clear()
    FAKE.ttn_error = ec.EpicentrAPIError("HTTP 400 phone mismatch", status=400)
    for _ in range(eo.TTN_MAX_TRIES + 3):
        go()
    patches = [c for c in FAKE.calls if c[0] == "set_shipment_number"]
    chk(f"9: PATCH-збій → рівно {eo.TTN_MAX_TRIES} спроб і стоп", len(patches) == eo.TTN_MAX_TRIES and row("t4")["epicentr_ttn_tries"] == eo.TTN_MAX_TRIES)
    chk("9: алерт про ТТН з підказкою про телефон", any("не записалась" in t and "телефон" in t for _k, t in ALERTS))
    chk("9: стан не ttn_set", row("t4")["epicentr_state"] != "ttn_set")
    # вже та сама
    reset(); live()
    FAKE.orders["t5"] = detail("t5"); go(); forwarded("t5", toysi_ttn="20400000000005")
    FAKE.orders["t5"]["address"]["shipment"]["number"] = "20400000000005"; FAKE.calls.clear(); go()
    chk("9: на Епіцентрі вже наша ТТН → ttn_set без запису", row("t5")["epicentr_state"] == "ttn_set" and not FAKE.writes())
    # інша
    reset(); live()
    FAKE.orders["t6"] = detail("t6"); go(); forwarded("t6", toysi_ttn="20400000000006")
    FAKE.orders["t6"]["address"]["shipment"]["number"] = "20499999999999"; FAKE.calls.clear(); go()
    chk("9: там уже ІНША ТТН → manual + алерт, без запису", row("t6")["epicentr_state"] == "manual" and not FAKE.writes() and any("інша ТТН" in t for _k, t in ALERTS))
    # Укрпошта бере ukrposhta_ttn
    reset(); live()
    FAKE.orders["t7"] = detail("t7", carrier="ukrposhta"); go(); forwarded("t7", toysi_ttn="20400000000007", ukrposhta_ttn="0505000000007"); FAKE.calls.clear(); go()
    chk("9: Укрпошта → ТТН з ukrposhta_ttn", [c for c in FAKE.calls if c[0] == "set_shipment_number"][0][2] == "0505000000007" if [c for c in FAKE.calls if c[0] == "set_shipment_number"] else False)
    # dry-run: confirmed вручну, ТТН є, але ворота закриті → не пише
    reset()
    FAKE.orders["t8"] = detail("t8")
    go(); set_row("t8", epicentr_state="confirmed_by_merchant"); forwarded("t8", toysi_ttn="20400000000008"); FAKE.calls.clear(); go()
    chk("9: DRY-RUN: ТТН не пишемо", not FAKE.writes())
    # неможливо перейти у confirmed
    reset(); live()
    FAKE.orders["t9"] = detail("t9"); go(); forwarded("t9", toysi_ttn="20400000000009"); FAKE.allowed = []; FAKE.calls.clear(); go()
    chk("9: «Підтверджено» недоступне → PATCH не пробуємо, помилка записана", not FAKE.writes() and row("t9")["epicentr_ttn_tries"] == 1)


# ---------------------------------------------------------------- 10. скасування/повернення після передачі
def test_after_forward():
    reset(); live()
    FAKE.orders["c1"] = detail("c1"); go(); forwarded("c1", toysi_ttn="20400000000011")
    FAKE.orders["c1"]["statusCode"] = "canceled"; FAKE.orders["c1"]["cancel"] = {"reasonCode": "customer_changed_mind"}
    go()
    chk("10: скасовано ПІСЛЯ передачі в Toysi → алерт «скасуйте в Toysi», локально cancelled", row("c1")["status"] == "cancelled" and any("скасуйте/зупиніть у Toysi" in t for _k, t in ALERTS))
    reset(); live()
    FAKE.orders["c2"] = detail("c2"); go(); forwarded("c2", toysi_ttn="20400000000012"); go()
    FAKE.orders["c2"]["statusCode"] = "return_requested"
    go()
    chk("10: запит на повернення → алерт про Toysi, кінцевий стан, delivery_status не чіпаємо", row("c2")["epicentr_state"] == "closed" and any("повертає товар" in t for _k, t in ALERTS) and row("c2")["delivery_status"] != "cancelled")
    reset(); live()
    FAKE.orders["c3"] = detail("c3"); go(); forwarded("c3", toysi_ttn="20400000000013"); go()
    FAKE.orders["c3"]["statusCode"] = "closed"
    go()
    chk("10: «Закрито» (успіх) — НЕ скасування", row("c3")["epicentr_state"] == "closed" and row("c3")["status"] != "cancelled")
    reset(); live()
    FAKE.orders["c4"] = detail("c4", carrier="meest"); go(); FAKE.orders["c4"]["statusCode"] = "canceled"; FAKE.orders["c4"]["cancel"] = {"x": 1}; go()
    chk("10: manual-замовлення скасовано покупцем → cancelled", row("c4")["epicentr_state"] == "cancelled")


# ---------------------------------------------------------------- 11. order_router
def test_router_check():
    reset()
    o = {"platform": "epicentr", "order_id": "r1", "internal_order_id": "epicentr_r1", "platform_order_number": "N1"}
    with orders_db.get_connection() as c:
        orders_db.insert_order(c, {"order_id": "r1", "platform": "epicentr", "payment_method": "cod", "items": [{"toysi_code": "1001", "name": "x", "qty": 1, "price": 1}], "epicentr_state": "confirmed_by_merchant"})
        FAKE.orders["r1"] = detail("r1", status="confirmed_by_merchant")
        chk("11: живий статус OK → дозволено", order_router._check_epicentr_not_cancelled(c, o) is True)
        FAKE.orders["r1"]["statusCode"] = "canceled"
        chk("11: скасовано → блок + статус epicentr_cancelled_before_forward", order_router._check_epicentr_not_cancelled(c, o) is False)
        c.commit()
    chk("11: після блоку замовлення випадає з кандидатів", "epicentr_r1" not in ready_ids())
    FAKE.orders["r1"]["statusCode"] = "confirmed_by_merchant"; FAKE.fail_get.add("r1")
    with orders_db.get_connection() as c:
        chk("11: API недоступне → fail-CLOSED (форвард відкладено)", order_router._check_epicentr_not_cancelled(c, o) is False)
        FAKE.fail_get.clear(); FAKE.calls.clear()
        chk("11: інша платформа — без виклику API", order_router._check_epicentr_not_cancelled(c, {"platform": "prom"}) is True and not FAKE.calls)
        FAKE.orders["r1"]["statusCode"] = ""
        chk("11: порожній statusCode → fail-closed", order_router._check_epicentr_not_cancelled(c, o) is False)
    chk("11: Telegram-фільтр пропускає «🟠 Епіцентр …» і лишає решту як було", telegram_triage.is_epicentr_alert("🟠 Епіцентр №1: НЕ підтверджено") and not telegram_triage.is_epicentr_alert("🟠 RoyalToys site_PT-1") and not telegram_triage.is_epicentr_alert("Епіцентр"))


def main():
    for t in (test_migration, test_forward_gate, test_prepare, test_ingest, test_dry_run, test_confirm_live, test_autocancel, test_prepaid, test_ttn, test_after_forward, test_router_check):
        print(f"\n--- {t.__name__}")
        try:
            t()
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            chk(f"{t.__name__}: виняток {type(e).__name__}: {e}", False)
    print(f"\n{'ВСІ ТЕСТИ ПРОЙШЛИ' if not F else 'ПРОВАЛЕНО: ' + str(len(F))}")
    for f in F:
        print("  FAIL:", f)
    return 1 if F else 0


if __name__ == "__main__":
    sys.exit(main())
