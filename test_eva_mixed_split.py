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
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ["ORDERS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "orders.db")
os.environ.pop("NP_TTN_APPLY", None)
os.environ.pop("RT_ORDER_SUBMIT", None)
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

    def _c(self, name, *a):
        self.calls.append(name)

    def load_supplier(self):
        return SUP

    def eva_live_status(self, oid):
        self._c("eva_live_status")
        return 1

    def ensure_receipt(self, conn, order):
        self._c("ensure_receipt")
        self.seen["receipt_items"] = [i["toysi_code"] for i in order["items"]]
        orders_db.mark_checkbox_ettn_registered(conn, order["internal_order_id"], "RCPT1")
        return True

    def eva_precheck(self, conn, order):
        self._c("eva_precheck")
        return self.precheck

    def toysi_build(self, order):
        self._c("toysi_build")
        self.seen["build_items"] = [i["toysi_code"] for i in order["items"]]
        return {"internal_order_id": order["internal_order_id"], "items": order["items"], "moneyback": 0.0, "first_name": "Іван", "last_name": "Іваненко", "phone": "380671112233",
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
        if isinstance(self.ttn_result, Exception):
            raise self.ttn_result
        return self.ttn_result

    def save_marking(self, ref, path):
        self._c("save_marking")

    def rt_dry_run(self, items, recipient):
        self._c("rt_dry_run")
        return {"ready": True, "cart_total": 1080}

    def rt_order(self, items, ttn, pdf, recipient):
        self._c("rt_order")
        self.seen["rt_items"] = [i["toysi_code"] for i in items]
        self.seen["rt_ledger_state"] = self.ledger.load().get("rt_order_state") if self.ledger else None
        return self.rt_result

    def rt_final_ok(self):
        return True

    def eva_push_ttn(self, oid, ttn):
        self._c("eva_push_ttn")
        self.seen["push"] = (oid, ttn)


MUTATING = {"ensure_receipt", "toysi_submit", "marketplace_accept", "create_ttn", "save_marking", "rt_order", "eva_push_ttn"}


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
rep = run(IID, d, "plan", "--expect-total", "3282")
chk("2a: plan без проблем, RT-аркуш із 5 рядків, опт-сума", rep["problems"] == [] and len(rep["preview"]["rt_worksheet"]) == 5 and rep["preview"]["rt_wholesale_sum"] == round(1800 * 0.6, 2))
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
chk("5a: без чека — відмова, Toysi не викликано", any("чек не видано" in p for p in rep["problems"]) and "toysi_submit" not in d.calls)
d = Fake()
rep = run(IID, d, "toysi", "--apply")
chk("5b: без --eva-ttn-from — відмова", any("--eva-ttn-from" in p for p in rep["problems"]) and "toysi_submit" not in d.calls)
d = Fake()
rep = run(IID, d, "toysi", "--eva-ttn-from", "toysi")
out = json.dumps(rep, ensure_ascii=False)
chk("5c: dry-run: payload показано, ключів нема, Toysi-позиції лише цифрові", "SECRET-MUST-NOT-LEAK" not in out and "auth_key" not in out and d.seen["build_items"] == [c for c, _, _ in TOYSI] and "toysi_submit" not in d.calls)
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
chk("8d: повторна передача блокується (12→12 EVA не дозволяє)", "eva_push_ttn" not in d.calls and rep["problems"] == [])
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

# ── 9. CLI ──
code = ems.main(["--order", "8-nonexistent", "park"], deps=Fake(), db_path=None, ledger_dir=LD)
chk("9a: main: нема замовлення → код виходу 1", code == 1)
code = ems.main(["--order", "8-086580537", "plan"], deps=Fake(), ledger_dir=LD)
chk("9b: main plan → 0", code == 0)

print(f"\n{'ВСЕ ОК' if not F else 'ПРОВАЛИ: ' + str(len(F))}")
sys.exit(1 if F else 0)
