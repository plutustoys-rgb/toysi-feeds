#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_rt_order_runner.py — конвеєр замовлень RoyalToys (20.10.2026). Офлайн (підміна зовнішніх викликів), тимчасова БД.
Інваріанти: (1) rt-замовлення НЕ потрапляють у get_orders_ready_to_forward (роутер Toysi їх не бачить, watchdog не алертить), але є в get_rt_orders_pending; delivered/returned/скасовані/sandbox/не оплачені — ні;
(2) map_items: усі rt-, є в supplier_rt.json, артикул/опт/габарити, залишок ≥ qty; змішане/нема/немає залишку → RunnerError; (3) DRY-RUN нічого не створює (ні ТТН, ні замовлення, БД не змінюється);
(4) реальний режим закритий воротами (RT_RUNNER_APPLY, NP_TTN_APPLY, RT_ORDER_SUBMIT, RT_RUNNER_SINCE; режим фіналу reserve підключено, balance — ні) — без них жодного створення ТТН; (5) ланцюг станів ttn_created → marking_ready → rt_ordered, ідемпотентний (повторний запуск не створює другу ТТН);
(6) чек не видано → ТТН не створюється; (7) трекінг НП: shipped/delivered/returned (лише за текстом), returned → алерт; (8) ПІБ і телефон отримувача передаються в RoyalToys (обов'язкові; власник 20.10)."""
import os
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ.pop("RT_AUTO_CONFIRM", None)      # брама автопідтвердження в оточенні не має впливати на старі тести
os.environ["ORDERS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "orders.db")
sys.path.insert(0, str(Path(__file__).parent))
import orders_db  # noqa: E402
import rt_order_runner as rr  # noqa: E402
import rt_cabinet  # noqa: E402
# ІЗОЛЯЦІЯ ЖУРНАЛУ АЛЕРТІВ (28.11.2026): rt_order_runner._alert → telegram_notify.send_throttled_alert ПИШЕ у reports/telegram_alerts.md і
# reports/.alert_throttle.json БОЙОВОЇ копії (AUDIT_NO_TELEGRAM глушить лише Telegram). Тричі за день це засмітило health_check хибними 🟠 (site_F1, site_Q1…).
import telegram_notify as _tn  # noqa: E402
_alert_tmp = Path(tempfile.mkdtemp())
_tn.ALERTS_LOG_FILE = _alert_tmp / "telegram_alerts.md"
_tn.ALERT_THROTTLE_FILE = _alert_tmp / ".alert_throttle.json"

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


SUP = {"rt-1": {"vendor_code": "200513", "cost": 155, "dims_cm": [10, 10, 10], "weight_kg": 0.3, "stock": 9},
       "rt-2": {"vendor_code": "300", "cost": 100, "dims_cm": [5, 5, 5], "weight_kg": None, "stock": 1},
       "rt-3": {"vendor_code": "", "cost": 100, "dims_cm": [5, 5, 5], "stock": 5},
       "rt-4": {"vendor_code": "400", "cost": 100, "dims_cm": None, "stock": 5}}


def new_order(oid, items=None, paid=1, platform="site", pm="prepaid", city="CITY", wh="5", receipt=True, status=None):
    orders_db.init_db()
    with orders_db.get_connection() as c:
        orders_db.insert_order(c, {"order_id": oid, "platform": platform, "payment_method": pm, "payment_confirmed": 0, "customer_name": "Іван Петренко", "phone": "380671112233",
                                   "email": "b@e.com", "np_branch": "Київ, Відділення №5", "np_city_ref": city, "np_warehouse_number": wh, "carrier": "nova_poshta",
                                   "items": items or [{"toysi_code": "rt-1", "name": "Бульбашки", "qty": 2, "price": 300}]})
        iid = f"{platform}_{oid}"
        c.execute("UPDATE orders SET payment_confirmed=?, checkbox_ettn_registered_at=?, status=COALESCE(?, status) WHERE internal_order_id=?", (paid, "2026-10-20T10:00:00" if receipt else None, status, iid))
        c.commit()
    return iid


def get(iid):
    with orders_db.get_connection() as c:
        return orders_db._row_to_dict(c.execute("SELECT * FROM orders WHERE internal_order_id=?", (iid,)).fetchone())


a = new_order("A1")
b = new_order("B1", items=[{"toysi_code": "100", "name": "Toysi", "qty": 1, "price": 100}])
cc = new_order("C1", paid=0)
dd = new_order("D1", status="sandbox_test")
with orders_db.get_connection() as c:
    ready = {o["internal_order_id"] for o in orders_db.get_orders_ready_to_forward(c)}
    pend = {o["internal_order_id"] for o in orders_db.get_rt_orders_pending(c)}
chk("get_orders_ready_to_forward: rt-замовлення (A1) НЕ потрапляє (роутер/watchdog їх не бачать), звичайне (B1) — так", a not in ready and b in ready)
chk("get_rt_orders_pending: лише оплачене rt (A1); не rt (B1), не оплачене (C1), sandbox (D1) — ні", pend == {a})

order = get(a)
items = rr.map_items(order, SUP)
chk("map_items: артикул, опт, габарити з supplier_rt.json, qty із замовлення", items[0]["vendor_code"] == "200513" and items[0]["cost"] == 155.0 and items[0]["qty"] == 2 and items[0]["dims_cm"] == [10, 10, 10])


def raises(items_, sup=SUP):
    try:
        rr.map_items({"items": items_}, sup)
        return False
    except rr.RunnerError:
        return True


chk("map_items: змішане / нема в файлі / залишок менший / нема артикулу / нема габаритів / порожньо → RunnerError",
    raises([{"toysi_code": "100", "qty": 1}]) and raises([{"toysi_code": "rt-99", "qty": 1}]) and raises([{"toysi_code": "rt-2", "qty": 2}]) and raises([{"toysi_code": "rt-3", "qty": 1}]) and raises([{"toysi_code": "rt-4", "qty": 1}]) and raises([]))


class Fake:
    def __init__(self, receipt_ok=True, ttn_info=None):
        self.calls = []
        self.receipt_ok = receipt_ok
        self.ttn_info = ttn_info
        self.rt_orders = []

    def tracking(self, ttn):
        self.calls.append("tracking")
        return self.ttn_info

    def ttn_dry_run(self, o):
        self.calls.append("ttn_dry")
        return {"cost": 140}

    def rt_dry_run(self, items, recipient=None):
        self.calls.append("rt_dry")
        return {"ready": True, "cart_total": 310.0, "min_order_note": ["Мінімальна…"]}

    def ensure_receipt(self, conn, o):
        self.calls.append("receipt")
        return self.receipt_ok

    def create_ttn(self, o):
        self.calls.append("create_ttn")
        return {"number": "20451500000001", "ref": "REF-1"}

    def save_marking(self, ref, path):
        self.calls.append("marking")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"%PDF-1.4 x")

    def rt_order(self, items, ttn, pdf, recipient=None):
        self.calls.append("rt_order")
        self.rt_orders.append({"items": items, "ttn": ttn, "pdf": pdf, "recipient": recipient})
        return {"submitted": True, "rt_order_ref": "RT-77"}


os.environ["RT_MARKING_DIR"] = tempfile.mkdtemp()
rr.MARKING_DIR = Path(os.environ["RT_MARKING_DIR"])
fk = Fake()
with orders_db.get_connection() as c:
    rep = rr.process_order(c, get(a), SUP, apply=False, deps=fk)
chk("DRY-RUN: чек (як було в роутері) + розрахунок ТТН; кабінет RoyalToys НЕ чіпається (спільний кошик), СТВОРЕННЯ немає, БД не змінена", fk.calls == ["receipt", "ttn_dry"] and get(a)["rt_state"] is None and not rep["problems"])
for k in ("RT_RUNNER_APPLY", "NP_TTN_APPLY", "RT_ORDER_SUBMIT"):
    os.environ.pop(k, None)
fk = Fake()
with orders_db.get_connection() as c:
    rep = rr.process_order(c, get(a), SUP, apply=True, deps=fk)
chk("apply=True без воріт → відмова з причиною, жодного створення (ні ТТН, ні кабінету), rt_error записано", fk.calls == ["receipt", "ttn_dry"] and rep["problems"] and "недоступний" in rep["problems"][0] and get(a)["rt_error"] and get(a)["rt_state"] is None)
os.environ.update({"RT_RUNNER_APPLY": "1", "NP_TTN_APPLY": "1", "RT_ORDER_SUBMIT": "1"})
ok, why = rr.apply_enabled()
chk("без RT_RUNNER_SINCE реальний режим закритий (старі замовлення, виконані вручну, не чіпаємо)", ok is False and "RT_RUNNER_SINCE" in why)
os.environ["RT_RUNNER_SINCE"] = "2026-01-01"
ok, why = rr.apply_enabled()
os.environ["RT_ORDER_MODE"] = "balance"
ok_b, why_b = rr.apply_enabled()
os.environ.pop("RT_ORDER_MODE")
chk("режим balance («З балансу» не підключено) → реальний режим закритий навіть з усіма змінними", ok_b is False and "не підключено" in why_b)
ok, why = rr.apply_enabled()
chk("усі ворота відкриті (тест) → дозволено", ok is True)
fk = Fake(receipt_ok=False)
with orders_db.get_connection() as c:
    rep = rr.process_order(c, get(a), SUP, apply=True, deps=fk)
chk("чек не видано → ТТН НЕ створюється", fk.calls == ["receipt"] and rep["problems"] and get(a)["rt_state"] is None)
fk = Fake(receipt_ok=False)
with orders_db.get_connection() as c:
    rr.process_order(c, get(a), SUP, apply=False, deps=fk)
chk("B1: у dry-run чек теж виписується (як робив роутер до PR) — інакше rt-замовлення без чека", fk.calls == ["receipt"])
fk = Fake()
with orders_db.get_connection() as c:
    rep = rr.process_order(c, get(a), SUP, apply=True, deps=fk)
st = get(a)
chk("ланцюг: чек → ТТН → наліпка → замовлення RoyalToys; стан rt_ordered, номер RT-77, ТТН збережена у toysi_ttn", fk.calls == ["receipt", "ttn_dry", "rt_dry", "create_ttn", "marking", "rt_order"] and st["rt_state"] == "rt_ordered" and st["rt_order_ref"] == "RT-77" and st["toysi_ttn"] == "20451500000001" and st["rt_ttn_ref"] == "REF-1" and Path(st["rt_marking_path"]).exists())
sent = fk.rt_orders[0]
chk("ПІБ і телефон отримувача ПЕРЕДАЮТЬСЯ в RoyalToys (обов'язкові; власник 20.10)", sent["recipient"] == ("Іван Петренко", "+380671112233"))
fk2 = Fake(ttn_info=None)
with orders_db.get_connection() as c:
    rr.process_order(c, get(a), SUP, apply=True, deps=fk2)
chk("повторний запуск ідемпотентний: ТТН/замовлення вдруге НЕ створюються (лише трекінг)", fk2.calls == ["tracking"] and get(a)["rt_state"] == "rt_ordered")
for info, want in (({"status": "Відправлення прямує", "status_code": "5", "delivered": False}, "shipped"), ({"status": "Відправлення отримано", "status_code": "9", "delivered": True}, "delivered")):
    iid = get(a)["internal_order_id"]
    with orders_db.get_connection() as c:
        rr.process_order(c, get(a), SUP, apply=True, deps=Fake(ttn_info=info))
        if want == "shipped":
            chk("трекінг: «прямує» → shipped", get(a)["rt_state"] == "shipped" and get(a)["delivery_status"] == "shipped")
        else:
            chk("трекінг: отримано → delivered, delivery_status=delivered, delivered_at проставлено", get(a)["rt_state"] == "delivered" and get(a)["delivery_status"] == "delivered")
with orders_db.get_connection() as c:
    chk("доставлене замовлення виходить із get_rt_orders_pending", a not in {o["internal_order_id"] for o in orders_db.get_rt_orders_pending(c)})
chk("_tracking_state: «створена/очікує» (1,2,3) — без змін; «Відмова одержувача» → returned; код 104/111 без тексту відмови — НЕ returned",
    rr._tracking_state({"status": "Створено", "status_code": "1", "delivered": False}) == (None, None) and rr._tracking_state({"status": "Відмова одержувача", "status_code": "103", "delivered": False}) == ("returned", "returned") and rr._tracking_state({"status": "Змінено адресу", "status_code": "104", "delivered": False}) == ("shipped", "shipped") and rr._tracking_state(None) == (None, None))
e = new_order("E1", city=None, wh=None)
with orders_db.get_connection() as c:
    rep = rr.process_order(c, get(e), SUP, apply=False, deps=Fake())
chk("нема розпізнаного відділення НП → зупинка з причиною (без дзвінків НП/RoyalToys)", rep["problems"] and "відділення" in rep["problems"][0])

# ---- 11.11: CityRef площадки не завжди валідний → довідник НП за Ref відділення ПЕРЕВАЖАЄ (інцидент eva_8-084262173 «City not found») ----
def ref_order(oid, city, wh, ref):
    iid = new_order(oid, city=city, wh=wh, platform="eva")
    with orders_db.get_connection() as c:
        c.execute("UPDATE orders SET np_ref_id=? WHERE internal_order_id=?", (ref, iid))
        c.commit()
    return iid


class FakeRef(Fake):
    def __init__(self, wh=None, boom=False):
        super().__init__()
        self.wh, self.boom, self.ref_calls, self.seen = wh, boom, [], []

    def np_warehouse_by_ref(self, ref):
        self.ref_calls.append(ref)
        if self.boom:
            raise RuntimeError("NP down")
        return self.wh

    def ttn_dry_run(self, o):
        self.seen.append((o.get("np_city_ref"), o.get("np_warehouse_number")))
        return super().ttn_dry_run(o)


fr = FakeRef(wh={"city_ref": "GOOD-CITY-GUID", "number": 303, "description": "Відділення №303"})
r1 = ref_order("R1", "EVA-BAD-CITY-ID", "999", "WH-REF-1")
with orders_db.get_connection() as c:
    rr.process_order(c, get(r1), SUP, apply=False, deps=fr)
chk("np_ref_id є → у ТТН іде city_ref/номер З ДОВІДНИКА НП (303), а не хибний city_id площадки", fr.ref_calls == ["WH-REF-1"] and fr.seen == [("GOOD-CITY-GUID", "303")])
fr = FakeRef(wh={"city_ref": "GOOD-CITY-GUID", "number": "7"})
r2 = ref_order("R2", None, None, "WH-REF-2")
with orders_db.get_connection() as c:
    rep = rr.process_order(c, get(r2), SUP, apply=False, deps=fr)
chk("площадка не дала city/номер, але дала Ref відділення → резолвиться з довідника, зупинки «відділення не визначено» нема", fr.seen == [("GOOD-CITY-GUID", "7")] and not any("відділення НП не визначено" in p for p in rep["problems"]))
fr = FakeRef(boom=True)
r3 = ref_order("R3", "PLATFORM-CITY", "5", "WH-REF-3")
with orders_db.get_connection() as c:
    rep = rr.process_order(c, get(r3), SUP, apply=False, deps=fr)
chk("довідник НП недоступний (виняток) → fail-open: лишаються дані площадки, не гірше за раніше", fr.seen == [("PLATFORM-CITY", "5")])
fr = FakeRef(wh={"city_ref": "", "number": None})
r4 = ref_order("R4", "PLATFORM-CITY", "5", "WH-REF-4")
with orders_db.get_connection() as c:
    rr.process_order(c, get(r4), SUP, apply=False, deps=fr)
chk("довідник дав неповну відповідь → лишаються дані площадки", fr.seen == [("PLATFORM-CITY", "5")])
fr = FakeRef(wh={"city_ref": "X", "number": "1"})
r5 = ref_order("R5", "PLATFORM-CITY", "5", None)
with orders_db.get_connection() as c:
    rr.process_order(c, get(r5), SUP, apply=False, deps=fr)
chk("нема np_ref_id → довідник НЕ викликається, дані площадки без змін", fr.ref_calls == [] and fr.seen == [("PLATFORM-CITY", "5")])
chk("_verified_np_destination: dict-вхід не мутується (повертається копія)", (lambda o: (rr._verified_np_destination(o, FakeRef(wh={"city_ref": "Z", "number": "9"})), o["np_city_ref"])[1] == "C")({"internal_order_id": "x", "np_ref_id": "R", "np_city_ref": "C", "np_warehouse_number": "1"}))
with orders_db.get_connection() as c:        # тестові R1–R5 не мають лишатися в черзі RT для наступних перевірок (A4 рахує всі оплачені rt-замовлення)
    c.execute("UPDATE orders SET status='sandbox_test' WHERE internal_order_id IN (?,?,?,?,?)", (r1, r2, r3, r4, r5))
    c.commit()
try:
    with orders_db.get_connection() as c:
        orders_db.set_rt_state(c, e, "bogus")
    ok2 = False
except ValueError:
    ok2 = True
chk("set_rt_state: невідомий стан/поле → ValueError", ok2)

# ---- аудит #897: A1–A5, M1, M3 ----
class DbFail(Fake):
    """create_ttn пройшов, а запис у БД після нього падає."""
    def create_ttn(self, o):
        r = super().create_ttn(o)
        real = orders_db.set_rt_state

        def boom(*a_, **k_):
            orders_db.set_rt_state = real
            raise RuntimeError("database is locked")
        orders_db.set_rt_state = boom
        return r


f1 = new_order("F1")
fk = DbFail()
with orders_db.get_connection() as c:
    r1 = rr.process_order(c, get(f1), SUP, apply=True, deps=fk)
st1 = get(f1)["rt_state"]
fk_b = Fake()
with orders_db.get_connection() as c:
    r2 = rr.process_order(c, get(f1), SUP, apply=True, deps=fk_b)
chk("A1: збій запису після create_ttn -> стан лишається ttn_creating, наступний запуск НЕ створює другу ТТН", st1 == "ttn_creating" and "create_ttn" not in fk_b.calls and r2["problems"] and "результат невідомий" in r2["problems"][0] and get(f1)["rt_state"] == "ttn_creating")
f2 = new_order("F2")
with orders_db.get_connection() as c:
    chk("A1: claim атомарний (другий claim з того ж стану — False)", orders_db.claim_rt_state(c, f2, None, "ttn_creating") is True and orders_db.claim_rt_state(c, f2, None, "ttn_creating") is False)

# ---- 29.12.2026: автоповтор створення ТТН, коли її ТОЧНО не створено (eva_8-087791343: поштомат → НП відмовила → ручне скидання) ----
class TtnFailThenOk(Fake):
    """create_ttn падає (виняток із заданим not_created_certain), другий виклик успішний."""
    def __init__(self, certain, fail_times=1):
        super().__init__()
        self.certain, self.fail_times, self.n = certain, fail_times, 0

    def create_ttn(self, o):
        self.n += 1
        if self.n <= self.fail_times:
            e = RuntimeError("НП відмовила: SeatsAmount must be 1")
            if self.certain is not None:
                e.not_created_certain = self.certain
            raise e
        return super().create_ttn(o)


tr1 = new_order("TR1")
fk_c = TtnFailThenOk(True)
with orders_db.get_connection() as c:
    rc1 = rr.process_order(c, get(tr1), SUP, apply=True, deps=fk_c)
chk("ТТН точно не створена → claim повернуто (rt_state=NULL), причина в rt_error, проблема в звіті", get(tr1)["rt_state"] is None and "відмовила" in (get(tr1)["rt_error"] or "") and rc1["problems"])
with orders_db.get_connection() as c:
    rc2 = rr.process_order(c, get(tr1), SUP, apply=True, deps=fk_c)
chk("наступний цикл сам створює ТТН і веде далі (без ручного скидання), ТТН створено рівно один раз успішно", fk_c.n == 2 and get(tr1)["toysi_ttn"] == "20451500000001" and get(tr1)["rt_state"] == "rt_ordered" and not rc2["problems"])
tr2 = new_order("TR2")
fk_d = TtnFailThenOk(False)
with orders_db.get_connection() as c:
    rr.process_order(c, get(tr2), SUP, apply=True, deps=fk_d)
fk_d2 = Fake()
with orders_db.get_connection() as c:
    rd2 = rr.process_order(c, get(tr2), SUP, apply=True, deps=fk_d2)
chk("результат невідомий (not_created_certain=False) → claim ЛИШАЄТЬСЯ, повтор НЕ створює другу ТТН", get(tr2)["rt_state"] == "ttn_creating" and "create_ttn" not in fk_d2.calls and "результат невідомий" in rd2["problems"][0])
tr3 = new_order("TR3")
fk_e = TtnFailThenOk(None)
with orders_db.get_connection() as c:
    rr.process_order(c, get(tr3), SUP, apply=True, deps=fk_e)
chk("виняток без позначки (будь-який чужий збій) → claim лишається (за замовчуванням безпечно)", get(tr3)["rt_state"] == "ttn_creating")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, tr3, "ttn_created"); c.commit()
    chk("release_rt_claim: стан уже інший → False і нічого не міняє", orders_db.release_rt_claim(c, tr3, "ttn_creating") is False and get(tr3)["rt_state"] == "ttn_created")
    try:
        orders_db.release_rt_claim(c, tr3, "rt_ordering"); _ok_rel = False
    except ValueError:
        _ok_rel = True
