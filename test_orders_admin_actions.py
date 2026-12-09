#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_orders_admin_actions.py — кнопки «Скасувати» / «Відпустити» в панелі замовлень (запит власника 09.12.2026).
ACTION_SCRIPT виконується проти ТИМЧАСОВОЇ orders.db (runner підміняє ssh: той самий скрипт, той самий argv). Перевіряє: лише ASCII у скрипті; відмови ДО ssh (погана дія/id); дозволи й відмови за станом
(не-сайт, оплачене карткою, є ТТН, RT/KV, уже скасоване); скасоване не потрапляє в get_orders_ready_to_forward; форварднуте → попередження про Toysi; release лише для held_review; збої ssh/таймаут/не-JSON;
маршрут /api/orders/act: CSRF 403 без X-Panel, з ним — виклик orders_admin.act."""
import http.client
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
TMP = tempfile.mkdtemp()
os.environ["ORDERS_DB_PATH"] = os.path.join(TMP, "orders.db")
sys.path.insert(0, str(Path(__file__).parent))
import orders_admin as oa  # noqa: E402
import orders_db  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


orders_db.init_db()
base = {"platform": "site", "payment_method": "cod", "payment_confirmed": 0, "customer_name": "Олена Коваленко", "phone": "380671234890", "np_branch": "Київ, Відділення №1", "items": [{"toysi_code": "100", "name": "x", "qty": 1, "price": 50}], "carrier": "nova_poshta", "status": "new"}
with orders_db.get_connection() as c:
    for oid, kw in (("PT-COD1", {}), ("PT-FWD1", {}), ("PT-PAID1", {"payment_method": "prepaid"}), ("PT-TTN1", {}), ("PT-RT1", {}), ("PT-HELD1", {"status": "held_review"}), ("PT-UNPAID1", {"payment_method": "prepaid", "status": "awaiting_manual_confirmation"}),
                    ("PT-PROM1", {"platform": "prom"})):
        orders_db.insert_order(c, dict(base, order_id=oid, **kw))
    c.execute("UPDATE orders SET forwarded_to_toysi_at='2026-12-09T10:00:00', toysi_order_id='100463165', status='forwarded_to_supplier' WHERE order_id='PT-FWD1'")
    c.execute("UPDATE orders SET payment_confirmed=1 WHERE order_id='PT-PAID1'")
    c.execute("UPDATE orders SET toysi_ttn='20451580000001', status='forwarded_to_supplier', forwarded_to_toysi_at='2026-12-09T10:00:00' WHERE order_id='PT-TTN1'")
    c.execute("UPDATE orders SET rt_state='rt_ordered' WHERE order_id='PT-RT1'")
    c.commit()


class R:
    def __init__(self, rc=0, out=b"", err=b""):
        self.returncode, self.stdout, self.stderr = rc, out, err


calls = []


def local_runner(cmd, **kw):
    """Те саме, що ssh: `python - <action> <oid>` зі скриптом на stdin, cwd = тека з orders.db."""
    calls.append(cmd)
    tail = cmd[-1].split("python3 - ", 1)[1].split()
    env = dict(os.environ)
    p = subprocess.run([sys.executable, "-", *tail], input=kw["input"], capture_output=True, cwd=TMP, env=env, timeout=30)
    return R(p.returncode, p.stdout, p.stderr)


chk("ACTION_SCRIPT лише ASCII (кирилиця через stdin ssh ламається)", oa.ACTION_SCRIPT.encode("ascii") is not None)
chk("погана дія → відмова ДО ssh", oa.act("delete", "site_PT-COD1", runner=local_runner)["code"] == "bad_action" and not calls)
for bad in ("site_PT-COD1; rm -rf /", "PT-COD1", "site_", "site_PT-$(id)", "site_PT-COD1\nX", "../x"):
    chk(f"погане id {bad!r} → відмова ДО ssh", oa.act("cancel", bad, runner=local_runner)["code"] == "bad_id")
chk("жодного ssh-виклику для поганих запитів", not calls)

r = oa.act("cancel", "site_PT-COD1", runner=local_runner)
chk("cancel COD (не передано) → ok, code cancelled", r["ok"] and r["code"] == "cancelled")
with orders_db.get_connection() as c:
    row = c.execute("SELECT status, delivery_status, cancelled_at, cancel_reason FROM orders WHERE order_id='PT-COD1'").fetchone()
    ready = [x["internal_order_id"] for x in orders_db.get_orders_ready_to_forward(c)]
chk("у базі: status/delivery_status cancelled, cancelled_at і причина проставлені", row[0] == "cancelled" and row[1] == "cancelled" and row[2] and row[3])
chk("скасоване COD НЕ потрапляє в get_orders_ready_to_forward", "site_PT-COD1" not in ready)
chk("повторне cancel ідемпотентне (already_cancelled)", oa.act("cancel", "site_PT-COD1", runner=local_runner)["code"] == "already_cancelled")

r = oa.act("cancel", "site_PT-FWD1", runner=local_runner)
chk("cancel вже переданого в Toysi → ok + попередження з номером Toysi", r["ok"] and r["code"] == "cancelled_forwarded" and "100463165" in r["msg"] and "Toysi" in r["msg"])
for oid, code in (("PT-PAID1", "paid"), ("PT-TTN1", "shipped"), ("PT-RT1", "supplier")):
    r = oa.act("cancel", "site_" + oid, runner=local_runner)
    chk(f"cancel {oid} → відмова {code}", (not r["ok"]) and r["code"] == code)
chk("cancel Prom-замовлення: id не 'site_…' → відмова ще в act (bad_id), ssh не викликається", oa.act("cancel", "prom_PT-PROM1", runner=local_runner)["code"] == "bad_id")
_p = subprocess.run([sys.executable, "-", "cancel", "prom_PT-PROM1"], input=oa.ACTION_SCRIPT.encode("ascii"), capture_output=True, cwd=TMP)
chk("друга лінія оборони: сам скрипт на не-site → not_site і база не змінена", json.loads(_p.stdout.decode().splitlines()[-1])["code"] == "not_site")
with orders_db.get_connection() as c:
    st = {x["order_id"]: (x["status"], x["cancelled_at"]) for x in c.execute("SELECT order_id, status, cancelled_at FROM orders WHERE order_id IN ('PT-PAID1','PT-TTN1','PT-RT1','PT-PROM1')")}
chk("відмовлені замовлення у базі НЕ змінились", all(v[1] is None and v[0] != "cancelled" for v in st.values()))
chk("cancel неоплаченого prepaid → ok", oa.act("cancel", "site_PT-UNPAID1", runner=local_runner)["ok"])
chk("cancel неіснуючого → not_found", oa.act("cancel", "site_PT-NOPE99", runner=local_runner)["code"] == "not_found")

with orders_db.get_connection() as c:
    c.execute("INSERT INTO orders (internal_order_id, order_id, platform, status, payment_method, payment_confirmed, items, created_at) VALUES ('site_PT-NORM99','PT-NORM99','site','new','cod',0,'[]','2026-12-09T10:00:00')")
    c.commit()
chk("release звичайного (status new) → not_held", oa.act("release", "site_PT-NORM99", runner=local_runner)["code"] == "not_held")
with orders_db.get_connection() as c:
    before = [x["internal_order_id"] for x in orders_db.get_orders_ready_to_forward(c)]
chk("утримане (held_review) ДО release НЕ в черзі форварду", "site_PT-HELD1" not in before)
r = oa.act("release", "site_PT-HELD1", runner=local_runner)
chk("release утриманого → ok released", r["ok"] and r["code"] == "released")
with orders_db.get_connection() as c:
    after = [x["internal_order_id"] for x in orders_db.get_orders_ready_to_forward(c)]
chk("після release замовлення потрапляє в чергу форварду", "site_PT-HELD1" in after)

chk("ssh код 255 → ok False з текстом", oa.act("cancel", "site_PT-COD1", runner=lambda c, **k: R(255, b"", b"Permission denied"))["ok"] is False)


def to(cmd, **kw):
    raise subprocess.TimeoutExpired(cmd, 1)


chk("таймаут → ok False «стан невідомий»", (lambda x: (not x["ok"]) and "невідом" in x["msg"])(oa.act("cancel", "site_PT-COD1", runner=to)))
chk("не-JSON → ok False", oa.act("cancel", "site_PT-COD1", runner=lambda c, **k: R(0, b"garbage"))["ok"] is False)
chk("команда ssh: BatchMode і id у кінці без шелл-метасимволів", "BatchMode=yes" in calls[0] and calls[0][-1].endswith("python3 - cancel site_PT-COD1"))

# ── панель: підпис стану «утримано»
from datetime import datetime  # noqa: E402
NOW = datetime(2026, 12, 9, 15, 0, 0)
st = oa.stage({"platform": "site", "status": "held_review", "payment_method": "cod", "payment_confirmed": 0, "created_at": "2026-12-09T14:50:00"}, NOW)
chk("stage: held_review → «held», потребує уваги", st[0] == "held" and st[2] is True)
st2 = oa.stage({"platform": "site", "status": "held_review", "cancelled_at": "2026-12-09T14:55:00", "payment_method": "cod", "payment_confirmed": 0, "created_at": "2026-12-09T14:50:00"}, NOW)
chk("stage: утримане, потім скасоване → «cancelled» (не червоне)", st2[0] == "cancelled" and st2[2] is False)

# ── маршрут панелі
import control_panel as cp  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402
got = {}
orig = oa.act
oa.act = lambda action, oid, runner=None: got.update(a=action, i=oid) or {"ok": True, "code": "cancelled", "msg": "ok"}
srv = ThreadingHTTPServer(("127.0.0.1", 0), cp.Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


def post(headers):
    h = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h.request("POST", "/api/orders/act", body=json.dumps({"action": "cancel", "id": "site_PT-COD1"}), headers=headers)
    r = h.getresponse()
    return r.status, r.read().decode("utf-8")


s1, _ = post({"Content-Type": "application/json"})
chk("панель: /api/orders/act без X-Panel → 403, дія НЕ виконана", s1 == 403 and not got)
s2, b2 = post({"Content-Type": "application/json", "X-Panel": "1"})
chk("панель: з X-Panel → 200 і orders_admin.act викликано з (cancel, id)", s2 == 200 and got == {"a": "cancel", "i": "site_PT-COD1"})
oa.act = lambda action, oid, runner=None: {"ok": False, "code": "paid", "msg": "no"}
s3, _ = post({"Content-Type": "application/json", "X-Panel": "1"})
chk("панель: відмова дії → 409", s3 == 409)
h = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
h.request("GET", "/")
page = h.getresponse().read().decode("utf-8")
chk("сторінка панелі має кнопки: ordAct/ordButtons і підтвердження confirm", "ordAct" in page and "ordButtons" in page and "confirm(" in page)
oa.act = orig
srv.shutdown()
print("FAILED:", F if F else "none")
sys.exit(1 if F else 0)
