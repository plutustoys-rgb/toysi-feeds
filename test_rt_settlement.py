#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_rt_settlement.py — взаєморозрахунки RoyalToys (Офлайн: розбір на СИНТЕТИЧНІЙ вибірці зі структурою таблиці нарахувань кабінету (`/ua/my/balance2/`, зняття структури 15.12.2026; суми/номери вигадані — репо публічне), журнал-діф, тротлінг, відмовостійкість, підключення до раннера."""
import json
import os
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["AUDIT_NO_TELEGRAM"] = "1"
sys.path.insert(0, str(Path(__file__).parent))
import rt_settlement as rs  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


NB = " "
D = "—"


def row(cls, *cells):
    return {"cls": cls, "cells": list(cells)}


# ── вибірка (СИНТЕТИЧНІ значення зі збереженою структурою й інваріантами кабінету; репо публічне — реальних сум/номерів немає; «1 000» у кабінеті з нерозривним пробілом) ─────────────────────────
ROWS = [
    row("", "Номер замовлення", "Статус замовлення", "Тип операції", "По замовленню"),
    row("", "(Витрати) Реалізація товарів і послуг", "(Надходження) Надходження коштів", "Фактичний залишок (надходження-витрати)", "Чекає повернення післяплати", "Чекає відправки з балансу", "Доступно до використання", "Сума замовлень в роботі"),
    row("blc", "Сума за операціями відображеними на сторінці", f"1{NB}234,50 грн.", f"5{NB}000 грн.", f"3{NB}765,50 грн.", D, "200 грн.", f"3{NB}565,50 грн.", "200 грн."),
    row("has_operations", "Платежі", D, "", D, f"5{NB}000 грн.", f"5{NB}000 грн.", D, D, f"5{NB}000 грн.", D),
    row("", "Платежное поручение входящее GS000000001 от 01.01.2026 10:00:00", "0 грн.", "500 грн.", "500 грн.", "0 грн.", "0 грн.", "500 грн.", "0 грн."),
    row("", "Платежное поручение входящее GS000000002 от 02.01.2026 10:00:00", "0 грн.", f"1{NB}000 грн.", f"1{NB}000 грн.", "0 грн.", "0 грн.", f"1{NB}000 грн.", "0 грн."),
    row("", "Платежное поручение входящее GS000000003 от 03.01.2026 10:00:00", "0 грн.", f"1{NB}000 грн.", f"1{NB}000 грн.", "0 грн.", "0 грн.", f"1{NB}000 грн.", "0 грн."),
    row("", "Платежное поручение входящее GS000000004 от 04.01.2026 10:00:00", "0 грн.", f"1{NB}500 грн.", f"1{NB}500 грн.", "0 грн.", "0 грн.", f"1{NB}500 грн.", "0 грн."),
    row("", "Платежное поручение входящее GS000000005 от 05.01.2026 10:00:00", "0 грн.", f"1{NB}000 грн.", f"1{NB}000 грн.", "0 грн.", "0 грн.", f"1{NB}000 грн.", "0 грн."),
    row("has_operations", "Замовлення #RT500000001", "Надіслано", "", D, D, D, D, "200 грн.", "-200 грн.", "200 грн."),
    row("", "Заказ покупателя RT500000001 от 09.01.2026 09:00:00", "0 грн.", "0 грн.", "0 грн.", "0 грн.", "200 грн.", "-200 грн.", "200 грн."),
    row("has_operations", "Замовлення #RT500000002", "Надіслано", "", "300,50 грн.", D, "-300,50 грн.", D, D, "-300,50 грн.", D),
    row("", "Реализация товаров и услуг GS000000020 от 10.01.2026 12:00:00", "300,50 грн.", "0 грн.", "-300,50 грн.", "0 грн.", "0 грн.", "-300,50 грн.", "0 грн."),
    row("has_operations", "Замовлення #RT500000003", "Відмінено", "", D, D, D, D, D, D, D),
    row("has_operations", "Замовлення #RT500000004", "Продано", "", "157 грн.", D, "-157 грн.", D, D, "-157 грн.", D),
    row("has_operations", "Замовлення #RT500000005", "Повернення", "", D, D, D, D, D, D, D),
]