chk("release_rt_claim: дозволено лише ttn_creating", _ok_rel)
with orders_db.get_connection() as c:        # не лишаємо тестові в черзі
    c.execute("UPDATE orders SET status='sandbox_test' WHERE internal_order_id IN (?,?,?)", (tr1, tr2, tr3))
    c.commit()

g = new_order("G1")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET toysi_ttn='20450000000001' WHERE internal_order_id=?", (g,))
    c.commit()
    pend = {o["internal_order_id"] for o in orders_db.get_rt_orders_pending(c)}
chk("A2: замовлення з уже внесеною вручну ТТН (rt_state NULL) конвеєр не бере (не дублює відправку)", g not in pend)

h = new_order("H1")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET refund_receipt_at='2026-10-20T10:00:00' WHERE internal_order_id=?", (h,))
    c.commit()
    pend = {o["internal_order_id"] for o in orders_db.get_rt_orders_pending(c)}
chk("A3: повернене через LiqPay (чек повернення) замовлення НЕ у черзі", h not in pend)

# A4: п'ять посилок у дорозі не блокують нове замовлення
shipped_ids = [new_order(f"S{n}") for n in range(5)]
with orders_db.get_connection() as c:
    for iid_ in (a, f1, f2):
        orders_db.set_rt_state(c, iid_, "manual")
    for n, iid in enumerate(shipped_ids):
        orders_db.set_rt_state(c, iid, "shipped", toysi_ttn=f"2045000000010{n}")
    c.commit()
