# -*- coding: utf-8 -*-
"""eva_mixed_cancel_react.py — АВТОРЕАКЦІЯ на скасування покупцем ЗМІШАНОГО замовлення EVA (Toysi + rt-позиції), 24.12.2026.

ЧОМУ. eva_mixed_auto веде змішане замовлення до оформлення (чек → Toysi → ТТН RT → резерв RoyalToys → «З балансу»), але коли покупець скасовує його ПІСЛЯ цього,
нічого не реагувало: замовлення зникало з кандидатів (cancelled_at), RT-частина (ТТН у НП + оплачене замовлення RoyalToys) лишалась «жити» — живий кейс 8-087390867
(скасовано 23.12 17:09, RT-замовлення 22 ₴ «передано на комплектацію», ТТН не передана в НП). Слово власника 24.12: усе має робитись автоматично.

ЩО РОБИТЬ (лише RT-частина; Toysi-частину повертає order_status_tracker._catchup_np_returns). Для замовлень EVA, скасованих за останні CATCHUP_DAYS діб, у яких журнал
(eva_mixed_split.Ledger) містить rt_order_ref + rt_ttn + rt_ttn_ref і ще нема cancel_react_done_at:
  1. Живий статус EVA має бути 9/10 (d.eva_cancelled_live) — інакше нічого не робимо (fail-closed).
  2. НП-статус ТТН RT-частини: «1» (створена, не передана) → ВИДАЛИТИ ТТН (d.delete_ttn; ворота NP_TTN_APPLY всередині); «2» → уже видалена; будь-який інший
     (посилка вже в НП) → НІЧОГО не видаляємо, алерт «потрібне рішення» раз і стоп (cancel_react_blocked).
  3. Повідомлення менеджеру RoyalToys у їхній чат (d.notify_rt_return → юзербот; лише № замовлення RT, ТТН і сума, без ПІБ/телефонів): скасувати замовлення, не відправляти,
     повернути суму на баланс. Раз (rt_cancel_msg_sent_at).
  4. Обидва кроки зроблено → cancel_react_done_at + ⚪-звіт.
Збої: лічильник спроб у журналі (cancel_react_tries); 🟠 алерт з CANCEL_REACT_ALERT_AFTER-ї невдалої спроби, повтор щоциклу. Гроші/відправлення: видаляється лише НЕпередана ТТН;
повернення суми робить менеджер RoyalToys — ми лише просимо й фіксуємо."""
import sys
from datetime import datetime, timedelta

import eva_mixed_auto as ema
import eva_mixed_split as ems

CATCHUP_DAYS = 4
CANCEL_REACT_ALERT_AFTER = 3
NP_NOT_HANDED = "1"
NP_DELETED = "2"


def cancel_text(rt_ref: str, ttn: str, total, confirmed: bool) -> str:
    base = f"Добрий день! Замовлення {rt_ref} (ТТН {ttn}) скасував покупець. Нашу ТТН видалено, посилку не відправляйте. "
    if confirmed:
        tail = f"Будь ласка, скасуйте замовлення і поверніть {total:g} грн на наш баланс. Підтвердьте, будь ласка." if isinstance(total, (int, float)) else \
            "Будь ласка, скасуйте замовлення і поверніть суму на наш баланс. Підтвердьте, будь ласка."
    else:
        tail = "Будь ласка, скасуйте резерв замовлення. Підтвердьте, будь ласка."
    return base + tail


def find_candidates(conn, ledger_dir=None, now=None, alert=None) -> list:
    since = ((now or datetime.now()) - timedelta(days=CATCHUP_DAYS)).isoformat(timespec="seconds")
    rows = conn.execute("SELECT internal_order_id FROM orders WHERE platform='eva' AND cancelled_at IS NOT NULL AND cancelled_at >= ? ORDER BY cancelled_at", (since,)).fetchall()
    out = []
    for r in rows:
        iid = r[0]
        try:
            led = ems.Ledger(iid, ledger_dir).load()
        except Exception as e:  # noqa: BLE001 — зіпсований журнал одного замовлення не гасить решту (аудит #2986, рек.1)
            print(f"[mixed_cancel] {iid}: журнал не прочитано ({type(e).__name__}) — пропуск", file=sys.stderr)
            if alert:
                alert(iid, "mixed_ledger", f"журнал замовлення не прочитано ({type(e).__name__}) — авторeакція на скасування пропускає його, потрібне ручне втручання")
            continue
        if led.get("rt_order_ref") and led.get("rt_ttn") and led.get("rt_ttn_ref") and not led.get("cancel_react_done_at") and not led.get("cancel_react_blocked"):
            out.append(iid)
    return out


def _fail(ledger, led, alert, iid, key, text):
    n = int(led.get("cancel_react_tries") or 0) + 1
    ledger.update(cancel_react_tries=n)
    if alert:
        alert(iid, key if n >= CANCEL_REACT_ALERT_AFTER else "buyer_cancel_try", f"{text} (спроб автореакції: {n}, повторю наступного циклу)")
    return False


