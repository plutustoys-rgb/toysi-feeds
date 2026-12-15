# -*- coding: utf-8 -*-
"""eva_mixed_auto.py — АВТОМАТИЧНЕ розділення оплаченого ЗМІШАНОГО замовлення EVA (Toysi-позиції + rt-позиції RoyalToys). 15.12.2026.

ЧОМУ. Раніше `rt_order_runner.eva_blocker` зупиняв такий кошик («mixed»), а розділяла його людина крок за кроком через `eva_mixed_split.py`
(разово, для 8-086580537). Власник 15.12: змішані замовлення повторюються — потрібна автоматика без ручної роботи.

ЩО РОБИТЬ. Нічого нового не вигадує: проганяє ТІ САМІ кроки `eva_mixed_split.run_step` (вони вже ідемпотентні, під lock-файлом і з власними
воротами) у порядку  plan → park → confirm → receipt → toysi → rt-ttn → rt-order → rt-confirm → eva-ttn.
  • Сума для чека — з ЖИВОЇ EVA (`price` замовлення), звірена з сумою позицій: розбіжність → крок receipt відмовляє (money-safety, як `--expect-total`).
  • Перша проблема будь-якого кроку → зупинка замовлення + алерт (раз на добу на замовлення+крок); решту кроків НЕ виконує.
  • «Очікування» (менеджер RoyalToys ще не виставив «Очікує оплати») — не проблема: наступний цикл (15 хв) продовжить з того самого місця.
  • `eva-ttn` у EVA — лише коли RT-частину підтверджено «З балансу» (журнал: rt_confirmed_at) — як у звичайному конвеєрі.
  • Продовження після `park`: замовлення з rt_state='manual' раннер уже не бачить, тому кандидатів шукаємо самі (EVA, оплачені, змішані, ще без
    переданої ТТН, створені НЕ раніше дати брами).

БРАМА: env `EVA_MIXED_AUTO=<ISO-дата/час вмикання, без часової зони>` (як RT_PROM_ORDERS_AUTO; ставить ЛИШЕ власник у .env VPS). Нема/0 → вимкнено
(поведінка як раніше: «mixed» → алерт). Невалідна → вимкнено + алерт. Старіші за дату замовлення не чіпаємо. Реальні дії всередині кроків додатково
закриті воротами модулів (RT_RUNNER_APPLY, NP_TTN_APPLY, RT_ORDER_SUBMIT, RT_AUTO_CONFIRM).
Ліміт: MAX_ORDERS_PER_RUN замовлень за запуск."""
import math
import os
import sys
from argparse import Namespace
from datetime import datetime

import eva_mixed_split as ems

GATE_ENV = "EVA_MIXED_AUTO"
MAX_ORDERS_PER_RUN = 2                 # скільки замовлень за запуск реально ВИКОНУЮТЬ нові кроки (очікування RoyalToys у ліміт не рахується — Б1)
MAX_CANDIDATES = 10                    # стеля всіх кандидатів за запуск
RESUME_SEQUENCE = ("rt-confirm", "eva-ttn")
SEQUENCE = ("plan", "park", "confirm", "receipt", "toysi", "rt-ttn", "rt-order", "rt-confirm", "eva-ttn")
WAIT_ALERT_HOURS = 6                   # очікування підтвердження RT довше — алерт (резерв живе ~2 доби)
OK_RT_STATES = (None, "manual")        # інші стани веде сам RT-раннер — не втручаємось


def gate_since():
    """None — вимкнено; 'INVALID' — задано некоректно (вважаємо вимкненим); інакше ISO-рядок."""
    raw = os.environ.get(GATE_ENV, "").strip()
    if raw in ("", "0"):
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return "INVALID"
    if dt.tzinfo is not None:
        return "INVALID"
    return dt.isoformat(timespec="seconds")


def gate_active():
    s = gate_since()
    return s not in (None, "INVALID")


def is_mixed_eva(order: dict) -> bool:
    """Замовлення EVA, у якому є і Toysi-, і rt-позиції (клас, який раніше блокував eva_blocker)."""
    if (order or {}).get("platform") != "eva":
        return False
    toysi, rt, other = ems.split_items(order.get("items"))
    return bool(toysi) and bool(rt)


def _led(iid, ledger_dir):
    return ems.Ledger(iid, ledger_dir)


def _done(order: dict, led: dict) -> bool:
    """Ланцюг завершено. УВАГА: orders.eva_ttn_pushed_at ставиться й як УТРИМАННЯ (крок toysi з вибором rt) і як передача трекером ТТН Toysi (вибір toysi) — саме по собі
    done не означає (аудит #2806, блокер 1). done = RT-частину підтверджено «З балансу» (rt_confirmed_at) І ТТН у EVA: журнал eva_ttn_pushed (вибір rt) АБО
    вибрано toysi і трекер її передав (eva_ttn_pushed_at)."""
    if not led.get("rt_confirmed_at"):
        return False
    if led.get("eva_ttn_pushed"):
        return True
    return led.get("eva_ttn_from") == "toysi" and bool(order.get("eva_ttn_pushed_at"))


