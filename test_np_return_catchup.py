"""Тест дозбору автоповернення НП (order_status_tracker._catchup_np_returns). Без мережі: НП і Telegram — підстановки; дані синтетичні."""
import os, sys, tempfile
from datetime import datetime, timedelta
from pathlib import Path

os.environ["ORDERS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "orders.db")
sys.path.insert(0, str(Path(__file__).parent))
import orders_db  # noqa: E402
import order_status_tracker as t  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


NOW = datetime(2026, 12, 24, 15, 0, 0)
orders_db.init_db()
SENT, CREATED = [], []
TRACK = {}
EXTRA = {}
POSS = {}
KW = {}
FAIL_CREATE = set()


class NP:
    @staticmethod
    def get_tracking_status(ttn):
        d = {"status_code": TRACK.get(ttn, "5"), "return_ttn": None, "based_ttn": None}
        d.update(EXTRA.get(ttn, {}))
        if d.get("raise"):
            raise RuntimeError("мережа")
        return d

    @staticmethod
    def check_return_possibility(ttn):
        return POSS.get(ttn, {"possible": True, "error": None, "data": [{"Ref": "ADDR-REF", "Address": "x"}]})

    @staticmethod
    def create_return_order(ttn, note="", **kw):
        if ttn in FAIL_CREATE:
            raise RuntimeError("НП відхилила")
        CREATED.append(ttn)
        KW[ttn] = (note, kw)
        return {"number": "2045" + ttn[-10:], "ref": "r"}


t.nova_poshta = NP
t.send_telegram_message = lambda m, *a, **k: SENT.append(m)


def mk(oid, ttn, platform="eva", ds="cancelled", cancelled_ago_days=1, created_ret=False):
    with orders_db.get_connection() as c:
        orders_db.insert_order(c, {"order_id": oid, "platform": platform, "payment_method": "prepaid", "payment_confirmed": 0, "customer_name": "Т", "phone": "380671112233",
                                   "np_branch": "К", "np_city_ref": "C", "np_warehouse_number": "5", "carrier": "nova_poshta", "items": [{"toysi_code": "1", "name": "т", "qty": 1, "price": 100.0}]})
        iid = f"{platform}_{oid}"
        c.execute("UPDATE orders SET delivery_status=?, toysi_ttn=?, cancelled_at=?, np_return_created_at=? WHERE internal_order_id=?",
                  (ds, ttn, (NOW - timedelta(days=cancelled_ago_days)).isoformat(timespec="seconds"), "2026-12-24T01:00:00" if created_ret else None, iid))
        c.commit()
    return iid


def row(iid):
    with orders_db.get_connection() as c:
        return dict(c.execute("SELECT * FROM orders WHERE internal_order_id=?", (iid,)).fetchone())


def run():
    with orders_db.get_connection() as c:
        return t._catchup_np_returns(c, now=NOW)


ok = mk("A1", "20400000000001")
deliv = mk("A2", "20400000000002"); TRACK["20400000000002"] = "9"
old = mk("A3", "20400000000003", cancelled_ago_days=6)
done = mk("A4", "20400000000004", created_ret=True)
site = mk("A5", "20400000000005", platform="site")
ship = mk("A6", "20400000000006", ds="shipped")
notyet = mk("A7", "20400000000007"); TRACK["20400000000007"] = "1"
nop = mk("A8", "20400000000008"); POSS["20400000000008"] = {"possible": False, "error": ["Документ не належить даному користувачу"], "data": None}

hasret = mk("A9", "20400000000009"); EXTRA["20400000000009"] = {"return_ttn": "20400000009999"}
based = mk("A10", "20400000000010"); EXTRA["20400000000010"] = {"based_ttn": "20400000010001"}
failc = mk("A11", "20400000000011"); FAIL_CREATE.add("20400000000011")
neterr = mk("A12", "20400000000012"); EXTRA["20400000000012"] = {"raise": True}

os.environ["NP_RETURN_APPLY"] = "0"
r = run()
chk("APPLY=0 → нічого не робить", r.get("skipped") and not CREATED and not SENT)

os.environ["NP_RETURN_APPLY"] = "1"
r = run()
chk("створено рівно одне повернення (ТТН A1)", CREATED == ["20400000000001"])
chk("A1: ReturnAddressRef береться з відповіді перевірки (Ref), примітка коротка", KW["20400000000001"][1].get("return_address_ref") == "ADDR-REF" and len(KW["20400000000001"][0]) <= 50)
chk("A1: мітка np_return_created_at + зворотна ТТН записані", bool(row(ok)["np_return_created_at"]) and bool(row(ok)["np_return_ttn"]))
chk("A2 (вручено, код 9) пропущено", row(deliv)["np_return_created_at"] is None)
chk("A3 (скасовано 6 діб тому) поза вікном", row(old)["np_return_created_at"] is None)
chk("A5 (site) і A6 (не скасовано) не кандидати", row(site)["np_return_created_at"] is None and row(ship)["np_return_created_at"] is None)
chk("A7 (код 1, ще не передано) пропущено", row(notyet)["np_return_created_at"] is None)
chk("A8 (неможливо) → алерт, повернення нема", row(nop)["np_return_created_at"] is None and sum("A8" in m or "20400000000008" in m for m in SENT) == 1)
chk("A9: документ повернення вже є → create НЕ викликано, номер збережено", "20400000000009" not in CREATED and row(hasret)["np_return_ttn"] == "20400000009999" and bool(row(hasret)["np_return_created_at"]))
chk("A10: інший документ на підставі ТТН → пропуск без створення", "20400000000010" not in CREATED and row(based)["np_return_created_at"] is None)
chk("A11: create кинув виняток → мітки нема, решта не зупинена", row(failc)["np_return_created_at"] is None and "20400000000001" in CREATED)
chk("A12: збій трекінгу НП → пропуск, нічого не створено", row(neterr)["np_return_created_at"] is None and "20400000000012" not in CREATED)
chk("лічильники: created=1, not_possible=1, skipped_status=2, already_has_return=1, skipped_based_doc=1, errors=1, create_failed=1", (r["created"], r["not_possible"], r["skipped_status"], r.get("already_has_return"), r.get("skipped_based_doc"), r["errors"], r.get("create_failed")) == (1, 1, 2, 1, 1, 1, 1))

n_created, n_sent = len(CREATED), len(SENT)
r2 = run()
chk("другий прогін: дублів повернення нема (ідемпотентність)", len(CREATED) == n_created)
chk("другий прогін: алерти (A8 неможливо, A11 збій create) не повторюються і create A11 не ретраїться", len(SENT) == n_sent and CREATED.count("20400000000011") == 0)

print("\nFAILED:", F if F else "none")
sys.exit(1 if F else 0)
