"""Тест авторeакції на скасування змішаного EVA-замовлення (eva_mixed_cancel_react). Без мережі: НП/RT/EVA — підстановки; дані синтетичні."""
import os, sys, tempfile, json
from datetime import datetime, timedelta
from pathlib import Path

os.environ["ORDERS_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "orders.db")
sys.path.insert(0, str(Path(__file__).parent))
import orders_db  # noqa: E402
import eva_mixed_split as ems  # noqa: E402
import eva_mixed_cancel_react as mc  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


NOW = datetime(2026, 12, 24, 16, 0, 0)
LD = Path(tempfile.mkdtemp())
orders_db.init_db()
ITEMS = [{"toysi_code": "111111", "name": "а", "qty": 1, "price": 60.0}, {"toysi_code": "rt-1s2", "name": "б", "qty": 1, "price": 22.0}]


def mk(oid, items=ITEMS, cancelled_ago=1, ledger=None):
    with orders_db.get_connection() as c:
        orders_db.insert_order(c, {"order_id": oid, "platform": "eva", "payment_method": "prepaid", "payment_confirmed": 1, "customer_name": "Т", "phone": "380671112233",
                                   "np_branch": "К", "np_city_ref": "C", "np_warehouse_number": "5", "carrier": "nova_poshta", "items": items})
        c.execute("UPDATE orders SET cancelled_at=? WHERE internal_order_id=?", ((NOW - timedelta(days=cancelled_ago)).isoformat(timespec="seconds"), f"eva_{oid}"))
        c.commit()
    if ledger is not None:
        ems.Ledger(f"eva_{oid}", LD).save(ledger)
    return f"eva_{oid}"


def led(iid):
    return ems.Ledger(iid, LD).load()


BASE = {"rt_order_ref": "RT000000001", "rt_ttn": "20400000000001", "rt_ttn_ref": "ref-1", "rt_total": 22.0, "rt_confirmed_at": "2026-12-23T14:15:05"}


class D:
    def __init__(self):
        self.np = {}; self.deleted = []; self.msgs = []; self.live = True; self.msg_ok = True; self.del_ok = True
    def eva_cancelled_live(self, order): return self.live
    def tracking(self, ttn):
        v = self.np.get(ttn, "1")
        if v == "ERR": raise RuntimeError("net")
        return {"status_code": v, "status": "x"}
    def delete_ttn(self, ref):
        if not self.del_ok: return False
        self.deleted.append(ref); return True
    def notify_rt_return(self, text):
        if not self.msg_ok: return False
        self.msgs.append(text); return True


ALERTS = []
alert = lambda iid, key, text, **k: ALERTS.append((iid, key, text))


def run(d):
    with orders_db.get_connection() as c:
        return mc.run_all(c, d, LD, alert, NOW)


a1 = mk("B1", ledger=dict(BASE))
d = D(); r = run(d)
chk("B1: ТТН видалено, повідомлення надіслано, done", d.deleted == ["ref-1"] and len(d.msgs) == 1 and led(a1).get("cancel_react_done_at") and led(a1).get("rt_ttn_deleted_at"))
chk("B1: текст без ПІБ/телефону, з № RT, ТТН і сумою", "RT000000001" in d.msgs[0] and "20400000000001" in d.msgs[0] and "22 грн" in d.msgs[0] and "380" not in d.msgs[0])
chk("B1: ⚪-звіт buyer_cancel_reacted", any(k == "buyer_cancel_reacted" for _, k, _ in ALERTS))
d2 = D(); run(d2)
chk("B1: другий прогін нічого не робить (ідемпотентність)", not d2.deleted and not d2.msgs)

a2 = mk("B2", ledger=dict(BASE, rt_ttn="20400000000002", rt_ttn_ref="ref-2", rt_order_ref="RT000000002")); d = D(); d.np["20400000000002"] = "5"; ALERTS.clear(); run(d)
chk("B2: посилка вже в НП (код 5) → нічого не видаляємо, blocked + алерт", not d.deleted and not d.msgs and led(a2).get("cancel_react_blocked") == "np_moving" and any(k == "buyer_cancel_np_moving" for _, k, _ in ALERTS))
d = D(); d.np["20400000000002"] = "5"; run(d)
chk("B2: наступний цикл не повторює (blocked)", not d.deleted and not d.msgs)

a3 = mk("B3", ledger=dict(BASE, rt_ttn="20400000000003", rt_ttn_ref="ref-3", rt_order_ref="RT000000003")); d = D(); d.np["20400000000003"] = "2"; run(d)
chk("B3: ТТН вже видалена (код 2) → delete не викликано, повідомлення надіслано", not d.deleted and len(d.msgs) == 1 and led(a3).get("cancel_react_done_at"))

a4 = mk("B4", ledger=dict(BASE, rt_ttn="20400000000004", rt_ttn_ref="ref-4", rt_order_ref="RT000000004")); d = D(); d.msg_ok = False; run(d)
chk("B4: повідомлення не надіслано → ТТН видалено, done нема, спроба пораховано", led(a4).get("rt_ttn_deleted_at") and not led(a4).get("cancel_react_done_at") and led(a4).get("cancel_react_tries") == 1)
d = D(); run(d)
chk("B4: наступний цикл: ТТН вдруге НЕ видаляється, повідомлення йде, done", not d.deleted and len(d.msgs) == 1 and led(a4).get("cancel_react_done_at"))

a5 = mk("B5", ledger=dict(BASE, rt_ttn="20400000000005", rt_ttn_ref="ref-5", rt_order_ref="RT000000005")); d = D(); d.del_ok = False; run(d)
chk("B5: видалення не вдалось → повідомлення НЕ шлемо, done нема", not d.msgs and not led(a5).get("cancel_react_done_at") and not led(a5).get("rt_ttn_deleted_at"))

a6 = mk("B6", ledger=dict(BASE, rt_ttn="20400000000006", rt_ttn_ref="ref-6", rt_order_ref="RT000000006")); d = D(); d.live = False; run(d)
chk("B6: живий статус EVA не скасовано → нічого", not d.deleted and not d.msgs)

a7 = mk("B7", ledger=dict(BASE), cancelled_ago=6); a8 = mk("B8", items=[ITEMS[0]], ledger=dict(BASE)); a9 = mk("B9", ledger={})
d = D(); run(d)
chk("B7 (поза вікном), B8 (не змішане), B9 (нема журналу RT) — не чіпаємо", "ref-1" not in d.deleted and not led(a7).get("cancel_react_done_at") and not led(a8).get("cancel_react_done_at") and led(a9) == {} and BASE["rt_ttn_ref"] not in d.deleted)

a10 = mk("B10", ledger=dict(BASE, rt_ttn="20400000000010", rt_ttn_ref="ref-10", rt_order_ref="RT000000010")); d = D(); d.np["20400000000010"] = "ERR"; run(d)
chk("B10: НП недоступна → нічого не видаляємо, повтор", not d.deleted and not d.msgs and led(a10).get("cancel_react_tries") == 1)

a11 = mk("B11", ledger=dict(BASE, rt_ttn="20400000000011", rt_ttn_ref="ref-11", rt_order_ref="RT000000011", rt_confirmed_at=None)); d = D(); run(d)
m11 = [m for m in d.msgs if "RT000000011" in m]
chk("B11: резерв не оплачений → текст без прохання повернути кошти", len(m11) == 1 and "поверніть" not in m11[0] and "резерв" in m11[0])

a12 = mk("B12", ledger=dict(BASE, rt_ttn="20400000000012", rt_ttn_ref="ref-12", rt_order_ref="RT000000012")); d = D(); d.np["20400000000012"] = ""; run(d)
chk("B12: порожній НП-код → не блокуємо назавжди, спроба пораховано, нічого не видалено", not led(a12).get("cancel_react_blocked") and led(a12).get("cancel_react_tries") == 1 and "ref-12" not in d.deleted)
a13 = mk("B13", ledger=dict(BASE, rt_ttn="20400000000013", rt_ttn_ref="ref-13", rt_order_ref="RT000000013")); ems.Ledger(a13, LD).path.write_text("{битий json", encoding="utf-8")
a14 = mk("B14", ledger=dict(BASE, rt_ttn="20400000000014", rt_ttn_ref="ref-14", rt_order_ref="RT000000014")); d = D(); ALERTS.clear(); run(d)
chk("B13: зіпсований журнал → алерт mixed_ledger, решта (B14) оброблена", any(k == "mixed_ledger" for _, k, _ in ALERTS) and "ref-14" in d.deleted)
print("\nFAILED:", F if F else "none")
sys.exit(1 if F else 0)
