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
import os
import sys
from argparse import Namespace
from datetime import datetime

import eva_mixed_split as ems

GATE_ENV = "EVA_MIXED_AUTO"
MAX_ORDERS_PER_RUN = 2
SEQUENCE = ("plan", "park", "confirm", "receipt", "toysi", "rt-ttn", "rt-order", "rt-confirm", "eva-ttn")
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


def _done(order: dict, ledger) -> bool:
    """Ланцюг завершено: ТТН передано в EVA. УВАГА: orders.eva_ttn_pushed_at ставиться й як УТРИМАННЯ (крок toysi з вибором rt), тому саме по собі done не означає;
    done = запис журналу eva_ttn_pushed (RT-ТТН) АБО вибрано ТТН Toysi і трекер її передав (eva_ttn_pushed_at)."""
    led = ledger.load()
    if led.get("eva_ttn_pushed"):
        return True
    return led.get("eva_ttn_from") == "toysi" and bool(order.get("eva_ttn_pushed_at"))


def find_candidates(conn, since: str, ledger_dir=None) -> list:
    """internal_order_id змішаних EVA-замовлень, які треба вести/продовжити (старіші найперше)."""
    import orders_db
    rows = conn.execute(
        "SELECT internal_order_id FROM orders WHERE platform='eva' AND created_at >= ? AND payment_confirmed=1 "
        "AND (rt_state IS NULL OR rt_state='manual') ORDER BY created_at, internal_order_id",
        (since,)).fetchall()
    out = []
    for (iid,) in [(r[0],) for r in rows]:
        o = orders_db.get_order(conn, iid)
        if not o or not is_mixed_eva(o) or ems.order_blockers(o):
            continue
        if o.get("rt_state") not in OK_RT_STATES or _done(o, ems.Ledger(iid, ledger_dir)):
            continue
        out.append(iid)
    return out


def _live_total(deps, order_id):
    """Сума замовлення з EVA (поле price) — джерело істини для --expect-total. None, якщо не прочитано."""
    fn = getattr(deps, "eva_live_total", None)
    if fn is None:
        return None
    try:
        v = fn(order_id)
        return float(v) if v is not None else None
    except Exception:  # noqa: BLE001
        return None


def run_order(iid: str, deps, db_path=None, ledger_dir=None, alert=None) -> dict:
    """Проганяє кроки для одного замовлення. Повертає {"order", "steps": {...}, "waiting": str|None, "problems": [...], "done": bool}."""
    oid = iid[len("eva_"):]
    rep = {"order": iid, "steps": {}, "waiting": None, "problems": [], "done": False}
    total = _live_total(deps, oid)
    if total is None:
        rep["problems"].append("EVA: сума замовлення не прочитана — чек не видаємо (fail-closed); повтор наступного циклу")
        return rep
    for step in SEQUENCE:
        args = Namespace(order=oid, db=None, step=step, apply=(step != "plan"), expect_total=total, eva_ttn_from="auto",
                         ack_old_reserve=False, show_costs=False, live=False, cabinet_check=False)
        r = ems.run_step(step, args, deps, db_path, ledger_dir)
        rep["steps"][step] = {"actions": r.get("actions"), "problems": r.get("problems")}
        if r.get("problems"):
            rep["problems"] = [f"{step}: {p}" for p in r["problems"]]
            if alert:
                alert(iid, "mixed_" + step.replace("-", "_"), "; ".join(rep["problems"])[:500])
            return rep
        if step == "rt-confirm" and not ems.Ledger(iid, ledger_dir).load().get("rt_confirmed_at"):
            rep["waiting"] = "RT-резерв ще не підтверджено «З балансу» (менеджер RoyalToys не виставив «Очікує оплати») — повторимо наступного циклу"
            return rep
    rep["done"] = True
    return rep


def run_all(conn, deps, db_path=None, ledger_dir=None, alert=None) -> list:
    """Для _run_pipeline раннера: усі кандидати (до MAX_ORDERS_PER_RUN). Повертає звіти у форматі раннера (problems — лише реальні)."""
    since = gate_since()
    if since == "INVALID":
        if alert:
            alert("eva_mixed_gate", "mixed_gate_invalid", f"{GATE_ENV} задано некоректно (потрібна ISO-дата без часової зони, напр. 2026-12-15T08:00) — автоматика змішаних EVA-замовлень вимкнена")
        return []
    if since is None:
        return []
    reports = []
    for iid in find_candidates(conn, since, ledger_dir)[:MAX_ORDERS_PER_RUN]:
        rep = run_order(iid, deps, db_path, ledger_dir, alert)
        rep["actions"] = [f"{k}: {'; '.join(map(str, v.get('actions') or []))[:160]}" for k, v in rep["steps"].items()]
        if rep["done"] and alert:
            alert(iid, "mixed_done", f"✅ змішане замовлення EVA розділено й оформлено автоматично (Toysi + RoyalToys, ТТН передано в EVA)")
        reports.append(rep)
    return reports


if __name__ == "__main__":
    sys.exit(0)