print("── money ──")
chk("money: «1 000 грн.» (nbsp) = 1000.0", rs.money(f"1{NB}000 грн.") == 1000.0)
chk("money: «-300,50 грн.» = -300.5", rs.money("-300,50 грн.") == -300.5)
chk("money: «—» / '' / None → None; «0 грн.» → 0.0 (нуль ≠ порожньо)", rs.money("—") is None and rs.money("") is None and rs.money(None) is None and rs.money("0 грн.") == 0.0)
chk("money: сміття → None, не виняток", rs.money("abc") is None)

print("── розбір синтетичної вибірки ──")
P = rs.parse_balance_rows(ROWS)
S = P["summary"]
chk("підсумок: реалізація 1234.5, надходження 5000, залишок 3765.5, чекає відправки 200, доступно 3565.5, в роботі 200",
    S == {"realization": 1234.5, "income": 5000.0, "actual": 3765.5, "wait_return": None, "wait_ship": 200.0, "available": 3565.5, "in_work": 200.0})
chk("інваріант кабінету: доступно = залишок − чекає відправки", abs(S["available"] - (S["actual"] - S["wait_ship"])) < 0.005)
chk("платежі: 5 рядків, сума = надходження (5000)", len(P["payments"]) == 5 and sum(p["income"] for p in P["payments"]) == S["income"])
byref = {o["ref"]: o for o in P["orders"]}
chk("замовлень 5, платіжні/документні рядки не стали замовленнями", len(P["orders"]) == 5 and set(byref) == {"RT500000001", "RT500000002", "RT500000003", "RT500000004", "RT500000005"})
o = byref["RT500000001"]
chk("RT500000001: «Надіслано», БЛОКУВАННЯ 200 (wait_ship), реалізації нема (None) — не списання", o["status"] == "Надіслано" and o["wait_ship"] == 200.0 and o["realization"] is None and o["in_work"] == 200.0)
chk("RT500000001: документ «Заказ покупателя» прив'язано до замовлення, не до платежів", len(o["docs"]) == 1 and o["docs"][0]["doc"].startswith("Заказ покупателя RT500000001") and o["docs"][0]["wait_ship"] == 200.0)
o = byref["RT500000002"]
chk("RT500000002: реалізація 300.5, чекає відправки None, документ реалізації GS000000020", o["realization"] == 300.5 and o["wait_ship"] is None and any("GS000000020" in d["doc"] and d["realization"] == 300.5 for d in o["docs"]))
chk("RT500000003 «Відмінено»: усі суми None (не 0 — немає руху)", byref["RT500000003"]["status"] == "Відмінено" and byref["RT500000003"]["realization"] is None and byref["RT500000003"]["wait_ship"] is None)
chk("RT500000005 «Повернення» розібрано без суми", byref["RT500000005"]["status"] == "Повернення" and byref["RT500000005"]["realization"] is None)
chk("порожній/сміттєвий вхід → порожній результат без винятку", rs.parse_balance_rows([]) == {"summary": None, "orders": [], "payments": [], "unparsed": []} and rs.parse_balance_rows([{"cls": "", "cells": []}, {"cells": None}])["orders"] == [])