new1 = new_order("N1")
fk = Fake(ttn_info={"status": "Відправлення прямує", "status_code": "5", "delivered": False})
rr.MAX_ORDERS_PER_RUN = 5
rr.load_supplier = lambda path=None: SUP
reps = rr.run(apply=False, deps=fk)
chk("A4: 5 посилок у дорозі + нове замовлення -> нове оброблено (ліміт лише на дії, не на трекінг)", any(r.get("order") == new1 for r in reps) and sum(1 for r in reps if r.get("state") == "shipped") == 5)
with orders_db.get_connection() as c:
    pend = {o["internal_order_id"] for o in orders_db.get_rt_orders_pending(c)}
chk("A2: стан manual — термінальний", not ({a, f1, f2} & pend))

# A5: однакові рядки зливаються, залишок — по сумі
try:
    rr.map_items({"items": [{"toysi_code": "rt-2", "qty": 1, "price": 300}, {"toysi_code": "rt-2", "qty": 1, "price": 300}]}, SUP)
    ok5 = False
except rr.RunnerError:
    ok5 = True
m = rr.map_items({"items": [{"toysi_code": "rt-1", "qty": 1, "price": 300}, {"toysi_code": "rt-1", "qty": 2, "price": 300}]}, SUP)
chk("A5: два рядки одного rt- зливаються (qty 3), залишок по сумі (1+1 при залишку 1 -> відмова)", ok5 and len(m) == 1 and m[0]["qty"] == 3)


class RtNotReady(Fake):
    def rt_dry_run(self, items, recipient=None):
        self.calls.append("rt_dry")
        return {"ready": False, "problems": ["сума"]}


p1 = new_order("P1")
fk = RtNotReady()
with orders_db.get_connection() as c:
    rp = rr.process_order(c, get(p1), SUP, apply=True, deps=fk)
chk("A5: кабінет RoyalToys не готовий -> ТТН НЕ створюється (без ТТН-сироти), стан NULL", "create_ttn" not in fk.calls and rp["problems"] and get(p1)["rt_state"] is None)
try:
    rr.map_items({"items": [{"toysi_code": "rt-1", "qty": 1, "price": 100}]}, SUP)
    ok6 = False
except rr.RunnerError:
    ok6 = True
chk("M3: клієнт сплатив менше за поточний опт (збиток) -> відмова, ручне рішення", ok6)
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, new1, "delivered")
    c.commit()
chk("M1: delivered -> delivered_at проставлено", get(new1)["delivered_at"])

# ---- повторний аудит #897: N1–N4 ----
n1 = new_order("NN1", city=None, wh=None)
n1b = new_order("NN2", items=[{"toysi_code": "rt-99", "name": "зник", "qty": 1, "price": 300}])
n1c = new_order("NN3", items=[{"toysi_code": "rt-1", "name": "збиток", "qty": 1, "price": 100}])
for iid_ in (n1, n1b, n1c):
    fk = Fake()
    with orders_db.get_connection() as c:
        rr.process_order(c, get(iid_), SUP, apply=False, deps=fk)
    chk(f"N1: {iid_} — чек виписується ПЕРШИМ кроком навіть коли замовлення не проходить перевірки (відділення/зник/збиток)", fk.calls[:1] == ["receipt"])

# N2: ліміт кроків не лишає решту без чека
rr.MAX_ORDERS_PER_RUN = 2
with orders_db.get_connection() as c:
    for iid_ in [x["internal_order_id"] for x in orders_db.get_rt_orders_pending(c)]:
        orders_db.set_rt_state(c, iid_, "manual")
    c.commit()
many = [new_order(f"W{n}") for n in range(5)]
rcpt = []


class Rc(Fake):
    def ensure_receipt(self, conn, o):
        rcpt.append(o["internal_order_id"])
        return True


rr.run(apply=False, deps=Rc())
chk("N2: 5 нових замовлень при ліміті 2 — чек (ensure_receipt) отримали ВСІ 5", set(many) <= set(rcpt))
rr.MAX_ORDERS_PER_RUN = 5

# N3: дата-помилка закриває ворота
os.environ["RT_RUNNER_SINCE"] = "20.10.2026"
ok, why = rr.apply_enabled()
os.environ["RT_RUNNER_SINCE"] = "2026-10-21"
ok2_, _ = rr.apply_enabled()
chk("N3: RT_RUNNER_SINCE=20.10.2026 (не ISO) -> ворота закриті; 2026-10-21 -> проходить цю перевірку", ok is False and "ISO" in why and ok2_ is True)
os.environ["RT_RUNNER_SINCE"] = "2026-01-01"


# N4: відкат rt_ordering -> marking_ready лише за явною ознакою «точно не надіслано»
class RtAmbiguous(Fake):
    def rt_order(self, items, ttn, pdf, recipient=None):
        self.calls.append("rt_order")
        return {"submitted": False, "problems": ["збій"]}


class RtCertain(Fake):
    def rt_order(self, items, ttn, pdf, recipient=None):
        self.calls.append("rt_order")
        return {"submitted": False, "not_submitted_certain": True, "problems": ["баланс"]}


q1 = new_order("Q1")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, q1, "marking_ready", toysi_ttn="20451500000009", rt_ttn_ref="R9", rt_marking_path=str(rr.MARKING_DIR / "x.pdf"))
    c.commit()
with orders_db.get_connection() as c:
    rr.process_order(c, get(q1), SUP, apply=True, deps=RtAmbiguous())
chk("N4: невизначений збій після кроку -> стан ЛИШАЄТЬСЯ rt_ordering (повтор не автоматичний)", get(q1)["rt_state"] == "rt_ordering")
q2 = new_order("Q2")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, q2, "marking_ready", toysi_ttn="20451500000010", rt_ttn_ref="R10", rt_marking_path=str(rr.MARKING_DIR / "x.pdf"))
    c.commit()
with orders_db.get_connection() as c:
    rr.process_order(c, get(q2), SUP, apply=True, deps=RtCertain())
chk("N4: явне «точно не надіслано» (до кліку) -> відкат у marking_ready", get(q2)["rt_state"] == "marking_ready")

# N7: apply без дійсного SINCE — нові замовлення все одно отримують чек, замовлення посеред ланцюга дають алерт
os.environ["RT_RUNNER_SINCE"] = "20.10.2026"
n7 = new_order("N7")
rcpt7 = []


class Rc7(Fake):
    def ensure_receipt(self, conn, o):
        rcpt7.append(o["internal_order_id"])
        return True


rr.run(apply=True, deps=Rc7())
chk("N7: apply без дійсного RT_RUNNER_SINCE -> нове оплачене замовлення все одно отримує чек (і не береться в роботу)", n7 in rcpt7 and get(n7)["rt_state"] is None)
os.environ["RT_RUNNER_SINCE"] = "2026-01-01"

# ПІБ/телефон обов'язкові: некоректні → стоп ДО ТТН
bad_r = new_order("RC1")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET customer_name='Іван', phone='123' WHERE internal_order_id=?", (bad_r,))
    c.commit()
fk = Fake()
with orders_db.get_connection() as c:
    rr_bad = rr.process_order(c, get(bad_r), SUP, apply=True, deps=fk)
chk("без повного ПІБ / з поганим телефоном -> стоп ДО створення ТТН (без ТТН-сироти), RunnerError з причиною", "create_ttn" not in fk.calls and rr_bad["problems"] and "ПІБ" in rr_bad["problems"][0] and get(bad_r)["rt_state"] is None)
chk("_recipient: нормалізує телефон 0671112233 -> +380671112233", rr._recipient({"customer_name": "Іван Петренко", "phone": "0671112233"}) == ("Іван Петренко", "+380671112233"))
# OrderError, що вийшла з order_flow (до кліку: сесія/автовхід/ворота), -> «точно не відправлено», а не вічне rt_ordering
_orig = rt_cabinet.order_flow
try:
    def _boom(*a, **k):
        raise rt_cabinet.OrderError("сесія кабінету не діє")
    rt_cabinet.order_flow = _boom
    r_oe = rr._Deps().rt_order([{"vendor_code": "MK 6039", "qty": 1, "cost": 20.0}], "20451565972503", "/x.pdf", None)
finally:
    rt_cabinet.order_flow = _orig
chk("OrderError з order_flow -> not_submitted_certain=True (крок відкочується, не застрягає у rt_ordering)", r_oe.get("not_submitted_certain") is True and not r_oe.get("submitted") and r_oe["problems"] == ["сесія кабінету не діє"])
class NoSession(Fake):
    def ensure_cabinet_session(self):
        self.calls.append("ensure_session")
        raise RuntimeError("капча")


ns1 = new_order("NS1")
fk = NoSession()
with orders_db.get_connection() as c:
    rns = rr.process_order(c, get(ns1), SUP, apply=True, deps=fk)
chk("B1 (аудит #923): нове замовлення (state NULL), автовхід не вдався -> ТТН НЕ створюється, кабінет не чіпаємо, стан NULL, причина в problems",
    fk.calls.count("ensure_session") == 1 and "create_ttn" not in fk.calls and "rt_dry" not in fk.calls and get(ns1)["rt_state"] is None and any("недоступний" in x for x in rns["problems"]))
class OkSession(Fake):
    def ensure_cabinet_session(self):
        self.calls.append("ensure_session")


ns2 = new_order("NS2")
fk = OkSession()
with orders_db.get_connection() as c:
    rr.process_order(c, get(ns2), SUP, apply=True, deps=fk)
chk("B1: автовхід (або жива сесія) ок -> йде далі: ensure_session ПЕРЕД rt_dry і ТТН", fk.calls.index("ensure_session") < fk.calls.index("rt_dry") < fk.calls.index("create_ttn"))
# ---- повернення: повідомлення RoyalToys про ТТН повернення (20.10) ----
class RetFake(Fake):
    def __init__(self, info, send_ok=True):
        super().__init__()
        self.ttn_info = info
        self.send_ok = send_ok
        self.sent = []

    def notify_rt_return(self, text):
        self.sent.append(text)
        return self.send_ok


rt1 = new_order("RET1")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, rt1, "returned", rt_order_ref="RT000773594", toysi_ttn="20451565972503")
    c.commit()
fk = RetFake({"status": "Відмова одержувача", "status_code": "102", "delivered": False, "return_ttn": None})
with orders_db.get_connection() as c:
    o1 = rr.notify_returns(c, fk, True)
chk("повернення без ТТН повернення в НП: не повідомляємо RoyalToys, не позначаємо, повторимо наступного циклу", fk.sent == [] and get(rt1)["rt_return_notified_at"] is None and o1[0].get("return_notice"))
fk = RetFake({"status": "Відмова одержувача", "status_code": "102", "delivered": False, "return_ttn": "20451570000001"}, send_ok=False)
with orders_db.get_connection() as c:
    o2 = rr.notify_returns(c, fk, False)
chk("dry-run (apply=False): нічого не шлемо RoyalToys і не позначаємо", fk.sent == [] and get(rt1)["rt_return_notified_at"] is None)
with orders_db.get_connection() as c:
    o3 = rr.notify_returns(c, fk, True)
chk("apply: текст для RoyalToys з № замовлення RT і обома ТТН, без ПІБ/телефону; автонадсилання не вдалось → все одно позначено (власник отримав алерт з текстом)",
    len(fk.sent) == 1 and "RT000773594" in fk.sent[0] and "20451565972503" in fk.sent[0] and "20451570000001" in fk.sent[0] and "Петренко" not in fk.sent[0] and get(rt1)["rt_return_notified_at"] and o3[0]["sent_to_rt"] is False)
fk2 = RetFake({"status": "Відмова", "delivered": False, "return_ttn": "20451570000001"})
with orders_db.get_connection() as c:
    o4 = rr.notify_returns(c, fk2, True)
chk("повторно (вже повідомлено) — нічого не шлемо вдруге", fk2.sent == [] and o4 == [])

