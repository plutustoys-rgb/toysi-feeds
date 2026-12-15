#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""rt_settlement.py — взаєморозрахунки з RoyalToys: автоматичне зчитування таблиці нарахувань кабінету (15.12.2026).

Навіщо (власник 15.12: «чому досі не налаштовані взаєморозрахунки у РТ, чому ти бігаєш до кабінета по кожному замовленню, чому автоматично не надається бухгалтеру»):
журнал поділу/конвеєра зберігає «баланс після» зі ШАПКИ списку замовлень відразу після кліку «З балансу» — він ще не оновлений (баланс до і після однаковий, хоча замовлення поставлено на відправку),
тож списання/блокування з нього не доводиться. Істина — таблиця `/ua/my/balance2/` (колонки: реалізація, надходження, фактичний залишок, чекає повернення,
чекає відправки з балансу, доступно, сума в роботі). Модуль лише ЧИТАЄ її (GET/HEAD, ті самі мережеві локи, що readonly_lock_decision) і дописує зміни
в `rt_settlement.jsonl` (поруч із kodv_ledger.jsonl; його публікує publish_kodv_ledger_private.sh у приватний репо, звідки бере бухгалтер).

Розуміння колонок (підказки кабінету, прочитано 15.12): «Чекає відправки з балансу» = замовлення поставлене на відправку, після відвантаження буде списане;
«Реалізація» з'являється при відвантаженні (документ «Реализация товаров и услуг …»). Тому «Надіслано» + wait_ship>0 і realization=None — це БЛОКУВАННЯ, ще не списання.

Ніяких записів у кабінет; єдиний запис — власні файли поруч із кодом (jsonl дописується, стан — атомарно tmp+replace).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
LEDGER_FILE = Path(os.environ.get("RT_SETTLEMENT_LEDGER", str(HERE / "rt_settlement.jsonl")))
STATE_FILE = Path(os.environ.get("RT_SETTLEMENT_STATE", str(HERE / ".secrets" / "rt_settlement_state.json")))
BALANCE_URL = "https://royaltoys.com.ua/ua/my/balance2/"
INTERVAL_S = 3 * 3600          # підписи на сторінці кабінету (15.12): «Інформація оновлюється раз на 6 годин» (таблиця) і «раз на 30 хвилин» (підсумок) — частіше читати немає сенсу
STALE_ALERT_S = 26 * 3600      # довше за добу без успішного читання — алерт
_ORDER_RE = re.compile(r"Замовлення\s*#\s*(RT\d{6,})")
_NUM_RE = re.compile(r"^-?\d[\d\s  ]*(?:[.,]\d+)?$")


def money(txt):
    """«1 000 грн.» / «-300,50 грн.» / «—» → float | None (порожнє й тире — None, «0 грн.» — 0.0). Юнікодний мінус нормалізується; nan/inf → None."""
    if txt is None:
        return None
    s = str(txt).replace("грн.", "").replace("грн", "").replace("\u00a0", " ").replace("\u202f", " ").replace("\u2212", "-").strip()
    if s in ("", "—", "-", "–"):
        return None
    s = s.replace(" ", "").replace(",", ".")
    try:
        v = float(s)
    except ValueError:
        return None
    if v != v or v in (float("inf"), float("-inf")):
        return None
    return round(v, 2)


def _cols(cells, start):
    """7 числових колонок таблиці: реалізація, надходження, фактичний залишок, чекає повернення, чекає відправки, доступно, в роботі."""
    names = ("realization", "income", "actual", "wait_return", "wait_ship", "available", "in_work")
    vals = [money(c) for c in (list(cells[start:start + 7]) + [None] * 7)[:7]]
    return dict(zip(names, vals))


