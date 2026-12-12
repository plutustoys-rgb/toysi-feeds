# -*- coding: utf-8 -*-
"""Регрес: статус Rozetka 50 «Клієнт не оплатив» (звірено живо 12.12.2026, замовлення 914800833) — скасувальний.
bank_check._cabinet_cancel_reason має повертати причину для 50 і None для живого/невідомого статусу. Мережа не потрібна."""
import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import rozetka_client
import bank_check

F = []
def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c: F.append(n)

chk("50 у ROZETKA_CANCELLED_STATUSES", 50 in rozetka_client.ROZETKA_CANCELLED_STATUSES)
chk("колишні скасувальні (40, 45, 49) лишились", all(x in rozetka_client.ROZETKA_CANCELLED_STATUSES for x in (40, 45, 49)))
chk("пост-відправкові 11/12/19 НЕ скасувальні (свідомо)", not any(x in rozetka_client.ROZETKA_CANCELLED_STATUSES for x in (11, 12, 19)))

_orig = rozetka_client.get_order_status
try:
    for st, want in ((50, True), (40, True), (1, False), (26, False), (None, False)):
        rozetka_client.get_order_status = lambda oid, _s=st: _s
        r = bank_check._cabinet_cancel_reason({"platform": "rozetka", "order_id": "914800833"})
        chk(f"_cabinet_cancel_reason(status={st}) {'причина' if want else 'None'}", bool(r) == want)
finally:
    rozetka_client.get_order_status = _orig

print(f"\n{'❌ ПРОВАЛЕНО: ' + str(F) if F else '✅ rozetka status 50 — усі перевірки коректні.'}")
sys.exit(1 if F else 0)