import nova_poshta as _np
import telegram_userbot_client as _ub
_orig_call = _np._call
try:
    _np._call = lambda m, c, p: [{"Status": "Відмова одержувача", "StatusCode": "102", "ActualDeliveryDate": "", "LastCreatedOnTheBasisNumber": "20451570000001", "LastCreatedOnTheBasisDocumentType": "CargoReturn"}]
    r_a = _np.get_tracking_status("20451565972503")
    _np._call = lambda m, c, p: [{"Status": "x", "LastCreatedOnTheBasisNumber": "20451565972503", "LastCreatedOnTheBasisDocumentType": "CargoReturn"}]
    r_b = _np.get_tracking_status("20451565972503")
    _np._call = lambda m, c, p: [{"Status": "x", "LastCreatedOnTheBasisNumber": "123", "LastCreatedOnTheBasisDocumentType": "CargoReturn"}]
    r_c = _np.get_tracking_status("20451565972503")
    _np._call = lambda m, c, p: [{"Status": "Відмова", "LastCreatedOnTheBasisNumber": "20451570000009", "LastCreatedOnTheBasisDocumentType": "Redirecting"}]
    r_e = _np.get_tracking_status("20451565972503")
    r_c = _np.get_tracking_status("20451565972503")
    _np._call = lambda m, c, p: [{"Status": "x"}]
    r_d = _np.get_tracking_status("20451565972503")
finally:
    _np._call = _orig_call
chk("get_tracking_status.return_ttn: 14 цифр + тип документа «повернення», не збігається з вихідною -> береться; збіг із вихідною / не 14 цифр / нема / інший тип (переадресація) -> None (based_* для діагностики)", r_a["return_ttn"] == "20451570000001" and r_b["return_ttn"] is None and r_c["return_ttn"] is None and r_d["return_ttn"] is None
    and r_e["return_ttn"] is None and r_e["based_ttn"] == "20451570000009" and r_e["based_type"] == "Redirecting")
os.environ.pop("TELEGRAM_USERBOT_RT_TARGET", None)
try:
    _ub.send_rt_notice("текст")
    ub_ok = False
except _ub.UserbotError:
    ub_ok = True
class _WarmFake:
    def __init__(self):
        self.calls = []

    def get_dialogs(self, limit=0):
        self.calls.append("dialogs")

    def send_message(self, tgt, text):
        self.calls.append(("send", tgt))


_wf = _WarmFake()
_ub._send_warm(_wf, 793520924, "т")
_wf2 = _WarmFake()
_ub._send_warm(_wf2, "@someone", "т")
chk("send_rt_notice: числовий id → спершу get_dialogs (прогрів кешу сутностей), потім відправка; @username — без прогріву", _wf.calls == ["dialogs", ("send", 793520924)] and _wf2.calls == [("send", "@someone")])
chk("send_rt_notice без TELEGRAM_USERBOT_RT_TARGET -> UserbotError, нічого не йде", ub_ok)
# аудит #927: notify_returns викликається з run() навіть коли інших замовлень «у роботі» немає
rt2 = new_order("RET2")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, rt2, "returned", rt_order_ref="RT000773595", toysi_ttn="20451565972999")
    c.commit()
fk3 = RetFake({"status": "Відмова", "delivered": False, "return_ttn": "20451570000002"})
os.environ.pop("RT_RETURN_NOTICE", None)
rr.run(apply=True, deps=fk3)
chk("RT_RETURN_NOTICE не задано (власник: «повернення поки не треба») -> run() повідомлення про повернення НЕ шле й не позначає", fk3.sent == [] and get(rt2)["rt_return_notified_at"] is None)
os.environ["RT_RETURN_NOTICE"] = "1"
rr.run(apply=True, deps=fk3)
os.environ.pop("RT_RETURN_NOTICE", None)
chk("run(): returned-замовлення без жодного іншого в роботі — повідомлення RoyalToys усе одно надіслано й позначено", any("RT000773595" in t for t in fk3.sent) and get(rt2)["rt_return_notified_at"])
# ---- автопідтвердження «З балансу» (рішення власника 20.10) ----
class AC(Fake):
    def __init__(self, conf):
        super().__init__()
        self.conf = list(conf)
        self.conf_calls = []

    def rt_order(self, items, ttn, pdf, recipient=None):
        self.calls.append("rt_order")
        return {"submitted": True, "rt_order_ref": "RT000900001", "total_on_checkout": 618.0}

    def rt_confirm(self, rt_ref, total):
        self.conf_calls.append((rt_ref, total))
        return self.conf.pop(0)


def _with_gate(val):
    if val is None:
        os.environ.pop("RT_AUTO_CONFIRM", None)
    else:
        os.environ["RT_AUTO_CONFIRM"] = val


_with_gate(None)
ac0 = new_order("AC0")
fk = AC([])
with orders_db.get_connection() as c:
    rr.process_order(c, get(ac0), SUP, apply=True, deps=fk)
chk("авто-брама RT_AUTO_CONFIRM вимкнена: резерв створено, підтвердження НЕ пробується (як було), rt_total збережено", fk.conf_calls == [] and get(ac0)["rt_state"] == "rt_ordered" and get(ac0)["rt_confirmed_at"] is None and get(ac0)["rt_total"] == 618.0)
_with_gate("1")
ac1 = new_order("AC1")
fk = AC([{"confirmed": True, "balance_before": 1000.0, "balance_after": 1000.0}])
with orders_db.get_connection() as c:
    rep1 = rr.process_order(c, get(ac1), SUP, apply=True, deps=fk)
chk("авто-брама увімкнена: після резерву одразу «З балансу» з номером RT і збереженою сумою; rt_confirmed_at проставлено", fk.conf_calls == [("RT000900001", 618.0)] and get(ac1)["rt_confirmed_at"] and not rep1["problems"])
fk = AC([])
with orders_db.get_connection() as c:
    rr.process_order(c, get(ac1), SUP, apply=True, deps=fk)
chk("уже підтверджене (rt_confirmed_at) — повторно не підтверджуємо", fk.conf_calls == [])
ac2 = new_order("AC2")
fk = AC([{"confirmed": False, "low_balance": True, "problems": ["недостатньо балансу: доступно 10, потрібно 618"]}])
with orders_db.get_connection() as c:
    rep2 = rr.process_order(c, get(ac2), SUP, apply=True, deps=fk)
chk("мало балансу: резерв лишається rt_ordered, НЕ позначено підтвердженим, без problems (алерт «поповніть»)", get(ac2)["rt_state"] == "rt_ordered" and get(ac2)["rt_confirmed_at"] is None and not rep2["problems"])
fk = AC([{"confirmed": True, "balance_before": 1000.0, "balance_after": 1000.0}])
with orders_db.get_connection() as c:
    rr.process_order(c, get(ac2), SUP, apply=True, deps=fk)
chk("після поповнення наступний цикл (rt_ordered) підтверджує сам", fk.conf_calls == [("RT000900001", 618.0)] and get(ac2)["rt_confirmed_at"])
chk("12.11: після підтвердження застарілий rt_error («недостатньо балансу») очищено — панель не показує хибну зупинку", get(ac2)["rt_error"] in (None, ""))
ac2b = new_order("AC2B")
fk = AC([{"confirmed": False, "low_balance": True, "problems": ["недостатньо балансу: доступно 10, потрібно 618"]}])
with orders_db.get_connection() as c:
    rr.process_order(c, get(ac2b), SUP, apply=True, deps=fk)
chk("12.11: мало балансу → rt_error у БД («недостатньо балансу RoyalToys … поповніть») — бачить панель без Telegram; стан лишається rt_ordered", "недостатньо балансу RoyalToys" in (get(ac2b)["rt_error"] or "") and "поповніть" in get(ac2b)["rt_error"] and get(ac2b)["rt_state"] == "rt_ordered" and not get(ac2b)["rt_confirmed_at"])
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET status='sandbox_test' WHERE internal_order_id=?", (ac2b,))
    c.commit()
ac3 = new_order("AC3")
fk = AC([{"confirmed": False, "already": True, "problems": ["статус не «Очікує оплати»"]}])
with orders_db.get_connection() as c:
    rr.process_order(c, get(ac3), SUP, apply=True, deps=fk)
chk("уже підтверджено вручну (status already) — позначаємо без повторного кліку", get(ac3)["rt_confirmed_at"] and len(fk.conf_calls) == 1)
ac4 = new_order("AC4")
fk = AC([{"confirmed": False, "cancelled": True, "problems": ["скасоване"]}])
with orders_db.get_connection() as c:
    rep4 = rr.process_order(c, get(ac4), SUP, apply=True, deps=fk)
chk("скасовано в кабінеті — стан manual, не підтверджено", get(ac4)["rt_state"] == "manual" and get(ac4)["rt_confirmed_at"] is None)
ac5 = new_order("AC5")
class ACboom(AC):
    def rt_confirm(self, rt_ref, total):
        raise RuntimeError("x")
fk = ACboom([])
with orders_db.get_connection() as c:
    rep5 = rr.process_order(c, get(ac5), SUP, apply=True, deps=fk)
chk("збій підтвердження після створеного резерву: стан rt_ordered лишається (резерв є), problems з поясненням, наступний цикл повторить", get(ac5)["rt_state"] == "rt_ordered" and any("збій" in x for x in rep5["problems"]))
_with_gate(None)
# аудит #929: у гілці rt_ordered — cancelled -> manual БЕЗ трекінгу/confirm_fail; unknown_status не підтверджує; «ttn-…» без номера RT -> ручна звірка
_with_gate("1")
ac6 = new_order("AC6")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, ac6, "rt_ordered", rt_order_ref="RT000900006", toysi_ttn="20451500000006")
    c.commit()
fk = AC([{"confirmed": False, "cancelled": True, "problems": ["скасоване"]}])
fk.ttn_info = {"status": "Відправлення прямує", "status_code": "5", "delivered": False}
with orders_db.get_connection() as c:
    rep6 = rr.process_order(c, get(ac6), SUP, apply=True, deps=fk)
chk("rt_ordered + скасовано в кабінеті: manual, трекінг НП НЕ перезаписує стан, без хибного «повторимо»", get(ac6)["rt_state"] == "manual" and "tracking" not in fk.calls and not rep6["problems"])
ac7 = new_order("AC7")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, ac7, "rt_ordered", rt_order_ref="RT000900007", toysi_ttn="20451500000007")
    c.commit()
fk = AC([{"confirmed": False, "unknown_status": True, "problems": ["невідомий"]}])
with orders_db.get_connection() as c:
    rep7 = rr.process_order(c, get(ac7), SUP, apply=True, deps=fk)
chk("невідомий статус у кабінеті: НЕ позначено підтвердженим, problems/rt_error, стан rt_ordered", get(ac7)["rt_confirmed_at"] is None and get(ac7)["rt_state"] == "rt_ordered" and rep7["problems"])
# 03.12.2026: «Новий»/«В обробці» після резерву = очікування менеджера RT, а НЕ збій (юніт не падає, без алерту «звірте вручну»); не підтверджуємо; старше доби або інший невідомий статус — як раніше (проблема)
import io as _io_w
import contextlib as _cl_w
def _wait_case(tag, block, age_h):
    iid = new_order(tag)
    with orders_db.get_connection() as c:
        orders_db.set_rt_state(c, iid, "rt_ordered", rt_order_ref="RT000800" + tag[-3:], toysi_ttn="20451500000" + tag[-3:])
        c.execute("UPDATE orders SET created_at=? WHERE internal_order_id=?", ((__import__("datetime").datetime.now() - __import__("datetime").timedelta(hours=age_h)).isoformat(timespec="seconds"), iid))
        c.commit()
    f = AC([{"confirmed": False, "unknown_status": True, "status_block": block.replace("REF", "RT000800" + tag[-3:]), "problems": ["невідомий"]}])
    with orders_db.get_connection() as c:
        r = rr.process_order(c, get(iid), SUP, apply=True, deps=f)
    return r, get(iid)
