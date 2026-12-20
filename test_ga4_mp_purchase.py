#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_ga4_mp_purchase.py - серверний GA4 purchase (Measurement Protocol, 20.12.2026). Усі дані синтетичні, мережі нема (sender підмінено).
Інваріанти: (1) attribution приймає ga_cid/ga_sid лише цифрового формату; (2) app.js читає cookie _ga/_ga_<ID> у ga_cid/ga_sid (node), не зберігає їх у localStorage;
(3) браузер отримав paid:true -> ga_browser_paid_at -> сервер мовчить; (4) пауза GRACE_MIN від першого спостереження; (5) один раз на замовлення, спроби обмежені;
(6) не шлемо: нема секрету, нема ga_cid, COD, неоплачене, sandbox/скасоване/утримане, змішаний кошик, старше LOOKBACK; (7) у тілі немає ПІБ/телефону/email/адреси; (8) секрет не потрапляє у вивід."""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["ORDERS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "orders.db")
os.environ.pop("GA4_MP_API_SECRET", None)
sys.path.insert(0, str(Path(__file__).parent))
import ga4_mp_purchase as mp  # noqa: E402
import orders_db  # noqa: E402
import site_order_api as api  # noqa: E402

HERE = Path(__file__).parent
F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


# ── 1. attribution: ga_cid / ga_sid ──
A = api._clean_attribution
good = json.loads(A({"ga_cid": "1234567890.1734000000", "ga_sid": "1734000000", "landing": "/x.html"}))
chk("attribution: валідні ga_cid/ga_sid зберігаються", good.get("ga_cid") == "1234567890.1734000000" and good.get("ga_sid") == "1734000000")
for bad in ({"ga_cid": "abc"}, {"ga_cid": "1.2"}, {"ga_cid": "1234567890.1734000000; DROP"}, {"ga_cid": "380671112233"}, {"ga_sid": "12"}, {"ga_sid": "17340000000000"}, {"ga_sid": "a734000000"}):
    chk(f"attribution: невалідне {bad} відкинуто", A(bad) is None)

# ── 2. app.js: читання cookie ──
app = (HERE / "site" / "assets" / "app.js").read_text(encoding="utf-8")
m = re.search(r"/\* GA-IDS-BEGIN \*/(.*?)/\* GA-IDS-END \*/", app, re.S)
chk("блок GA-IDS-BEGIN…GA-IDS-END є в app.js", bool(m))
chk("checkout шле attrWithGa() у payload.attribution", "var attr=attrWithGa(); if(attr){ payload.attribution=attr; }" in app)
chk("app.js: server_reported -> purchase без GA4 (__noga), Meta/Ads як раніше", 'j.server_reported===true ? {transaction_id:o, __noga:true}' in app and "delete gp.__noga" in app and "adsConversion(+j.value, o);" in app)
mt = re.search(r"  function track\(name, items, value, extra\)\{.*?\n  \}\n", app, re.S)
chk("функція track() знайдена в app.js", bool(mt))
if mt:
    TRACK_H = r"""
