#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Тести eva_refund_receipts: коли RETURN створюється, а коли ні (дані синтетичні, мережа не потрібна)."""
import json
import sys
from datetime import date, timedelta

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import eva_refund_receipts as er

_FAILS = []


def _chk(name, cond):
    print(f"[{'OK ' if cond else 'FAIL'}] {name}")
    if not cond:
        _FAILS.append(name)


def _order(**kw):
    base = {"internal_order_id": "eva_8-000000001", "order_id": "8-000000001", "items": json.dumps([{"price": 100, "qty": 1}]),
            "created_at": "2026-05-01T10:00:00", "cancelled_at": "2026-05-02T10:00:00", "delivered_at": None, "delivery_status": "cancelled",
            "forwarded_to_toysi_at": "2026-05-01T11:00:00", "toysi_ttn": "20450000000000", "np_delivered": False, "np_refusal": True, "np_code": "102",
            "eva_status": 9, "eva_payment": "failed", "checkbox_receipt_id": "r1"}
    base.update(kw)
    return base


_TODAY = date(2026, 5, 20)
_DAYS = {date(2026, 5, 1) + timedelta(days=i) for i in range(10)}
_ST = {"days": _DAYS, "credits": {}, "text": ""}


def _verdict(st=None, **kw):
    return er.decide(_order(**kw), st or _ST, _TODAY)[0]


_chk("скасовано, грошей нема, не отримано → create", _verdict() == "create")
_chk("НП: отримано → received", _verdict(np_delivered=True) == "received")
_chk("БД: delivered → received", _verdict(delivery_status="delivered", np_delivered=False) == "received")
_chk("delivered_at заповнено → received", _verdict(delivered_at="2026-05-04") == "received")
_chk("EVA не 9 → wait", _verdict(eva_status=7) == "wait")
_chk("оплата не failed → human", _verdict(eva_payment="authorized") == "human")
_chk("зарахування за SOID → human", _verdict(st=dict(_ST, credits={"8-000000001": [("2026-05-02", 98.0)]})) == "human")
_chk("номер згаданий у тексті виписки → human", _verdict(st=dict(_ST, text="SOID 8- Платежi 000000001")) == "human")
_chk("схожий довший номер не рахується", _verdict(st=dict(_ST, text="UA1000000001234")) == "create")
_chk("НП не відповів → wait", _verdict(np_delivered=None) == "wait")
for _code in ("1", "5", "6", "7", "8", "101"):
    _chk(f"НП код {_code} (не відмова) → wait", _verdict(np_refusal=False, np_code=_code) == "wait")
for _code in ("2", "3"):
    _chk(f"НП код {_code} (видалена/не знайдена) → human", _verdict(np_refusal=False, np_code=_code) == "human")
_chk("передано без ТТН → human", _verdict(toysi_ttn="", np_delivered=None) == "human")
for _field in ("rt_state", "rt_order_ref", "kv_state", "kv_order_number"):
    _chk(f"{_field} без ТТН → human", _verdict(toysi_ttn=None, forwarded_to_toysi_at=None, np_delivered=None, **{_field: "x"}) == "human")
_chk("чек старший за вікно дубля → human", er.decide(_order(), _ST, date(2026, 9, 1))[0] == "human")
_chk("не передано й без ТТН → create", _verdict(toysi_ttn=None, forwarded_to_toysi_at=None, np_delivered=None) == "create")
_chk("дірка у виписках → wait", _verdict(st=dict(_ST, days=_DAYS - {date(2026, 5, 3)})) == "wait")
_chk("строк ще не минув → wait", _verdict(st=dict(_ST, days={date(2026, 5, 1), date(2026, 5, 2), date(2026, 5, 3), date(2026, 5, 4)})) == "wait")
_chk("рівно створення+4 → create", _verdict(st=dict(_ST, days={date(2026, 5, d) for d in (2, 3, 4, 5)})) == "create")
_chk("пізнє скасування вимагає виписок до дати скасування+1",
     _verdict(cancelled_at="2026-05-15T10:00:00") == "wait")

# process: дубль, пробний режим, живий режим, невідповідність суми, відмови
_SELL = {"id": "s1", "serial": 11, "fiscal_code": "FC", "total_sum": 10000, "goods": [{}]}
_calls = []


def _run(code):
    def f(serial, dry_run, expect_fiscal, expect_sum):
        _calls.append((serial, dry_run, expect_fiscal, expect_sum))
        return code
    return f


er.DUP_WINDOW_DAYS = 100000          # process() бере сьогоднішню дату, а тестові замовлення мають сталі дати