w1, o1 = _wait_case("WT101", "REF 2 шт. Сума замовлення: 169,02 грн Новий", 1)
chk("статус «Новий» (замовлення 1 год): очікування — problems порожні, rt_error не ставиться, не підтверджено, є запис про очікування", not w1["problems"] and not o1["rt_error"] and o1["rt_confirmed_at"] is None and any("чекаємо" in a for a in w1["actions"]))
w2, o2 = _wait_case("WT102", "REF 2 шт. Сума замовлення: 169,02 грн В обробці", 2)
chk("статус «В обробці» (2 год): теж очікування без problems", not w2["problems"] and o2["rt_confirmed_at"] is None)
w3, o3 = _wait_case("WT103", "REF 2 шт. Сума замовлення: 169,02 грн Новий", 30)
chk("«Новий» вже 30 год: очікування закінчилось — problems як раніше (збій, не мовчимо)", bool(w3["problems"]) and o3["rt_confirmed_at"] is None)
w4, o4 = _wait_case("WT104", "REF 2 шт. Сума замовлення: 169,02 грн Повернення", 1)
chk("інший невідомий статус («Повернення») навіть для свіжого замовлення: problems як раніше", bool(w4["problems"]))
w5, o5 = _wait_case("WT105", "", 1)
chk("порожній status_block (нічого не знаємо): problems як раніше", bool(w5["problems"]))
w6, o6 = _wait_case("WT106", "REF 2 шт. Сума замовлення: 169,02 грн Новий", 23.9)
chk("«Новий» 23,9 год: ще очікування", not w6["problems"])
w7, o7 = _wait_case("WT107", "REF 2 шт. Сума замовлення: 169,02 грн Новий", 24.1)
chk("«Новий» 24,1 год: очікування закінчилось — problems", bool(w7["problems"]))
w8, o8 = _wait_case("WT108", "REF 2 шт. Сума замовлення: 169,02 грн Новий", -5)
chk("created_at у майбутньому (битий запис): не чекаємо вічно — problems як раніше", bool(w8["problems"]))
# 23.12.2026: ескалація «застрягло в Новий» (реальний випадок 23.12: товар віддаленого складу, резерв неможливий, 3 год мовчання). Поріг RT_WAIT_ESCALATE_MIN (90 хв від оформлення в RT) — не підтверджує і не дає problems, лише 🟠 rt_stuck_new.
_esc = []
_orig_alert_w = rr._alert
rr._alert = lambda oid, key, text, cooldown=0: _esc.append((oid, key, cooldown))
def _esc_case(tag, block, wait_min):
    iid = new_order(tag)
    with orders_db.get_connection() as c:
        orders_db.set_rt_state(c, iid, "rt_ordered", rt_order_ref="RT000800" + tag[-3:], toysi_ttn="20451500000" + tag[-3:])
        c.execute("UPDATE orders SET rt_updated_at=? WHERE internal_order_id=?", ((__import__("datetime").datetime.now() - __import__("datetime").timedelta(minutes=wait_min)).isoformat(timespec="seconds"), iid))
        c.commit()
    f = AC([{"confirmed": False, "unknown_status": True, "status_block": block.replace("REF", "RT000800" + tag[-3:]), "problems": ["невідомий"]}])
    with orders_db.get_connection() as c:
        r = rr.process_order(c, get(iid), SUP, apply=True, deps=f)
    return iid, r, get(iid)
_esc.clear()
e1, er1, eo1 = _esc_case("WT109", "REF 1 шт. Сума замовлення: 1602,00 грн Новий", 60)
chk("«Новий» 60 хв: ще очікування, rt_stuck_new НЕ шлемо", not any(k == "rt_stuck_new" for _, k, _c in _esc) and not er1["problems"])
_esc.clear()
e2, er2, eo2 = _esc_case("WT110", "REF 1 шт. Сума замовлення: 1602,00 грн Новий", 89)
chk("«Новий» 89 хв: межа не досягнута — алерту нема", not any(k == "rt_stuck_new" for _, k, _c in _esc))
_esc.clear()
e3, er3, eo3 = _esc_case("WT111", "REF 1 шт. Сума замовлення: 1602,00 грн Новий", 95)
chk("«Новий» 95 хв: 🟠 rt_stuck_new для цього замовлення з повтором раз на 12 год, НЕ підтверджено, problems порожні, є запис в actions",
    [(o, k, c) for o, k, c in _esc if k == "rt_stuck_new"] == [(e3, "rt_stuck_new", rr.RT_WAIT_ESCALATE_COOLDOWN)] and eo3["rt_confirmed_at"] is None and not er3["problems"] and any("rt_stuck_new" in a for a in er3["actions"]))
_esc.clear()
e4, er4, eo4 = _esc_case("WT112", "REF 1 шт. Сума замовлення: 1602,00 грн В обробці", 130)
chk("«В обробці» 130 хв: теж ескалація", any(k == "rt_stuck_new" for _, k, _c in _esc))
_esc.clear()
chk("_rt_wait_minutes: rt_updated_at має перевагу над created_at; бите/майбутнє значення → None",
    abs(rr._rt_wait_minutes({"rt_updated_at": "2026-12-23T11:40:46", "created_at": "2026-12-23T10:54:34"}, now=__import__("datetime").datetime(2026, 12, 23, 14, 40, 46)) - 180) < 0.01
    and rr._rt_wait_minutes({"rt_updated_at": "", "created_at": "2026-12-23T10:54:34"}, now=__import__("datetime").datetime(2026, 12, 23, 11, 54, 34)) == 60
    and rr._rt_wait_minutes({"rt_updated_at": "2026-12-23T15:00:00"}, now=__import__("datetime").datetime(2026, 12, 23, 14, 0, 0)) is None
    and rr._rt_wait_minutes({}) is None)
# аудит #2968: health_check показує як 🟠 лише категорію error (класифікація за заголовком алерту) — текст має бути «error», інакше Код не побачить його в brief
_txt_cap = []
rr._alert = lambda oid, key, text, cooldown=0: _txt_cap.append(text)
_esc_case("WT113", "REF 1 шт. Сума замовлення: 1602,00 грн Новий", 100)
import telegram_digest as _td_esc
chk("текст алерту rt_stuck_new класифікується як «error» (потрапляє в health_check як 🟠)", bool(_txt_cap) and _td_esc._classify("🟠 RoyalToys eva_X: " + _txt_cap[0]) == "error")
rr._alert = _orig_alert_w
ac8 = new_order("AC8")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, ac8, "rt_ordered", rt_order_ref="ttn-20451500000008", toysi_ttn="20451500000008")
    c.commit()
fk = AC([])
with orders_db.get_connection() as c:
    rr.process_order(c, get(ac8), SUP, apply=True, deps=fk)
chk("rt_order_ref без номера RT («ttn-…») -> автопідтвердження не пробується (ручна звірка), не падає", fk.conf_calls == [] and get(ac8)["rt_confirmed_at"] is None)
ac9 = new_order("AC9")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, ac9, "rt_ordered", rt_order_ref="RT000900009", toysi_ttn="20451500000009")
    c.commit()
fk = AC([])
with orders_db.get_connection() as c:
    rr.process_order(c, get(ac9), SUP, apply=False, deps=fk)
chk("dry-run (apply=False) при ввімкненій брамі: підтвердження недосяжне", fk.conf_calls == [])
_with_gate(None)
# 21.10: одиничний таймаут НП у трекінгу не має слати власнику «конвеєр зупинено»
class TrackBoom(Fake):
    def tracking(self, ttn):
        raise nova_poshta_mod.NovaPoshtaAPIError("Read timed out")


import nova_poshta as nova_poshta_mod
tb = new_order("TB1")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, tb, "rt_ordered", rt_order_ref="RT000900099", toysi_ttn="20451500000099")
    c.commit()
fk = TrackBoom()
with orders_db.get_connection() as c:
    rtb = rr.process_order(c, get(tb), SUP, apply=True, deps=fk)
chk("таймаут НП у трекінгу rt_ordered: без problems/алерту/rt_error, стан не змінено, повтор наступного циклу", not rtb["problems"] and get(tb)["rt_state"] == "rt_ordered" and not get(tb)["rt_error"] and any("недоступний" in a for a in rtb["actions"]))
# ---- ланцюжок EVA→RoyalToys (21.10): платформа eva у конвеєрі RT ----
class EvaFake(Fake):
    def __init__(self, precheck=True, cancelled_live=False):
        super().__init__()
        self.precheck = precheck
        self.cancelled_live = cancelled_live
        self.pushed = []

    def eva_precheck(self, conn, o):
        self.calls.append("eva_precheck")
        return self.precheck

    def eva_accept_and_push_ttn(self, conn, o, ttn):
        self.calls.append("eva_push")
        self.pushed.append(ttn)
        return True

    def eva_cancelled_live(self, o):
        return self.cancelled_live


_alerts = []
_orig_alert = rr._alert
rr._alert = lambda oid, key, text, cooldown=0: _alerts.append((oid, key))
ev1 = new_order("E1", platform="eva")
with orders_db.get_connection() as c:
    pend_ids = {o["internal_order_id"] for o in orders_db.get_rt_orders_pending(c)}
chk("get_rt_orders_pending: передплачене EVA-замовлення з rt-позицією потрапляє в чергу", ev1 in pend_ids)
fk = EvaFake()
with orders_db.get_connection() as c:
    rev1 = rr.process_order(c, get(ev1), SUP, apply=True, deps=fk)
chk("EVA: передперевірка скасування ДО чека/ТТН; після резерву ТТН передано в EVA (11→12) з нашою ТТН; стан rt_ordered",
    fk.calls.index("eva_precheck") < fk.calls.index("receipt") < fk.calls.index("create_ttn") and fk.pushed == ["20451500000001"] and get(ev1)["rt_state"] == "rt_ordered" and not rev1["problems"])
ev2 = new_order("E2", platform="eva")
fk = EvaFake(precheck=False)
with orders_db.get_connection() as c:
    rev2 = rr.process_order(c, get(ev2), SUP, apply=True, deps=fk)
chk("EVA: скасовано покупцем до оформлення -> ні чека, ні ТТН, стан NULL, причина в problems", "receipt" not in fk.calls and "create_ttn" not in fk.calls and get(ev2)["rt_state"] is None and rev2["problems"])
ev3 = new_order("E3", platform="eva")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, ev3, "rt_ordered", rt_order_ref="RT000900031", toysi_ttn="20451500000031")
    c.commit()
_alerts.clear()
fk = EvaFake(cancelled_live=True)
with orders_db.get_connection() as c:
    rr.process_order(c, get(ev3), SUP, apply=True, deps=fk)
chk("EVA rt_ordered: скасовано покупцем ПІСЛЯ оформлення -> 🟠 алерт eva_cancelled і БЕЗ ретраю ТТН у EVA (спершу скасування)", fk.pushed == [] and any(k == "eva_cancelled" for _, k in _alerts))
ev3b = new_order("E3B", platform="eva")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, ev3b, "rt_ordered", rt_order_ref="RT000900032", toysi_ttn="20451500000032")
    c.commit()
fk = EvaFake()
with orders_db.get_connection() as c:
    rr.process_order(c, get(ev3b), SUP, apply=True, deps=fk)
