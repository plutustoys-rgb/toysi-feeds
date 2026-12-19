# -*- coding: utf-8 -*-
"""test_kodv_cancel_events.py — подія «скасування ПІСЛЯ чека» (kodv_cancel_events.py, VPS) і дописування в КОДВ_CHANNEL (kodv_cancel_events_to_channel.py, лаптоп). Офлайн, синтетичні дані."""
import json
import sqlite3
import sys
import tempfile
import types
from datetime import datetime
from pathlib import Path

sys.path.insert(0, ".")
import kodv_cancel_events as kce
import kodv_cancel_events_to_channel as tc

fails = 0


def chk(name, ok):
    global fails
    print(("[OK ] " if ok else "[FAIL] ") + name)
    if not ok:
        fails += 1


NOW = datetime(2026, 12, 19, 22, 0)
COLS = ["internal_order_id", "order_id", "status", "platform", "created_at", "checkbox_receipt_id", "items", "cancelled_at", "delivery_status", "rt_error", "prom_payment_status",
        "liqpay_payment_id", "payment_confirmed", "refund_receipt_id", "rt_order_ref", "rt_total", "customer_name", "phone"]


def mk(rows):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE orders (%s)" % ",".join(COLS))
    for r in rows:
        d = {k: None for k in COLS}
        d.update(r)
        c.execute("INSERT INTO orders VALUES (%s)" % ",".join("?" * len(COLS)), [d[k] for k in COLS])
    return c


ITEMS = json.dumps([{"toysi_code": "rt-1", "price": 131.0, "qty": 4}])
base = {"checkbox_receipt_id": "rcpt-1", "items": ITEMS, "created_at": "2026-12-17T14:39:05", "payment_confirmed": 1, "customer_name": "Іван Петренко", "phone": "380500000000"}
rows = [
    dict(base, internal_order_id="eva_A", order_id="A", platform="eva", rt_error="buyer_cancelled_after_rt_order: x", rt_order_ref="RT1", rt_total=348.0),
    dict(base, internal_order_id="prom_B", order_id="B", platform="prom", cancelled_at="2026-12-18T10:00:00", prom_payment_status="paid"),
    dict(base, internal_order_id="rz_C", order_id="C", platform="rozetka", delivery_status="cancelled"),
    dict(base, internal_order_id="site_D", order_id="D", platform="site", cancelled_at="x", liqpay_payment_id="LP1", refund_receipt_id="ref-9"),
    dict(base, internal_order_id="eva_E", order_id="E", platform="eva", status="new"),                                              # не скасоване
    dict(base, internal_order_id="eva_S", order_id="S", platform="eva", status="cancelled"),                                 # статус cancelled (без delivery_status)
    dict(base, internal_order_id="eva_F", order_id="F", platform="eva", cancelled_at="x", checkbox_receipt_id=None),  # чека нема
    dict(base, internal_order_id="eva_G", order_id="G", platform="eva", cancelled_at="x", created_at="2026-11-20T10:00:00"),  # старше 14 діб
    dict(base, internal_order_id="eva_T", order_id="T", platform="eva", rt_error="cancel_react_try:3:buyer_cancel_np_moving: x", rt_order_ref="RT2", rt_total=100.0),   # автореакція не вдалась
    dict(base, internal_order_id="rz_U", order_id="U", platform="rozetka", status="rozetka_cancelled_before_forward"),
    dict(base, internal_order_id="eva_H", order_id="H", platform="eva", delivery_status="returned"),                  # повернення посилки — не ця подія
]
fake = types.ModuleType("eva_orders_client")
fake.get_order = lambda oid: {"payment": {"method": "liqpay", "status": "failed"}}
sys.modules["eva_orders_client"] = fake
with tempfile.TemporaryDirectory() as td:
    ev = Path(td, "ev.jsonl")
    c = mk(rows)
    n = kce.append_events(c, ev, NOW)
    got = [json.loads(l) for l in ev.read_text(encoding="utf-8").splitlines()]
    byid = {g["internal_order_id"]: g for g in got}
    chk("події лише для скасованих із чеком за 14 діб (eva_A, prom_B, rz_C, site_D, eva_S status=cancelled, eva_T cancel_react_try, rz_U *_cancelled_before_forward)", n == 7 and set(byid) == {"eva_A", "prom_B", "rz_C", "site_D", "eva_S", "eva_T", "rz_U"})
    chk("сума чека за позиціями 4×131 = 524", byid["eva_A"]["receipt_total"] == 524.0)
    chk("EVA: стан оплати з живого API (liqpay:failed), RT-ref і сума RT, примітка про RT", byid["eva_A"]["payment"] == "liqpay:failed" and byid["eva_A"]["rt_ref"] == "RT1" and byid["eva_A"]["rt_total"] == 348.0 and "RoyalToys" in byid["eva_A"]["note"])
    chk("Prom: prom_payment_status; Rozetka: payment_confirmed; сайт: liqpay id + refund_receipt_id", byid["prom_B"]["payment"] == "paid" and byid["rz_C"]["payment"] == "paid"
        and byid["site_D"]["payment"] == "liqpay_id_є" and byid["site_D"]["refund_receipt_id"] == "ref-9")
    chk("eva_T: у примітці — ТТН ще не вилучена", "ТТН ще НЕ вилучена" in byid["eva_T"]["note"])
    chk("персональних даних у події нема (ПІБ/телефон)", all("customer_name" not in g and "phone" not in g and "Петренко" not in json.dumps(g, ensure_ascii=False) for g in got))
    chk("ідемпотентно: другий прогін 0 нових, файл не росте", kce.append_events(c, ev, NOW) == 0 and len(ev.read_text(encoding="utf-8").splitlines()) == 7)
    fake.get_order = lambda oid: (_ for _ in ()).throw(RuntimeError("EVA 500"))
    ev2 = Path(td, "ev2.jsonl")
    n2 = kce.append_events(mk([rows[0]]), ev2, NOW)
    chk("EVA API недоступний → подію все одно пишемо зі станом unknown", n2 == 1 and json.loads(ev2.read_text(encoding="utf-8"))["payment"] == "unknown")
    chk("порожня БД/без кандидатів → 0, файл не створюється", kce.append_events(mk([]), Path(td, "none.jsonl"), NOW) == 0 and not Path(td, "none.jsonl").exists())