def eligible(order: dict, since: str, led: dict) -> bool:
    """Чи веде це замовлення оркестратор. ЄДИНИЙ предикат і для find_candidates, і для фільтра pending раннера (аудит #2806, п.4: не-eligible лишаються у старому
    шляху з блокером «mixed» та алертом — тихого дропу нема)."""
    if not order or not is_mixed_eva(order) or ems.order_blockers(order):
        return False
    if str(order.get("created_at") or "") < since or not order.get("payment_confirmed"):
        return False
    st = order.get("rt_state")
    if st not in OK_RT_STATES:
        return False
    if st == "manual" and not (led or order.get("rt_error") == ems.PARK_NOTE):
        return False        # вручну запарковане (не нами й без журналу) — не чіпаємо (п.6: можливий другий чек)
    if led.get("auto_stopped"):
        return False        # термінальна зупинка (скасовано покупцем) — далі лише людина (п.5)
    return not _done(order, led)


def find_candidates(conn, since: str, ledger_dir=None, alert=None) -> list:
    """internal_order_id змішаних EVA-замовлень, які треба вести/продовжити (старіші найперше)."""
    import orders_db
    rows = conn.execute(
        "SELECT internal_order_id FROM orders WHERE platform='eva' AND created_at >= ? AND payment_confirmed=1 "
        "AND (rt_state IS NULL OR rt_state='manual') ORDER BY created_at, internal_order_id", (since,)).fetchall()
    out = []
    for r in rows:
        iid = r[0]
        try:
            o = orders_db.get_order(conn, iid)
            if eligible(o, since, _led(iid, ledger_dir).load()):
                out.append(iid)
        except Exception as e:  # noqa: BLE001 — зіпсований журнал одного замовлення не блокує решту (аудит #2806, п.11)
            if alert:
                alert(iid, "mixed_ledger", f"журнал/стан замовлення не прочитано ({type(e).__name__}) — автоматика це замовлення пропускає, потрібне ручне втручання")
    return out


def _live_total(deps, order_id):
    """Сума замовлення з EVA (поле price) — джерело істини для --expect-total. None, якщо не прочитано чи не число >0 (NaN/inf/0/від'ємне — теж None)."""
    fn = getattr(deps, "eva_live_total", None)
    if fn is None:
        return None
    try:
        v = fn(order_id)
        v = float(v)
    except Exception:  # noqa: BLE001
        return None
    return v if math.isfinite(v) and v > 0 else None


def preflight():
    """(ok, why). ВСІ ворота RT закриті → нічого не виконуємо ДО чека/Toysi (аудит #2806, п.2: інакше Toysi-частина піде, а RT-частина стоятиме)."""
    import rt_order_runner as rr
    ok, why = rr.apply_enabled()
    if not ok:
        return False, why
    if os.environ.get("RT_AUTO_CONFIRM") != "1":
        return False, "RT_AUTO_CONFIRM≠1: автопідтвердження «З балансу» не ввімкнене (рішення власника 20.10)"
    return True, ""


def _executed(order: dict, led: dict) -> str:
    out = []
    if order.get("checkbox_ettn_registered_at"):
        out.append("фіскальний чек ВИДАНО")
    if order.get("forwarded_to_toysi_at"):
        out.append(f"замовлення в Toysi створено ({order.get('toysi_order_id')})")
    if led.get("rt_ttn"):
        out.append(f"ТТН RT-частини {led['rt_ttn']}")
    if led.get("rt_order_ref"):
        out.append(f"резерв RoyalToys {led['rt_order_ref']}")
    if led.get("rt_confirmed_at"):
        out.append("«З балансу» ВИКОНАНО")
    return "; ".join(out) or "незворотних кроків ще не було"