print("── діф журналу ──")
ev, st = rs.diff_events(P, {}, "2026-12-15T19:30:00")
orders_ev = [e for e in ev if e["kind"] == "order"]
chk("перший прогін: 5 подій замовлень (усі first_seen) + 1 підсумок", len(orders_ev) == 5 and all(e["first_seen"] for e in orders_ev) and sum(1 for e in ev if e["kind"] == "summary") == 1)
chk("підсумок у журналі несе доступно 3565.5 і суму платежів 5000", [e for e in ev if e["kind"] == "summary"][0]["available"] == 3565.5 and [e for e in ev if e["kind"] == "summary"][0]["payments_total"] == 5000.0)
ev2, st2 = rs.diff_events(P, json.loads(json.dumps(st)), "2026-12-15T19:45:00")
chk("повторний прогін без змін → 0 подій (ідемпотентно, через JSON-круг state)", ev2 == [])
# RT500000001 відвантажено: з'явилась реалізація, блокування зникло
import copy  # noqa: E402
ROWS2 = copy.deepcopy(ROWS)
ROWS2[9] = row("has_operations", "Замовлення #RT500000001", "Передано в доставку", "", "200 грн.", D, "-200 грн.", D, D, "-200 грн.", D)
ROWS2[10] = row("", "Реализация товаров и услуг GS000000099 от 11.01.2026 10:00:00", "200 грн.", "0 грн.", "-200 грн.", "0 грн.", "0 грн.", "-200 грн.", "0 грн.")
ev3, st3 = rs.diff_events(rs.parse_balance_rows(ROWS2), json.loads(json.dumps(st)), "2026-12-16T10:30:00")
ch = [e for e in ev3 if e["kind"] == "order"]
chk("відвантаження RT500000001: рівно ОДНА подія замовлення, не first_seen, реалізація 200, блокування знято", len(ch) == 1 and ch[0]["ref"] == "RT500000001" and not ch[0]["first_seen"] and ch[0]["realization"] == 200.0 and ch[0]["wait_ship"] is None)

print("── run_if_due: журнал, тротлінг, відмовостійкість ──")
tmp = Path(tempfile.mkdtemp())
sp, lp = tmp / "state.json", tmp / "led.jsonl"
clock = [1_000_000.0]
alerts, calls = [], {"ensure": 0, "read": 0}


def ensure_ok():
    calls["ensure"] += 1


def read_ok():
    calls["read"] += 1
    return ROWS


r1 = rs.run_if_due(read=read_ok, ensure=ensure_ok, alert=lambda *a: alerts.append(a), now=lambda: clock[0], state_path=sp, ledger_path=lp)
lines = [json.loads(x) for x in lp.read_text(encoding="utf-8").splitlines()]
chk("перший запуск: прочитано, 6 рядків журналу, помилки нема", r1 == {"ran": True, "events": 6, "error": None} and len(lines) == 6)
r2 = rs.run_if_due(read=read_ok, ensure=ensure_ok, now=lambda: clock[0] + 600, state_path=sp, ledger_path=lp)
chk("через 10 хв: тротлінг — НЕ читає кабінет (read/ensure не викликані вдруге)", r2["ran"] is False and calls == {"ensure": 1, "read": 1})
clock[0] += rs.INTERVAL_S + 1
r3 = rs.run_if_due(read=read_ok, ensure=ensure_ok, now=lambda: clock[0], state_path=sp, ledger_path=lp)
chk("через 3 год без змін у кабінеті: читає, 0 нових рядків, журнал не росте", r3 == {"ran": True, "events": 0, "error": None} and len(lp.read_text(encoding="utf-8").splitlines()) == 6)


def read_boom():
    raise RuntimeError("сесія не діє")


clock[0] += rs.INTERVAL_S + 1
before = lp.read_text(encoding="utf-8")
r4 = rs.run_if_due(read=read_boom, ensure=ensure_ok, alert=lambda *a: alerts.append(a), now=lambda: clock[0], state_path=sp, ledger_path=lp)
chk("збій читання: виняток НЕ летить, помилка в результаті, журнал не змінено, алерту ще нема (менше доби)", r4["ran"] and r4["error"] and "RuntimeError" in r4["error"] and lp.read_text(encoding="utf-8") == before and not alerts)
clock[0] += 27 * 3600
r5 = rs.run_if_due(read=read_boom, ensure=ensure_ok, alert=lambda *a: alerts.append(a), now=lambda: clock[0], state_path=sp, ledger_path=lp)
chk("збій понад 26 год без успіху → рівно один алерт 'stale'", r5["error"] and len(alerts) == 1 and alerts[0][1] == "stale")


def ensure_boom():
    raise RuntimeError("автовхід не вдався")