def _proc(order=None, receipts=(), code=0, live=False, sell=None, st=None):
    _calls.clear()
    return er.process([order or _order()], st or _ST, token="t", receipts=list(receipts),
                      get_receipt=lambda token, rid: sell or _SELL, run=_run(code), live=live)[0]


r = _proc()
_chk("пробний режим: run з dry_run=True, verdict create", r["verdict"] == "create" and _calls == [(11, True, "FC", 100.0)])
r = _proc(live=True)
_chk("живий режим: dry_run=False з фіскальним кодом і сумою → created", r["verdict"] == "created" and _calls == [(11, False, "FC", 100.0)])
r = _proc(receipts=[{"type": "RETURN", "related_receipt_id": "s1", "status": "DONE", "serial": 12}], live=True)
_chk("RETURN уже є → done, run не викликано", r["verdict"] == "done" and not _calls)
r = _proc(order=_order(np_delivered=True), live=True)
_chk("отримано → run не викликано", r["verdict"] == "received" and not _calls)
r = _proc(live=True, st=dict(_ST, credits={"8-000000001": [("d", 1)]}))
_chk("гроші прийшли → run не викликано", r["verdict"] == "human" and not _calls)
r = _proc(live=True, sell=dict(_SELL, total_sum=12000))
_chk("сума чека ≠ позиціям → human без run", r["verdict"] == "human" and not _calls)
r = _proc(live=True, sell=dict(_SELL, goods=[{}, {}]))
_chk("багатопозиційний чек → human без run", r["verdict"] == "human" and "позицій: 2" in r["reason"] and not _calls)
_chk("run → 2 → human", _proc(code=2, live=True)["verdict"] == "human")
_chk("run → 3 → failed", _proc(code=3, live=True)["verdict"] == "failed")


def _boom(token, rid):
    raise RuntimeError("x")


_chk("збій читання чека → failed, не падає",
     er.process([_order()], _ST, token="t", receipts=[], get_receipt=_boom, run=_run(0))[0]["verdict"] == "failed")

# рішення власника: два замовлення — без чека повернення, Checkbox не чіпаємо
for _ex in ("eva_8-086939067", "eva_8-087390867"):
    r = _proc(order=_order(internal_order_id=_ex), live=True)
    _chk(f"виняток власника {_ex} → excluded, run не викликано, не в відкритих", r["verdict"] == "excluded" and not _calls and "excluded" not in er.OPEN_VERDICTS)

# load_statements: лише денні виписки від since; зарахування за SOID
_txn = {"date": "2026-05-02", "amount": 98.0, "purpose": "LIQPAY ID 1 SOID 8- 000000001 PBK TYPE acquiring"}
_st = er.load_statements(date(2026, 5, 1),
                         files=["x/2026-04-30_privat_vypiska.pdf", "x/2026-05-02_privat_vypiska.pdf", "x/2026-Q3_other.pdf"],
                         extract=lambda f: [_txn], text=lambda f: "t")
_chk("load_statements: дні лише денних від since", _st["days"] == {date(2026, 5, 2)})
_chk("load_statements: SOID зарахування", "8-000000001" in _st["credits"])


def _bad(f):
    raise ValueError("не PDF")


try:
    er.load_statements(date(2026, 5, 1), files=["x/2026-05-02_privat_vypiska.pdf"], extract=_bad, text=lambda f: "")
    _chk("непрочитана виписка → виняток", False)
except ValueError:
    _chk("непрочитана виписка → виняток", True)


# fetch_orders: маркер і помилка ssh
class _R:
    def __init__(self, code, out):
        self.returncode, self.stdout, self.stderr = code, out, b""


_chk("fetch_orders: читає рядок з маркером",
     er.fetch_orders(runner=lambda *a, **k: _R(0, b'noise\n@@EVAREF@@{"orders": [], "errors": 0}\n')) == {"orders": [], "errors": 0})
for _bad_r in (_R(255, b""), _R(0, b"noise")):
    try:
        er.fetch_orders(runner=lambda *a, **k: _bad_r)
        _chk("fetch_orders: збій → виняток", False)
    except RuntimeError:
        _chk("fetch_orders: збій → виняток", True)

er.REMOTE_SCRIPT.encode("ascii")
compile(er.REMOTE_SCRIPT, "remote", "exec")
_chk("віддалений скрипт: ASCII, компілюється, mode=ro", "mode=ro" in er.REMOTE_SCRIPT)

if _FAILS:
    print(f"\n❌ ПРОВАЛЕНО: {len(_FAILS)} — {_FAILS}")
    sys.exit(1)
print("\n✅ eva_refund_receipts — усе коректно")