def run_order(iid: str, deps, db_path=None, ledger_dir=None, alert=None, now=None) -> dict:
    """Проганяє кроки для одного замовлення. Повертає {"order", "steps": {...}, "waiting": str|None, "problems": [...], "done": bool}."""
    import orders_db
    oid = iid[len("eva_"):]
    rep = {"order": iid, "steps": {}, "waiting": None, "problems": [], "done": False}
    total = _live_total(deps, oid)
    if total is None:
        rep["problems"].append("EVA: сума замовлення не прочитана — чек не видаємо (fail-closed); повтор наступного циклу")
        if alert:
            alert(iid, "mixed_total", rep["problems"][0], cooldown=6 * 3600)
        return rep
    steps = SEQUENCE
    if ems.Ledger(iid, ledger_dir).load().get("rt_order_ref"):
        steps = RESUME_SEQUENCE      # RT-резерв уже оформлено: лишилось підтвердити «З балансу» (+ ТТН в EVA). Попередні кроки вже виконані й ідемпотентні; не повторюємо їх, бо живий статус EVA міг піти далі (5/7, вибір toysi) — аудит #2806 Б5
    for step in steps:
        args = Namespace(order=oid, db=None, step=step, apply=(step != "plan"), expect_total=total, eva_ttn_from="auto",
                         ack_old_reserve=False, show_costs=False, live=False, cabinet_check=False)
        if step == "eva-ttn":
            led = ems.Ledger(iid, ledger_dir).load()
            if led.get("eva_ttn_from") == "toysi":
                # ТТН Toysi в EVA передає order_status_tracker (як у звичайному потоці) — оркестратор НЕ дублює PATCH 12 (аудит #2806, п.7: гонка з трекером)
                with orders_db.get_connection(db_path) if db_path else orders_db.get_connection() as c:
                    o = orders_db.get_order(c, iid)
                if o.get("eva_ttn_pushed_at"):
                    rep["done"] = True
                else:
                    rep["waiting"] = "ТТН Toysi в EVA передасть трекер, щойно Toysi її створить — повторимо наступного циклу"
                return rep
        r = ems.run_step(step, args, deps, db_path, ledger_dir)
        rep["steps"][step] = {"actions": r.get("actions"), "problems": r.get("problems")}
        if r.get("problems"):
            rep["problems"] = [f"{step}: {p}" for p in r["problems"]]
            if alert:
                text = "; ".join(rep["problems"])[:420]
                cancelled = any("СКАСОВАНЕ" in p for p in r["problems"])
                with orders_db.get_connection(db_path) if db_path else orders_db.get_connection() as c:
                    o = orders_db.get_order(c, iid) or {}
                led = ems.Ledger(iid, ledger_dir).load()
                if cancelled:
                    ems.Ledger(iid, ledger_dir).update(auto_stopped="cancelled_by_buyer")      # термінально: далі лише людина (п.5)
                    text += f" | ПОКУПЕЦЬ СКАСУВАВ. Уже виконано: {_executed(o, led)}. Автоматику зупинено; потрібне РУЧНЕ рішення (чек повернення, Toysi, ТТН/резерв RoyalToys); кошти повертає EVA"
                alert(iid, "mixed_" + step.replace("-", "_"), text[:700])
            return rep
        if step == "rt-confirm":
            led = ems.Ledger(iid, ledger_dir)
            if not led.load().get("rt_confirmed_at"):
                since = led.load().get("mixed_wait_since")
                if not since:
                    since = (now or datetime.now()).isoformat(timespec="seconds")
                    led.update(mixed_wait_since=since)
                rep["waiting"] = "RT-резерв ще не підтверджено «З балансу» (менеджер RoyalToys не виставив «Очікує оплати») — повторимо наступного циклу"
                try:
                    hours = ((now or datetime.now()) - datetime.fromisoformat(since)).total_seconds() / 3600
                except ValueError:
                    hours = 0
                if hours >= WAIT_ALERT_HOURS and alert:
                    alert(iid, "mixed_wait", f"RT-резерв не підтверджується вже {hours:.0f} год (статус у кабінеті RoyalToys не «Очікує оплати» або вже змінений вручну) — звірте кабінет RoyalToys і баланс; резерв живе ~2 доби", cooldown=6 * 3600)
                return rep
    rep["done"] = True
    return rep


def run_all(conn, deps, db_path=None, ledger_dir=None, alert=None, pre=None) -> list:
    """Для _run_pipeline раннера: усі кандидати (до MAX_ORDERS_PER_RUN). Повертає звіти у форматі раннера (problems — лише реальні)."""
    since = gate_since()
    if since == "INVALID":
        if alert:
            alert("eva_mixed_gate", "mixed_gate_invalid", f"{GATE_ENV} задано некоректно (потрібна ISO-дата без часової зони, напр. 2026-12-15T08:00) — автоматика змішаних EVA-замовлень вимкнена")
        return []
    if since is None:
        return []
    cands = find_candidates(conn, since, ledger_dir, alert)[:MAX_CANDIDATES]
    if not cands:
        return []
    ok, why = (pre or preflight)()
    if not ok:      # ворота закриті → ДО чека/Toysi нічого не робимо, але не мовчимо
        for iid in cands:
            if alert:
                alert(iid, "mixed_gates", f"змішане EVA-замовлення НЕ оформлюється автоматично: {why}. Нічого не виконано (чек/Toysi/ТТН не чіпали)")
        return [{"order": iid, "problems": [f"ворота: {why}"], "actions": [], "steps": {}, "waiting": None, "done": False} for iid in cands]
    reports = []
    active = 0
    for iid in cands:
        if active >= MAX_ORDERS_PER_RUN:
            break        # решта лишається НЕ «handled» → раннер веде їх старим шляхом (блокер «mixed» + алерт), доки слот не звільниться (Б1)
        rep = run_order(iid, deps, db_path, ledger_dir, alert)
        rep["actions"] = [f"{k}: {'; '.join(map(str, v.get('actions') or []))[:160]}" for k, v in rep["steps"].items()]
        if not rep["waiting"]:
            active += 1
        if rep["done"] and alert:
            alert(iid, "mixed_done", "змішане замовлення EVA розділено й оформлено автоматично (Toysi + RoyalToys; ТТН передано/передасть трекер)")
        reports.append(rep)
    return reports


if __name__ == "__main__":
    sys.exit(0)