clock[0] += rs.INTERVAL_S + 1
r6 = rs.run_if_due(read=read_ok, ensure=ensure_boom, now=lambda: clock[0], state_path=sp, ledger_path=lp)
chk("ensure_session кинув виняток → читання не робилось, виняток не вилетів", r6["error"] and calls["read"] == 2)


def read_empty():
    return [row("", "щось інше", "x")]


clock[0] += rs.INTERVAL_S + 1
r7 = rs.run_if_due(read=read_empty, ensure=ensure_ok, now=lambda: clock[0], state_path=sp, ledger_path=lp)
chk("таблиця без розпізнаних рядків (змінилась розмітка) → помилка, а не «0 подій»", r7["error"] and "жодного рядка" in r7["error"])
chk("журнал лише дописується (перший рядок незмінний після всіх прогонів)", lp.read_text(encoding="utf-8").startswith(before.splitlines()[0]))

print("── підключення до раннера ──")
import rt_order_runner as rr  # noqa: E402


class DepsWith:
    n = 0

    def settlement_step(self):
        DepsWith.n += 1


rr._settlement_step(DepsWith())
chk("раннер: deps із settlement_step → викликається", DepsWith.n == 1)
os.environ["RT_SETTLEMENT"] = "0"
rr._settlement_step(DepsWith())
chk("RT_SETTLEMENT=0 → пропуск", DepsWith.n == 1)
os.environ.pop("RT_SETTLEMENT")


class DepsWithout:
    pass


rr._settlement_step(DepsWithout())
chk("тестовий deps без settlement_step → тихий пропуск, без мережі", True)
_orig = rs.run_if_due
rs.run_if_due = lambda **kw: (_ for _ in ()).throw(RuntimeError("boom"))
try:
    rr._settlement_step(None)
    ok = True
except Exception:  # noqa: BLE001
    ok = False
rs.run_if_due = _orig
chk("збій settlement у бойовому шляху (deps=None) НЕ валить цикл раннера", ok)
chk("SYSTEM_MAP згадує rt_settlement", "rt_settlement" in (Path(__file__).parent / "SYSTEM_MAP.md").read_text(encoding="utf-8"))
chk("publish_kodv_ledger_private.sh копіює rt_settlement.jsonl", "rt_settlement.jsonl" in (Path(__file__).parent / "publish_kodv_ledger_private.sh").read_text(encoding="utf-8"))

