#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_rt_cart_verdict.py — звірка суми кошика RoyalToys з очікуваною (rt_cabinet.cart_total_verdict, total_after_label, checkout_total_verdict). Без мережі. exit 0/1."""
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import rt_cabinet as rc  # noqa: E402

F = []


def chk(n, c):
    print(("OK   " if c else "FAIL ") + n)
    if not c:
        F.append(n)


v = rc.cart_total_verdict
chk("рівно очікувана → ok", v(310.0, 310.0) == "ok")
chk("в межах допуску 0,5 → ok", v(310.0, 310.5) == "ok" and v(310.0, 309.5) == "ok")
chk("дорожче за допуск → above (зупинка)", v(310.0, 310.51) == "above" and v(310.0, 400.0) == "above")
chk("eva_8-085834599: 238.28 проти 310.00 → below (оформлення йде далі)", v(310.0, 238.28) == "below")
chk("трохи дешевше за допуск → below", v(310.0, 309.49) == "below")
chk("нульова/від'ємна сума кошика → invalid (зупинка, не «дешевше»)", v(310.0, 0.0) == "invalid" and v(310.0, -5.0) == "invalid" and v(0.0, 100.0) == "invalid")

# --- строгий парсер суми після «Всього» (аудит PR #2290)
t = rc.total_after_label
chk("реальний підсумок кошика: «Всього 238,28 грн. Продовжити…» → 238.28", t("Всього 238,28 грн. Продовжити замовлення +38 (067)") == 238.28)
chk("з двокрапкою: «Всього: 238,28 грн» → 238.28", t("Всього: 238,28 грн") == 238.28)
chk("тисячі з пробілом / nbsp → 1238", t("Всього: 1 238,28 грн") == 1238.28 and t("Всього: 1 238 грн") == 1238.0)
chk("ціле без копійок: «Всього: 310 грн» → 310.0", t("Всього: 310 грн") == 310.0)
chk("1.238,28 (крапка тисяч) → None (зупинка, не хибні 238.28)", t("Всього: 1.238,28 грн") is None)
chk("«Знижка 10 грн Разом 310 грн» → None (не хибні 10.0)", t("Всього: Знижка 10 грн Разом 310 грн") is None)
chk("нема мітки / порожньо → None", t("Разом 310 грн") is None and t("") is None and t(None) is None)

# --- звірка на оформленні
cv = rc.checkout_total_verdict
chk("оформлення: сума = кошику = очікуваній → ok", cv(310.0, 310.0, 310.0) == "ok")
chk("оформлення: сума = кошику, дешевше за очікувану (eva_8-085834599) → ok", cv(310.0, 238.28, 238.28) == "ok")
chk("оформлення: сума дорожча за очікувану → above_expected", cv(310.0, 238.28, 310.51) == "above_expected")
chk("оформлення: сума ≠ кошика (дешевше) → cart_mismatch", cv(310.0, 310.0, 238.28) == "cart_mismatch")
chk("оформлення: не прочитано → unread", cv(310.0, 238.28, None) == "unread")

print("\n" + ("ВСІ ТЕСТИ ПРОЙДЕНО" if not F else "ПРОВАЛЕНО: " + str(len(F))))
sys.exit(1 if F else 0)