const FB_EVENT = {purchase: "Purchase"};
function run(extra){
  const calls = {ga: [], fb: []};
  const window = { PT_ANALYTICS: {ga4: "G-X", fb: "1"}, gtag: (...a) => calls.ga.push(a), fbq: (...a) => calls.fb.push(a) };
  const f = new Function("window", "FB_EVENT", TRACK + "; track('purchase', [{id:'100', name:'n', price:250, qty:2}], 500, " + JSON.stringify(extra) + ");");
  f(window, FB_EVENT);
  return {ga: calls.ga, fb: calls.fb.length};
}
console.log(JSON.stringify({normal: run({transaction_id: "T1"}), reported: run({transaction_id: "T1", __noga: true})}));
"""
    with tempfile.TemporaryDirectory() as td:
        sc = Path(td) / "t.js"
        sc.write_text("const TRACK = " + json.dumps(mt.group(0)) + ";\n" + TRACK_H, encoding="utf-8")
        rr = subprocess.run(["node", str(sc)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    try:
        oo = json.loads(rr.stdout.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        oo = {}
        print(rr.stdout, rr.stderr)
    chk("track(): звичайно -> GA4 purchase з transaction_id + Meta", len(oo.get("normal", {}).get("ga", [])) == 1 and oo["normal"]["ga"][0][2].get("transaction_id") == "T1" and oo["normal"]["fb"] == 1)
    chk("track(): __noga (server_reported) -> GA4 НЕ шлеться, Meta шлеться, службовий ключ у GA4 не потрапляє", oo.get("reported", {}).get("ga") == [] and oo.get("reported", {}).get("fb") == 1)
chk("пауза GRACE_MIN зафіксована: 10 хв", mp.GRACE_MIN == 10 and mp.MAX_TRIES == 5 and mp.LOOKBACK_DAYS == 3)
HARNESS = r"""
function run(cookie, stored, win){
  const doc = { cookie: cookie };
  const f = new Function("document", "attrRead", "window", BLOCK + "; return attrWithGa();");
  return f(doc, () => stored, win === undefined ? { PT_ANALYTICS: { ga4: "G-WXC4TYX0VF" } } : win);
}
const out = {
  both: run("a=1; _ga=GA1.1.1234567890.1734000000; _ga_WXC4TYX0VF=GS1.1.1734000111.3.1.1734000222.0.0.0; b=2", null),
  gs2: run("_ga=GA1.2.111111.222222; _ga_WXC4TYX0VF=GS2.1.s1734000333$o1$g1$t1734000444$j0$l0$h0", {landing: "/p.html", gclid: "G1"}),
  none: run("x=1; _gat=1", null),
  noneWithStored: run("x=1", {landing: "/p.html"}),
  bad: run("_ga=GA1.1.abc.def; _ga_X=GS1.1.zz.1", null),
  frag: run("my_ga=GA1.1.1234567890.1734000000", null),
  twoStreams: run("_ga=GA1.1.1234567890.1734000000; _ga_AAAAAA=GS1.1.1700000001.1.1.1.0.0.0; _ga_WXC4TYX0VF=GS2.1.s1734000999$o2$g1", null),
  otherOnly: run("_ga=GA1.1.1234567890.1734000000; _ga_AAAAAA=GS1.1.1700000001.1.1.1.0.0.0", null),
  noWindow: run("_ga=GA1.1.1234567890.1734000000; _ga_AAAAAA=GS1.1.1700000001.1.1.1.0.0.0", null, {})
};
console.log(JSON.stringify(out));
"""
if m:
    with tempfile.TemporaryDirectory() as td:
        script = Path(td) / "h.js"
        script.write_text("const BLOCK = " + json.dumps(m.group(1)) + ";\n" + HARNESS, encoding="utf-8")
        r = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    try:
        o = json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        o = {}
        print(r.stdout, r.stderr)
    chk("cookie GA1.1 + GS1.1 -> ga_cid '<a>.<b>' і ga_sid", o.get("both") == {"ga_cid": "1234567890.1734000000", "ga_sid": "1734000111"})
    chk("формат GS2 (s<sid>$...) і збережені мітки (first-touch) зливаються з ga_*", o.get("gs2") == {"landing": "/p.html", "gclid": "G1", "ga_cid": "111111.222222", "ga_sid": "1734000333"})
    chk("нема cookie _ga -> null (поле attribution не додається, без міток)", o.get("none") is None)
    chk("нема cookie _ga, але є збережені мітки -> лише вони", o.get("noneWithStored") == {"landing": "/p.html"})
    chk("сміття замість цифр у cookie -> ігнорується", o.get("bad") is None)
    chk("чужий cookie, що закінчується на _ga (my_ga=...), не береться", o.get("frag") is None)
    chk("cookie сесії береться саме потоку сайту (_ga_<ID з PT_ANALYTICS>), а не першого-ліпшого _ga_*", o.get("twoStreams") == {"ga_cid": "1234567890.1734000000", "ga_sid": "1734000999"})
    chk("є лише cookie чужого потоку -> sid не шлемо (cid лишається)", o.get("otherOnly") == {"ga_cid": "1234567890.1734000000"})
    chk("PT_ANALYTICS нема (window без налаштувань) -> запасний варіант: перший _ga_*", o.get("noWindow") == {"ga_cid": "1234567890.1734000000", "ga_sid": "1700000001"})
chk("ga_cid/ga_sid НЕ пишуться в localStorage (не first-touch): блок GA-IDS не викликає setItem", m is not None and "setItem" not in m.group(1))

# ── 3. БД і sweep ──
orders_db.init_db()
with orders_db.get_connection() as c:
    cols = {r[1] for r in c.execute("PRAGMA table_info(orders)")}
chk("колонки ga_seen_confirmed_at, ga_browser_paid_at, ga_mp_sent_at, ga_mp_tries є", {"ga_seen_confirmed_at", "ga_browser_paid_at", "ga_mp_sent_at", "ga_mp_tries"} <= cols)

NOW = datetime(2026, 12, 20, 12, 0, 0)
ATTR = json.dumps({"ga_cid": "1234567890.1734000000", "ga_sid": "1734000111", "landing": "/p.html"})
seq = [0]


def mk(pm="prepaid", paid=1, status=None, attr=ATTR, charged=500, group=None, created=None, items=None, cancelled_at=None):
    seq[0] += 1
    oid = f"PT-20261220-{100000 + seq[0]:06d}-{seq[0]:06x}"
    with orders_db.get_connection() as c:
        orders_db.insert_order(c, {"order_id": oid, "platform": "site", "payment_method": pm, "payment_confirmed": 0, "customer_name": "Секретне Імя", "phone": "380671112233", "email": "secret@e.com",
                                   "np_branch": "Київ, Відділення №5", "np_city_ref": "C", "np_warehouse_number": "5", "carrier": "nova_poshta",
                                   "items": items or [{"toysi_code": "100", "name": "Іграшка", "qty": 2, "price": 250}]})
        c.execute("UPDATE orders SET payment_confirmed=?, status=COALESCE(?, status), site_charged_total=?, attribution=?, site_group_id=?, created_at=?, cancelled_at=? WHERE internal_order_id=?",
                  (paid, status, charged, attr, group, (created or NOW - timedelta(hours=1)).isoformat(), cancelled_at, f"site_{oid}"))
        c.commit()
    return oid


def row(oid):
    with orders_db.get_connection() as c:
        return dict(c.execute("SELECT * FROM orders WHERE internal_order_id=?", (f"site_{oid}",)).fetchone())


class Sender:
    def __init__(self, status=204, exc=None):
        self.calls, self.status, self.exc = [], status, exc

    def __call__(self, body, secret, mid):
        self.calls.append((body, secret, mid))
        if self.exc:
            raise self.exc
        return self.status, ""


def sweep(now, sender):
    with orders_db.get_connection() as c:
        return mp.sweep(c, now=now, sender=sender)


# без секрету - нічого
o_nosecret = mk()
s0 = Sender()
sweep(NOW, s0)
chk("нема GA4_MP_API_SECRET -> нічого не робимо й нічого не позначаємо", not s0.calls and row(o_nosecret)["ga_seen_confirmed_at"] is None)

os.environ["GA4_MP_API_SECRET"] = "SECRET-VALUE-XYZ"
with orders_db.get_connection() as c:   # о_nosecret уже не кандидат: виключаємо, щоб не плутати наступні перевірки
    c.execute("UPDATE orders SET ga_browser_paid_at=? WHERE internal_order_id=?", (NOW.isoformat(), f"site_{o_nosecret}"))
    c.commit()
o1 = mk()
o_cod = mk(pm="cod", paid=0)
o_unpaid = mk(paid=0)
o_sandbox = mk(status="sandbox_test")
o_cancel = mk(status="cancelled")
o_cancel2 = mk(cancelled_at=(NOW - timedelta(minutes=5)).isoformat())
import site_order_guard  # noqa: E402
o_hold = mk(status=site_order_guard.HOLD_STATUS)
o_noattr = mk(attr=json.dumps({"landing": "/p.html"}))
o_nullattr = mk(attr=None)
o_mixed_child = mk(group="PT-20261220-999999-abcdef")
o_old = mk(created=NOW - timedelta(days=5))
o_browser = mk()
sw = Sender()
st = sweep(NOW, sw)
chk("1-й прохід: підтверджена оплата лише ПОЗНАЧАЄТЬСЯ (ga_seen_confirmed_at), нічого не шлемо", not sw.calls and row(o1)["ga_seen_confirmed_at"] == NOW.isoformat() and st["waiting"] >= 1)
with orders_db.get_connection() as c:   # браузер отримав paid:true у проміжку
    c.execute("UPDATE orders SET ga_browser_paid_at=? WHERE internal_order_id=?", (NOW.isoformat(), f"site_{o_browser}"))
    c.commit()
sw = Sender()
sweep(NOW + timedelta(minutes=mp.GRACE_MIN - 1), sw)
chk("до кінця паузи GRACE_MIN нічого не шлемо", not sw.calls)
sw = Sender()
st = sweep(NOW + timedelta(minutes=mp.GRACE_MIN + 1), sw)
sent_ids = [c_[0]["events"][0]["params"]["transaction_id"] for c_ in sw.calls]
chk("після паузи шлемо рівно одне замовлення (o1); решта відсіяна", sent_ids == [o1] and st["sent"] == 1)
body = sw.calls[0][0] if sw.calls else {}
ev = (body.get("events") or [{}])[0]
p = ev.get("params", {})
chk("тіло: client_id із cookie, подія purchase, transaction_id = довгий номер, UAH, value=site_charged_total, session_id", body.get("client_id") == "1234567890.1734000000" and ev.get("name") == "purchase"
    and p.get("transaction_id") == o1 and p.get("currency") == "UAH" and p.get("value") == 500.0 and p.get("session_id") == "1734000111")
chk("тіло: items = item_id/item_name/price/quantity (qty 2 x 250)", p.get("items") == [{"item_id": "100", "item_name": "Іграшка", "price": 250.0, "quantity": 2}])
dumped = json.dumps(body, ensure_ascii=False)
chk("тіло без ПІБ/телефону/email/адреси", all(x not in dumped for x in ("Секретне", "380671112233", "secret@e.com", "Відділення", "Київ")))
chk("секрет передано окремим аргументом, у тілі його нема", sw.calls[0][1] == "SECRET-VALUE-XYZ" and "SECRET-VALUE-XYZ" not in dumped and sw.calls[0][2] == mp.DEFAULT_MEASUREMENT_ID)
r1 = row(o1)
chk("після відправки: ga_mp_sent_at (захоплення), ga_mp_tries=1", r1["ga_mp_sent_at"] and r1["ga_mp_tries"] == 1)
for name, oid in (("COD", o_cod), ("неоплачене", o_unpaid), ("sandbox_test", o_sandbox), ("скасоване (status)", o_cancel), ("скасоване (cancelled_at)", o_cancel2), ("утримане (hold)", o_hold),
                  ("без ga_cid", o_noattr), ("attribution=NULL", o_nullattr), ("змішаний кошик (site_group_id)", o_mixed_child), ("старше LOOKBACK", o_old), ("браузер отримав paid:true", o_browser)):
    chk(f"НЕ шлемо: {name}", oid not in sent_ids)
sw = Sender()
sweep(NOW + timedelta(hours=2), sw)
chk("повторний прохід не шле вдруге (один раз на замовлення)", not [1 for c_ in sw.calls if c_[0]["events"][0]["params"]["transaction_id"] == o1])

# збої й стеля спроб
o_fail = mk()
sweep(NOW + timedelta(hours=3), Sender())            # позначили
fails = Sender(status=500)
for i in range(mp.MAX_TRIES + 3):
    sweep(NOW + timedelta(hours=4, minutes=i), fails)
mine = [c_ for c_ in fails.calls if c_[0]["events"][0]["params"]["transaction_id"] == o_fail]
chk(f"HTTP 500: ретраї до стелі MAX_TRIES={mp.MAX_TRIES}, потім стоп; ga_mp_sent_at порожнє", len(mine) == mp.MAX_TRIES and row(o_fail)["ga_mp_sent_at"] is None and row(o_fail)["ga_mp_tries"] == mp.MAX_TRIES)
o_exc = mk()
sweep(NOW + timedelta(hours=5), Sender())
err = io.StringIO()
with contextlib.redirect_stderr(err):
    st = sweep(NOW + timedelta(hours=5, minutes=30), Sender(exc=urllib.error.URLError("boom SECRET-VALUE-XYZ")))
chk("невідомий результат (виняток посеред відправки): прохід не падає, рахується unknown, секрет/текст винятку у вивід не потрапляє, повтору НЕМАЄ (ga_mp_sent_at лишається, tries=1)",
    st["unknown"] == 1 and "SECRET-VALUE-XYZ" not in err.getvalue() and "boom" not in err.getvalue() and row(o_exc)["ga_mp_sent_at"] and row(o_exc)["ga_mp_tries"] == 1)
again = Sender()
sweep(NOW + timedelta(hours=6), again)
chk("після невідомого результату наступні проходи НЕ повторюють відправку (не більше одного разу)", not [1 for c_ in again.calls if c_[0]["events"][0]["params"]["transaction_id"] == o_exc])
o_refused = mk()
sweep(NOW + timedelta(hours=6, minutes=1), Sender())
refused = Sender(exc=urllib.error.URLError(ConnectionRefusedError()))
with contextlib.redirect_stderr(io.StringIO()):
    sweep(NOW + timedelta(hours=6, minutes=40), refused)
ok_after = Sender()
sweep(NOW + timedelta(hours=7, minutes=10), ok_after)
chk("з'єднання не встановлено (відомо, що не дійшло): захоплення знімається і наступний прохід відправляє", row(o_refused)["ga_mp_sent_at"] is not None and [1 for c_ in ok_after.calls if c_[0]["events"][0]["params"]["transaction_id"] == o_refused])
# паралельний прохід: другий sweep запускається З ВСЕРЕДИНИ відправки першого
o_par = mk()
sweep(NOW + timedelta(hours=8), Sender())
inner_calls = []


class Nested(Sender):
    def __call__(self, body, secret, mid):
        r_ = super().__call__(body, secret, mid)
        if not inner_calls:
            inner_calls.append(1)
            with orders_db.get_connection() as c2:
                mp.sweep(c2, now=NOW + timedelta(hours=8, minutes=30), sender=nested2)
        return r_


nested2 = Sender()
nested = Nested()
sweep(NOW + timedelta(hours=8, minutes=30), nested)
total = [1 for c_ in nested.calls + nested2.calls if c_[0]["events"][0]["params"]["transaction_id"] == o_par]
chk("паралельні проходи: одне замовлення відправлено рівно один раз (атомарне захоплення)", len(total) == 1)
o_late = mk()
sweep(NOW + timedelta(hours=6), Sender())
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET ga_browser_paid_at=? WHERE internal_order_id=?", (NOW.isoformat(), f"site_{o_late}"))
    c.commit()
sl = Sender()
sweep(NOW + timedelta(hours=7), sl)
chk("браузер встиг отримати paid:true під час паузи -> сервер мовчить", not [1 for c_ in sl.calls if c_[0]["events"][0]["params"]["transaction_id"] == o_late])

# ── 4. HTTP: paid GET ставить ga_browser_paid_at ──
o_http = mk()
o_http_unpaid = mk(paid=0)
api._PAID_LIMITER = api.RateLimiter(1000, 60)
srv = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


def get(oid):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/order/paid?o={oid}", timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


chk("HTTP: неоплачене -> paid=false і ga_browser_paid_at НЕ ставиться", get(o_http_unpaid)["paid"] is False and row(o_http_unpaid)["ga_browser_paid_at"] is None)
chk("HTTP: оплачене -> paid=true і ga_browser_paid_at ставиться", get(o_http)["paid"] is True and row(o_http)["ga_browser_paid_at"] is not None)
chk("HTTP: браузер перший -> у відповіді НЕМАЄ server_reported", "server_reported" not in get(o_http))
o_srv = mk()
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET ga_mp_sent_at=? WHERE internal_order_id=?", (NOW.isoformat(), f"site_{o_srv}"))
    c.commit()
js = get(o_srv)
chk("HTTP: сервер уже відправив -> paid=true + server_reported=true; ga_browser_paid_at НЕ ставиться (браузер GA4 пропустить)", js["paid"] is True and js.get("server_reported") is True and row(o_srv)["ga_browser_paid_at"] is None and js["value"] == 500.0)
first = row(o_http)["ga_browser_paid_at"]
get(o_http)
chk("HTTP: повторний GET не перезаписує мітку (одноразово)", row(o_http)["ga_browser_paid_at"] == first)
sh = Sender()
sweep(NOW + timedelta(hours=8), sh)
sweep(NOW + timedelta(hours=9), sh)
chk("замовлення, яке браузер уже підтвердив (HTTP), сервер не шле", not [1 for c_ in sh.calls if c_[0]["events"][0]["params"]["transaction_id"] == o_http])
# збій запису мітки -> 503 (браузер перепитає), а не «шліть наосліп»
o_503 = mk()
good_path = api.DB_PATH
api.DB_PATH = os.path.join(tempfile.mkdtemp(), "no_such_dir", "x.db")
try:
    get(o_503)
    code503 = None
except urllib.error.HTTPError as e:
    code503 = e.code
api.DB_PATH = good_path
chk("HTTP: мітку записати не вдалося -> 503 (не paid:true без мітки), ga_browser_paid_at порожнє; після відновлення -> 200 paid:true", code503 == 503 and row(o_503)["ga_browser_paid_at"] is None and get(o_503)["paid"] is True)
import inspect  # noqa: E402
chk("_mark_browser_paid: короткий timeout=2 (не 90 с BUSY_TIMEOUT)", "timeout=2" in inspect.getsource(api._mark_browser_paid))
# вікно SELECT->claim: під час відправки першого замовлення браузер встигає забрати друге
o_a = mk()
o_b = mk()
sweep(NOW + timedelta(days=1), Sender())        # позначили обидва (перший прохід лише ставить ga_seen_confirmed_at)
sent_b = []


class Racer(Sender):
    def __call__(self, body, secret, mid):
        r_ = super().__call__(body, secret, mid)
        tid = body["events"][0]["params"]["transaction_id"]
        other = o_b if tid == o_a else o_a
        if not sent_b:
            sent_b.append(api._mark_browser_paid(other))       # браузер забирає ДРУГЕ замовлення, поки перше летить
        return r_


rc = Racer()
sweep(NOW + timedelta(days=1, minutes=30), rc)
ids_ = [c_[0]["events"][0]["params"]["transaction_id"] for c_ in rc.calls]
chk("гонка SELECT->claim: коли браузер забрав друге замовлення під час відправки першого, сервер друге НЕ шле (умови claim)", sent_b == [True] and len(ids_) == 1 and ids_[0] in (o_a, o_b))
# вичерпані спроби -> попередження в журналі
errx = io.StringIO()
with contextlib.redirect_stderr(errx):
    stx = sweep(NOW + timedelta(hours=5), Sender())
chk("вичерпані спроби (o_fail) -> лічильник exhausted і рядок-попередження в журналі", stx["exhausted"] >= 1 and "вичерпали" in errx.getvalue())
srv.shutdown()

# ── 5. build_body / config ──
b = mp.build_body("PT-X", {"paid": True, "currency": "UAH", "value": 10, "items": [{"id": 5, "name": None, "price": 10, "qty": None}]}, "111111.222222")
chk("build_body: без session_id ключа нема; name=None -> ''; qty=None -> 1", "session_id" not in b["events"][0]["params"] and b["events"][0]["params"]["items"] == [{"item_id": "5", "item_name": "", "price": 10.0, "quantity": 1}])
os.environ.pop("GA4_MP_API_SECRET", None)
chk("config: без секрету порожній рядок, measurement_id за замовчуванням G-WXC4TYX0VF", mp.config()[0] == "" and mp.config()[1] == "G-WXC4TYX0VF")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = mp.validate()
chk("validate без секрету: код 2, мережі не торкається", rc == 2)

print("\nFAIL:" if F else "\nOK: усі перевірки пройдені", *F, sep="\n")
sys.exit(1 if F else 0)