def parse_balance_rows(rows) -> dict:
    """rows — [{'cls': 'has_operations', 'cells': ['текст', ...]}, ...] у порядку таблиці. Чиста функція (тестується на синтетичній вибірці зі структурою таблиці).
    Повертає {'summary': {...}|None, 'orders': [{'ref','status','docs':[...],...колонки}], 'payments': [{'doc','income'}]}."""
    out = {"summary": None, "orders": [], "payments": [], "unparsed": []}
    cur = None            # поточне замовлення (рядки-документи під ним належать йому)
    in_payments = False
    for r in rows or []:
        cells = [re.sub(r"\s+", " ", str(c or "")).strip() for c in (r.get("cells") or [])]
        if not cells:
            continue
        head = cells[0]
        if head.startswith("Сума за операціями"):
            out["summary"] = _cols(cells, 1)
            continue
        if head == "Платежі":
            in_payments, cur = True, None
            continue
        m = _ORDER_RE.search(head)
        if m and len(cells) < 10:
            out["unparsed"].append(head[:60])          # рядок замовлення з несподіваною кількістю клітинок — не губимо мовчки (run_if_due → помилка)
            continue
        if m:
            in_payments = False
            cur = {"ref": m.group(1), "status": cells[1], "docs": []}
            cur.update(_cols(cells, 3))
            out["orders"].append(cur)
            continue
        if in_payments and head.startswith("Платеж"):
            c = _cols(cells, 1)
            out["payments"].append({"doc": head, "income": c["income"]})
            continue
        if cur is not None and len(cells) >= 8:           # документ під замовленням («Заказ покупателя…», «Реализация товаров и услуг…»)
            c = _cols(cells, 1)
            cur["docs"].append({"doc": head, "realization": c["realization"], "wait_ship": c["wait_ship"]})
    return out


def snapshot_key(o: dict) -> tuple:
    return (o.get("status"), o.get("realization"), o.get("wait_ship"), tuple(d.get("doc") for d in o.get("docs", [])))


def diff_events(parsed: dict, state: dict, now: str) -> tuple:
    """Нові рядки журналу (лише зміни відносно state) і новий state. Чиста функція. state = {'orders': {ref: [key…]}, 'summary': [...] }."""
    events, st_orders = [], dict(state.get("orders") or {})
    by_ref = {}
    for o in parsed.get("orders", []):           # дубль ref у таблиці: беремо останній рядок (інакше два рядки по черзі перебивали б ключ і давали подію на кожен прогін)
        by_ref[o["ref"]] = o
    for o in by_ref.values():
        key = list(snapshot_key(o))
        key[3] = list(key[3])
        if st_orders.get(o["ref"]) != key:
            events.append({"ts": now, "kind": "order", "ref": o["ref"], "status": o["status"], "realization": o["realization"],
                           "wait_ship": o["wait_ship"], "available_row": o["available"], "in_work": o["in_work"], "docs": o["docs"],
                           "first_seen": o["ref"] not in st_orders})
            st_orders[o["ref"]] = key
    s = parsed.get("summary")
    skey = [s.get(k) for k in sorted(s)] if s else None
    if s and state.get("summary") != skey:
        events.append({"ts": now, "kind": "summary", **s, "payments_total": round(sum((p["income"] or 0) for p in parsed.get("payments", [])), 2)})
    return events, {"orders": st_orders, "summary": skey if s else state.get("summary")}