src = Path("daily_report.py").read_text(encoding="utf-8")
i = src.index("import kodv_cancel_events")
chk("daily_report викликає модуль у try/except (збій не валить звіт)", "try:" in src[i - 40:i] and "except Exception" in src[i:i + 200] and "append_events(conn)" in src[i:i + 120])
chk("publish_kodv_ledger_private.sh копіює kodv_cancel_events.jsonl", "kodv_cancel_events.jsonl" in Path("publish_kodv_ledger_private.sh").read_text(encoding="utf-8"))

# --- лаптоп: у канал
evs = tc.parse_events("\n".join([json.dumps(g, ensure_ascii=False) for g in got] + ["биті {", "", '{"no_id": 1}']))
chk("parse_events пропускає биті рядки й без internal_order_id", len(evs) == 7)
chk("вердикт EVA failed → НЕ списана; paid → СПИСАНА; authorized → лише авторизація; unknown → звірте", "НЕ списана" in tc._payment_verdict({"platform": "eva", "payment": "liqpay:failed"})
    and "СПИСАНА" in tc._payment_verdict({"platform": "eva", "payment": "liqpay:paid"}) and "авторизація" in tc._payment_verdict({"platform": "eva", "payment": "liqpay:authorized"})
    and "звірте" in tc._payment_verdict({"platform": "eva", "payment": "unknown"}))
with tempfile.TemporaryDirectory() as td:
    ch = Path(td, "КОДВ_CHANNEL.md")
    ch.write_bytes("## [Бухгалтер → Код] старий запис\r\n- рядок\r\n".encode("utf-8"))
    k = tc.sync(evs, ch, "2026-12-19 22:05")
    txt = ch.read_bytes().decode("utf-8")
    chk("7 нових подій дописано угору, старий запис нижче, CRLF збережено", k == 7 and txt.index("kce:eva_A") < txt.index("старий запис") and "\r\n" in txt and "\n" not in txt.replace("\r\n", ""))
    chk("рядок містить платформу, order_id, чек, суму й вердикт оплати", "eva A, чек rcpt-1, 524.0 грн" in txt and "НЕ списана" in txt)
    chk("резервна копія .bak_* створена, .tmp не лишився", len(list(Path(td).glob("КОДВ_CHANNEL.md.bak_*"))) == 1 and not list(Path(td).glob("*.tmp")))
    chk("ідемпотентно: другий запуск 0 і файл не змінився", tc.sync(evs, ch, "2026-12-19 23:00") == 0 and ch.read_bytes().decode("utf-8") == txt)
    chk("нова подія додається окремо (маркер kce)", tc.sync(evs + [dict(evs[0], internal_order_id="eva_Z", order_id="Z")], ch, "2026-12-20 09:00") == 1 and "kce:eva_Z" in ch.read_text(encoding="utf-8"))

print("\nALL OK" if not fails else "\nFAILED: %d" % fails)
sys.exit(1 if fails else 0)