chk("EVA rt_ordered (автопідтвердження вимкнено): ТТН у EVA ще не передано -> ретрай 11→12", fk.pushed == ["20451500000032"])
ev4 = new_order("E4", platform="eva", pm="cod")
with orders_db.get_connection() as c:
    pend2 = {o["internal_order_id"] for o in orders_db.get_rt_orders_pending(c)}
    cods = {o["internal_order_id"] for o in orders_db.get_rt_cod_orders(c)}
chk("EVA + накладений платіж + rt-позиція: НЕ в черзі конвеєра, але видно get_rt_cod_orders (алерт, не мовчимо)", ev4 not in pend2 and ev4 in cods)
_alerts.clear()
rr.run(apply=True, deps=EvaFake())
chk("run(): для COD-замовлення з rt-позицією іде алерт rt_cod", any(oid == ev4 and k == "rt_cod" for oid, k in _alerts))
ev5 = new_order("E5", platform="eva")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET status='eva_cancelled_before_forward' WHERE internal_order_id=?", (ev5,))
    c.commit()
    pend3 = {o["internal_order_id"] for o in orders_db.get_rt_orders_pending(c)}
chk("EVA зі статусом eva_cancelled_before_forward виключено з черги", ev5 not in pend3)
# — аудит #938: блокери ДО чека (змішаний кошик, не-НП перевізник), 12 лише ПІСЛЯ підтвердження (автопідтвердження), 11 одразу —
class EvaFake2(EvaFake):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.accepted = []

    def eva_accept(self, o):
        self.calls.append("eva_accept")
        self.accepted.append(o["internal_order_id"])

    def rt_confirm(self, rt_ref, total):
        self.calls.append("rt_confirm")
        return {"confirmed": True, "balance_before": 1000.0, "balance_after": 1000.0}

    def rt_order(self, items, ttn, pdf, recipient=None):
        self.calls.append("rt_order")
        return {"submitted": True, "rt_order_ref": "RT000900040", "total_on_checkout": 100.0}


_alerts.clear()
evm = new_order("EMX", platform="eva", items=[{"toysi_code": "rt-1", "name": "a", "qty": 1, "price": 300}, {"toysi_code": "100", "name": "toysi", "qty": 1, "price": 100}])
fk = EvaFake2()
with orders_db.get_connection() as c:
    rem = rr.process_order(c, get(evm), SUP, apply=True, deps=fk)
chk("EVA змішаний кошик (rt- + Toysi): ЧЕК НЕ видається, ТТН нема, алерт eva_mixed (Toysi-частину ніхто не форвардить)", "receipt" not in fk.calls and "create_ttn" not in fk.calls and any(k == "eva_mixed" for _, k in _alerts) and rem["problems"])
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET carrier='ukrposhta' WHERE internal_order_id=?", (new_order("EUP", platform="eva"),))
    c.commit()
evu = "eva_EUP"
fk = EvaFake2()
_alerts.clear()
with orders_db.get_connection() as c:
    rr.process_order(c, get(evu), SUP, apply=True, deps=fk)
chk("EVA з перевізником не НП (ukrposhta): ЧЕК НЕ видається, ТТН НП не створюється, алерт eva_carrier", "receipt" not in fk.calls and "create_ttn" not in fk.calls and any(k == "eva_carrier" for _, k in _alerts))
_with_gate("1")
eva_ok = new_order("EOK", platform="eva")
fk = EvaFake2()
with orders_db.get_connection() as c:
    rr.process_order(c, get(eva_ok), SUP, apply=True, deps=fk)
chk("автопідтвердження ввімкнено: після резерву спершу «З балансу», ТІЛЬКИ ПОТІМ 12 з ТТН у EVA", fk.calls.index("rt_confirm") < fk.calls.index("eva_push") and fk.pushed == ["20451500000001"])
class EvaLow(EvaFake2):
    def rt_confirm(self, rt_ref, total):
        self.calls.append("rt_confirm")
        return {"confirmed": False, "low_balance": True, "problems": ["мало"]}
eva_low = new_order("ELO", platform="eva")
fk = EvaLow()
with orders_db.get_connection() as c:
    rr.process_order(c, get(eva_low), SUP, apply=True, deps=fk)
chk("мало балансу: ТТН у EVA НЕ передається (посилка не йде), але 11 «підтверджене продавцем» виставлено одразу", fk.pushed == [] and fk.accepted == [eva_low])
_with_gate(None)
# — аудит #938 (повторний): B1 звичайні EVA-замовлення НЕ отримують чек у route_order; B2 «reserved» лише без автопідтвердження; N1 скасоване покупцем не підтверджується з балансу
import order_router as _orr
import checkbox_client as _cbc
_cc = []
_orig_cr2 = _cbc.create_receipt
_cbc.create_receipt = lambda **kw: (_cc.append(kw.get("payment_type")) or {"id": "r-x"})
try:
    ev_plain = new_order("EPL", platform="eva", receipt=False)
    with orders_db.get_connection() as c:
        okd = _orr._ensure_site_prepaid_receipt(c, get(ev_plain))
    n_default = len(_cc)
    with orders_db.get_connection() as c:
        oki = _orr._ensure_site_prepaid_receipt(c, get(ev_plain), include_eva=True)
finally:
    _cbc.create_receipt = _orig_cr2
chk("B1: _ensure_site_prepaid_receipt за замовчуванням для EVA нічого не видає (route_order/звичайний EVA-потік не змінено); лише include_eva=True (конвеєр RT) видає чек", okd is True and n_default == 0 and oki is True and len(_cc) == 1)
_with_gate("1")
_alerts.clear()
st1 = new_order("ST1")
fk = EvaFake2()
with orders_db.get_connection() as c:
    rr.process_order(c, get(st1), SUP, apply=True, deps=fk)
chk("B2: сайт + автопідтвердження ввімкнено → хибного алерту «reserved» НЕМАЄ", not any(k == "reserved" for _, k in _alerts))
_with_gate(None)
_alerts.clear()
st2 = new_order("ST2")
with orders_db.get_connection() as c:
    rr.process_order(c, get(st2), SUP, apply=True, deps=EvaFake2() if False else Fake())
st3 = new_order("ST3", platform="eva")
with orders_db.get_connection() as c:
    rr.process_order(c, get(st3), SUP, apply=True, deps=EvaFake2())
chk("B2: автопідтвердження вимкнено → «reserved» іде і для сайту, і для EVA (власник має підтвердити вручну)", sum(1 for _, k in _alerts if k == "reserved") == 2)
_with_gate("1")
ev7 = new_order("E7", platform="eva")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, ev7, "rt_ordered", rt_order_ref="RT000900071", toysi_ttn="20451500000071")
    c.commit()
fk = EvaFake2(cancelled_live=True)
with orders_db.get_connection() as c:
    rr.process_order(c, get(ev7), SUP, apply=True, deps=fk)
chk("N1: EVA скасовано покупцем після резерву → «З балансу» НЕ виконується, ТТН у EVA не передається", "rt_confirm" not in fk.calls and fk.pushed == [])
_with_gate(None)
rr._alert = _orig_alert
# реальний Deps.ensure_receipt для EVA: той самий безпечний шлях, що й сайт (claim + прапорець), чек CASHLESS ОДИН раз
import checkbox_client as _cbc
_calls_r = []
_orig_cr = _cbc.create_receipt


def _fake_create(**kw):
    _calls_r.append((kw.get("payment_type"), kw.get("footer"), kw.get("total_amount")))
    return {"id": "rcpt-eva-1"}


_cbc.create_receipt = _fake_create
try:
    ev6 = new_order("E6", platform="eva", receipt=False)
    d_real = rr._Deps()
    with orders_db.get_connection() as c:
        r1_ = d_real.ensure_receipt(c, get(ev6))
    with orders_db.get_connection() as c:
        r2_ = d_real.ensure_receipt(c, get(ev6))
finally:
    _cbc.create_receipt = _orig_cr
chk("Deps.ensure_receipt для EVA: чек CASHLESS ОДИН раз (footer «EVA замовлення …», сума = позиції), повторний виклик — прапорець; результат True",
    r1_ is True and r2_ is True and len(_calls_r) == 1 and _calls_r[0][0] == "CASHLESS" and "EVA замовлення E6" in _calls_r[0][1] and _calls_r[0][2] == 600.0)

# --- статус з кабінету RT (read-only) для тексту клієнту: refresh_cabinet_statuses ---
class CabFake(Fake):
    def __init__(self, got=None, boom=False):
        super().__init__()
        self.got = got or {}
        self.boom = boom
        self.asked = []

    def cabinet_statuses(self, refs):
        self.asked.append(list(refs))
        if self.boom:
            raise RuntimeError("сесія не прийнята")
        return self.got


def _mk_cab(oid, ref, state="rt_ordered"):
    iid = new_order(oid)
    with orders_db.get_connection() as c:
        orders_db.set_rt_state(c, iid, state, rt_order_ref=ref, toysi_ttn="20451565972503")
        c.commit()
    return iid


cb1 = _mk_cab("CB1", "RT000900001")
cb2 = _mk_cab("CB2", "RT000900002")
cb3 = _mk_cab("CB3", "RT000900003", state="shipped")        # shipped: НП — джерело, кабінет не питаємо
_alerts.clear()
rr._alert = lambda oid, key, text, cooldown=0: _alerts.append((oid, key))      # попередня підміна вже знята (рядок вище) — ставимо знову на цей блок
with orders_db.get_connection() as c:
    _pend = [o for o in orders_db.get_rt_orders_pending(c) if o["internal_order_id"] in (cb1, cb2, cb3)]
    _fk = CabFake({"RT000900001": "Зібраний", "RT000900002": "Відмінено"})
    _n = rr.refresh_cabinet_statuses(c, _fk, _pend)
chk("refresh_cabinet_statuses: питає кабінет ОДИН раз і лише про rt_ordered (CB1, CB2; shipped CB3 — ні)", len(_fk.asked) == 1 and set(_fk.asked[0]) == {"RT000900001", "RT000900002"})
chk("refresh_cabinet_statuses: статус збережено (Зібраний / Відмінено), змінено 2", get(cb1)["rt_cabinet_status"] == "Зібраний" and get(cb2)["rt_cabinet_status"] == "Відмінено" and _n == 2 and get(cb3).get("rt_cabinet_status") is None)
chk("refresh_cabinet_statuses: «Відмінено» після підтвердження → алерт rt_cancelled_live для CB2 (і лише для нього)", (cb2, "rt_cancelled_live") in _alerts and not any(o == cb1 for o, k in _alerts))
_t0 = get(cb1)["rt_updated_at"]
with orders_db.get_connection() as c:
    _n2 = rr.refresh_cabinet_statuses(c, CabFake({"RT000900001": "Зібраний", "RT000900002": "Відмінено"}), [o for o in orders_db.get_rt_orders_pending(c) if o["internal_order_id"] in (cb1, cb2, cb3)])
chk("повторне читання без змін → 0 змін; rt_updated_at НЕ змінюється (інакше «застрягло» ніколи не спрацює)", _n2 == 0 and get(cb1)["rt_updated_at"] == _t0)
with orders_db.get_connection() as c:
    _n3 = rr.refresh_cabinet_statuses(c, CabFake({"RT000900001": None}), orders_db.get_rt_orders_pending(c))
chk("не знайдено/невідомий підпис (None) → попереднє значення НЕ стирається", _n3 == 0 and get(cb1)["rt_cabinet_status"] == "Зібраний")
with orders_db.get_connection() as c:
    _n4 = rr.refresh_cabinet_statuses(c, CabFake(boom=True), orders_db.get_rt_orders_pending(c))