print("── додаткові перевірки за аудитом PR ──")
chk("money: юнікодний мінус «−300,00» = -300.0; nan/inf → None (json.dumps не напише NaN)", rs.money("\u2212300,00 грн.") == -300.0 and rs.money("nan") is None and rs.money("inf") is None and rs.money("-inf") is None)
# дубль ref: стабільність між прогонами
dup = rs.parse_balance_rows(ROWS + [row("has_operations", "Замовлення #RT500000001", "Передано в доставку", "", D, D, D, D, D, D, D)])
e_d1, s_d1 = rs.diff_events(dup, {}, "t1")
e_d2, _ = rs.diff_events(dup, json.loads(json.dumps(s_d1)), "t2")
chk("дубль ref у таблиці з різними даними: другий прогін без змін → 0 подій (беремо останній рядок)", e_d2 == [])
# рядок замовлення з 9 клітинок не губиться мовчки
short = rs.parse_balance_rows(ROWS + [row("has_operations", "Замовлення #RT500000077", "Новий", "", D, D, D, D, D, D)])
chk("рядок замовлення з 9 клітинок → у unparsed, а не «документом» попереднього", short["unparsed"] and "RT500000077" in short["unparsed"][0] and all(d["doc"] != "Замовлення #RT500000077" for oo in short["orders"] for d in oo["docs"]))
lp2, sp2 = tmp / "led2.jsonl", tmp / "state2.json"
r8 = rs.run_if_due(read=lambda: ROWS + [row("has_operations", "Замовлення #RT500000077", "Новий", "", D, D, D, D, D, D)], ensure=ensure_ok, now=lambda: 5_000_000.0, state_path=sp2, ledger_path=lp2)
chk("unparsed → помилка run_if_due, журнал не створено (fail-closed, бухгалтеру не віддаємо неповне)", r8["error"] and "несподіваною кількістю клітинок" in r8["error"] and not lp2.exists())
# зміна лише статусу дає подію
ROWS3 = copy.deepcopy(ROWS)
ROWS3[9] = row("has_operations", "Замовлення #RT500000001", "Відмінено", "", D, D, D, D, "200 грн.", "-200 грн.", "200 грн.")
e_s, _ = rs.diff_events(rs.parse_balance_rows(ROWS3), json.loads(json.dumps(st)), "t3")
chk("зміна ЛИШЕ статусу (суми ті самі) → рівно одна подія замовлення", len([e for e in e_s if e["kind"] == "order"]) == 1)
# last_ok / first_try пишуться
stt = json.loads(sp.read_text(encoding="utf-8"))
chk("state: last_ok і first_try записані після успішного читання", stt.get("last_ok") and stt.get("first_try") and stt["last_ok"] >= stt["first_try"])
# журнал лише дописується
lp3 = tmp / "led3.jsonl"
lp3.write_text('{"kind":"old"}\n', encoding="utf-8")
rs.append_events([{"kind": "x"}], lp3)
chk("append_events ДОПИСУЄ: старий рядок на місці", lp3.read_text(encoding="utf-8").splitlines()[0] == '{"kind":"old"}' and len(lp3.read_text(encoding="utf-8").splitlines()) == 2)
# збій збереження state не вбиває і не дублює журнал
bad_state = tmp / "afile"
bad_state.write_text("x", encoding="utf-8")
lp4 = tmp / "led4.jsonl"
r9 = rs.run_if_due(read=read_ok, ensure=ensure_ok, now=lambda: 6_000_000.0, state_path=bad_state / "sub" / "s.json", ledger_path=lp4)
chk("state недоступний → виняток не летить, читання пропущено, журнал НЕ дописано (без дублів щоцикл)", r9["ran"] is False and r9["error"] and not lp4.exists())
# раннер: run() справді кличе крок, і alert передається
calls_run = []
_ps, _ss = rr._run_pipeline, rr._settlement_step
rr._run_pipeline = lambda apply, deps, db_path: []
rr._settlement_step = lambda deps: calls_run.append(deps)
rr.run(apply=False, deps=None)
rr._run_pipeline, rr._settlement_step = _ps, _ss
chk("rt_order_runner.run() викликає _settlement_step", len(calls_run) == 1)
got = {}
_orig2 = rs.run_if_due
rs.run_if_due = lambda **kw: got.update(kw)
rr._settlement_step(None)
rs.run_if_due = _orig2
chk("у бойовому шляху run_if_due отримує alert=rt_order_runner._alert", got.get("alert") is rr._alert)
src = (Path(__file__).parent / "rt_settlement.py").read_text(encoding="utf-8")
chk("читач має єдину навігацію page.goto(BALANCE_URL), жодних click/fill/type/press/submit і лок через readonly_lock_decision",
    src.count("page.goto(") == 1 and "readonly_lock_decision" in src and not any(w in src for w in (".click(", ".fill(", ".type(", ".press(", ".submit(", "method=\"POST\"")))
pub = (Path(__file__).parent / "publish_kodv_ledger_private.sh").read_text(encoding="utf-8")
chk("publish: git add rt_settlement.jsonl стоїть ДО перевірки «Без змін»", 0 <= pub.index("git add rt_settlement.jsonl") < pub.index("git diff --cached --quiet"))
chk(".gitignore містить rt_settlement.jsonl (реальні фінанси не потраплять у публічний репо через git add .)", "rt_settlement.jsonl" in (Path(__file__).parent / ".gitignore").read_text(encoding="utf-8").splitlines())

print("\nFAIL:" if F else "\nOK: усі перевірки пройдені", *F, sep="\n")
sys.exit(1 if F else 0)