def _load_state(path=None) -> dict:
    try:
        d = json.loads(Path(path or STATE_FILE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_state(d: dict, path=None) -> None:
    p = Path(path or STATE_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(p) + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def append_events(events: list, path=None) -> None:
    if not events:
        return
    p = Path(path or LEDGER_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:                 # лише дописування (журнал; не перезаписувати)
        for e in events:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")


def read_rows() -> list:
    """Читає таблицю нарахувань кабінету (ЛИШЕ ЧИТАННЯ). OrderError — сесія не діє. Рядки: [{'cls','cells'}]."""
    import rt_cabinet
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    if not Path(rt_cabinet.STATE_FILE).exists():
        raise rt_cabinet.OrderError("файл сесії кабінету RoyalToys відсутній")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(storage_state=str(rt_cabinet.STATE_FILE), service_workers="block")

            def _lock(r):
                try:
                    u = urlparse(r.request.url)
                    if rt_cabinet.readonly_lock_decision(r.request.method, (u.hostname or "").lower() in rt_cabinet.HOST_OK, u.path, u.query) == "continue":
                        return r.continue_()
                except Exception:  # noqa: BLE001
                    pass
                return r.abort()
            ctx.route("**/*", _lock)
            page = ctx.new_page()
            page.goto(BALANCE_URL, wait_until="domcontentloaded", timeout=rt_cabinet.NAV_TIMEOUT_MS)
            page.wait_for_timeout(2500)
            if not rt_cabinet._logged_in(page):
                raise rt_cabinet.OrderError("сесія кабінету RoyalToys не діє")
            rows = page.eval_on_selector_all(
                ".balance__page table.zebra tr",
                "els => els.map(r => ({cls: r.className || '', cells: Array.from(r.children).map(c => (c.innerText || '').replace(/\\s+/g, ' ').trim())}))")
            if not any((r.get("cells") or [""])[0].startswith("Сума за операціями") for r in rows):
                raise rt_cabinet.OrderError("таблиця нарахувань порожня або без підсумкового рядка (сесія не авторизована або змінилась розмітка)")
            return rows
        finally:
            browser.close()


def run_if_due(read=None, ensure=None, alert=None, now=None, state_path=None, ledger_path=None, interval_s=INTERVAL_S) -> dict:
    """Один крок для циклу раннера: не частіше за interval_s прочитати таблицю, дописати зміни в журнал. Не кидає виняток (читання/розбір/запис у try, збереження стану теж; best-effort, але збій
    довше за STALE_ALERT_S без успішного читання — алерт). Повертає {'ran','events','error'}."""
    now = now or time.time
    t = now()
    st = _load_state(state_path)
    if st.get("last_try") and t - st["last_try"] < interval_s:
        return {"ran": False, "events": 0, "error": None}
    st["last_try"] = t
    st.setdefault("first_try", t)
    try:
        _save_state(st, state_path)               # тротлінг переживає збій наступних кроків (інакше без state читання/журнал повторювались би щоцикл)
    except Exception as e:  # noqa: BLE001
        print(f"[rt_settlement] стан не збережено ({type(e).__name__}) — читання пропущено, щоб не дублювати журнал", file=sys.stderr)
        return {"ran": False, "events": 0, "error": f"state: {type(e).__name__}"}
    res = {"ran": True, "events": 0, "error": None}
    try:
        if ensure is None:
            import rt_cabinet
            ensure = rt_cabinet.ensure_session
        ensure()
        rows = (read or read_rows)()
        parsed = parse_balance_rows(rows)
        if parsed.get("unparsed"):
            raise RuntimeError("рядок(и) замовлення з несподіваною кількістю клітинок: " + ", ".join(parsed["unparsed"][:3]) + " — розмітка змінилась, журнал не оновлено")
        if not parsed["orders"] and not parsed["summary"]:
            raise RuntimeError("розбір таблиці нарахувань не дав жодного рядка")
        events, new_state = diff_events(parsed, st, datetime.fromtimestamp(t).isoformat(timespec="seconds"))
        append_events(events, ledger_path)
        st.update(new_state)
        st["last_ok"] = t
        res["events"] = len(events)
    except Exception as e:  # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {str(e)[:160]}"
        print(f"[rt_settlement] читання не вдалось: {res['error']}", file=sys.stderr)
        if alert and t - (st.get("last_ok") or st.get("first_try") or t) > STALE_ALERT_S:
            try:
                alert("rt_settlement", "stale", "взаєморозрахунки RT не читались понад добу (" + res["error"] + ") — бухгалтер не отримує оновлень; перевірте сесію кабінету")
            except Exception:  # noqa: BLE001
                pass
    try:
        _save_state(st, state_path)
    except Exception as e:  # noqa: BLE001
        print(f"[rt_settlement] стан не збережено ({type(e).__name__})", file=sys.stderr)
    return res


if __name__ == "__main__":
    try:
        from dotenv import load_dotenv
        load_dotenv(HERE / ".env")
    except ImportError:
        pass
    out = run_if_due(interval_s=0)
    print("[rt_settlement]", json.dumps(out, ensure_ascii=False))
    sys.exit(0 if not out["error"] else 1)
