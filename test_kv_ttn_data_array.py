#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_kv_ttn_data_array.py — orders/delivery/ttn-data шле тіло МАСИВОМ [{id, Documents}] (30.11.2026, IT KIDDISVIT). Без мережі. exit 0/1."""
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import kiddisvit_api as ka  # noqa: E402

F = []


def chk(n, c):
    print(("OK   " if c else "FAIL ") + n)
    if not c:
        F.append(n)


class Stub(ka.KiddisvitClient):
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def _need_live(self, path):
        return None

    def _request(self, method, path, body=None, as_is=False, retry=True):
        self.calls.append((method, path, body, as_is, retry))
        return self.reply


docs = [{"type": "marking", "BinaryData": "AAA"}, {"type": "document", "BinaryData": "BBB"}]
ok_reply = {"status": "success", "data": [{"id": "abc", "status": True, "errorMessage": ""}]}
c = Stub(ok_reply)
res = c.orders_ttn_data("abc", docs)
m, p, body, as_is, retry = c.calls[0]
chk("метод POST, шлях orders/delivery/ttn-data", m == "POST" and p == "orders/delivery/ttn-data")
chk("тіло — МАСИВ з одним елементом", isinstance(body, list) and len(body) == 1)
chk("елемент: id (рядок) і Documents як передано", body[0] == {"id": "abc", "Documents": docs})
chk("без автоповтору й as_is=True (як раніше)", retry is False and as_is is True)
chk("успішна відповідь розгортається з data у список", res == [{"id": "abc", "status": True, "errorMessage": ""}])
# помилка верхнього рівня лишається «не ок»: [{status: error}]
c2 = Stub({"status": "error"})
res2 = c2.orders_ttn_data("abc", docs)
chk("{'status':'error'} → [{'status':'error'}] (раннер вважає неуспіхом)", res2 == [{"status": "error"}])
import kv_order_runner as kr  # noqa: E402
chk("docs_push_ok: успіх масиву з data так, помилка ні", kr.docs_push_ok(res) and not kr.docs_push_ok(res2))
print("\n" + ("ВСІ ТЕСТИ ПРОЙДЕНО" if not F else "ПРОВАЛЕНО: " + str(len(F))))
sys.exit(1 if F else 0)