chk("збій читання кабінету (сесія/мережа) → без винятку, без алерту, статуси як були", _n4 == 0 and get(cb1)["rt_cabinet_status"] == "Зібраний")
with orders_db.get_connection() as c:
    _n5 = rr.refresh_cabinet_statuses(c, Fake(), orders_db.get_rt_orders_pending(c))
chk("deps без cabinet_statuses (старі підміни) → 0, нічого не ламається", _n5 == 0)
chk("_Deps має cabinet_statuses (справжній виклик read_order_statuses)", hasattr(rr._Deps, "cabinet_statuses"))
rr._alert = _orig_alert

# --- правки аудиту #944 (N6, N8): dry-run не питає кабінет; rt_updated_at не чіпається; не знайдено — не алерт ---
cb4 = _mk_cab("CB4", "RT000900004")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET rt_updated_at='2026-01-01T00:00:00' WHERE internal_order_id=?", (cb4,))
    c.commit()
    orders_db.set_rt_cabinet_status(c, cb4, "Зібраний")
    c.commit()
chk("set_rt_cabinet_status НЕ чіпає rt_updated_at (явно старе значення лишається)", get(cb4)["rt_updated_at"] == "2026-01-01T00:00:00" and get(cb4)["rt_cabinet_status"] == "Зібраний" and bool(get(cb4)["rt_cabinet_checked_at"]))
_fk2 = CabFake({"RT000900004": "Зібраний"})
rr._run_pipeline(False, deps=_fk2)
chk("dry-run (apply=False): кабінет статусів НЕ читається", _fk2.asked == [])
rr._alert = lambda oid, key, text, cooldown=0: _alerts.append((oid, key))
_alerts.clear()
with orders_db.get_connection() as c:
    rr.refresh_cabinet_statuses(c, CabFake({}), [o for o in orders_db.get_rt_orders_pending(c) if o["internal_order_id"] == cb4])
chk("не знайдено у списку (None) → без алерту", not _alerts)
rr._alert = _orig_alert

# 23.12.2026: товар віддаленого складу (Одеса) — RT приймає лише по СВОЇЙ ТТН; конвеєр НЕ створює ТТН/замовлення «По своей ТТН», ставить manual + негайний алерт
class RemoteWh(Fake):
    def rt_dry_run(self, items, recipient=None):
        self.calls.append("rt_dry")
        return {"ready": True, "cart_total": 310.0, "remote_items": ["200513"]}


os.environ.update({"RT_RUNNER_APPLY": "1", "NP_TTN_APPLY": "1", "RT_ORDER_SUBMIT": "1", "RT_RUNNER_SINCE": "2026-01-01"})
_rw = []
rr._alert = lambda oid, key, text, cooldown=0: _rw.append((oid, key, cooldown, text))
rw1 = new_order("RW1")
fk = RemoteWh()
with orders_db.get_connection() as c:
    rwr = rr.process_order(c, get(rw1), SUP, apply=True, deps=fk)
chk("віддалений склад: ТТН НЕ створюється, замовлення в RT НЕ оформлюється, чек уже видано; стан manual з причиною",
    "create_ttn" not in fk.calls and "rt_order" not in fk.calls and "marking" not in fk.calls and "receipt" in fk.calls and get(rw1)["rt_state"] == "manual" and "Одес" in (get(rw1).get("rt_error") or ""))
chk("віддалений склад: негайний алерт rt_remote_warehouse (повтор раз на 12 год), текст «збій…» (health_check класифікує як помилку), problems порожні (немає другого алерту «конвеєр зупинено»)",
    [(o, k, cd) for o, k, cd, _t in _rw] == [(rw1, "rt_remote_warehouse", 12 * 60 * 60)] and _rw[0][3].startswith("збій") and not rwr["problems"])
import telegram_digest as _tdg  # noqa: E402
chk("віддалений склад: текст алерту → клас «error»", _tdg._classify(_rw[0][3]) == "error")
# наступний цикл: manual не береться в обробку (немає повторів кожні 15 хв)
with orders_db.get_connection() as c:
    _pend = [o for o in orders_db.get_rt_orders_pending(c) if o["internal_order_id"] == rw1]
chk("manual-замовлення поза діями конвеєра: rt_state manual не входить у ACTION_STATES (повтору кожні 15 хв нема)", get(rw1)["rt_state"] == "manual" and "manual" not in rr.ACTION_STATES and all(o.get("rt_state") not in rr.ACTION_STATES for o in _pend))
# dry-run (apply=False): нічого не пишемо в БД
_rw.clear()
rw2 = new_order("RW2")
fk = RemoteWh()
with orders_db.get_connection() as c:
    rr.process_order(c, get(rw2), SUP, apply=False, deps=fk)
chk("dry-run: стан не змінюється, алерту rt_remote_warehouse нема", get(rw2)["rt_state"] is None and not any(k == "rt_remote_warehouse" for _o, k, _c, _t in _rw))
# Prom: чек після цього кроку → текст алерту НЕ каже «чек уже видано»; EVA: виставляється 11 (авто-скасування за 24 год)
_rw.clear()
_tp = rr.remote_warehouse_text({"platform": "prom"}, ["A", "A"])
_ts = rr.remote_warehouse_text({"platform": "eva"}, ["A"])
chk("віддалений склад, текст алерту: Prom — «чек НЕ видано», решта — «чек уже видано»; артикули без дублів",
    "чек НЕ видано" in _tp and "чек уже видано" not in _tp and "чек уже видано" in _ts and _tp.count("A") == _tp.replace("A", "", 1).count("A") + 1 and _tp.startswith("збій"))
class RemoteEva(RemoteWh):
    def eva_accept(self, order):
        self.calls.append("eva_accept")
_rw.clear()
rw4 = new_order("RW4", platform="eva")
fk = RemoteEva()
with orders_db.get_connection() as c:
    rr.process_order(c, get(rw4), SUP, apply=True, deps=fk)
chk("віддалений склад, EVA: eva_accept (11) виставлено, ТТН/замовлення RT нема, текст «чек уже видано»",
    "eva_accept" in fk.calls and "create_ttn" not in fk.calls and "rt_order" not in fk.calls and _rw and "чек уже видано" in _rw[0][3])
rr._alert = _orig_alert
for k in ("RT_RUNNER_APPLY", "NP_TTN_APPLY", "RT_ORDER_SUBMIT", "RT_RUNNER_SINCE"):
    os.environ.pop(k, None)

# ---- 23.12.2026: автооформлення віддаленого складу по ТТН RT (RT_REMOTE_AUTO + RT_AUTO_CONFIRM) + читання ТТН + автозапит у чат (аудит #2970)
from datetime import datetime as _dt
chk("remote_ttn_ask_due: оформлено ср 23.12 15:17 → запит ср з 18:15 (до — ні); у вікні лише 9:00–22:00; оформлено ср о 20:00 → не раніше ніж +30 хв; п'ятниця → субота; неділя → вівторок; сміття → False",
    not rr.remote_ttn_ask_due("2026-12-23T15:17:00", _dt(2026, 12, 23, 18, 0)) and rr.remote_ttn_ask_due("2026-12-23T15:17:00", _dt(2026, 12, 23, 18, 16))
    and not rr.remote_ttn_ask_due("2026-12-23T15:17:00", _dt(2026, 12, 23, 22, 30)) and not rr.remote_ttn_ask_due("2026-12-23T15:17:00", _dt(2026, 12, 24, 3, 0))
    and not rr.remote_ttn_ask_due("2026-12-23T20:00:00", _dt(2026, 12, 23, 20, 10)) and rr.remote_ttn_ask_due("2026-12-23T20:00:00", _dt(2026, 12, 23, 20, 31))
    and not rr.remote_ttn_ask_due("2026-12-25T10:00:00", _dt(2026, 12, 25, 20, 0)) and rr.remote_ttn_ask_due("2026-12-25T10:00:00", _dt(2026, 12, 26, 18, 30))
    and not rr.remote_ttn_ask_due("2026-12-27T10:00:00", _dt(2026, 12, 28, 20, 0)) and rr.remote_ttn_ask_due("2026-12-27T10:00:00", _dt(2026, 12, 29, 18, 20)) and not rr.remote_ttn_ask_due("xx", _dt(2026, 12, 29, 18, 20)))
chk("_ask_throttled: нема мітки → True; свіжа → False; стара (>20 год) → True; ліміт запитів (#3) → False завжди",
    rr._ask_throttled({}) and not rr._ask_throttled({"rt_error": "remote_ttn_ask:2026-12-23T18:20:00#1"}, _dt(2026, 12, 24, 8, 0)) and rr._ask_throttled({"rt_error": "remote_ttn_ask:2026-12-23T18:20:00#1"}, _dt(2026, 12, 24, 15, 0))
    and not rr._ask_throttled({"rt_error": "remote_ttn_ask:2026-12-20T18:20:00#3"}, _dt(2026, 12, 24, 15, 0)))
_e = os.environ
for k in ("RT_REMOTE_AUTO", "RT_AUTO_CONFIRM", "RT_REMOTE_AUTO_ONLY"):
    _e.pop(k, None)
_r0 = rr.remote_auto_enabled("x")
_e["RT_REMOTE_AUTO"] = "1"
_r1 = rr.remote_auto_enabled("x")                  # без RT_AUTO_CONFIRM (брама автооплати) — вимкнено
_e["RT_AUTO_CONFIRM"] = "1"
_r2 = rr.remote_auto_enabled("x")
_e["RT_REMOTE_AUTO_ONLY"] = "a,b"
_r3 = (rr.remote_auto_enabled("x"), rr.remote_auto_enabled("a"))
chk("remote_auto_enabled: потрібні ОБИДВА прапори (RT_REMOTE_AUTO і RT_AUTO_CONFIRM); RT_REMOTE_AUTO_ONLY звужує до переліку", _r0 is False and _r1 is False and _r2 is True and _r3 == (False, True))
for k in ("RT_REMOTE_AUTO", "RT_AUTO_CONFIRM", "RT_REMOTE_AUTO_ONLY"):
    _e.pop(k, None)


class RemoteAuto(Fake):
    def __init__(self, submitted=True, certain=True, ttns=None, chat_ok=True, paid=True, nptrack=True):
        super().__init__(ttn_info=({"status": "створена", "status_code": "1"} if nptrack else {"status": "Номер не знайдено", "status_code": "3"}))
        self.submitted, self.certain, self.ttns, self.chat_ok, self.paid = submitted, certain, ttns or {}, chat_ok, paid
        self.asked = []
        self.pushed = []

    def rt_dry_run(self, items, recipient=None):
        self.calls.append("rt_dry")
        return {"ready": True, "cart_total": 310.0, "remote_items": ["200513"]}

    def np_city_by_ref(self, ref):
        self.calls.append("np_city")
        return {"name": "Тестове", "area": "Київська"}

    def np_warehouse_by_ref(self, ref):
        return {"city_ref": "C", "number": "5", "description": "Відділення №5: вул. Тестова, 1"}

    def rt_remote_order(self, items, recipient, city, wh, wh_desc=""):
        self.calls.append("rt_remote_order")
        self.last = (city, wh, wh_desc)
        if self.submitted:
            return {"submitted": True, "rt_order_ref": "RT000900001", "total_on_checkout": 310.0, "paid_verified": self.paid}
        return {"submitted": False, "not_submitted_certain": self.certain, "problems": ["місто не знайдено"]}

    def eva_accept(self, order):
        self.calls.append("eva_accept")

    def rt_read_ttns(self, refs):
        return {r: self.ttns.get(r) for r in refs}

    def rt_chat_ask(self, text):
        self.asked.append(text)
        return self.chat_ok

    def eva_accept_and_push_ttn(self, conn, order, ttn):
        self.pushed.append(ttn)
        return True


