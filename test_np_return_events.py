# -*- coding: utf-8 -*-
"""test_np_return_events.py — сигнал Аудитору після повернення товару (np_return_events.py на VPS + np_return_events_to_channel.py на лаптопі). Синтетичні дані."""
import json
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, ".")
import np_return_events as ev
import np_return_events_to_channel as tc

fails = 0


def chk(name, ok):
    global fails
    print(("[OK ] " if ok else "[FAIL] ") + name)
    if not ok:
        fails += 1


NOW = datetime(2026, 12, 28, 10, 0)
COLS = ["internal_order_id", "order_id", "platform", "delivery_status", "toysi_ttn", "np_return_ttn", "np_return_received_at", "items", "payment_confirmed", "refund_receipt_id", "customer_name", "phone"]
ITEMS = json.dumps([{"price": 63.0, "qty": 1}, {"price": 2.5, "qty": 2}])


def mk(rows):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE orders (%s)" % ",".join(COLS))
    for r in rows:
        d = {k: None for k in COLS}
        d.update(r)
        c.execute("INSERT INTO orders VALUES (%s)" % ",".join("?" * len(COLS)), [d[k] for k in COLS])
    return c


base = {"items": ITEMS, "toysi_ttn": "20450000000001", "np_return_ttn": "59000000000001", "payment_confirmed": 1, "customer_name": "Іван Тестовий", "phone": "380500000000"}
rows = [
    dict(base, internal_order_id="eva_A", order_id="A", platform="eva", delivery_status="cancelled", np_return_received_at="2026-12-27T15:00:00"),
    dict(base, internal_order_id="prom_B", order_id="B", platform="prom", delivery_status="returned", np_return_received_at="2026-12-26T09:00:00"),
    dict(base, internal_order_id="rz_C", order_id="C", platform="rozetka", delivery_status="returned", np_return_received_at=None),                 # ще не доїхало
    dict(base, internal_order_id="eva_D", order_id="D", platform="eva", delivery_status="returned", np_return_received_at="2026-11-01T09:00:00"),   # давно (поза вікном)
    dict(base, internal_order_id="eva_E", order_id="E", platform="eva", delivery_status="delivered", np_return_received_at="2026-12-27T09:00:00"),   # не повернення
]
pay = lambda r: {"eva_A": "liqpay:failed", "prom_B": "paid"}.get(r["internal_order_id"], "unknown")
with tempfile.TemporaryDirectory() as td:
    f = Path(td, "e.jsonl")
    c = mk(rows)
    n = ev.append_events(c, f, NOW, pay)
    got = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines()]
    byid = {g["internal_order_id"]: g for g in got}
    chk("події лише для повернених/скасованих із ОТРИМАНОЮ зворотною ТТН у вікні (eva_A, prom_B)", n == 2 and set(byid) == {"eva_A", "prom_B"})
    chk("причина: cancelled/returned; сума позицій 63+2×2.5=68; стан оплати з підміни", byid["eva_A"]["reason"] == "cancelled" and byid["prom_B"]["reason"] == "returned"
        and byid["eva_A"]["total"] == 68.0 and byid["eva_A"]["payment"] == "liqpay:failed" and byid["prom_B"]["payment"] == "paid")
    chk("персональних даних у події нема", all("customer_name" not in g and "phone" not in g and "Тестовий" not in json.dumps(g, ensure_ascii=False) for g in got))
    chk("ідемпотентно: другий прогін 0, файл не росте", ev.append_events(c, f, NOW, pay) == 0 and len(f.read_text(encoding="utf-8").splitlines()) == 2)
    c.execute("UPDATE orders SET np_return_received_at='2026-12-28T08:00:00' WHERE internal_order_id='rz_C'")
    chk("пізніше rz_C доїхало → одна нова подія", ev.append_events(c, f, NOW, pay) == 1)
    chk("порожня БД → 0, файл не створюється", ev.append_events(mk([]), Path(td, "none.jsonl"), NOW, pay) == 0 and not Path(td, "none.jsonl").exists())

src = Path("daily_report.py").read_text(encoding="utf-8")
i = src.index("import np_return_events")
chk("daily_report викликає у try/except (збій не валить звіт)", "try:" in src[i - 40:i] and "except Exception" in src[i:i + 250] and "append_events(conn)" in src[i:i + 200])
chk("publish_kodv_ledger_private.sh копіює np_return_events.jsonl", "np_return_events.jsonl" in Path("publish_kodv_ledger_private.sh").read_text(encoding="utf-8"))
chk("local_cabinet_audit.ps1 викликає np_return_events_to_channel.py", "np_return_events_to_channel.py" in Path("local_cabinet_audit.ps1").read_text(encoding="utf-8"))

# --- лаптоп
evs = tc.base.parse_events("\n".join([json.dumps(g, ensure_ascii=False) for g in got] + ["биті {", "", '{"no_id": 1}']))
chk("parse_events пропускає биті рядки", len(evs) == 2)
chk("вердикти: EVA failed → НЕ списана; Prom paid → повернення потрібне; not_confirmed → ймовірно нічого; невідомо → звірте",
    "НЕ списана" in tc._verdict({"platform": "eva", "payment": "liqpay:failed"}) and "потрібне повернення" in tc._verdict({"platform": "prom", "payment": "paid"})
    and "повертати нічого" in tc._verdict({"platform": "rozetka", "payment": "not_confirmed"}) and "звірте" in tc._verdict({"platform": "prom", "payment": "unknown"}))
with tempfile.TemporaryDirectory() as td:
    ch = Path(td, "EXECUTOR_CHANNEL.md")
    ch.write_bytes("## [Аудитор → Код] старий запис\r\n- рядок\r\n".encode("utf-8"))
    k = tc.sync(evs, ch, "28.12.2026 11:00")
    txt = ch.read_bytes().decode("utf-8")
    chk("2 події угорі, старий запис нижче, CRLF збережено", k == 2 and txt.index("npr:eva_A") < txt.index("старий запис") and "\r\n" in txt and "\n" not in txt.replace("\r\n", ""))
    chk("заголовок адресований Аудитору, є зворотна ТТН, вердикт оплати й дія", "[Автомат → Аудитор]" in txt and "59000000000001" in txt and "НЕ списана" in txt and "поверніть гроші" in txt)
    chk("бекап створено, .tmp не лишився", len(list(Path(td).glob("EXECUTOR_CHANNEL.md.bak_*"))) == 1 and not list(Path(td).glob("*.tmp")))
    chk("ідемпотентно: другий запуск 0, файл не змінився", tc.sync(evs, ch, "28.12.2026 12:00") == 0 and ch.read_bytes().decode("utf-8") == txt)

print("\nALL OK" if not fails else "\nFAILED: %d" % fails)
sys.exit(1 if fails else 0)
