"""Тест контролю зворотних посилок НП (np_returns_watch). Без мережі: tracking і notify — підстановки."""
import os, sys, tempfile
from datetime import datetime, timedelta
from pathlib import Path

os.environ["ORDERS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "orders.db")
sys.path.insert(0, str(Path(__file__).parent))
import orders_db  # noqa: E402
import np_returns_watch as w  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


NOW = datetime(2026, 12, 13, 12, 0, 0)
orders_db.init_db()


def mk(oid, ttn, status="returned", carrier="nova_poshta", created=None):
    with orders_db.get_connection() as c:
        orders_db.insert_order(c, {"order_id": oid, "platform": "eva", "payment_method": "prepaid", "payment_confirmed": 0, "customer_name": "Т", "phone": "380671112233",
                                   "np_branch": "К", "np_city_ref": "C", "np_warehouse_number": "5", "carrier": carrier, "items": [{"toysi_code": "1", "name": "т", "qty": 1, "price": 100.0}]})
        c.execute("UPDATE orders SET delivery_status=?, toysi_ttn=?, created_at=? WHERE internal_order_id=?", (status, ttn, (created or NOW - timedelta(days=5)).isoformat(timespec="seconds"), f"eva_{oid}"))
        c.commit()
    return f"eva_{oid}"


def row(iid):
    with orders_db.get_connection() as c:
        return dict(c.execute("SELECT * FROM orders WHERE internal_order_id=?", (iid,)).fetchone())


class Net:
    def __init__(self, table):
        self.table, self.calls = table, []

    def __call__(self, ttns):
        self.calls.append(list(ttns))
        return {t: self.table[t] for t in ttns if t in self.table}


def run(net, now=NOW, ok=True):
    sent = []
    def notify(t):
        sent.append(t)
        return ok
    with orders_db.get_connection() as c:
        st = w.run(c, notify, now=now, tracking=net)
    return st, sent


# 1. відмова + зворотна ТТН отримана → зберегли номер, закрили, тиші
A = mk("100", "20450000000001")
net = Net({"20450000000001": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000001"}, "59000000000001": {"status": "Відправлення отримано", "status_code": "9"}})
st, sent = run(net)
r = row(A)
chk("1: номер зворотної ТТН збережено, received_at виставлено, алерту нема", r["np_return_ttn"] == "59000000000001" and r["np_return_received_at"] and not sent and st["received"] == 1)
chk("1b: np_return_created_at НЕ чіпаємо (його ставить лише автоповернення)", r["np_return_created_at"] is None)
net2 = Net({})
run(net2)
chk("1c: закрите замовлення більше не опитується", not net2.calls)

# 2. відмова без зворотного документа: першого дня мовчимо, через 2 доби — один алерт
B = mk("101", "20450000000002")
net = Net({"20450000000002": {"status": "Відмова", "status_code": "102", "return_ttn": None}})
st, sent = run(net)
chk("2a: перше бачення — first_seen проставлено, алерту нема", row(B)["np_return_first_seen_at"] and not sent)
st, sent = run(net, now=NOW + timedelta(days=1))
chk("2b: через 1 добу — ще тихо", not sent)
st, sent = run(net, now=NOW + timedelta(days=3))
chk("2c: через 3 доби — РІВНО один алерт про відсутній зворотний документ", len(sent) == 1 and "Відмова без зворотного документа" in sent[0] and row(B)["np_return_alert_kind"] == "no_return_doc")
st, sent = run(net, now=NOW + timedelta(days=4))
chk("2d: повторного алерту нема", not sent)
net_ret = Net({"20450000000002": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000002"}, "59000000000002": {"status": "Відправлення отримано", "status_code": "9"}})
st, sent = run(net_ret, now=NOW + timedelta(days=5))
chk("2e: зворотну ТТН створено й отримано → закрито без нового алерту", row(B)["np_return_received_at"] and not sent)

# 3. зворотна ТТН є, не отримана понад 7 діб → один алерт
C = mk("102", "20450000000003")
net = Net({"20450000000003": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000003"}, "59000000000003": {"status": "Прибув у відділення", "status_code": "7"}})
st, sent = run(net)
st, sent2 = run(net, now=NOW + timedelta(days=6))
chk("3a: до 7 діб — тихо", not sent and not sent2)
st, sent = run(net, now=NOW + timedelta(days=8))
chk("3b: понад 7 діб — один алерт «не доїхало» з номером зворотної ТТН", len(sent) == 1 and "59000000000003" in sent[0] and "не доїхало" in sent[0])
st, sent = run(net, now=NOW + timedelta(days=9))
chk("3c: без повтору", not sent)

# 3d. «не доїхало»: notify=False → мітку не ставимо, повтор можливий
C2 = mk("109", "20450000000010")
netc = Net({"20450000000010": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000010"}, "59000000000010": {"status": "Прибув у відділення", "status_code": "7"}})
run(netc)
st, sent = run(netc, now=NOW + timedelta(days=8), ok=False)
chk("3d: notify=False на «не доїхало» → мітку не ставимо", len(sent) == 1 and row(C2)["np_return_alert_kind"] is None)
st, sent = run(netc, now=NOW + timedelta(days=8, hours=1), ok=True)
chk("3e: повтор → мітка є", len(sent) == 1 and row(C2)["np_return_alert_kind"] == "return_not_received")

# 4. не вдалось надіслати → мітку не ставимо, повторимо
D = mk("103", "20450000000004")
net = Net({"20450000000004": {"status": "Відмова", "status_code": "102", "return_ttn": None}})
run(net)
st, sent = run(net, now=NOW + timedelta(days=3), ok=False)
chk("4a: notify=False → мітку не ставимо", len(sent) == 1 and row(D)["np_return_alert_kind"] is None)
st, sent = run(net, now=NOW + timedelta(days=3, hours=1), ok=True)
chk("4b: повтор наступного циклу успішний → мітка є", len(sent) == 1 and row(D)["np_return_alert_kind"] == "no_return_doc")

# 5. невідомий стан (НП не віддала ТТН) — не проблема
E = mk("104", "20450000000005")
st, sent = run(Net({}), now=NOW + timedelta(days=30))
chk("5: НП не віддала ТТН → нічого (ні алерту, ні закриття)", not sent and row(E)["np_return_received_at"] is None and st["unknown"] >= 1)

# 5b. НП віддає запис зі StatusCode 3 «Номер не знайдено» (а не порожню відповідь) — теж НЕВІДОМО (аудит #2773)
E2 = mk("110", "20450000000011")
st, sent = run(Net({"20450000000011": {"status": "Номер не знайдено", "status_code": "3", "return_ttn": None}}), now=NOW + timedelta(days=30))
chk("5b: код 3 на оригінальну ТТН → не алертимо, first_seen НЕ ставимо", not sent and row(E2)["np_return_first_seen_at"] is None)
E3 = mk("111", "20450000000012")
netc3 = Net({"20450000000012": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000012"}, "59000000000012": {"status": "Номер не знайдено", "status_code": "3"}})
run(netc3)
st, sent = run(netc3, now=NOW + timedelta(days=30))
chk("5c: код 3 на зворотну ТТН → не алертимо «не доїхало»", not sent and row(E3)["np_return_received_at"] is None)

# 5d. код 11 («отримано» з грошовим переказом) закриває
E4 = mk("112", "20450000000013")
run(Net({"20450000000013": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000013"}, "59000000000013": {"status": "Відправлення отримано. Грошовий переказ видано", "status_code": "11"}}))
chk("5d: код 11 закриває зворотну ТТН", row(E4)["np_return_received_at"] is not None)

# 5e. уже збережений np_return_ttn (автоповернення) мовчки не перезаписуємо
E5 = mk("113", "20450000000014")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET np_return_ttn='AUTO-REF-1' WHERE internal_order_id=?", (E5,)); c.commit()
run(Net({"20450000000014": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000014"}, "59000000000014": {"status": "Прибув", "status_code": "7"}}))
chk("5e: номер заявки автоповернення (не цифри) замінено справжньою ТТН", row(E5)["np_return_ttn"] == "59000000000014")
E5b = mk("113b", "20450000000114")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET np_return_ttn='59000000000114' WHERE internal_order_id=?", (E5b,)); c.commit()
run(Net({"20450000000114": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000999"}, "59000000000114": {"status": "Прибув", "status_code": "7"}}))
chk("5e2: збережена справжня ТТН (цифри) не перезаписується", row(E5b)["np_return_ttn"] == "59000000000114")

# 5f. 24.12.2026: СКАСОВАНЕ покупцем замовлення з автоповерненням (np_return_created_at) теж доводимо до «отримано»; без автоповернення — не чіпаємо
E6 = mk("114", "20450000000015", status="cancelled")
E7 = mk("115", "20450000000016", status="cancelled")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET np_return_created_at='2026-12-12T10:00:00', np_return_ttn='104-75105861' WHERE internal_order_id=?", (E6,)); c.commit()
n6 = Net({"20450000000015": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000015"}, "59000000000015": {"status": "Відправлення отримано", "status_code": "9"},
          "20450000000016": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000016"}, "59000000000016": {"status": "Відправлення отримано", "status_code": "9"}})
run(n6)
chk("5f: cancelled + автоповернення → ТТН збережено, received_at виставлено", row(E6)["np_return_ttn"] == "59000000000015" and row(E6)["np_return_received_at"] is not None)
chk("5f2: cancelled БЕЗ автоповернення не відстежується", row(E7)["np_return_received_at"] is None and "20450000000016" not in sum(n6.calls, []))
# 5g. автоповернення створено (номер заявки є), а НП ще не виписала зворотну ТТН: через 3 доби хибного «Відмова без зворотного документа» НЕМАЄ (аудит #2993)
E8 = mk("116", "20450000000017", status="cancelled")
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET np_return_created_at='2026-12-10T10:00:00', np_return_ttn='104-75105862' WHERE internal_order_id=?", (E8,)); c.commit()
n8 = Net({"20450000000017": {"status": "Відмова", "status_code": "102"}})
run(n8, now=NOW)
s8, sent8 = run(n8, now=NOW + timedelta(days=3))
chk("5g: заявка є, ТТН ще нема, +3 доби → жодного алерту", s8["alerts"] == 0 and not sent8 and row(E8)["np_return_alert_kind"] is None)

# 6. збій НП не валить цикл
F1 = mk("105", "20450000000006")
def boom(_):
    raise RuntimeError("down")
with orders_db.get_connection() as c:
    st = w.run(c, lambda t: True, now=NOW, tracking=boom)
chk("6: виняток НП проковтнуто, стан не змінено", st["candidates"] >= 1 and row(F1)["np_return_received_at"] is None)

# 6b. під час notify() у БД немає відкритої write-транзакції (інакше lock на час HTTP до Telegram; аудит #2773 N1)
import sqlite3
L1 = mk("120", "20450000000020")   # буде закрито («отримано»)
L2 = mk("121", "20450000000021")   # буде алерт «без зворотного документа»
netl = Net({"20450000000020": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000020"}, "59000000000020": {"status": "Відправлення отримано", "status_code": "9"},
            "20450000000021": {"status": "Відмова", "status_code": "102", "return_ttn": None}})
run(netl)   # first_seen для обох
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET np_return_received_at=NULL WHERE internal_order_id=?", (L1,)); c.commit()
locks = []
def notify_probe(t):
    probe = sqlite3.connect(os.environ["ORDERS_DB_PATH"], timeout=0.2, isolation_level=None)
    try:
        probe.execute("BEGIN IMMEDIATE")          # потрібен write-lock: якщо його тримає run() — OperationalError
        probe.execute("ROLLBACK")
    except sqlite3.OperationalError as e:
        locks.append(str(e))
    finally:
        probe.close()
    return True
with orders_db.get_connection() as c:
    w.run(c, notify_probe, now=NOW + timedelta(days=3), tracking=netl)
chk("6b: у notify() БД не заблокована (немає відкритої write-транзакції)", not locks)

# 6c. те саме для гілки «не доїхало» (закрите замовлення → одразу алерт на наступному)
L4 = mk("122", "20450000000022")
L5 = mk("123", "20450000000023")
netm = Net({"20450000000022": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000022"}, "59000000000022": {"status": "Відправлення отримано", "status_code": "9"},
            "20450000000023": {"status": "Відмова", "status_code": "102", "return_ttn": "59000000000023"}, "59000000000023": {"status": "Прибув у відділення", "status_code": "7"}})
run(netm)
with orders_db.get_connection() as c:
    c.execute("UPDATE orders SET np_return_received_at=NULL WHERE internal_order_id=?", (L4,)); c.commit()
locks.clear()
with orders_db.get_connection() as c:
    w.run(c, notify_probe, now=NOW + timedelta(days=8), tracking=netm)
chk("6c: у notify() гілки «не доїхало» БД не заблокована", not locks and row(L5)["np_return_alert_kind"] == "return_not_received")

# 7. фільтри: не returned / інший перевізник / старше 90 діб
G1 = mk("106", "20450000000007", status="shipped")
G2 = mk("107", "20450000000008", carrier="ukrposhta")
G3 = mk("108", "20450000000009", created=NOW - timedelta(days=120))
net = Net({})
run(net)
asked = {t for call in net.calls for t in call}
chk("7: shipped / ukrposhta / >90 діб НП не питаємо", not ({"20450000000007", "20450000000008", "20450000000009"} & asked))

print("\nВСЕ ОК" if not F else f"\nПРОВАЛИ: {F}")
sys.exit(1 if F else 0)