def react_one(conn, d, iid: str, ledger_dir=None, alert=None, now=None) -> dict:
    import orders_db
    rep = {"order": iid, "actions": [], "problems": []}
    ledger = ems.Ledger(iid, ledger_dir)
    led = ledger.load()
    order = orders_db.get_order(conn, iid) or {}
    if not ema.is_mixed_eva(order):
        return rep
    if not d.eva_cancelled_live(order):
        rep["problems"].append("EVA: живий статус не «скасовано» — нічого не робимо")
        return rep
    rt_ref, ttn, ref = led["rt_order_ref"], led["rt_ttn"], led["rt_ttn_ref"]
    # 2. ТТН у НП
    if not led.get("rt_ttn_deleted_at"):
        try:
            st = d.tracking(ttn)
        except Exception as e:  # noqa: BLE001
            rep["problems"].append(f"НП-статус не прочитано ({type(e).__name__})")
            _fail(ledger, led, alert, iid, "buyer_cancel_np_unknown", f"покупець скасував змішане замовлення ПІСЛЯ оформлення RT-частини (RT {rt_ref}, ТТН {ttn}), статус ТТН у НП не прочитано — автовидалення відкладено")
            return rep
        code = str((st or {}).get("status_code") or "")
        if not code:      # НП віддала порожню відповідь/без коду — не вважаємо, що посилка в дорозі: рахуємо спробу, повторимо (аудит #2986, рек.2)
            rep["problems"].append("НП-статус порожній")
            _fail(ledger, led, alert, iid, "buyer_cancel_np_unknown", f"покупець скасував змішане замовлення (RT {rt_ref}, ТТН {ttn}), НП не віддала статус ТТН — автовидалення відкладено")
            return rep
        if code not in (NP_NOT_HANDED, NP_DELETED):
            ledger.update(cancel_react_blocked="np_moving")
            rep["problems"].append(f"ТТН RT-частини вже в НП (код {code or '?'})")
            if alert:
                alert(iid, "buyer_cancel_np_moving", f"покупець скасував змішане замовлення, але ТТН RT-частини {ttn} уже в НП (статус «{(st or {}).get('status') or 'невідомий'}») — ТТН НЕ видаляю; потрібне рішення: зупинити/повернути посилку, скасувати замовлення {rt_ref} у RoyalToys")
            return rep
        if code == NP_NOT_HANDED:
            try:
                ok = d.delete_ttn(ref)
            except Exception as e:  # noqa: BLE001
                ok = False
                print(f"[mixed_cancel] {iid}: видалення ТТН не вдалось: {type(e).__name__}: {str(e)[:150]}", file=sys.stderr)
            if not ok:
                rep["problems"].append("видалення ТТН не вдалось")
                _fail(ledger, led, alert, iid, "buyer_cancel_delete_failed", f"покупець скасував змішане замовлення (RT {rt_ref}, ТТН {ttn}), автовидалення ТТН НЕ вдалось")
                return rep
        ledger.update(rt_ttn_deleted_at=(now or datetime.now()).isoformat(timespec="seconds"))
        led = ledger.load()
        rep["actions"].append(f"ТТН RT-частини {ttn} видалено в НП")
    # 3. повідомлення менеджеру RT
    if not led.get("rt_cancel_msg_sent_at"):
        text = cancel_text(rt_ref, ttn, led.get("rt_total"), bool(led.get("rt_confirmed_at")))
        try:
            sent = bool(d.notify_rt_return(text))
        except Exception as e:  # noqa: BLE001
            sent = False
            print(f"[mixed_cancel] {iid}: повідомлення RT не надіслано: {type(e).__name__}", file=sys.stderr)
        if not sent:
            rep["problems"].append("повідомлення менеджеру RT не надіслано")
            _fail(ledger, led, alert, iid, "buyer_cancel_msg_failed", f"ТТН RT-частини {ttn} видалено, але повідомлення менеджеру RoyalToys про скасування {rt_ref} не надіслано")
            return rep
        ledger.update(rt_cancel_msg_sent_at=(now or datetime.now()).isoformat(timespec="seconds"))
        rep["actions"].append(f"менеджеру RoyalToys надіслано прохання скасувати {rt_ref}")
    ledger.update(cancel_react_done_at=(now or datetime.now()).isoformat(timespec="seconds"))
    if alert:
        alert(iid, "buyer_cancel_reacted", f"покупець скасував змішане замовлення: ТТН RT-частини {ttn} видалена в НП, менеджеру RoyalToys надіслано прохання скасувати {rt_ref} і повернути суму (звіт; відповідь менеджера веде Код)")
    return rep


def run_all(conn, d, ledger_dir=None, alert=None, now=None) -> list:
    out = []
    for iid in find_candidates(conn, ledger_dir, now, alert):
        try:
            out.append(react_one(conn, d, iid, ledger_dir, alert, now))
        except Exception as e:  # noqa: BLE001 — збій одного замовлення не гасить решту
            print(f"[mixed_cancel] {iid}: збій {type(e).__name__}: {str(e)[:150]}", file=sys.stderr)
            out.append({"order": iid, "actions": [], "problems": [f"збій {type(e).__name__}"]})
    return out
