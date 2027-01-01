#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_eva_mixed_split.py — eva_mixed_split.py (ручне розділення змішаного оплаченого замовлення EVA). Офлайн: тимчасова БД, підміна ВСІХ зовнішніх викликів (Toysi/EVA/НП/RoyalToys/Checkbox), жодної мережі.
Інваріанти: (1) класифікація позицій і суми (6 Toysi + 5 rt = 3282); сторонній код → відмова; (2) DRY-RUN кожного кроку нічого не змінює (БД, журнал) і не викликає жодного «пишучого» виклику;
(3) park → rt_state='manual' виключає замовлення з get_rt_orders_pending (юніт перестає падати), не чіпає нічого іншого; (4) receipt: лише з --expect-total, що збігається; чек на ВСІ 11 позицій; повтор — без дубля;
(5) toysi: без чека — відмова; у Toysi йдуть ЛИШЕ Toysi-позиції, moneyback 0, без auth-ключів у виводі; повтор не дублює; відмова Toysi знімає утримання ТТН; --eva-ttn-from rt утримує ТТН від трекера;
(6) rt-ttn: лише rt-позиції, claim у журналі ДО виклику НП, ворота NP_TTN_APPLY, невідомий результат → без автоповтору; (7) rt-order: ворота RT_ORDER_SUBMIT, claim, невизначений результат → без автоповтору, однозначна відмова → можна повторити;
(8) eva-ttn: лише після утримання, формат ТТН, один раз (12→12 EVA не дозволяє); (9) CLI main: код виходу."""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ["ORDERS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "orders.db")
os.environ.pop("NP_TTN_APPLY", None)
os.environ.pop("RT_ORDER_SUBMIT", None)
os.environ["RT_MARKING_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).parent))
import orders_db  # noqa: E402
import eva_mixed_split as ems  # noqa: E402

F = []
LD = Path(tempfile.mkdtemp())


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


TOYSI = [("234541", 300.0, 1), ("173030", 250.0, 1), ("235606", 400.0, 1), ("214495", 150.0, 1), ("263685", 120.0, 1), ("310207", 262.0, 1)]
RT = [("rt-60001", 500.0, 1), ("rt-60004", 450.0, 1), ("rt-25018s32558", 300.0, 1), ("rt-26689s35220", 350.0, 1), ("rt-44210", 200.0, 1)]
SUP = {c: {"vendor_code": "V" + c[3:8], "cost": p * 0.6, "dims_cm": [10, 10, 10], "weight_kg": 0.3, "stock": 5} for c, p, q in RT}


def mk_items(extra=None):
    return [{"toysi_code": c, "name": "т" + c, "qty": q, "price": p} for c, p, q in TOYSI + RT] + (extra or [])


def new_order(oid="8-086580537", items=None, paid=1, receipt=False):
    orders_db.init_db()
    with orders_db.get_connection() as c:
        orders_db.insert_order(c, {"order_id": oid, "platform": "eva", "payment_method": "prepaid", "payment_confirmed": 0, "customer_name": "Іваненко Іван Іванович", "phone": "380671112233",
                                   "np_branch": "Київ, Відділення №5", "np_city_ref": "CITYREF", "np_warehouse_number": "5", "carrier": "nova_poshta", "items": items or mk_items()})
        c.execute("UPDATE orders SET payment_confirmed=?, checkbox_ettn_registered_at=? WHERE internal_order_id=?", (paid, "2026-12-13T10:00:00" if receipt else None, f"eva_{oid}"))
        c.commit()
    return f"eva_{oid}"


def get(iid):
    with orders_db.get_connection() as c:
        return orders_db.get_order(c, iid)


def snap(iid):
    return json.dumps(get(iid), sort_keys=True, default=str)


class Fake:
    def __init__(self, ttn_result=None, submit_result=None, rt_result=None, precheck=True):
        self.calls = []
        self.ttn_result = ttn_result if ttn_result is not None else {"number": "20450000000001", "ref": "REF1", "cost": 70}
        self.submit_result = submit_result if submit_result is not None else {"accepted": True, "toysi_order_id": 555, "is_duplicate": False, "response_code": 1, "message": "ok", "should_retry": False}
        self.rt_result = rt_result if rt_result is not None else {"submitted": True, "rt_order_ref": "RT123456", "total_on_checkout": 1080.0}
        self.precheck = precheck
        self.ledger = None
        self.seen = {}
        self.eva_status = 1                 # живий статус EVA (або Exception)
        self.marking_fail = False
        self.cabinet_ready = True
        self.final_ok = True
        self.sleep = 0.0
        self.moneyback = 0.0
        self.ttn_queue = []                  # якщо задано — кожен create_ttn бере наступний результат
        self.delete_fail = None              # Exception → delete_ttn падає; False → «не видалено»
        self.deleted = []

    def _c(self, name, *a):
        self.calls.append(name)

    def load_supplier(self):
        return SUP

    def eva_live_status(self, oid):
        self._c("eva_live_status")
        if isinstance(self.eva_status, Exception):
            raise self.eva_status
        return self.eva_status

    def eva_live_tracking(self, oid):
        self._c("eva_live_tracking")
        if isinstance(self.eva_status, Exception):
            raise self.eva_status
        return self.eva_status, getattr(self, "eva_tracking", None)

    def eva_confirm(self, oid):
        self._c("eva_confirm")

    def ensure_cabinet_session(self):
        self._c("ensure_cabinet_session")

    def ensure_receipt(self, conn, order):
        self._c("ensure_receipt")
        if order.get("receipt_claim_at"):          # як справжній _ensure_site_prepaid_receipt: claim уже взято → False, чек не видається
            return False
        self.seen["receipt_items"] = [i["toysi_code"] for i in order["items"]]
        orders_db.mark_checkbox_ettn_registered(conn, order["internal_order_id"], "RCPT1")
        return True

    def eva_precheck(self, conn, order):
        self._c("eva_precheck")
        return self.precheck

    def toysi_build(self, order):
        self._c("toysi_build")
        self.seen["build_items"] = [i["toysi_code"] for i in order["items"]]
        return {"internal_order_id": order["internal_order_id"], "items": order["items"], "moneyback": self.moneyback, "first_name": "Іван", "last_name": "Іваненко", "phone": "380671112233",
                "shipping_city_name": "Київ", "auth_key": "SECRET-MUST-NOT-LEAK"}

    def toysi_stock(self, order):
        self._c("toysi_stock")
        return True, ""

    def toysi_submit(self, t):
        self._c("toysi_submit")
        self.seen["submit_items"] = [i["toysi_code"] for i in t["items"]]
        return self.submit_result

    def toysi_payload_public(self, t):
        return {k: v for k, v in t.items() if k not in ("auth_key", "auth_user")}

    def marketplace_accept(self, order):
        self._c("marketplace_accept")

    def ttn_dry_run(self, o):
        self._c("ttn_dry_run")
        return {"cost": 70}

    def create_ttn(self, o):
        self._c("create_ttn")
        self.seen["ttn_items"] = [i["toysi_code"] for i in o["items"]]
        self.seen["ledger_state_at_create"] = self.ledger.load().get("rt_ttn_state") if self.ledger else None
        self.seen["reseat_state_at_create"] = self.ledger.load().get("rt_reseat_state") if self.ledger else None
        time.sleep(self.sleep)
        if self.ttn_queue:
            res = self.ttn_queue.pop(0)
            if isinstance(res, Exception):
                raise res
            return res
        if isinstance(self.ttn_result, Exception):
            raise self.ttn_result
        return self.ttn_result

    def delete_ttn(self, ref):
        self._c("delete_ttn")
        self.deleted.append(ref)
        if isinstance(self.delete_fail, Exception):
            raise self.delete_fail
        return self.delete_fail is not False

    def save_marking(self, ref, path):
        self._c("save_marking")
        if self.marking_fail:
            raise RuntimeError("marking down")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(b"%PDF-1.4 stub")

    def rt_dry_run(self, items, recipient):
        self._c("rt_dry_run")
        return {"ready": self.cabinet_ready, "cart_total": 1080, "problems": [] if self.cabinet_ready else ["x"]}

    def rt_order(self, items, ttn, pdf, recipient):
        self._c("rt_order")
        self.seen["rt_items"] = [i["toysi_code"] for i in items]
        self.seen["rt_ttn_arg"] = ttn
        self.seen["rt_ledger_state"] = self.ledger.load().get("rt_order_state") if self.ledger else None
        time.sleep(self.sleep)
        return self.rt_result

    def rt_final_ok(self):
        return self.final_ok

    def rt_confirm(self, ref, total, apply):
        self._c("rt_confirm_apply" if apply else "rt_confirm_check")
        self.seen["confirm_args"] = (ref, total, apply)
        if apply:
            self.seen["confirm_ledger_state"] = self.ledger.load().get("rt_confirm_state") if self.ledger else None
        return self.confirm_result(apply) if callable(getattr(self, "confirm_result", None)) else {"ready": True, "confirmed": apply, "clicked": apply, "problems": [], "balance_before": 2000.0, "balance_after": 1058.95, "status_block": "RT123456 Очікує оплати"}

    def eva_push_ttn(self, oid, ttn):
        self._c("eva_push_ttn")
        self.seen["push"] = (oid, ttn)


MUTATING = {"ensure_receipt", "toysi_submit", "marketplace_accept", "create_ttn", "delete_ttn", "save_marking", "rt_order", "rt_confirm_apply", "eva_push_ttn", "eva_confirm"}


def run(iid, deps, step, *flags):
    oid = iid[len("eva_"):]
    args = ems.build_parser().parse_args(["--order", oid, step, *flags])
    deps.ledger = ems.Ledger(iid, LD)
    return ems.run_step(step, args, deps, ledger_dir=LD)


# ── 1. класифікація, суми ──
toysi, rt, other = ems.split_items(mk_items())
chk("1a: 6 Toysi + 5 rt", (len(toysi), len(rt), len(other)) == (6, 5, 0))
chk("1b: сума всіх позицій = 3282, частини 1482 + 1800", ems.items_total(mk_items()) == 3282.0 and ems.items_total(toysi) == 1482.0 and ems.items_total(rt) == 1800.0)
chk("1c: сторонній код (kv-, порожній) → other", len(ems.split_items([{"toysi_code": "kv-1"}, {"toysi_code": ""}, {"toysi_code": "RT-9"}])[2]) == 2)
IID = new_order()
o = get(IID)
chk("1d: нормальне змішане замовлення без блокерів", ems.order_blockers(o) == [])
chk("1e: не змішане (лише Toysi) → блокер", any("не змішане" in b for b in ems.order_blockers({**o, "items": mk_items()[:6]})))
chk("1f: сторонній код → блокер", any("ні Toysi, ні rt-" in b for b in ems.order_blockers({**o, "items": mk_items([{"toysi_code": "kv-5", "qty": 1, "price": 1}])})))
chk("1g: неоплачене / скасоване / не НП → блокери", len(ems.order_blockers({**o, "payment_confirmed": 0})) == 1 and len(ems.order_blockers({**o, "cancelled_at": "x"})) == 1 and len(ems.order_blockers({**o, "carrier": "ukrposhta"})) == 1)
chk("1h: TTN-валідація 14 цифр", ems.eva_ttn_len_ok("20450000000001") and not ems.eva_ttn_len_ok("123") and not ems.eva_ttn_len_ok("") and not ems.eva_ttn_len_ok("2045000000000a"))

# ── 2. plan і DRY-RUN: нічого не змінюється ──
before = snap(IID)
d = Fake()
rep0 = run(IID, Fake(), "plan", "--expect-total", "3282")
rep = run(IID, d, "plan", "--expect-total", "3282", "--show-costs")
chk("2a: plan без проблем, статус EVA показано ЗАВЖДИ (без --live), RT-аркуш із 5 рядків, опт-сума", "eva_live_status" in d.calls and rep["preview"]["eva_status"] == 1 and rep["problems"] == [] and len(rep["preview"]["rt_worksheet"]) == 5 and rep["preview"]["rt_wholesale_sum"] == round(1800 * 0.6, 2))
chk("2a2: plan за замовчуванням НЕ друкує опт-ціни RoyalToys", "opt_cost" not in json.dumps(rep0) and "rt_wholesale_sum" not in json.dumps(rep0))
chk("2b: plan не викликає пишучих викликів і не міняє БД", not (set(d.calls) & MUTATING) and snap(IID) == before)
chk("2c: plan --expect-total 3300 → проблема розбіжності", any("≠ очікувана" in p for p in run(IID, Fake(), "plan", "--expect-total", "3300")["problems"]))
for st, fl in (("park", []), ("receipt", ["--expect-total", "3282"]), ("toysi", ["--eva-ttn-from", "toysi"]), ("rt-ttn", []), ("rt-order", []), ("eva-ttn", ["--eva-ttn-from", "rt"])):
    d = Fake()
    run(IID, d, st, *fl)
    chk(f"2d: dry-run '{st}' нічого не пише (БД/журнал/виклики)", snap(IID) == before and not (set(d.calls) & MUTATING) and ems.Ledger(IID, LD).load() == {})

# ── 3. park ──
with orders_db.get_connection() as c:
    pend_before = [x["internal_order_id"] for x in orders_db.get_rt_orders_pending(c)]
chk("3a: до park замовлення в черзі RT-раннера (воно і падає)", IID in pend_before)
rep = run(IID, Fake(), "park", "--apply")
chk("3b: park → rt_state=manual, rt_error із поясненням", get(IID)["rt_state"] == "manual" and "eva_mixed_split" in (get(IID)["rt_error"] or "") and rep["problems"] == [])
with orders_db.get_connection() as c:
    chk("3c: після park get_rt_orders_pending його НЕ повертає", IID not in [x["internal_order_id"] for x in orders_db.get_rt_orders_pending(c)])
chk("3d: park повтор — без змін/проблем", run(IID, Fake(), "park", "--apply")["problems"] == [])
IID2 = new_order("8-000000001")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, IID2, "ttn_created", rt_ttn_ref="X")
    c.commit()
chk("3e: park не чіпає замовлення, яке RT-раннер уже веде", run(IID2, Fake(), "park", "--apply")["problems"] != [] and get(IID2)["rt_state"] == "ttn_created")

# ── 4. receipt ──
d = Fake()
rep = run(IID, d, "receipt", "--apply")
chk("4a: без --expect-total чек не видається", rep["problems"] != [] and "ensure_receipt" not in d.calls)
rep = run(IID, d, "receipt", "--apply", "--expect-total", "3000")
chk("4b: розбіжна сума → чек не видається", any("≠ --expect-total" in p for p in rep["problems"]) and "ensure_receipt" not in d.calls)
rep = run(IID, d, "receipt", "--apply", "--expect-total", "3282")
chk("4c: чек на ВСІ 11 позицій (обидві частини), один виклик", rep["problems"] == [] and d.calls.count("ensure_receipt") == 1 and len(d.seen["receipt_items"]) == 11 and get(IID)["checkbox_ettn_registered_at"])
d = Fake()
rep = run(IID, d, "receipt", "--apply", "--expect-total", "3282")
chk("4d: повтор — чека вдруге НЕ видає", "ensure_receipt" not in d.calls and rep["problems"] == [])

# ── 5. toysi ──
IID3 = new_order("8-000000003")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, IID3, "manual", rt_error="x")
    c.commit()
d = Fake()
rep = run(IID3, d, "toysi", "--apply", "--eva-ttn-from", "toysi")
chk("5a: без чека — передача в Toysi НЕ блокується (чек видається після передачі перевізнику)", not any("чек не видано" in p for p in rep["problems"]))
IID_EQ = new_order("8-000000002", items=[{"toysi_code": "111", "name": "a", "qty": 1, "price": 100.0}, {"toysi_code": "rt-60001", "name": "b", "qty": 1, "price": 100.0}], receipt=True)
d = Fake()
rep = run(IID_EQ, d, "toysi", "--apply")
chk("5b: auto при рівних сумах — зупинка, Toysi не викликано", any("рівні" in p for p in rep["problems"]) and "toysi_submit" not in d.calls)
d = Fake()
rep = run(IID, d, "toysi", "--eva-ttn-from", "toysi")
out = json.dumps(rep, ensure_ascii=False)
chk("5c: dry-run: payload показано, ключів і ПІБ/телефону нема, Toysi-позиції лише цифрові", "SECRET-MUST-NOT-LEAK" not in out and "auth_key" not in out and "Іваненко" not in out and "380671112233" not in out and d.seen["build_items"] == [c for c, _, _ in TOYSI] and "toysi_submit" not in d.calls)
d = Fake(precheck=False)
rep = run(IID, d, "toysi", "--apply", "--eva-ttn-from", "toysi")
chk("5d: скасоване на EVA → не передаємо", any("скасоване" in p for p in rep["problems"]) and "toysi_submit" not in d.calls and not get(IID)["forwarded_to_toysi_at"])
d = Fake(submit_result={"accepted": False, "response_code": 4, "message": "bad", "should_retry": False})
rep = run(IID, d, "toysi", "--apply", "--eva-ttn-from", "rt")
chk("5e: відмова Toysi → не позначено переданим і утримання ТТН знято", rep["problems"] != [] and not get(IID)["forwarded_to_toysi_at"] and not get(IID)["eva_ttn_pushed_at"] and ems.Ledger(IID, LD).load().get("eva_ttn_hold_at") is None)
d = Fake()
rep = run(IID, d, "toysi", "--apply", "--eva-ttn-from", "rt")
g = get(IID)
chk("5f: у Toysi пішли ЛИШЕ 6 Toysi-позицій, один submit, rt- не пішли", rep["problems"] == [] and d.seen["submit_items"] == [c for c, _, _ in TOYSI] and d.calls.count("toysi_submit") == 1)
chk("5g: рядок позначено переданим (toysi_order_id=555), EVA 1→11 викликано", g["forwarded_to_toysi_at"] and g["toysi_order_id"] == "555" and "marketplace_accept" in d.calls)
chk("5h: --eva-ttn-from rt → eva_ttn_pushed_at утримано + журнал", g["eva_ttn_pushed_at"] and ems.Ledger(IID, LD).load().get("eva_ttn_hold_at"))
d = Fake()
rep = run(IID, d, "toysi", "--apply", "--eva-ttn-from", "rt")
chk("5i: повтор toysi — не дублює submit", "toysi_submit" not in d.calls and rep["problems"] == [])
with orders_db.get_connection() as c:
    chk("5j: після forward RT-раннер рядок уже не бачить (forwarded_to_toysi_at) — RT веде лише скрипт", IID not in [x["internal_order_id"] for x in orders_db.get_rt_orders_pending(c)])

# ── 6. rt-ttn ──
d = Fake()
rep = run(IID, d, "rt-ttn", "--apply")
chk("6a: без NP_TTN_APPLY=1 ТТН не створюється", any("NP_TTN_APPLY" in p for p in rep["problems"]) and "create_ttn" not in d.calls and ems.Ledger(IID, LD).load().get("rt_ttn") is None)
os.environ["NP_TTN_APPLY"] = "1"
os.environ["RT_ORDER_SUBMIT"] = "1"
bad = new_order("8-000000004", items=mk_items())
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, bad, "manual")
    orders_db.mark_checkbox_ettn_registered(c, bad, "R")
    c.commit()
SUP_BAK = dict(SUP)
SUP["rt-60001"] = {**SUP["rt-60001"], "cost": 9999.0}
d = Fake()
rep = run(bad, d, "rt-ttn", "--apply")
chk("6b: ціна нижча за опт (збиток) → ТТН не створюється (перевірки раннера)", any("збиток" in p or "опт" in p for p in rep["problems"]) and "create_ttn" not in d.calls)
SUP.update(SUP_BAK)
d = Fake()
d.ledger = ems.Ledger(IID, LD)
rep = run(IID, d, "rt-ttn", "--apply")
L = ems.Ledger(IID, LD).load()
chk("6c: ТТН лише з 5 rt-позиціями; claim 'creating' у журналі ДО виклику НП", rep["problems"] == [] and d.seen["ttn_items"] == [c for c, _, _ in RT] and d.seen["ledger_state_at_create"] == "creating")
chk("6d: журнал: ТТН, ref, стан created, наліпка", L.get("rt_ttn") == "20450000000001" and L.get("rt_ttn_state") == "created" and L.get("marking_path") and "save_marking" in d.calls)
d = Fake()
rep = run(IID, d, "rt-ttn", "--apply")
chk("6e: повтор — другої платної ТТН НЕ створює", "create_ttn" not in d.calls and rep["problems"] == [])
IID5 = new_order("8-000000005")
with orders_db.get_connection() as c:
    orders_db.set_rt_state(c, IID5, "manual")
    orders_db.mark_checkbox_ettn_registered(c, IID5, "R")
    c.commit()
d = Fake(ttn_result=RuntimeError("timeout"))
rep = run(IID5, d, "rt-ttn", "--apply")
chk("6f: збій НП → claim лишається, проблема з поясненням", rep["problems"] != [] and ems.Ledger(IID5, LD).load().get("rt_ttn_state") == "creating")
d = Fake()
rep = run(IID5, d, "rt-ttn", "--apply")
chk("6g: невідомий результат → автоповтору нема (друга платна ТТН)", "create_ttn" not in d.calls and any("невідомий" in p for p in rep["problems"]))

# ── 7. rt-order ──
d = Fake()
os.environ.pop("RT_ORDER_SUBMIT")
rep = run(IID, d, "rt-order", "--apply")
chk("7a: без RT_ORDER_SUBMIT=1 — не оформлює", any("RT_ORDER_SUBMIT" in p for p in rep["problems"]) and "rt_order" not in d.calls)
os.environ["RT_ORDER_SUBMIT"] = "1"
d = Fake(rt_result={"submitted": False, "not_submitted_certain": True, "problems": ["кошик"]})
d.ledger = ems.Ledger(IID, LD)
rep = run(IID, d, "rt-order", "--apply")
chk("7b: однозначна відмова → проблема, claim знято (повтор можливий)", rep["problems"] != [] and ems.Ledger(IID, LD).load().get("rt_order_state") is None and d.seen["rt_ledger_state"] == "ordering")
d = Fake(rt_result={"submitted": False, "problems": ["таймаут"]})
rep = run(IID, d, "rt-order", "--apply")
chk("7c: невизначений результат → claim 'ordering' лишається", ems.Ledger(IID, LD).load().get("rt_order_state") == "ordering" and rep["problems"] != [])
d = Fake()
rep = run(IID, d, "rt-order", "--apply")
chk("7d: після невизначеного — автоповтору нема", "rt_order" not in d.calls and any("невідомий" in p for p in rep["problems"]))
ems.Ledger(IID, LD).update(rt_order_state=None)
d = Fake()
rep = run(IID, d, "rt-order", "--apply")
L = ems.Ledger(IID, LD).load()
chk("7e: успіх → rt_order_ref у журналі; у RoyalToys лише rt-позиції", rep["problems"] == [] and L.get("rt_order_ref") == "RT123456" and d.seen["rt_items"] == [c for c, _, _ in RT])
d = Fake()
rep = run(IID, d, "rt-order", "--apply")
chk("7f: повтор — другого замовлення RoyalToys нема", "rt_order" not in d.calls and rep["problems"] == [])

# ── 8. eva-ttn ──
d = Fake()
rep = run(IID5, d, "eva-ttn", "--apply", "--eva-ttn-from", "rt")
chk("8a: без утримання (toysi --eva-ttn-from rt) — не пушимо", rep["problems"] != [] and "eva_push_ttn" not in d.calls)
d = Fake()
rep = run(IID, d, "eva-ttn", "--apply", "--eva-ttn-from", "rt")
chk("8b: RT-ТТН у EVA рівно один раз, у правильне замовлення", rep["problems"] == [] and d.seen["push"] == ("8-086580537", "20450000000001") and d.calls.count("eva_push_ttn") == 1)
chk("8c: журнал фіксує передачу", ems.Ledger(IID, LD).load().get("eva_ttn_pushed", "").startswith("20450000000001"))
d = Fake()
rep = run(IID, d, "eva-ttn", "--apply", "--eva-ttn-from", "rt")
chk("8d: повторна передача блокується (консервативно: 12 незворотний)", "eva_push_ttn" not in d.calls and rep["problems"] == [])
IID6 = new_order("8-000000006")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET toysi_ttn='abc' WHERE internal_order_id=?", (IID6,))
    c.commit()
d = Fake()
rep = run(IID6, d, "eva-ttn", "--apply", "--eva-ttn-from", "toysi")
chk("8e: некоректний формат ТТН Toysi → не пушимо", rep["problems"] != [] and "eva_push_ttn" not in d.calls)
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET toysi_ttn='20450000000777', eva_ttn_pushed_at=? WHERE internal_order_id=?", ("2026-12-13T12:00:00", IID6))
    c.commit()
d = Fake()
rep = run(IID6, d, "eva-ttn", "--apply", "--eva-ttn-from", "toysi")
chk("8f: ТТН Toysi уже передав трекер → нічого не робимо", "eva_push_ttn" not in d.calls and rep["problems"] == [])

# ── 10. правки аудиту ──
os.environ["NP_TTN_APPLY"] = "1"
os.environ["RT_ORDER_SUBMIT"] = "1"


def prepared(oid, items=None, receipt=True, manual=True):
    iid = new_order(oid, items=items, receipt=receipt)
    if manual:
        with orders_db.get_connection() as c:
            orders_db.set_rt_state(c, iid, "manual")
            c.commit()
    return iid


# 10a. живий статус EVA перед чеком (fail-closed у --apply)
OA = new_order("8-100000001")
for label, st in (("10", 10), ("9", 9), ("5", 5)):
    d = Fake()
    d.eva_status = st
    rep = run(OA, d, "receipt", "--apply", "--expect-total", "3282")
    chk(f"10a: EVA статус {label} → чек НЕ видається", "ensure_receipt" not in d.calls and rep["problems"] != [] and not get(OA)["checkbox_ettn_registered_at"])
d = Fake()
d.eva_status = RuntimeError("api down")
rep = run(OA, d, "receipt", "--apply", "--expect-total", "3282")
chk("10b: статус EVA не прочитано → fail-closed, чек НЕ видається", "ensure_receipt" not in d.calls and any("не прочитано" in p for p in rep["problems"]))
d = Fake()
d.eva_status = RuntimeError("api down")
rep = run(OA, d, "receipt", "--expect-total", "3282")
chk("10c: dry-run при недоступному EVA — без проблеми, статус показано як «не прочитано»", rep["problems"] == [] and "не прочитано" in str(rep["preview"]["eva_status"]))
# claim чека вже взято
OCL = new_order("8-100000002")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET receipt_claim_at='2026-12-13T09:00:00' WHERE internal_order_id=?", (OCL,))
    c.commit()
d = Fake()
rep = run(OCL, d, "receipt", "--apply", "--expect-total", "3282")
chk("10d: claim чека вже взято → чек НЕ видається (результат невідомий)", "ensure_receipt" not in d.calls and any("claim" in p for p in rep["problems"]))

# 10e. EVA-статус у решті кроків
OB = prepared("8-100000003")
for step, fl in (("toysi", ["--eva-ttn-from", "toysi"]), ("rt-ttn", [])):
    for st in (10, RuntimeError("down")):
        d = Fake()
        d.eva_status = st
        rep = run(OB, d, step, "--apply", *fl)
        chk(f"10e: '{step}' --apply при EVA={st!r} → нічого не робить", not (set(d.calls) & MUTATING) and rep["problems"] != [])
ems.Ledger(OB, LD).update(rt_ttn="20450000000009", rt_ttn_ref="R9", marking_path=str(Path(os.environ["RT_MARKING_DIR"]) / "ok.pdf"))
Path(ems.Ledger(OB, LD).load()["marking_path"]).write_bytes(b"%PDF")
d = Fake()
d.eva_status = 10
rep = run(OB, d, "rt-order", "--apply")
chk("10f: rt-order при EVA=10 → не оформлює", "rt_order" not in d.calls and rep["problems"] != [])

# 10g. наліпка: збій save_marking після створення ТТН → повтор лише дозавантажує наліпку
OM = prepared("8-100000004")
d = Fake()
d.marking_fail = True
rep = run(OM, d, "rt-ttn", "--apply")
L = ems.Ledger(OM, LD).load()
chk("10g: збій наліпки → ТТН у журналі, marking_path нема, проблема", L.get("rt_ttn") == "20450000000001" and not L.get("marking_path") and rep["problems"] != [] and d.calls.count("create_ttn") == 1)
d = Fake()
rep = run(OM, d, "rt-ttn")
chk("10h: dry-run повтору нічого не качає й не створює", "save_marking" not in d.calls and "create_ttn" not in d.calls and any("повторно завантажуємо" in a for a in rep["actions"]))
d = Fake()
rep = run(OM, d, "rt-ttn", "--apply")
L = ems.Ledger(OM, LD).load()
chk("10i: повтор --apply: НОВУ ТТН не створює, наліпку завантажує", "create_ttn" not in d.calls and d.calls.count("save_marking") == 1 and rep["problems"] == [] and L.get("marking_path") and Path(L["marking_path"]).exists())
d = Fake()
run(OM, d, "rt-ttn", "--apply")
chk("10j: третій запуск — нічого", not (set(d.calls) & MUTATING))

# 10k. ворота ДО платної ТТН
for label, setup in (("RT_ORDER_SUBMIT≠1", lambda d: os.environ.pop("RT_ORDER_SUBMIT")), ("режим фіналу не підключено", lambda d: setattr(d, "final_ok", False)), ("кабінет не готовий", lambda d: setattr(d, "cabinet_ready", False))):
    O = prepared("8-1000001" + str(abs(hash(label)) % 90 + 10))
    d = Fake()
    setup(d)
    rep = run(O, d, "rt-ttn", "--apply")
    os.environ["RT_ORDER_SUBMIT"] = "1"
    chk(f"10k: {label} → платна ТТН НЕ створюється", "create_ttn" not in d.calls and rep["problems"] != [] and ems.Ledger(O, LD).load().get("rt_ttn_state") is None)

# 10l. номер ТТН друкується до запису у журнал
import io  # noqa: E402
import contextlib  # noqa: E402
O = prepared("8-100000005")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    run(O, Fake(), "rt-ttn", "--apply")
chk("10l: номер ТТН надруковано в журнал процесу", "20450000000001" in buf.getvalue())

# 10m. dry-run з ВІДКРИТИМИ воротами і виконаними передумовами нічого не створює (rt-ttn, rt-order, eva-ttn)
O = prepared("8-100000006")
d = Fake()
rep = run(O, d, "rt-ttn")
chk("10m: rt-ttn dry-run при відкритих воротах — ТТН не створено, журнал порожній", rep["problems"] == [] and "create_ttn" not in d.calls and "save_marking" not in d.calls and ems.Ledger(O, LD).load() == {})
mp = Path(os.environ["RT_MARKING_DIR"]) / "dry.pdf"
mp.write_bytes(b"%PDF")
ems.Ledger(O, LD).update(rt_ttn="20450000000002", rt_ttn_ref="R2", rt_ttn_state="created", marking_path=str(mp))
led_before = ems.Ledger(O, LD).load()
d = Fake()
rep = run(O, d, "rt-order")
chk("10n: rt-order dry-run при відкритих воротах — замовлення не оформлено, журнал без змін", rep["problems"] == [] and "rt_order" not in d.calls and ems.Ledger(O, LD).load() == led_before)
ems.Ledger(O, LD).update(eva_ttn_from="rt", eva_ttn_hold_at="2026-12-13T10:00:00", rt_order_ref="RT777")
with orders_db.get_connection() as c:
    orders_db.mark_eva_ttn_pushed(c, O)
    c.commit()
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET forwarded_to_toysi_at='2026-12-13T09:00:00', toysi_order_id='1' WHERE internal_order_id=?", (O,))
    c.commit()
led_before = ems.Ledger(O, LD).load()
d = Fake()
rep = run(O, d, "eva-ttn", "--eva-ttn-from", "rt")
chk("10o: eva-ttn dry-run при виконаних передумовах — нічого не передано, журнал без змін", rep["problems"] == [] and "eva_push_ttn" not in d.calls and ems.Ledger(O, LD).load() == led_before)
d = Fake()
rep = run(O, d, "eva-ttn", "--apply", "--eva-ttn-from", "rt")
chk("10p: ті самі передумови з --apply → передано рівно раз", rep["problems"] == [] and d.calls.count("eva_push_ttn") == 1 and d.seen["push"] == ("8-100000006", "20450000000002"))

# 10q. eva-ttn rt: утримання, rt_order_ref, статус EVA
def eva_case(oid, hold=True, ref=True, status=1):
    O = prepared(oid)
    with orders_db.get_connection() as c:
        c.execute("UPDATE orders SET forwarded_to_toysi_at='2026-12-13T09:00:00', toysi_order_id='1' WHERE internal_order_id=?", (O,))
        c.commit()
    kw = {"rt_ttn": "20450000000003", "rt_ttn_ref": "R3", "eva_ttn_from": "rt"}
    if hold:
        kw["eva_ttn_hold_at"] = "2026-12-13T10:00:00"
    if ref:
        kw["rt_order_ref"] = "RT888"
    ems.Ledger(O, LD).update(**kw)
    d = Fake()
    d.eva_status = status
    return O, d


O, d = eva_case("8-100000007", hold=False)
rep = run(O, d, "eva-ttn", "--apply", "--eva-ttn-from", "rt")
chk("10q: БЕЗ утримання ТТН (є rt_order_ref, статус 1) → не передаємо", "eva_push_ttn" not in d.calls and any("утримання" in p for p in rep["problems"]))
O, d = eva_case("8-100000008", ref=False)
rep = run(O, d, "eva-ttn", "--apply", "--eva-ttn-from", "rt")
chk("10r: RT-частина не оформлена (нема rt_order_ref) → не передаємо", "eva_push_ttn" not in d.calls and any("rt_order_ref" in p for p in rep["problems"]))
for st in (9, 10, 12, 5, RuntimeError("down")):
    O, d = eva_case("8-1000001" + str(20 + (st if isinstance(st, int) else 99)), status=st)
    rep = run(O, d, "eva-ttn", "--apply", "--eva-ttn-from", "rt")
    chk(f"10s: EVA={st!r} → ТТН не передаємо", "eva_push_ttn" not in d.calls and rep["problems"] != [])
for st in (1, 11):
    O, d = eva_case("8-1000002" + str(st), status=st)
    rep = run(O, d, "eva-ttn", "--apply", "--eva-ttn-from", "rt")
    chk(f"10t: EVA={st} → ТТН передано", rep["problems"] == [] and d.calls.count("eva_push_ttn") == 1)

# 10t2. EVA вже на 12 з НАШОЮ ТТН (передання відбулося, облік не записався) → не повторюємо, дописуємо облік
O, d = eva_case("8-1000003", status=12)
d.eva_tracking = "20450000000003"
rep = run(O, d, "eva-ttn", "--apply", "--eva-ttn-from", "rt")
with orders_db.get_connection() as c:
    row = orders_db.get_order(c, O)
chk("10t2: EVA=12 з нашою ТТН → без нового PATCH, облік дописано, проблем нема", rep["problems"] == [] and "eva_push_ttn" not in d.calls and row["eva_ttn_pushed_at"] and "знайдено в EVA" in str(ems.Ledger(O, LD).load().get("eva_ttn_pushed")))
O, d = eva_case("8-1000004", status=12)
d.eva_tracking = "20459999999999"
rep = run(O, d, "eva-ttn", "--apply", "--eva-ttn-from", "rt")
chk("10t3: EVA=12 з ЧУЖОЮ ТТН → проблема, не чіпаємо, облік не пишемо", rep["problems"] != [] and "eva_push_ttn" not in d.calls and not ems.Ledger(O, LD).load().get("eva_ttn_pushed"))
O, d = eva_case("8-1000005", status=12)
d.eva_tracking = "20450000000003"
rep = run(O, d, "eva-ttn", "--eva-ttn-from", "rt")
chk("10t4: dry-run при EVA=12 з нашою ТТН → облік НЕ пишемо", rep["problems"] == [] and not ems.Ledger(O, LD).load().get("eva_ttn_pushed"))

# 10u. auto-вибір ТТН за величиною
chk("10u: auto: RT 1800 > Toysi 1482 → rt", ems.choose_eva_ttn(get(IID), "auto")[0] == "rt")
big_toysi = {"items": [{"toysi_code": "111", "qty": 2, "price": 100.0}, {"toysi_code": "rt-1", "qty": 1, "price": 50.0}]}
chk("10v: auto: Toysi > RT → toysi; рівність → None; явний вибір перемагає", ems.choose_eva_ttn(big_toysi, "auto")[0] == "toysi" and ems.choose_eva_ttn(get(IID_EQ), "auto")[0] is None and ems.choose_eva_ttn(big_toysi, "rt")[0] == "rt")
rep = run(IID_EQ, Fake(), "plan")
chk("10w: plan показує обидві суми й вибір; при рівності — проблема", rep["preview"]["eva_ttn_choice"]["toysi_sum"] == 100.0 and rep["preview"]["eva_ttn_choice"]["rt_sum"] == 100.0 and rep["preview"]["eva_ttn_choice"]["chosen"] is None and rep["problems"] != [])
rep = run(IID, Fake(), "plan")
chk("10x: plan головного замовлення: 1482 / 1800 → rt", rep["preview"]["eva_ttn_choice"] == {"toysi_sum": 1482.0, "rt_sum": 1800.0, "requested": "auto", "chosen": "rt", "why": rep["preview"]["eva_ttn_choice"]["why"]})
OAu = prepared("8-100000009")
d = Fake()
rep = run(OAu, d, "toysi", "--apply")        # auto за замовчуванням → rt (1800 > 1482) → утримання ТТН
chk("10y: toysi --apply (auto→rt): утримання ТТН виставлено, журнал eva_ttn_from=rt", rep["problems"] == [] and get(OAu)["eva_ttn_pushed_at"] and ems.Ledger(OAu, LD).load().get("eva_ttn_from") == "rt")
OTo = prepared("8-100000010", items=[{"toysi_code": "111", "name": "a", "qty": 1, "price": 900.0}, {"toysi_code": "rt-60001", "name": "b", "qty": 1, "price": 100.0}])
d = Fake()
rep = run(OTo, d, "toysi", "--apply")
chk("10z: toysi --apply (auto→toysi): утримання НЕ ставимо (ТТН Toysi передасть трекер)", rep["problems"] == [] and not get(OTo)["eva_ttn_pushed_at"] and ems.Ledger(OTo, LD).load().get("eva_ttn_from") == "toysi")
d = Fake()
rep = run(OAu, d, "eva-ttn", "--apply", "--eva-ttn-from", "toysi")
chk("10za: eva-ttn з вибором, що суперечить журналу toysi-кроку → відмова", "eva_push_ttn" not in d.calls and any("не збігається" in p for p in rep["problems"]))

# 10zb. confirm: 1→11
OC = prepared("8-100000011")
d = Fake()
rep = run(OC, d, "confirm")
chk("10zb: confirm dry-run: статус показано, EVA не чіпано", "eva_confirm" not in d.calls and rep["preview"]["eva_status"] == 1 and rep["problems"] == [])
d = Fake()
rep = run(OC, d, "confirm", "--apply")
chk("10zc: confirm --apply зі статусу 1 → 11 рівно раз", d.calls.count("eva_confirm") == 1 and rep["problems"] == [])
d = Fake()
d.eva_status = 11
rep = run(OC, d, "confirm", "--apply")
chk("10zd: уже 11 → нічого не робить (ідемпотентно)", "eva_confirm" not in d.calls and rep["problems"] == [])
for st in (9, 10, 12, 5, RuntimeError("down")):
    d = Fake()
    d.eva_status = st
    rep = run(OC, d, "confirm", "--apply")
    chk(f"10ze: confirm при EVA={st!r} → не виставляє 11", "eva_confirm" not in d.calls and rep["problems"] != [])

# 10zf. маска ПІБ у rt-ttn
rep = run(prepared("8-100000012"), Fake(), "rt-ttn")
chk("10zf: rt-ttn preview без ПІБ", "Іваненко" not in json.dumps(rep, ensure_ascii=False) and rep["preview"]["recipient"] == "І***")


# ── 11. правки повторного аудиту ──
os.environ["NP_TTN_APPLY"] = "1"
os.environ["RT_ORDER_SUBMIT"] = "1"


def race(iid, step, mk, n=2):
    """n одночасних --apply одного кроку; повертає (результати, deps)."""
    deps = [mk() for _ in range(n)]
    out = [None] * n
    bar = threading.Barrier(n)

    def w(i):
        bar.wait()
        out[i] = run(iid, deps[i], step, "--apply")
    ts = [threading.Thread(target=w, args=(i,)) for i in range(n)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return out, deps


# 11a. lock: два одночасні rt-ttn → рівно одна платна ТТН
OR1 = prepared("8-100000020")


def slow_ttn():
    d = Fake()
    d.sleep = 0.5
    return d


out, deps = race(OR1, "rt-ttn", slow_ttn)
chk("11a: два одночасні rt-ttn --apply → рівно ОДНА створена ТТН", sum(x.calls.count("create_ttn") for x in deps) == 1)
chk("11b: друга сесія отримала зрозумілу відмову з шляхом lock", sum(1 for o in out if any(".lock" in p and "вручну" in p for p in o["problems"])) == 1)
chk("11c: lock знято після кроку", not (LD / f"{OR1}.lock").exists())
# rt-order
OR2 = prepared("8-100000021")
mp2 = Path(os.environ["RT_MARKING_DIR"]) / "r2.pdf"
mp2.write_bytes(b"%PDF")
ems.Ledger(OR2, LD).update(rt_ttn="20450000000004", rt_ttn_ref="R4", marking_path=str(mp2))


def slow_order():
    d = Fake()
    d.sleep = 0.5
    return d


out, deps = race(OR2, "rt-order", slow_order)
chk("11d: два одночасні rt-order --apply → рівно ОДНЕ замовлення RoyalToys", sum(x.calls.count("rt_order") for x in deps) == 1 and not (LD / f"{OR2}.lock").exists())
# lock знімається після успіху, після проблеми і після виняткy (в т.ч. KeyboardInterrupt)
O = prepared("8-100000022")
run(O, Fake(), "rt-ttn", "--apply")
chk("11e: lock знято після успіху", not (LD / f"{O}.lock").exists())
d = Fake(ttn_result=RuntimeError("boom"))
run(prepared("8-100000023"), d, "rt-ttn", "--apply")
chk("11f: lock знято після винятку всередині кроку", not any(LD.glob("*100000023*.lock")))
O = prepared("8-100000024")
d = Fake(ttn_result=KeyboardInterrupt())
try:
    run(O, d, "rt-ttn", "--apply")
except KeyboardInterrupt:
    pass
chk("11g: lock знято після KeyboardInterrupt (finally)", not (LD / f"{O}.lock").exists())
# застарілий lock: не знімається, крок не виконується, dry-run працює
O = prepared("8-100000025")
(LD / f"{O}.lock").write_text("pid=1 step=rt-ttn at=old", encoding="utf-8")
d = Fake()
rep = run(O, d, "rt-ttn", "--apply")
chk("11h: застарілий lock → крок НЕ виконується, lock лишається, повідомлення зі шляхом і віком", not (set(d.calls) & MUTATING) and (LD / f"{O}.lock").exists() and any("lock-файл" in p and "вік" in p for p in rep["problems"]))
d = Fake()
rep = run(O, d, "rt-ttn")
chk("11i: dry-run lock не потребує", rep["problems"] == [] and not (set(d.calls) & MUTATING))
for st, fl in (("receipt", ["--expect-total", "3282"]), ("toysi", []), ("rt-order", []), ("eva-ttn", []), ("confirm", [])):
    d = Fake()
    rep = run(O, d, st, "--apply", *fl)
    chk(f"11j: '{st}' --apply при чужому lock → нічого не пише", not (set(d.calls) & MUTATING) and any("lock-файл" in p for p in rep["problems"]))

# 11k. eva-ttn rt: Toysi-частина має бути передана
O, d = eva_case("8-100000030")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET forwarded_to_toysi_at=NULL, toysi_order_id=NULL WHERE internal_order_id=?", (O,))
    c.commit()
rep = run(O, d, "eva-ttn", "--apply", "--eva-ttn-from", "rt")
chk("11k: eva-ttn rt без forwarded_to_toysi_at → не передаємо", "eva_push_ttn" not in d.calls and any("forwarded_to_toysi_at" in p for p in rep["problems"]))

# 11l. auto при нульовій сумі
zero_rt = {"items": [{"toysi_code": "111", "qty": 1, "price": 100.0}, {"toysi_code": "rt-1", "qty": 1, "price": 0.0}]}
chk("11l: auto: сума RT-частини 0 → None (зупинка), явний вибір працює", ems.choose_eva_ttn(zero_rt, "auto")[0] is None and ems.choose_eva_ttn(zero_rt, "toysi")[0] == "toysi")

# 11m. rt-ttn без чека
O = prepared("8-100000031", receipt=False)
d = Fake()
rep = run(O, d, "rt-ttn", "--apply")
chk("11m: rt-ttn без чека → ТТН не створюється", "create_ttn" not in d.calls and any("чек" in p for p in rep["problems"]))

# 11n. receipt/confirm без order_blockers: неоплачене/скасоване
for label, sql in (("неоплачене", "UPDATE orders SET payment_confirmed=0 WHERE internal_order_id=?"), ("скасоване", "UPDATE orders SET cancelled_at='2026-12-13T08:00:00' WHERE internal_order_id=?")):
    O = new_order("8-1000000" + ("40" if label == "неоплачене" else "41"))
    with orders_db.get_connection() as c:
        c.execute(sql, (O,))
        c.commit()
    d = Fake()
    rep = run(O, d, "receipt", "--apply", "--expect-total", "3282")
    chk(f"11n: receipt для {label} замовлення → чек НЕ видається", "ensure_receipt" not in d.calls and rep["problems"] != [])
    d = Fake()
    rep = run(O, d, "confirm", "--apply")
    chk(f"11o: confirm для {label} замовлення → 1→11 НЕ виставляється", "eva_confirm" not in d.calls and rep["problems"] != [])

# 11p. moneyback ≠ 0
O = prepared("8-100000042")
d = Fake()
d.moneyback = 150.0
rep = run(O, d, "toysi", "--apply", "--eva-ttn-from", "toysi")
chk("11p: moneyback≠0 → Toysi НЕ викликано", "toysi_submit" not in d.calls and any("moneyback" in p for p in rep["problems"]))

# 11q. _marking_ok перевіряє ІСНУВАННЯ файлу
O = prepared("8-100000043")
ems.Ledger(O, LD).update(rt_ttn="20450000000005", rt_ttn_ref="R5", marking_path=str(Path(os.environ["RT_MARKING_DIR"]) / "нема_такого.pdf"))
d = Fake()
rep = run(O, d, "rt-ttn", "--apply")
chk("11q: marking_path є, а файла нема → rt-ttn дозавантажує наліпку (нової ТТН нема)", "create_ttn" not in d.calls and d.calls.count("save_marking") == 1)
ems.Ledger(O, LD).update(marking_path=str(Path(os.environ["RT_MARKING_DIR"]) / "нема_такого.pdf"))
d = Fake()
rep = run(O, d, "rt-order", "--apply")
chk("11r: rt-order при зниклому файлі наліпки → не оформлює", "rt_order" not in d.calls and any("наліпки" in p for p in rep["problems"]))

# 11s. rt-order без ТТН — явне повідомлення
O = prepared("8-100000044")
d = Fake()
rep = run(O, d, "rt-order", "--apply")
chk("11s: rt-order без ТТН у журналі → явна відмова (не KeyError)", "rt_order" not in d.calls and any("нема ТТН RT-частини" in p for p in rep["problems"]) and not any("KeyError" in p for p in rep["problems"]))

# 11t. eva-ttn у режимі toysi виставляє eva_ttn_pushed_at
O = prepared("8-100000045")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET toysi_ttn='20450000000555', forwarded_to_toysi_at='2026-12-13T09:00:00', toysi_order_id='5' WHERE internal_order_id=?", (O,))
    c.commit()
d = Fake()
rep = run(O, d, "eva-ttn", "--apply", "--eva-ttn-from", "toysi")
chk("11t: eva-ttn toysi: ТТН передано і eva_ttn_pushed_at виставлено", rep["problems"] == [] and d.seen.get("push") == ("8-100000045", "20450000000555") and get(O)["eva_ttn_pushed_at"])
d = Fake()
rep = run(O, d, "eva-ttn", "--apply", "--eva-ttn-from", "toysi")
chk("11u: повтор після eva-ttn toysi → друге передання не робиться", "eva_push_ttn" not in d.calls)

# 11v. нагадування власнику в rt-кроках
rep = run(prepared("8-100000046"), Fake(), "rt-ttn")
chk("11v: rt-ttn нагадує, що RT-частину веде власник і де журнал", any("ЛИШЕ ВЛАСНИК" in a and "eva_split" in a for a in rep["actions"]))
mp3 = Path(os.environ["RT_MARKING_DIR"]) / "r3.pdf"
mp3.write_bytes(b"%PDF")
O = prepared("8-100000047")
ems.Ledger(O, LD).update(rt_ttn="20450000000006", rt_ttn_ref="R6", marking_path=str(mp3))
rep = run(O, Fake(), "rt-order")
chk("11w: rt-order нагадує про резерв ~2 доби й журнал; опт-ціни приховані без --show-costs", any("ЛИШЕ ВЛАСНИК" in a for a in rep["actions"]) and "wholesale_sum" not in rep["preview"] and "cost" not in json.dumps(rep["preview"]["rt_items"]))
rep = run(O, Fake(), "rt-order", "--show-costs")
chk("11x: rt-order --show-costs показує опт", "wholesale_sum" in rep["preview"])


# 11y. rt-order / eva-ttn для неоплаченого або скасованого замовлення
for label, sql in (("неоплаченого", "UPDATE orders SET payment_confirmed=0 WHERE internal_order_id=?"), ("скасованого", "UPDATE orders SET cancelled_at='2026-12-13T08:00:00' WHERE internal_order_id=?")):
    O, d = eva_case("8-1000000" + ("50" if label == "неоплаченого" else "51"), ref=False)
    ems.Ledger(O, LD).update(marking_path=str(mp3))
    with orders_db.get_connection() as c:
        c.execute(sql, (O,))
        c.commit()
    rep = run(O, d, "rt-order", "--apply")
    chk(f"11y: rt-order для {label} замовлення → не оформлює", "rt_order" not in d.calls and rep["problems"] != [])
    ems.Ledger(O, LD).update(rt_order_ref="RT1")
    d = Fake()
    rep = run(O, d, "eva-ttn", "--apply", "--eva-ttn-from", "rt")
    chk(f"11z: eva-ttn для {label} замовлення → не передає", "eva_push_ttn" not in d.calls and rep["problems"] != [])


# ── 12. rt-reseat: заміна ТТН RT-частини на ОДНЕ місце (рішення власника 13.12.2026) ──
os.environ["NP_TTN_APPLY"] = "1"
os.environ["RT_ORDER_SUBMIT"] = "1"


def legacy(oid, reserve="RT1", seats=None):
    """Замовлення після старого rt-ttn (4 місця, без rt_ttn_seats) + наліпка, за потреби резерв RoyalToys."""
    iid = prepared(oid)
    mp = Path(os.environ["RT_MARKING_DIR"]) / f"{iid}_rt.pdf"
    mp.write_bytes(b"%PDF-OLD")
    kw = dict(rt_ttn="20450000000001", rt_ttn_ref="OLDREF", rt_ttn_state="created", marking_path=str(mp))
    if reserve:
        kw.update(rt_order_ref=reserve, rt_order_state="reserved")
    if seats:
        kw["rt_ttn_seats"] = seats
    ems.Ledger(iid, LD).update(**kw)
    return iid, mp


NEWTTN = {"number": "20450000000002", "ref": "NEWREF", "cost": 60}
RS, mp = legacy("8-100000070")
before = (snap(RS), json.dumps(ems.Ledger(RS, LD).load(), sort_keys=True))
d = Fake(ttn_result=NEWTTN)
rep = run(RS, d, "rt-reseat", "--ack-old-reserve")
chk("12a: dry-run rt-reseat нічого не створює/не видаляє, журнал і БД не змінені", rep["problems"] == [] and not (set(d.calls) & MUTATING) and (snap(RS), json.dumps(ems.Ledger(RS, LD).load(), sort_keys=True)) == before)
chk("12a2: dry-run каже про ОДНЕ місце і стару ТТН", any("ОДНИМ місцем" in a for a in rep["actions"]) and rep["preview"]["old_ttn"] == "20450000000001")
d = Fake(ttn_result=NEWTTN)
rep = run(RS, d, "rt-reseat", "--apply")
chk("12b: є резерв RoyalToys без --ack-old-reserve → відмова, нічого не створено", any("ack-old-reserve" in p for p in rep["problems"]) and "create_ttn" not in d.calls and "delete_ttn" not in d.calls)
d = Fake(ttn_result=NEWTTN)
rep = run(RS, d, "rt-reseat", "--apply", "--ack-old-reserve")
L = ems.Ledger(RS, LD).load()
chk("12c: reseat --apply: рівно одна нова ТТН, claim reseat_state=creating ДО НП, потім старе видалено ПІСЛЯ створення", rep["problems"] == [] and d.calls.count("create_ttn") == 1 and d.seen["reseat_state_at_create"] == "creating" and d.calls.index("create_ttn") < d.calls.index("delete_ttn"))
chk("12d: видалено саме стару ТТН (OLDREF), не нову", d.deleted == ["OLDREF"] and L.get("rt_ttn_prev_deleted"))
chk("12e: журнал: нова ТТН/ref, rt_ttn_seats=1, reseat_state=done, старе збережено, резерв скинуто (старий — у rt_order_ref_replaced)",
    L.get("rt_ttn") == "20450000000002" and L.get("rt_ttn_ref") == "NEWREF" and L.get("rt_ttn_seats") == 1 and L.get("rt_reseat_state") == "done" and L.get("rt_ttn_prev") == "20450000000001"
    and L.get("rt_order_ref") is None and L.get("rt_order_ref_replaced") == "RT1" and L.get("rt_order_state") is None)
chk("12f: наліпка нова (stub), стара збережена окремо під _prev.pdf", Path(L["marking_path"]).read_bytes() == b"%PDF-1.4 stub" and mp.with_name(mp.stem + "_prev.pdf").read_bytes() == b"%PDF-OLD")
d = Fake(ttn_result=NEWTTN)
rep = run(RS, d, "rt-reseat", "--apply", "--ack-old-reserve")
chk("12g: повтор — ідемпотентний: ні нової ТТН, ні повторного видалення", rep["problems"] == [] and "create_ttn" not in d.calls and "delete_ttn" not in d.calls and any("уже з ОДНИМ місцем" in a for a in rep["actions"]))
d = Fake()
rep = run(RS, d, "rt-order", "--apply")
chk("12h: після reseat rt-order оформляє НОВИЙ резерв із НОВОЮ ТТН", rep["problems"] == [] and d.seen.get("rt_ttn_arg") == "20450000000002")

# збій видалення старої: нова записана, повтор видаляє лише стару
RD, _ = legacy("8-100000071")
d = Fake(ttn_result=NEWTTN)
d.delete_fail = RuntimeError("np down")
rep = run(RD, d, "rt-reseat", "--apply", "--ack-old-reserve")
L = ems.Ledger(RD, LD).load()
chk("12i: НП не видалила стару → проблема, але нова ТТН уже в журналі, prev_deleted порожнє", any("не видалено" in p for p in rep["problems"]) and L.get("rt_ttn") == "20450000000002" and not L.get("rt_ttn_prev_deleted"))
d = Fake(ttn_result=NEWTTN)
rep = run(RD, d, "rt-reseat", "--apply", "--ack-old-reserve")
L = ems.Ledger(RD, LD).load()
chk("12j: повтор — НОВУ ТТН не створює, лише видаляє стару OLDREF", rep["problems"] == [] and "create_ttn" not in d.calls and d.deleted == ["OLDREF"] and L.get("rt_ttn_prev_deleted"))
d = Fake()
d.delete_fail = False
RD2, _ = legacy("8-100000072")
rep = run(RD2, d, "rt-reseat", "--apply", "--ack-old-reserve")
chk("12k: delete_ttn повернув False (ворота/НП) → проблема, prev_deleted порожнє", any("не видалили" in p for p in rep["problems"]) and not ems.Ledger(RD2, LD).load().get("rt_ttn_prev_deleted"))

# збій створення нової: claim лишається, автоповтору нема, стару НЕ видаляє
RF, _ = legacy("8-100000073")
d = Fake(ttn_result=RuntimeError("timeout"))
rep = run(RF, d, "rt-reseat", "--apply", "--ack-old-reserve")
L = ems.Ledger(RF, LD).load()
chk("12l: збій створення → проблема; стару ТТН не видалено; журнал лишився зі старою як чинною + claim", rep["problems"] != [] and "delete_ttn" not in d.calls and L.get("rt_ttn") == "20450000000001" and L.get("rt_reseat_state") == "creating")
d = Fake(ttn_result=NEWTTN)
rep = run(RF, d, "rt-reseat", "--apply", "--ack-old-reserve")
chk("12m: невідомий результат → автоповтору нема (друга платна ТТН)", "create_ttn" not in d.calls and any("невідомий" in p for p in rep["problems"]))
RN, _ = legacy("8-100000074")
d = Fake(ttn_result={"number": None, "ref": "X"})
rep = run(RN, d, "rt-reseat", "--apply", "--ack-old-reserve")
chk("12n: НП не повернула номер → claim лишається, стару не видаляє", rep["problems"] != [] and "delete_ttn" not in d.calls and ems.Ledger(RN, LD).load().get("rt_reseat_state") == "creating")

# ворота й передумови
RG, _ = legacy("8-100000075")
os.environ.pop("NP_TTN_APPLY")
d = Fake(ttn_result=NEWTTN)
rep = run(RG, d, "rt-reseat", "--apply", "--ack-old-reserve")
chk("12o: без NP_TTN_APPLY=1 — не створює, claim НЕ ставиться", any("NP_TTN_APPLY" in p for p in rep["problems"]) and "create_ttn" not in d.calls and not ems.Ledger(RG, LD).load().get("rt_reseat_state"))
os.environ["NP_TTN_APPLY"] = "1"
os.environ.pop("RT_ORDER_SUBMIT")
d = Fake(ttn_result=NEWTTN)
rep = run(RG, d, "rt-reseat", "--apply", "--ack-old-reserve")
chk("12p: без RT_ORDER_SUBMIT=1 — не створює", any("RT_ORDER_SUBMIT" in p for p in rep["problems"]) and "create_ttn" not in d.calls)
os.environ["RT_ORDER_SUBMIT"] = "1"
d = Fake(ttn_result=NEWTTN)
d.cabinet_ready = False
rep = run(RG, d, "rt-reseat", "--apply", "--ack-old-reserve")
chk("12q: кабінет RoyalToys не готовий — не створює", "create_ttn" not in d.calls and rep["problems"] != [])
for st in (9, 10, 5):
    d = Fake(ttn_result=NEWTTN)
    d.eva_status = st
    rep = run(RG, d, "rt-reseat", "--apply", "--ack-old-reserve")
    chk(f"12r: живий статус EVA {st} → не створює/не видаляє", "create_ttn" not in d.calls and "delete_ttn" not in d.calls and rep["problems"] != [])
d = Fake(ttn_result=NEWTTN)
d.eva_status = RuntimeError("down")
rep = run(RG, d, "rt-reseat", "--apply", "--ack-old-reserve")
chk("12s: статус EVA не прочитано (--apply) → fail-closed", "create_ttn" not in d.calls and rep["problems"] != [])
RE, _ = legacy("8-100000076")
ems.Ledger(RE, LD).update(eva_ttn_pushed="x")
d = Fake(ttn_result=NEWTTN)
rep = run(RE, d, "rt-reseat", "--apply", "--ack-old-reserve")
chk("12t: ТТН уже передано в EVA → заміна заборонена", "create_ttn" not in d.calls and any("EVA" in p for p in rep["problems"]))
RR = prepared("8-100000077", receipt=False)
ems.Ledger(RR, LD).update(rt_ttn="20450000000001", rt_ttn_ref="OLDREF")
d = Fake(ttn_result=NEWTTN)
rep = run(RR, d, "rt-reseat", "--apply")
chk("12u: чек не видано → не створює", "create_ttn" not in d.calls and any("чек" in p for p in rep["problems"]))
RX = prepared("8-100000078")
d = Fake(ttn_result=NEWTTN)
rep = run(RX, d, "rt-reseat", "--apply")
chk("12v: у журналі нема ТТН → відмова (спершу rt-ttn)", "create_ttn" not in d.calls and rep["problems"] != [])
RO, _ = legacy("8-100000079")
ems.Ledger(RO, LD).update(rt_order_state="ordering")
d = Fake(ttn_result=NEWTTN)
rep = run(RO, d, "rt-reseat", "--apply", "--ack-old-reserve")
chk("12w: rt-order у стані ordering (невідомо) → не чіпаємо ТТН", "create_ttn" not in d.calls and rep["problems"] != [])

# ТТН, створена вже з одним місцем (rt-ttn), reseat не чіпає; без резерву --ack не потрібен
R1, _ = legacy("8-100000080", reserve=None, seats=1)
d = Fake(ttn_result=NEWTTN)
rep = run(R1, d, "rt-reseat", "--apply")
chk("12x: ТТН уже з одним місцем — нічого не робить (ні створення, ні видалення)", rep["problems"] == [] and "create_ttn" not in d.calls and "delete_ttn" not in d.calls)
R2, _ = legacy("8-100000081", reserve=None)
d = Fake(ttn_result=NEWTTN)
rep = run(R2, d, "rt-reseat", "--apply")
chk("12y: старе замовлення без резерву — --ack-old-reserve не потрібен, заміна проходить", rep["problems"] == [] and d.calls.count("create_ttn") == 1)
R3 = prepared("8-100000082")
d = Fake()
run(R3, d, "rt-ttn", "--apply")
chk("12z: rt-ttn пише rt_ttn_seats=1 (ТТН від нашого LiveDeps — одне місце)", ems.Ledger(R3, LD).load().get("rt_ttn_seats") == 1)

# захист: «стара» ТТН збігається з поточною (зіпсований журнал) → поточну НЕ видаляємо
RC, _ = legacy("8-100000084", reserve=None, seats=1)
ems.Ledger(RC, LD).update(rt_ttn_prev="20450000000001", rt_ttn_prev_ref="OLDREF")      # OLDREF == rt_ttn_ref
d = Fake()
rep = run(RC, d, "rt-reseat", "--apply")
chk("12ad: prev_ref == поточний ref → delete_ttn НЕ викликається, є проблема", "delete_ttn" not in d.calls and any("збігається" in p for p in rep["problems"]))

# lock для rt-reseat
RL, _ = legacy("8-100000083")
(LD / f"{RL}.lock").write_text("pid=1 step=rt-reseat at=old", encoding="utf-8")
d = Fake(ttn_result=NEWTTN)
rep = run(RL, d, "rt-reseat", "--apply", "--ack-old-reserve")
chk("12aa: чужий lock → rt-reseat не стартує", any("lock" in p for p in rep["problems"]) and "create_ttn" not in d.calls)
chk("12ab: rt-reseat у LOCKED_STEPS і STEPS", "rt-reseat" in ems.LOCKED_STEPS and "rt-reseat" in ems.STEPS)

# LiveDeps: ОДНЕ місце справді передається в np_ttn (Fake це не перевіряє)
import np_ttn as _np  # noqa: E402
_calls = []
_orig = (_np.create_ttn, _np.delete_ttn, _np.with_supplier_dims)
_np.create_ttn = lambda o, apply=False, **kw: (_calls.append(("create", apply, kw)) or {"number": "1", "ref": "r", "price": {"cost": 1}})
_np.delete_ttn = lambda ref, apply=False: (_calls.append(("delete", ref, apply)) or True)
_np.with_supplier_dims = lambda o: o
try:
    ld = object.__new__(ems.LiveDeps)
    ld.create_ttn({"items": []})
    ld.ttn_dry_run({"items": []})
    ld.delete_ttn("OLD")
finally:
    _np.create_ttn, _np.delete_ttn, _np.with_supplier_dims = _orig
chk("12ac: LiveDeps.create_ttn / ttn_dry_run передають one_seat=True, delete_ttn — apply=True", _calls == [("create", True, {"one_seat": True}), ("create", False, {"one_seat": True}), ("delete", "OLD", True)])


# ── 13. rt-confirm («З балансу») ──
C1 = new_order("8-086580601", receipt=True)
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET status='new' WHERE internal_order_id=?", (C1,)); c.commit()
os.environ["RT_ORDER_SUBMIT"] = "1"
os.environ["RT_AUTO_CONFIRM"] = "1"
d = Fake()
rep = run(C1, d, "rt-confirm", "--apply")
chk("13a: без резерву в журналі → проблема, жодного виклику кабінету", rep["problems"] != [] and not [x for x in d.calls if x.startswith("rt_confirm")])
ems.Ledger(C1, LD).update(rt_order_ref="RT123456", rt_order_state="ordered")
d = Fake()
rep = run(C1, d, "rt-confirm", "--apply")
chk("13b: резерв є, а rt_total нема → не тиснемо, кабінет не чіпаємо", any("rt_total" in p for p in rep["problems"]) and not [x for x in d.calls if x.startswith("rt_confirm")])
ems.Ledger(C1, LD).update(rt_total=941.05)
d = Fake()
rep = run(C1, d, "rt-confirm")
chk("13c: dry-run — лише перевірка кабінету (apply=False), журнал без claim, сума/номер у виклик передані", d.calls.count("rt_confirm_check") == 1 and "rt_confirm_apply" not in d.calls and d.seen["confirm_args"] == ("RT123456", 941.05, False) and ems.Ledger(C1, LD).load().get("rt_confirm_state") is None and rep["problems"] == [])
os.environ.pop("RT_ORDER_SUBMIT")
d = Fake()
rep = run(C1, d, "rt-confirm", "--apply")
chk("13d: --apply без RT_ORDER_SUBMIT=1 → не тискає", any("RT_ORDER_SUBMIT" in p for p in rep["problems"]) and "rt_confirm_apply" not in d.calls)
os.environ["RT_ORDER_SUBMIT"] = "1"
os.environ.pop("RT_AUTO_CONFIRM")
d = Fake()
rep = run(C1, d, "rt-confirm", "--apply")
chk("13e: --apply без RT_AUTO_CONFIRM=1 → не тискає", any("RT_AUTO_CONFIRM" in p for p in rep["problems"]) and "rt_confirm_apply" not in d.calls)
os.environ["RT_AUTO_CONFIRM"] = "1"
d = Fake()
d.confirm_result = lambda apply: {"ready": False, "unknown_status": True, "problems": ["статус невідомий"], "status_block": "RT123456 Новий"}
rep = run(C1, d, "rt-confirm", "--apply")
chk("13f: статус «Новий» (менеджер RT ще не виставив оплату) → чекаємо: НЕ проблема, НЕ клік, claim нема", rep["problems"] == [] and "rt_confirm_apply" not in d.calls and ems.Ledger(C1, LD).load().get("rt_confirm_state") is None and any("чекаємо" in a for a in rep["actions"]))
d = Fake()
d.confirm_result = lambda apply: {"ready": False, "low_balance": True, "problems": ["недостатньо балансу: доступно 10, потрібно 941.05"]}
rep = run(C1, d, "rt-confirm", "--apply")
chk("13g: мало балансу → проблема, НЕ клік", rep["problems"] != [] and "rt_confirm_apply" not in d.calls)
d = Fake()
d.eva_status = 10
rep = run(C1, d, "rt-confirm", "--apply")
chk("13h: EVA скасовано (10) → не тискає", rep["problems"] != [] and "rt_confirm_apply" not in d.calls)
d = Fake()
d.confirm_result = lambda apply: {"ready": True, "confirmed": False, "clicked": False, "problems": ["посилання змінилось"]} if apply else {"ready": True, "confirmed": False, "clicked": False, "problems": []}
rep = run(C1, d, "rt-confirm", "--apply")
chk("13i: клік не виконано → проблема, claim знято (повтор можливий)", rep["problems"] != [] and ems.Ledger(C1, LD).load().get("rt_confirm_state") is None)
d = Fake()
d.confirm_result = lambda apply: {"ready": True, "confirmed": False, "clicked": True, "problems": ["результат невідомий"]} if apply else {"ready": True, "confirmed": False, "clicked": False, "problems": []}
rep = run(C1, d, "rt-confirm", "--apply")
chk("13j: клік був, результат невідомий → claim 'confirming' лишається", rep["problems"] != [] and ems.Ledger(C1, LD).load().get("rt_confirm_state") == "confirming")
d = Fake()
rep = run(C1, d, "rt-confirm", "--apply")
chk("13k: після невідомого результату — автоповтору нема (жодного кліку, жодного звернення до кабінету)", any("невідомий" in p for p in rep["problems"]) and not [x for x in d.calls if x.startswith("rt_confirm")])
ems.Ledger(C1, LD).update(rt_confirm_state=None)
d = Fake()
rep = run(C1, d, "rt-confirm", "--apply")
L = ems.Ledger(C1, LD).load()
claim_at_click = d.seen.get("confirm_ledger_state")
chk("13l: успіх → один клік apply, rt_confirmed_at і баланси в журналі, стан confirmed", rep["problems"] == [] and d.calls.count("rt_confirm_apply") == 1 and d.seen["confirm_args"] == ("RT123456", 941.05, True) and L.get("rt_confirm_state") == "confirmed" and L.get("rt_confirmed_at") and L.get("rt_balance_after") == 1058.95)
chk("13l2: у момент кліку «З балансу» claim уже стоїть у журналі (claim ДО кліку)", claim_at_click == "confirming")
d = Fake()
rep = run(C1, d, "rt-confirm", "--apply")
chk("13m: повтор після успіху — другого списання нема", not [x for x in d.calls if x.startswith("rt_confirm")] and rep["problems"] == [])
# 13n. два одночасні --apply → рівно один клік
C2 = new_order("8-086580602", receipt=True)
ems.Ledger(C2, LD).update(rt_order_ref="RT123457", rt_order_state="ordered", rt_total=500.0)
def mk_slow_confirm():
    d = Fake()
    def cr(apply):
        if apply:
            time.sleep(0.6)
        return {"ready": True, "confirmed": apply, "clicked": apply, "problems": [], "balance_before": 900.0, "balance_after": 400.0}
    d.confirm_result = cr
    return d
out, deps2 = race(C2, "rt-confirm", mk_slow_confirm)
chk("13n: два одночасні rt-confirm --apply → рівно ОДИН клік «З балансу» (замок кроку)", sum(x.calls.count("rt_confirm_apply") for x in deps2) == 1)
before_c = snap(C1)
run(C1, Fake(), "rt-confirm")
chk("13p: rt-confirm dry-run не змінює БД замовлення", snap(C1) == before_c)
chk("13q: rt-confirm у списку кроків і в LOCKED_STEPS (apply береться під замком)", "rt-confirm" in ems.STEPS and "rt-confirm" in ems.LOCKED_STEPS and "rt-confirm" in ems.STEP_FUNCS)


# 13r–13w. зауваження аудиту #2768 (F1/F2/F3/F6)
C3 = new_order("8-086580603", receipt=True)
ems.Ledger(C3, LD).update(rt_order_ref="RT123458", rt_order_state="ordered", rt_total=300.0)
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET rt_state='rt_ordered' WHERE internal_order_id=?", (C3,)); c.commit()
d = Fake()
rep = run(C3, d, "rt-confirm", "--apply")
chk("13r (F2): rt_state='rt_ordered' (веде runner) → rt-confirm не тисне і кабінет не чіпає", any("rt_state" in p for p in rep["problems"]) and not [x for x in d.calls if x.startswith("rt_confirm")])
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET rt_state='manual' WHERE internal_order_id=?", (C3,)); c.commit()
d = Fake()
def raise_not_clicked(apply):
    if apply:
        raise ems.NotClicked("сесія не прийнята")
    return {"ready": True, "confirmed": False, "clicked": False, "problems": []}
d.confirm_result = raise_not_clicked
rep = run(C3, d, "rt-confirm", "--apply")
chk("13s (F3): збій ДО кліку (NotClicked) → claim знято, повтор можливий", rep["problems"] != [] and ems.Ledger(C3, LD).load().get("rt_confirm_state") is None)
d = Fake()
def raise_unknown(apply):
    if apply:
        raise RuntimeError("браузер впав")
    return {"ready": True, "confirmed": False, "clicked": False, "problems": []}
d.confirm_result = raise_unknown
rep = run(C3, d, "rt-confirm", "--apply")
chk("13t (F3): інший виняток під час кліку → claim 'confirming' лишається (результат невідомий)", any("НЕВІДОМИЙ" in p for p in rep["problems"]) and ems.Ledger(C3, LD).load().get("rt_confirm_state") == "confirming")
d = Fake()
rep = run(C3, d, "rt-confirm", "--apply")
chk("13u: після винятку — автоповтору нема", not [x for x in d.calls if x.startswith("rt_confirm")])
# 13y (аудит retro #2768): rt-confirm не тисне при незавершеному reseat/rt-ttn (creating)
for nm in ("rt_reseat_state", "rt_ttn_state"):
    C6 = new_order("8-0865807" + str(len(nm)), receipt=True)
    ems.Ledger(C6, LD).update(rt_order_ref="RT123460", rt_order_state="ordered", rt_total=300.0, **{nm: "creating"})
    with orders_db.get_connection() as c:
        c.execute("UPDATE orders SET rt_state='manual', forwarded_to_toysi_at='2026-12-13T10:00:00' WHERE internal_order_id=?", (C6,)); c.commit()
    d = Fake()
    rep = run(C6, d, "rt-confirm", "--apply")
    chk(f"13y: rt-confirm при {nm}=creating → проблема, кабінет не чіпаємо, клік не робиться", any("creating" in p or "ТТН" in p for p in rep["problems"]) and not [x for x in d.calls if x.startswith("rt_confirm")])
# F1: reseat не чіпає вже підтверджений/підтверджуваний резерв
for nm, upd in (("rt_confirmed_at", {"rt_confirmed_at": "2026-12-15T10:00:00"}), ("rt_confirm_state=confirming", {"rt_confirm_state": "confirming"})):
    C4 = new_order("8-0865806" + str(10 + len(nm) % 7) + str(len(nm)), receipt=True)
    ems.Ledger(C4, LD).update(rt_ttn="20450000000009", rt_ttn_ref="REFX", rt_ttn_seats=4, rt_order_ref="RT123459", rt_order_state="ordered", rt_total=300.0, **upd)
    with orders_db.get_connection() as c:
        c.execute("UPDATE orders SET rt_state='manual', forwarded_to_toysi_at='2026-12-13T10:00:00' WHERE internal_order_id=?", (C4,)); c.commit()
    d = Fake()
    rep = run(C4, d, "rt-reseat", "--apply", "--ack-old-reserve")
    chk(f"13v (F1): reseat при {nm} → відмова, нової ТТН нема", any("підтверджено" in p for p in rep["problems"]) and "create_ttn" not in d.calls)
# F1: після успішного reseat сліди підтвердження обнулені
C5 = new_order("8-086580620", receipt=True)
ems.Ledger(C5, LD).update(rt_ttn="20450000000009", rt_ttn_ref="REFX", rt_ttn_seats=4, rt_order_ref="RT123460", rt_order_state="ordered", rt_total=300.0, rt_confirm_state="confirming")
ems.Ledger(C5, LD).update(rt_confirm_state=None)
d = Fake()
rep = run(C5, d, "rt-reseat", "--apply", "--ack-old-reserve")
L5 = ems.Ledger(C5, LD).load()
chk("13w (F1): після reseat rt_total/rt_confirm_state/rt_confirmed_at обнулені разом з rt_order_ref", rep["problems"] == [] and L5.get("rt_order_ref") is None and L5.get("rt_total") is None and L5.get("rt_confirmed_at") is None and L5.get("rt_confirm_state") is None)
# F6: LiveDeps.rt_confirm передає apply і перекладає OrderError у NotClicked
import rt_cabinet as _rc
_orig_cfb = _rc.confirm_from_balance
_seen = []
try:
    _rc.confirm_from_balance = lambda ref, total, apply=False: (_seen.append((ref, total, apply)) or {"ready": True})
    _ld = ems.LiveDeps.__new__(ems.LiveDeps)
    _ld.rt_confirm("RT123456", 10.0, True)
    def _boom(ref, total, apply=False):
        raise _rc.OrderError("сесія не прийнята")
    _rc.confirm_from_balance = _boom
    try:
        _ld.rt_confirm("RT123456", 10.0, False); _nc = False
    except ems.NotClicked:
        _nc = True
finally:
    _rc.confirm_from_balance = _orig_cfb
chk("13x (F6): LiveDeps.rt_confirm → confirm_from_balance(ref,total,apply) і OrderError → NotClicked", _seen == [("RT123456", 10.0, True)] and _nc)

# ── 9. CLI ──
code = ems.main(["--order", "8-nonexistent", "park"], deps=Fake(), db_path=None, ledger_dir=LD)
chk("9a: main: нема замовлення → код виходу 1", code == 1)
code = ems.main(["--order", "8-086580537", "plan"], deps=Fake(), ledger_dir=LD)
chk("9b: main plan → 0", code == 0)

print(f"\n{'ВСЕ ОК' if not F else 'ПРОВАЛИ: ' + str(len(F))}")
sys.exit(1 if F else 0)