os.environ.update({"RT_RUNNER_APPLY": "1", "NP_TTN_APPLY": "1", "RT_ORDER_SUBMIT": "1", "RT_RUNNER_SINCE": "2026-01-01", "RT_AUTO_CONFIRM": "1"})
_ra = []
rr._alert = lambda oid, key, text, cooldown=0: _ra.append((oid, key, text))
os.environ.pop("RT_REMOTE_AUTO", None)
ra0 = new_order("RA0", platform="eva")
fk = RemoteAuto()
with orders_db.get_connection() as c:
    rr.process_order(c, get(ra0), SUP, apply=True, deps=fk)
chk("RT_REMOTE_AUTO не задано → автооформлення НЕ запускається (ручний стоп, як раніше)", "rt_remote_order" not in fk.calls and get(ra0)["rt_state"] == "manual")
os.environ["RT_REMOTE_AUTO"] = "1"
_ra.clear()
ra1 = new_order("RA1", platform="eva")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET np_ref_id = ? WHERE internal_order_id = ?", ("WREF", ra1))
    c.commit()
fk = RemoteAuto()
with orders_db.get_connection() as c:
    rr.process_order(c, get(ra1), SUP, apply=True, deps=fk)
o1 = get(ra1)
chk("авто: оформлено по ТТН RT — стан rt_ordered, номер RT, оплату підтверджено (rt_confirmed_at), НАШОЇ ТТН нема, create_ttn/rt_order не викликались, EVA 11 виставлено; місто/відділення/опис НП передано",
    o1["rt_state"] == "rt_ordered" and o1["rt_order_ref"] == "RT000900001" and o1["rt_confirmed_at"] and not o1.get("toysi_ttn") and "create_ttn" not in fk.calls and "rt_order" not in fk.calls and "eva_accept" in fk.calls
    and fk.last[0]["name"] == "Тестове" and fk.last[1] == "5" and "вул. Тестова" in fk.last[2])
chk("авто: інформаційний алерт rt_remote_ordered (не «збій»)", [k for _o, k, _t in _ra] == ["rt_remote_ordered"] and not _ra[0][2].startswith("збій"))
# оплата не підтверджена → НЕ вважаємо оплаченим + алерт «збій»
_ra.clear()
ra5 = new_order("RA5", platform="eva")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET np_ref_id = ? WHERE internal_order_id = ?", ("WREF", ra5))
    c.commit()
fk = RemoteAuto(paid=False)
with orders_db.get_connection() as c:
    rr.process_order(c, get(ra5), SUP, apply=True, deps=fk)
chk("авто: замовлення створено, але баланс не впав → rt_confirmed_at НЕ ставиться, rt_error з причиною, 🟠 rt_remote_unpaid «збій…», інформаційного rt_remote_ordered нема",
    get(ra5)["rt_state"] == "rt_ordered" and not get(ra5)["rt_confirmed_at"] and "не підтверджена" in (get(ra5)["rt_error"] or "") and [k for _o, k, _t in _ra] == ["rt_remote_unpaid"] and _ra[0][2].startswith("збій"))
fk = RemoteAuto()
with orders_db.get_connection() as c:
    rp5 = rr.process_order(c, get(ra5), SUP, apply=True, deps=fk)
chk("rt_ordered без ТТН і без підтвердженої оплати: ТТН у EVA НЕ пушиться (None), трекінг НП не викликається", not fk.pushed and "tracking" not in fk.calls)
# наступні цикли: ТТН RT ще нема → чекаємо; до часу запиту чат мовчить
_orig_due = rr.remote_ttn_ask_due
rr.remote_ttn_ask_due = lambda created_at, now=None: False
fk = RemoteAuto()
with orders_db.get_connection() as c:
    rp = rr.process_order(c, get(ra1), SUP, apply=True, deps=fk)
chk("ТТН RT нема, час запиту не настав: чекаємо, чат RT не чіпаємо, ТТН у EVA не пушиться", not fk.asked and any("ще нема" in a for a in rp["actions"]) and not fk.pushed)
rr.remote_ttn_ask_due = lambda created_at, now=None: True
fk = RemoteAuto()
with orders_db.get_connection() as c:
    rp = rr.process_order(c, get(ra1), SUP, apply=True, deps=fk)
chk("ТТН RT нема, час настав: автозапит у чат RT ОДИН раз (текст з номером RT, без ПІБ/телефону), мітка «#1» в rt_error", len(fk.asked) == 1 and "RT000900001" in fk.asked[0] and (get(ra1)["rt_error"] or "").startswith("remote_ttn_ask:") and "#1" in get(ra1)["rt_error"])
fk = RemoteAuto()
with orders_db.get_connection() as c:
    rr.process_order(c, get(ra1), SUP, apply=True, deps=fk)
chk("повтор у межах доби: другого запиту в чат НЕМА (антиспам)", not fk.asked)
_ra.clear()
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, ra1, None, rt_error="remote_ttn_ask:2026-12-01T18:20:00#3")
    c.commit()
fk = RemoteAuto()
with orders_db.get_connection() as c:
    rr.process_order(c, get(ra1), SUP, apply=True, deps=fk)
chk("ліміт автозапитів (3) вичерпано: у чат НЕ пишемо, 🟠 rt_remote_ttn_missing «збій…»", not fk.asked and [k for _o, k, _t in _ra] == ["rt_remote_ttn_missing"] and _ra[0][2].startswith("збій"))
fk = RemoteAuto(ttns={"RT000900001": "20450000000011"}, nptrack=False)
with orders_db.get_connection() as c:
    rr.process_order(c, get(ra1), SUP, apply=True, deps=fk)
chk("число в кабінеті, але НП його не знає → не приймаємо як ТТН (toysi_ttn порожнє)", not get(ra1).get("toysi_ttn"))
fk = RemoteAuto(ttns={"RT000900001": "20450000000011"})
with orders_db.get_connection() as c:
    rr.process_order(c, get(ra1), SUP, apply=True, deps=fk)
o1 = get(ra1)
chk("ТТН RT з'явилась у кабінеті й існує в НП: записано в toysi_ttn, rt_error очищено", o1["toysi_ttn"] == "20450000000011" and o1["rt_error"] is None)
fk = RemoteAuto(ttns={"RT000900001": "20450000000011"})
with orders_db.get_connection() as c:
    rr.process_order(c, get(ra1), SUP, apply=True, deps=fk)
chk("наступний цикл: штатний код передає ТТН RT в EVA", fk.pushed == ["20450000000011"])
# збій автооформлення (точно не відправлено) → manual + причина в алерті; «невідомо» → STUCK без повтору
_ra.clear()
ra2 = new_order("RA2", platform="eva")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET np_ref_id = ? WHERE internal_order_id = ?", ("WREF", ra2))
    c.commit()
fk = RemoteAuto(submitted=False, certain=True)
with orders_db.get_connection() as c:
    rr.process_order(c, get(ra2), SUP, apply=True, deps=fk)
chk("авто не вдалось (точно не відправлено): manual, в алерті причина «автооформлення не вдалось», замовлення в RT не створено", get(ra2)["rt_state"] == "manual" and any("автооформлення не вдалось" in t for _o, _k, t in _ra))
ra3 = new_order("RA3", platform="eva")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET np_ref_id = ? WHERE internal_order_id = ?", ("WREF", ra3))
    c.commit()
fk = RemoteAuto(submitted=False, certain=False)
with orders_db.get_connection() as c:
    rp3 = rr.process_order(c, get(ra3), SUP, apply=True, deps=fk)
chk("результат оформлення невідомий: стан rt_ordering (STUCK, конвеєр сам не повторює) + problems", get(ra3)["rt_state"] == "rt_ordering" and rp3["problems"])
_ra.clear()
ra6 = new_order("RA6", platform="eva")      # без np_ref_id → опису відділення нема → автооформлення заборонено
fk = RemoteAuto()
with orders_db.get_connection() as c:
    rr.process_order(c, get(ra6), SUP, apply=True, deps=fk)
chk("нема опису відділення НП (np_ref_id) → автооформлення НЕ запускається (rt_remote_order не викликано), manual з причиною", "rt_remote_order" not in fk.calls and get(ra6)["rt_state"] == "manual" and any("опис відділення" in t for _o, _k, t in _ra))
chk("текст ручного стопу: Prom із уже виданим чеком (авто-гілка) → «чек уже видано», без чека → «НЕ видано»",
    "чек уже видано" in rr.remote_warehouse_text({"platform": "prom"}, ["A"], True) and "чек НЕ видано" in rr.remote_warehouse_text({"platform": "prom"}, ["A"], False))
rr.remote_ttn_ask_due = _orig_due
rr._alert = _orig_alert
for k in ("RT_RUNNER_APPLY", "NP_TTN_APPLY", "RT_ORDER_SUBMIT", "RT_RUNNER_SINCE", "RT_REMOTE_AUTO", "RT_AUTO_CONFIRM"):
    os.environ.pop(k, None)

# 23.12.2026: віддалений склад — оплата підтверджується статусом кабінету «Очікує відправки (Віддалений склад)» (paid_verified за балансом бував False)
rr._alert = lambda oid, key, text, cooldown=0: None
rp1 = new_order("RP1", platform="eva")
rp2 = new_order("RP2", platform="eva")
with orders_db.get_connection() as c:
    for _o in (rp1, rp2):
        orders_db.set_rt_state(c, _o, "rt_ordered", rt_order_ref="RT0009000" + ("11" if _o == rp1 else "12"), rt_error="оплата «З балансу» не підтверджена (баланс не впав на суму) — звірте статус у кабінеті RT")
    orders_db.set_rt_state(c, rp2, None, toysi_ttn="20450000000099")
    c.commit()
_cf = CabFake({"RT000900011": "Очікує відправки (Віддалений склад)", "RT000900012": "Очікує відправки (Віддалений склад)"})
with orders_db.get_connection() as c:
    rr.refresh_cabinet_statuses(c, _cf, [o for o in orders_db.get_rt_orders_pending(c) if o["internal_order_id"] in (rp1, rp2)])
chk("рефреш статусів: без нашої ТТН + «Очікує відправки…» → rt_confirmed_at і очищений rt_error «не підтверджена»; з нашою ТТН (звичайний потік) — НЕ чіпається", get(rp1)["rt_confirmed_at"] and get(rp1)["rt_error"] is None and not get(rp2)["rt_confirmed_at"])
rp3 = new_order("RP3", platform="eva")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, rp3, "rt_ordered", rt_order_ref="RT000900013")
    c.commit()
with orders_db.get_connection() as c:
    rr.refresh_cabinet_statuses(c, CabFake({"RT000900013": "Новий"}), [o for o in orders_db.get_rt_orders_pending(c) if o["internal_order_id"] == rp3])
chk("статус «Новий» без ТТН — оплату НЕ вважаємо підтвердженою", not get(rp3)["rt_confirmed_at"])
rr._alert = _orig_alert

chk("тест пише алерти у ТИМЧАСОВИЙ журнал, а не в бойовий reports/ (28.11: тричі засмітив health_check)", _tn.ALERTS_LOG_FILE.parent == _alert_tmp and _tn.ALERTS_LOG_FILE.exists() and _tn.ALERT_THROTTLE_FILE.parent == _alert_tmp)

print("\nFAIL:" if F else "\nOK: усі перевірки пройдені", *F, sep="\n")
sys.exit(1 if F else 0)
