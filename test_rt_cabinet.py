#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_rt_cabinet.py — rt_cabinet.safe_link (аудит PR #871): режим читання не відкриває небезпечних посилань. Офлайн, без Playwright."""
import sys
from pathlib import Path
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).parent))
import rt_cabinet as rc  # noqa: E402
F = []
def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)
B = "https://royaltoys.com.ua"
for ok in ("/ua/my/", "/ua/my/orders/", "/ua/my/orders/?page=2", "/ua/my/orders/12/", "/ua/my/profile/", "/ua/dropshipping/"):
    chk(f"дозволено: {ok}", rc.safe_link(B + ok))
bad = ["/orders/12/del", "/orders/12/drop", "/my/orders/repeat/12", "/my/order/reorder/12", "/my/orders/pay/12", "/my/orders/confirm/12", "/my/orders/12/send", "/my/orders/12/close", "/my/orders/12/status/2",
       "/my/signout", "/my/logout/", "/my/wishlist/add/3", "/my/orders/12/annul", "/my/orders/create", "/my/orders/add", "/order/delete/12", "/cart/add/5", "/ua/auth/", "/my/orders/12/скасувати", "/my/orders/видалити", "/my/orders/отмена",
       "/my/orders/?action=remove", "/ua/my/?logout", "/ua/my/orders/cancelorder/12", "/ua/my/cart/removeitem/3", "/ua/my/orders/%64elete/12", "/ua/my/orders/disable/", "/my/orders/archive/", "/my/orders/return/", "/my/orders/unlink", "/ua/my/orders/?mode=delete", "/ua/my/orders/?go=logout", "/my/orders/?token=abc", "/my/orders/?do=cancel", "/my/orders/?status=2", "/blog/", "/ua/category/igrushki/"]
for b in bad:
    chk(f"заблоковано: {b}", not rc.safe_link(B + b))
chk("чужий хост і підрядок у query: заблоковано", not rc.safe_link("https://evil.tld/?r=royaltoys.com.ua/my/") and not rc.safe_link("https://royaltoys.com.ua.evil.tld/my/") and not rc.safe_link("http://royaltoys.com.ua/my/"))
chk("_norm лишає лише ?page=N", rc._norm(B + "/my/orders/?page=3&sort=x") == B + "/my/orders/?page=3" and rc._norm(B + "/my/orders/?sort=x") == B + "/my/orders/")
import os as _os, io as _io, contextlib as _cl
for k in ("RT_CABINET_EMAIL", "RT_CABINET_PHONE", "RT_CABINET_PASSWORD"):
    _os.environ.pop(k, None)
import dotenv as _dotenv
_dotenv.load_dotenv = lambda *a, **k: False      # тест не має підтягувати реальні RT_CABINET_* з локального .env (інакше запустив би справжній вхід)
_err = _io.StringIO()
with _cl.redirect_stderr(_err):
    _rc = rc.vps_login()
chk("--vps-login без RT_CABINET_PHONE/PASSWORD у середовищі → код 1, браузер не запускається, облікових даних у виводі нема", _rc == 1 and "RT_CABINET_EMAIL" in _err.getvalue())
src = Path(rc.__file__).read_text(encoding="utf-8")
chk("пароль ніколи не друкується: у файлі нема print з password/phone-змінними", not any(("password" in ln or "phone" in ln) and "print(" in ln and "RT_CABINET_" not in ln for ln in src.splitlines()))
B2 = "https://royaltoys.com.ua"
for pw_ in ("x~y", "a*b@c", "pa ss&w=rd", "Zażółć1", "abc123"):
    from urllib.parse import quote as _q, quote_plus as _qp
    chk(f"замок: пароль {pw_!r} у query (сирий/quote/quote_plus) → leaks", rc.leaks_secret(pw_, f"{B2}/ua/auth/email/?password={pw_}") and rc.leaks_secret(pw_, f"{B2}/x?p={_q(pw_, safe='')}") and rc.leaks_secret(pw_, f"{B2}/x?p={_qp(pw_)}"))
chk("замок: браузерне кодування `~`→%7E і `*` сирий (a*b%40c) ловиться через unquote", rc.leaks_secret("x~y", f"{B2}/x?p=x%7Ey") and rc.leaks_secret("a*b@c", f"{B2}/x?p=a*b%40c"))
chk("замок: пароль у fragment → leaks", rc.leaks_secret("secret1", f"{B2}/x#secret1"))
chk("замок: легітимне — короткий пароль «ua»/«auth» збігається зі шляхом, але не з query → НЕ leaks", not rc.leaks_secret("ua", f"{B2}/ua/auth/email/") and not rc.leaks_secret("auth", f"{B2}/ua/auth/email/") and not rc.leaks_secret("royal", f"{B2}/ua/auth/email/?page=2"))
chk("замок: тіло запиту на сторонній хост з паролем → leaks; без тіла/без пароля → ні; порожній секрет → ні", rc.leaks_secret("pw123456", "https://evil.tld/c", "email=a&password=pw123456") and not rc.leaks_secret("pw123456", "https://evil.tld/c", "email=a") and not rc.leaks_secret("", f"{B2}/x?p=1"))
chk("замок: бінарне (не UTF-8) тіло на сторонній хост не ламає перевірку; пароль у бінарному тілі ловиться; без пароля — ні", rc.leaks_secret("pw123456", "https://evil.tld/c", b"\xff\xfe\x00pw123456\x80") and not rc.leaks_secret("pw123456", "https://evil.tld/c", b"\xff\xfe\x00\x80"))
# --- оформлення замовлення (валідація без мережі) ---
import tempfile as _tf3, json as _j3
with _tf3.TemporaryDirectory() as td3:
    pdf = Path(td3) / "m.pdf"
    pdf.write_bytes(b"%PDF-1.4" + bytes([10]) + b"x" * 300)
    base = {"items": [{"vendor_code": "200513", "qty": 2, "cost": 155}], "recipient_name": "Іваненко Іван", "recipient_phone": "050 123-45-67", "ttn_number": "2045 1500 0000 00", "marking_pdf": str(pdf), "comment": "c"}
    ok = rc.validate_order(base)
    chk("validate_order: нормалізація телефону (+380…), № ТТН (14 цифр без пробілів), позиції", ok["recipient_phone"] == "+380501234567" and ok["ttn_number"] == "20451500000000" and ok["items"] == [{"vendor_code": "200513", "qty": 2, "cost": 155.0}])
    def bad(**kw):
        d = dict(base)
        d.update(kw)
        try:
            rc.validate_order(d)
            return False
        except rc.OrderError:
            return True
    chk("validate_order: відмови — порожні позиції, qty 0/100+/не число, один зі слова ПІБ, поганий телефон, ТТН не 14 цифр", bad(items=[]) and bad(items=[{"vendor_code": "1", "qty": 1}]) and bad(items=[{"vendor_code": "200513", "qty": 0}]) and bad(items=[{"vendor_code": "200513", "qty": 101}]) and bad(items=[{"vendor_code": "200513", "qty": "x"}]) and bad(recipient_name="Іваненко") and bad(recipient_phone="123") and bad(ttn_number="123") and bad(ttn_number="2045150000000a"))
    okp = rc.validate_order({**base, "items": [{"vendor_code": "7209(Green)", "qty": 1, "cost": 100}]})
    chk("validate_order: артикул з дужками «7209(Green)» (реальний артикул RT, eva_8-084262173 12.11) ПРИЙМАЄТЬСЯ", okp["items"][0]["vendor_code"] == "7209(Green)")
    chk("validate_order: небезпечні символи в артикулі все ще відхиляються (; ' \" < > $ ` | & та переноси)",
        all(bad(items=[{"vendor_code": v, "qty": 1, "cost": 100}]) for v in ("7209;rm", "a'b", 'a"b', "a<b>", "a$b", "a`b", "a|b", "a&b", "a\nb", "a\\b")))
    notpdf = Path(td3) / "n.pdf"
    notpdf.write_bytes(b"<html>" + b"x" * 300)
    tiny = Path(td3) / "t.pdf"
    tiny.write_bytes(b"%PDF")
    big = Path(td3) / "b.pdf"
    big.write_bytes(b"%PDF-1.4" + bytes([10]) + b"x" * (3 * 1024 * 1024))
    chk("validate_order: marking_pdf — не PDF / замалий / завеликий / нема файлу → відмова", bad(marking_pdf=str(notpdf)) and bad(marking_pdf=str(tiny)) and bad(marking_pdf=str(big)) and bad(marking_pdf=str(Path(td3) / "none.pdf")))
    nop = validate_order_no_pii = rc.validate_order({k: v for k, v in base.items() if k not in ("recipient_name", "recipient_phone")})
    chk("ПІБ і телефон необов'язкові: без них валідація проходить, у нормалізованому замовленні порожні (поля форми не заповнюються)", nop["recipient_name"] == "" and nop["recipient_phone"] == "")
    ld = rc.lock_decision
    chk("lock_decision: GET/HEAD — continue; POST onestep БЕЗ озброєння — final_blocked; З озброєнням — final_pass; чужі POST — abort навіть озброєно; allow-list POST — continue", ld("GET", False, "/x", False) == "continue" and ld("POST", True, "/ua/onestep", False) == "final_blocked" and ld("POST", True, "/ua/onestep", True) == "final_pass" and ld("POST", True, "/ua/orders/pay", True) == "abort" and ld("POST", False, "/ua/onestep", True) == "abort" and ld("POST", True, "/ua/cart/add", False) == "continue")
    chk("_squash: ТТН у групах і з nbsp збігається з 14 цифрами", rc._squash("2045 1500\u00a00000 00") == "20451500000000")
    crv = rc.cart_row_vendor_code
    chk("артикул у кошику з пробілом: «MK 6039» не обрізається до «MK»; найдовший збіг; без збігу — перше слово", crv("Планер\nАрт.: MK 6039\nЦіна", ["MK 6039"]) == "MK 6039" and crv("Арт.: MK 6039", ["MK", "MK 6039"]) == "MK 6039" and crv("Арт.: 200513 Ціна", ["200513"]) == "200513" and crv("Арт.: ABC 1", ["XYZ"]) == "ABC" and crv("", ["A"]) == "")
    chk("артикул-префікс не збігається з довшим чужим («MK 60» ≠ «MK 6039»)", crv("Арт.: MK 6039", ["MK 60"]) == "MK")
    chk("22.11: артикул M 0003(Red) з nbsp у кошику збігається з очікуваним зі звичайним пробілом (не «M»)", crv("Арт.: M 0003(Red) Ціна 84", ["M 0003(Red)"]) == "M 0003(Red)")
    chk("nbsp/вузький пробіл/кілька пробілів між частинами артикулу й після «Арт.:» не заважають", crv("Арт.: MK  6039", ["MK 6039"]) == "MK 6039" and crv("Арт. :   M   0003(Red)", ["M 0003(Red)"]) == "M 0003(Red)")
    chk("M 0003(Red) НЕ плутається з M 0003(Blue) і з M 0003", crv("Арт.: M 0003(Blue)", ["M 0003(Red)"]) == "M" and crv("Арт.: M 0003(Red)", ["M 0003(Red)", "M 0003"]) == "M 0003(Red)" and crv("Арт.: M 0003", ["M 0003(Red)", "M 0003"]) == "M 0003")
    rhv = rc.row_has_vendor_code
    _rows = ["Зелений Арт.: M 0003(Green) 106 грн. - + В кошик", "Чорний Арт.: M 0003(Black) 106 грн. - + В кошик", "Синій Арт.: M 0003(Blue) 106 грн. - + В кошик", "Червоний Арт.: M 0003(Red) 106 грн. - + В кошик"]
    chk("варіанти на сторінці товару: рядок «Червоний … M 0003(Red)» належить ЛИШЕ артикулу M 0003(Red) (не Green/Black/Blue)", [i for i, t in enumerate(_rows) if rhv(t, "M 0003(Red)")] == [3] and [i for i, t in enumerate(_rows) if rhv(t, "M 0003(Green)")] == [0])
    chk("рядок варіанту: nbsp у артикулі збігається з очікуваним зі звичайним пробілом", rhv("Червоний Арт.: M 0003(Red) 106 грн.", "M 0003(Red)"))
    chk("require_recipient=True: без ПІБ/телефону -> відмова (RoyalToys не пропускає без них); з ними — проходить", bad(require_recipient=True, recipient_name="", recipient_phone="") and rc.validate_order(dict(base, require_recipient=True))["recipient_phone"] == "+380501234567")
    chk("якщо ПІБ/телефон вказано, але некоректні → відмова (не вказувати взагалі)", bad(recipient_name="Іваненко") and bad(recipient_phone="123"))
    chk("validate_order: cost обов'язкова, скінченна і > 0 (nan/inf/0/-1/нема → відмова); дублі артикулів → відмова", bad(items=[{"vendor_code": "200513", "qty": 1, "cost": float("nan")}]) and bad(items=[{"vendor_code": "200513", "qty": 1, "cost": float("inf")}]) and bad(items=[{"vendor_code": "200513", "qty": 1, "cost": 0}]) and bad(items=[{"vendor_code": "200513", "qty": 1, "cost": -5}]) and bad(items=[{"vendor_code": "200513", "qty": 1}]) and bad(items=[{"vendor_code": "200513", "qty": 1, "cost": 10}, {"vendor_code": "200513", "qty": 2, "cost": 10}]))
    chk("allow-list POST: лише спостережені шляхи, прив'язані до початку; /onestep/update, /onestep/payment, /x/cart/add, фінал /onestep — НЕ пропускаються", all(rc._ONESTEP_OK_RE.search(x) for x in ("/ua/cart/add", "/ua/cart/delete", "/ua/cart/save", "/ua/onestep/shipping", "/ua/data/shipping/15/warehouse", "/ua/orderaddon", "/cart/add")) and not any(rc._ONESTEP_OK_RE.search(x) for x in ("/ua/onestep/update", "/ua/onestep/payment", "/ua/onestep", "/x/ua/cart/add", "/ua/onestep/total", "/ua/cart/clear")))
chk("_money/_balance: «155 грн.», «1 234,50 грн», «Доступно 0.00» (з переносом рядка), «Доступно 1 250.5»", rc._money("Всього" + chr(10) + "155 грн.") == 155.0 and rc._money("1 234,50 грн") == 1234.5 and rc._balance("Доступно" + chr(10) + "0.00") == 0.0 and rc._balance("Доступно 1 250.5") == 1250.5 and rc._balance("нема") is None)
lst_before = "Мої замовлення #RT000773500 от Вчора 10:00 Новий Сума замовлення 99,00 грн. Кількість 2шт."
lst_after = "Мої замовлення #RT000773594 от Сьогодні 17:27 Новий Сума замовлення 30,40 грн. Кількість 1шт. " + lst_before
cnr = rc.confirm_new_reserve
chk("confirm_new_reserve: один новий RT із сумою оформлення → підтверджено (ТТН у списку не потрібна)", cnr(lst_after, {"RT000773500"}, 30.40)[0] == "RT000773594")
chk("confirm_new_reserve: сума не збігається → не підтверджено", cnr(lst_after, {"RT000773500"}, 31.40)[0] is None)
chk("confirm_new_reserve: нічого нового → None; два нових RT → None (неоднозначно); сума невідома → None",
    cnr(lst_before, {"RT000773500"}, 99.0)[0] is None and cnr(lst_after + " RT000773595 Сума замовлення 30,40 грн.", {"RT000773500"}, 30.40)[0] is None and cnr(lst_after, {"RT000773500"}, None)[0] is None)
chk("confirm_new_reserve: кількість штук збігається → ок; не збігається (інше замовлення з тією ж сумою) → None", cnr(lst_after, {"RT000773500"}, 30.40, 1)[0] == "RT000773594" and cnr(lst_after, {"RT000773500"}, 30.40, 2)[0] is None)
import tempfile as _tf, json as _js
_mk = Path(_tf.mkdtemp()) / "m.json"
_calls = []
def _lg(rc):
    def f():
        _calls.append(rc); return rc
    return f
_t = [1000.0]
rc.ensure_session(check=lambda: True, login=_lg(0), marker=_mk, now=lambda: _t[0])
chk("ensure_session: сесія діє → вхід не пробується", _calls == [] and not _mk.exists())
rc.ensure_session(check=lambda: False, login=_lg(0), marker=_mk, now=lambda: _t[0])
chk("ensure_session: сесія не діє → одна спроба входу, маркер зі статусом «успіх»", _calls == [0] and _js.loads(_mk.read_text(encoding="utf-8"))["rc"] == 0)
def _raises(**kw):
    try:
        rc.ensure_session(**kw); return None
    except rc.OrderError as e:
        return str(e)
_calls.clear(); _mk.write_text("{}", encoding="utf-8")
m1 = _raises(check=lambda: False, login=_lg(1), marker=_mk, now=lambda: _t[0])
chk("ensure_session: невдалий вхід → OrderError і маркер на 1 год", m1 is not None and _calls == [1] and _js.loads(_mk.read_text(encoding="utf-8"))["wait"] == rc.LOGIN_WAIT_FAIL_S)
_t[0] += 600
m2 = _raises(check=lambda: False, login=_lg(0), marker=_mk, now=lambda: _t[0])
chk("ensure_session: повторна спроба в межах години НЕ входить (тротлінг)", m2 is not None and _calls == [1])
_t[0] += rc.LOGIN_WAIT_FAIL_S
_raises(check=lambda: False, login=_lg(3), marker=_mk, now=lambda: _t[0])
chk("ensure_session: після години спроба знову; капча → маркер на 3 год", _calls == [1, 3] and _js.loads(_mk.read_text(encoding="utf-8"))["wait"] == rc.LOGIN_WAIT_CAPTCHA_S)
_t[0] += rc.LOGIN_WAIT_FAIL_S + 10
m3 = _raises(check=lambda: False, login=_lg(0), marker=_mk, now=lambda: _t[0])
chk("ensure_session: після капчі 1 год ще замало", m3 is not None and _calls == [1, 3])
_t[0] += rc.LOGIN_WAIT_CAPTCHA_S
rc.ensure_session(check=lambda: False, login=_lg(0), marker=_mk, now=lambda: _t[0])
chk("ensure_session: після 3 год вхід знову і успіх", _calls == [1, 3, 0])
def _boom_check():
    raise RuntimeError("timeout")
_calls.clear()
mx = _raises(check=_boom_check, login=_lg(0), marker=_mk, now=lambda: _t[0] + 99999)
chk("ensure_session: збій перевірки сесії -> OrderError, вхід НЕ пробується (аудит #923 N2)", mx is not None and _calls == [])
def _boom_login():
    raise RuntimeError("x")
_mk2 = Path(_tf.mkdtemp()) / "m2.json"
mx2 = _raises(check=lambda: False, login=_boom_login, marker=_mk2, now=lambda: 5000.0)
chk("ensure_session: виняток під час входу -> OrderError, маркер «розпочато» на 1 год лишився (N1)", mx2 is not None and _js.loads(_mk2.read_text(encoding="utf-8"))["wait"] == rc.LOGIN_WAIT_FAIL_S and _js.loads(_mk2.read_text(encoding="utf-8"))["rc"] is None)
_mk3 = Path(_tf.mkdtemp()) / "m3.json"; _mk3.write_text("[1,2]", encoding="utf-8")
chk("ensure_session: маркер не-словник (сміття) -> не падає AttributeError, одна спроба", _raises(check=lambda: False, login=_lg(0), marker=_mk3, now=lambda: 7000.0) is None)
bl = rc.balance_lock_decision
Q = "dop1=fromBalance&dop2=773594"
chk("balance_lock: fromBalance свого замовлення — final_pass ЛИШЕ озброєний; без озброєння — abort",
    bl("GET", True, "/1sbuttons/", Q, True, "773594") == "final_pass" and bl("GET", True, "/1sbuttons/", Q, False, "773594") == "abort")
chk("balance_lock: cancelOrder / чуже замовлення / зайвий параметр / сторонній хост / POST — abort навіть озброєний",
    all(bl(m, h, "/1sbuttons/", q, True, "773594") == "abort" for m, h, q in (("GET", True, "dop1=cancelOrder&dop2=773594"), ("GET", True, "dop1=fromBalance&dop2=773595"), ("GET", True, Q + "&x=1"), ("GET", False, Q), ("POST", True, Q))))
chk("balance_lock: будь-який шлях із 1sbuttons, крім єдиного дозволеного (/1sbuttons/x, /1sbuttons.php, //1sbuttons, дубль dop1, порожній dop1) — abort",
    all(bl("GET", True, pth, q, True, "773594") == "abort" for pth, q in (("/1sbuttons/x", Q), ("/1sbuttons.php", Q), ("//1sbuttons/", Q), ("/1sbuttons/", Q + "&dop1=cancelOrder"), ("/1sbuttons/", Q + "&dop1="), ("/1SBUTTONS/x", "dop1=toTrash"))))
chk("balance_lock: logout/delete/cancel у шляху чи query — abort; звичайні GET — continue; /ua/1sbuttons теж не проходить",
    bl("GET", True, "/ua/my/orders/", "logout", False, "1") == "abort" and bl("GET", True, "/ua/my/orders/", "", False, "1") == "continue" and bl("GET", True, "/ua/1sbuttons/", Q, True, "773594") == "abort" and bl("GET", True, "/x/", "dop1=cancelOrder", False, "1") == "abort")
def _raises2(f):
    try:
        f(); return None
    except rc.OrderError as e:
        return str(e)
_os.environ.pop("RT_ORDER_SUBMIT", None)          # аудит #925 B1: тест НІКОЛИ не має виконуватись із відкритою брамою; фіктивний номер (не реальне замовлення)
_rt_before = _os.environ.get("RT_ORDER_SUBMIT")
chk("confirm_from_balance: поганий rt_ref / некоректна сума / apply без RT_ORDER_SUBMIT — OrderError ДО мережі (None-сума тепер дозволена: для замовлень без збереженої суми)",
    _raises2(lambda: rc.confirm_from_balance("773594", 30.4)) and _raises2(lambda: rc.confirm_from_balance("RT000000001", -5.0)) and _raises2(lambda: rc.confirm_from_balance("RT000000001", 30.4, apply=True)) and _rt_before is None)
_bv = rc.balance_confirm_verdict
chk("balance_confirm_verdict: клік 1 + статус змінився -> підтверджено (навіть якщо баланс не змінився — живий факт 20.10); клік 0/2 або статус той самий -> ні",
    _bv(1, True, 1000.0, 1000.0, 30.4)[0] is True and _bv(1, True, 1000.0, 969.6, 30.4)[0] is True and _bv(0, True, 1000.0, 969.6, 30.4)[0] is False and _bv(2, True, 1, 1, 1)[0] is False and _bv(1, False, 1000.0, 969.6, 30.4)[0] is False)
_cs = rc.classify_rt_status
chk("classify_rt_status: «Очікує оплати» → pending; «Передано на комплектацію (Алматинська)», «Відвантажено» → confirmed; «Відмінено» → cancelled; кнопка «Відмініти замовлення» сама НЕ означає скасування; Новий/В обробці/Повернення/порожньо → unknown",
    _cs("RT1 Очікує оплати Відмініти замовлення") == "pending" and _cs("RT1 Передано на комплектацію (Алматинська) Відмініти замовлення") == "confirmed" and _cs("RT1 Відвантажено") == "confirmed"
    and _cs("RT1 Відмінено") == "cancelled" and _cs("RT1 Видалено") == "cancelled" and _cs("RT1 Відмініти замовлення") == "unknown" and all(_cs(x) == "unknown" for x in ("RT1 Новий", "RT1 В обробці", "RT1 Повернення", "")))

# --- статус замовлення з кабінету (read-only) для тексту клієнту ---
_T = "Фільтр Статус замовлення: Неважливо Новий В обробці Очікує оплати Відмінено #RT000773594 от Учора 17:27 Зібраний Сума замовлення 30,40 грн. #RT000773500 от 10.10 Виконано Сума 5 #RT000773400 от 09.10 Відмінено Сума 7"
_P = rc.parse_order_statuses(_T, ["RT000773594", "RT000773500", "RT000773400", "RT000999999", "bad"])
chk("parse_order_statuses: статус беремо з БЛОКУ свого замовлення (не зі словника-фільтра нагорі): Зібраний / Виконано / Відмінено; немає в списку або кривий номер → None",
    _P == {"RT000773594": "Зібраний", "RT000773500": "Виконано", "RT000773400": "Відмінено", "RT000999999": None, "bad": None})
chk("parse_order_statuses: «Передано на комплектацію (Алматинська)» — повний підпис, не обрізаний",
    rc.parse_order_statuses("#RT000000111 от 1 Передано на комплектацію (Алматинська) Сума 1", ["RT000000111"])["RT000000111"] == "Передано на комплектацію (Алматинська)")
chk("parse_order_statuses: невідоме слово статусу → None (нічого не вигадуємо)", rc.parse_order_statuses("#RT000000111 от 1 Щось нове Сума 1", ["RT000000111"])["RT000000111"] is None)
_rl = rc.readonly_lock_decision
chk("readonly_lock_decision: GET списку/картинок — continue; будь-який POST, logout, cancelOrder, 1sbuttons/fromBalance, onestep — abort",
    _rl("GET", True, "/ua/my/orders/", "") == "continue" and _rl("GET", False, "/img/a.png", "") == "continue" and _rl("POST", True, "/ua/my/orders/", "") == "abort"
    and _rl("GET", True, "/ua/logout/", "") == "abort" and _rl("GET", True, "/1sbuttons/", "dop1=cancelOrder&dop2=1") == "abort" and _rl("GET", True, "/1sbuttons/", "dop1=fromBalance&dop2=1") == "abort"
    and _rl("GET", True, "/ua/onestep/", "") == "abort" and _rl("POST", False, "/x", "") == "abort")
chk("read_order_statuses: порожній список → {} без мережі", rc.read_order_statuses([]) == {})
_os.environ.pop("RT_ORDER_SUBMIT", None)
try:
    rc.order_flow(base, submit=True)
    ok_sub = False
except rc.OrderError:
    ok_sub = True
chk("--submit-balance без RT_ORDER_SUBMIT=1 → відмова ДО будь-якої мережі", ok_sub)
# --- правки аудиту #944 (N2, N3, N5, N8) ---
chk("readonly_lock_decision: кодований URL (%63ancelOrder, %6Cogout, %64op1=%66romBalance, /%31sbuttons/) і чужий/зсунутий хост — abort",
    _rl("GET", True, "/ua/my/orders/", "x=%63ancelOrder") == "abort" and _rl("GET", True, "/ua/%6Cogout/", "") == "abort"
    and _rl("GET", True, "/ua/my/orders/", "%64op1=%66romBalance&dop2=1") == "abort" and _rl("GET", True, "/%31sbuttons/", "") == "abort"
    and _rl("GET", False, "/1sbuttons/", "dop1=cancelOrder&dop2=1") == "abort" and _rl("GET", False, "/ua/logout/", "") == "abort")
chk("readonly_lock_decision: кожне небезпечне слово окремо (cancel, exit, delete, remove, clear, checkout, signout, logoff, otmen) — abort; список і звичайні картинки — continue",
    all(_rl("GET", True, "/ua/my/" + w + "/", "") == "abort" for w in ("cancel", "exit", "delete", "remove", "clear", "checkout", "signout", "logoff", "otmen"))
    and _rl("GET", True, "/ua/my/orders/", "") == "continue" and _rl("GET", False, "/wa-data/public/img/a.jpg", "") == "continue")
_Pp = rc.parse_order_statuses
chk("parse: RT000000111 не плутається з RT0000001110 (межа \\b)", _Pp("#RT0000001110 от 1 Виконано Сума 1 #RT000000111 от 2 Зібраний Сума 2", ["RT000000111", "RT0000001110"]) == {"RT000000111": "Зібраний", "RT0000001110": "Виконано"})
chk("parse: повтор ТОГО Ж номера в картці не обриває блок («Новий» зі словника не підміняє «Зібраний»)", _Pp("Замовлення RT000773594 створено! #RT000773594 от 1 Зібраний Сума 1", ["RT000773594"])["RT000773594"] == "Зібраний")
chk("parse: картка без статусу перед карткою зі статусом → None (статус сусіда не береться)", _Pp("#RT000000201 от 1 Сума 1 #RT000000202 от 2 Відвантажено Сума 2", ["RT000000201", "RT000000202"]) == {"RT000000201": None, "RT000000202": "Відвантажено"})
chk("parse: футер списку («Кіл-сть замовлень … Фільтр Новий В обробці») не дає статус останній картці без статусу", _Pp("#RT000000301 от 1 Сума 1 Кіл-сть замовлень на сторінці 10 20 Фільтр замовлень Новий В обробці", ["RT000000301"])["RT000000301"] is None)
chk("read_order_statuses: поллер НЕ запускає автовхід (немає виклику ensure_session) і без файлу сесії → OrderError до браузера",
    "ensure_session()" not in __import__("inspect").getsource(rc.read_order_statuses) and (_raises2(lambda: (setattr(rc, "STATE_FILE", __import__("pathlib").Path("Z:/нема/state.json")), rc.read_order_statuses(["RT000000001"]))) is not None))

_of_src = __import__("inspect").getsource(rc.order_flow)
chk("order_flow: submit=True стартує з not_submitted_certain=True (помилка ДО кліку = точно не відправлено, runner відкочує крок; 28.11 eva_8-085489509)",
    '"not_submitted_certain": bool(submit)' in _of_src)
_k = _of_src.index('res["not_submitted_certain"] = False') if _of_src.count('res["not_submitted_certain"] = False') == 1 else -1
chk("order_flow: not_submitted_certain скидається в False РІВНО раз — після перевірок кнопки й безпосередньо перед кліком #checkout-btn",
    _k > _of_src.index('sub.first.get_attribute("type")') and _k < _of_src.index('sub.first.evaluate("e => e.click()")'))

import ast as _ast
_tree = _ast.parse(open(rc.__file__, encoding="utf-8").read())
_bad = [n.lineno for n in _ast.walk(_tree) if isinstance(n, _ast.Call) and isinstance(n.func, _ast.Attribute) and n.func.attr in ("evaluate", "eval_on_selector", "eval_on_selector_all") and n.args and not isinstance(n.args[0], (_ast.Constant, _ast.Name)) and not (n.func.attr != "evaluate" and isinstance(n.args[0], _ast.Constant))]
chk("rt_cabinet: JS-діагностики page.evaluate — суцільні рядкові константи (без конкатенації/невизначених імен; аудит #2104 зловив bs*2)", not _bad)

class _FakePhone:
    """Двійник поля телефону: mode — як поле реагує. fill_keeps: чи тримає .fill(); typed_ok: які формати друку приймає (за кількістю цифр)."""
    def __init__(self, fill_keeps, typed_ok):
        self.v, self.fill_keeps, self.typed_ok, self.log = "", fill_keeps, typed_ok, []
    def fill(self, val, timeout=0):
        self.log.append("fill")
        self.v = val if (self.fill_keeps or val == "") else ""
    def click(self, timeout=0): self.log.append("click")
    def press_sequentially(self, text, delay=0, timeout=0):
        self.log.append("type:" + str(len(text)))
        self.v = text if len(text) in self.typed_ok else ""
    def input_value(self): return self.v
    def evaluate(self, js):
        return {"ph": "+38 (0__) ___-__-__", "ml": 19, "attrs": "type,data-mask"} if "placeholder" in js else None
_ph = "+380501234567"
_f1 = _FakePhone(True, ()); rc.enter_phone(_f1, _ph)
chk("enter_phone: поле тримає fill → без друку клавішами", _f1.log == ["fill"])
_f2 = _FakePhone(False, (13,)); rc.enter_phone(_f2, _ph)
chk("enter_phone: fill стирається, друк +380… (13 знаків) проходить з першої спроби", _f2.log.count("fill") == 2 and "type:13" in _f2.log and "type:10" not in _f2.log)
_f3 = _FakePhone(False, (10,)); rc.enter_phone(_f3, _ph)
chk("enter_phone: приймає лише національний 0XXXXXXXXX — знаходить другим форматом", "type:13" in _f3.log and "type:10" in _f3.log and _f3.v == "0501234567")
_f4 = _FakePhone(False, ())
try:
    rc.enter_phone(_f4, _ph); _ok4 = False; _msg4 = ""
except rc.OrderError as _e:
    _ok4 = True; _msg4 = str(_e)
chk("enter_phone: жодний формат не тримається → OrderError (ДО кліку) з атрибутами поля, без номера", _ok4 and "data-mask" in _msg4 and "501234567" not in _msg4)
try:
    rc.enter_phone(_FakePhone(True, ()), "12"); _ok5 = False
except rc.OrderError:
    _ok5 = True
chk("enter_phone: порожній/короткий номер → OrderError до будь-якого введення", _ok5)


_fp = _FakePhone(True, ()); _fp.v = "+38 (050) 123-45-67"
chk("phone_still_ok: значення з маскою (+38 (050) 123-45-67) збігається з +380501234567", rc.phone_still_ok(_fp, "+380501234567"))
_fp.v = ""
chk("phone_still_ok: порожнє поле → False", not rc.phone_still_ok(_fp, "+380501234567"))
_fp.v = "+38 (050) 999-99-99"
chk("phone_still_ok: чужий номер (інші останні 9 цифр) → False", not rc.phone_still_ok(_fp, "+380501234567"))
_of2 = __import__("inspect").getsource(rc.order_flow)
_pc = _of2.index("телефон отримувача зник із форми до кліку")
chk("order_flow: повторна перевірка телефону стоїть ПЕРЕД скиданням прапора й кліком (аудит #2107)",
    _pc < _of2.index('res["not_submitted_certain"] = False') < _of2.index('sub.first.evaluate("e => e.click()")'))

class _FakePhoneTimeout(_FakePhone):
    def evaluate(self, js):
        if "e.focus()" in js: raise TimeoutError("Timeout 8000ms exceeded")
        if "getBoundingClientRect" in js: return {"len": 0, "y": 700, "h": 30, "vh": 720, "cov": "div#loader.overlay"}
        return _FakePhone.evaluate(self, js)
    def is_visible(self): return True
    def is_enabled(self): return True
    def is_editable(self): return True
try:
    rc.enter_phone(_FakePhoneTimeout(False, ()), "+380501234567"); _m6 = ""
except rc.OrderError as _e6:
    _m6 = str(_e6)
chk("enter_phone: збій кроку → OrderError з назвою кроку, станом поля і елементом, що перекриває; без номера", "крок «focus»" in _m6 and "TimeoutError" in _m6 and "div#loader.overlay" in _m6 and "501234567" not in _m6)

# 23.12.2026: ознака віддаленого складу на картці товару RT (живий текст M 5853E-5 vs склади Києва)
_REM = "Арт.: M 5853E-5 1 602 грн. Під замовлення Наличие на складах: Віддалений склад: 10 Відправка з Одеси протягом 1-3 робочих днів Новою поштою(по ТТН, створеній нашою системою)."
_KYIV1 = "Арт.: 8001 1 055 грн. Наличие на складах:Пожарського: 1 Рекомендована роздрібна ціна для продажу товару"
_KYIV2 = "Арт.: 8002 Наличие на складах:Алматинська: 3"
chk("is_remote_warehouse: «Віддалений склад»/«Відправка з Одеси» → True; «Пожарського»/«Алматинська»/порожній/None → False",
    rc.is_remote_warehouse(_REM) and rc.is_remote_warehouse("Наличие на складах:\nВіддалений склад: 3") and rc.is_remote_warehouse("Відправка з Одеси протягом 1-3 днів")
    and not rc.is_remote_warehouse(_KYIV1) and not rc.is_remote_warehouse(_KYIV2) and not rc.is_remote_warehouse("") and not rc.is_remote_warehouse(None))

# 23.12.2026: оформлення віддаленого складу по ТТН RT — чисті функції (аудит #2970: область/тип/вулиця, ТТН-префікс)
_cities = ["Почніть вводити місто", "Калита", "Київ", "Київець", "Дмитрівка (Бориспільський р-н, Київська обл)", "Дмитрівка (Чернігівський р-н, Чернігівська обл)", "Дмитрівка"]
chk("match_city_option: точний збіг; «Київ» не плутається з «Київець»; нема міста → None",
    rc.match_city_option(_cities, "Калита", "Київська") == "Калита" and rc.match_city_option(_cities, "Київ", "Київська") == "Київ" and rc.match_city_option(_cities, "Нема", "") is None)
chk("match_city_option: кілька «Дмитрівка» → за областю у дужках (Київська → Бориспільський); область не збігається → None (не беремо просте «Дмитрівка» навмання); без області неоднозначно → None",
    rc.match_city_option(_cities, "Дмитрівка", "Київська область") == "Дмитрівка (Бориспільський р-н, Київська обл)" and rc.match_city_option(_cities, "Дмитрівка", "") is None and rc.match_city_option(_cities, "Дмитрівка", "Львівська") is None)
chk("match_city_option: ЄДИНИЙ кандидат з дужками й ІНШОЮ областю → None (аудит #2970 Б1); з тією ж областю → він; єдиний без дужок → він",
    rc.match_city_option(["Тестове (Броварський р-н, Київська обл)"], "Тестове", "Полтавська") is None and rc.match_city_option(["Тестове (Броварський р-н, Київська обл)"], "Тестове", "Київська") == "Тестове (Броварський р-н, Київська обл)" and rc.match_city_option(["Тестове"], "Тестове", "Полтавська") == "Тестове")
_wh = ["Оберіть відділення", "Відділення №1: вул. Миру, 40", "Відділення №10: вул. Інша, 1", "Поштомат \"Нова пошта\" №1234: вул. X", "Відділення №01: дубль"]
chk("match_warehouse_option: №1 → лише «Відділення №1…» (не №10, не 1234); «№01» і «№1» — неоднозначно → None; нема → None; поштомат за номером — ок",
    rc.match_warehouse_option(_wh[:3], "1") == "Відділення №1: вул. Миру, 40" and rc.match_warehouse_option(_wh, "1") is None and rc.match_warehouse_option(_wh[:3], "7") is None and rc.match_warehouse_option(_wh[:4], "1234") == _wh[3])
chk("match_warehouse_option з описом НП: тип (відділення ≠ поштомат №5) і вулиця мають збігтись, інакше None",
    rc.match_warehouse_option(["Поштомат \"Нова пошта\" №5: вул. Тестова, 1"], "5", "Відділення №5: вул. Тестова, 1") is None and rc.match_warehouse_option(["Відділення №5: вул. Тестова, 1"], "5", "Відділення №5: вул. Тестова, 1") == "Відділення №5: вул. Тестова, 1"
    and rc.match_warehouse_option(["Відділення №5: вул. Інша, 1"], "5", "Відділення №5: вул. Тестова, 1") is None and rc.match_warehouse_option(["Поштомат \"Нова пошта\" №5: вул. Тестова, 1"], "5", "Поштомат \"Нова пошта\" №5: вул. Тестова, 1") is not None)
_lst = "Мої замовлення RT000900002 Нова пошта Статус Очікує відправки (Віддалений склад) ТТН 20450000000011 Сума замовлення 1 000,00 грн RT000900001 Відмінено 20450000000022 Кіл-сть замовлень"
_p = rc.parse_order_ttns(_lst, ["RT000900002", "RT000900001", "RT000000001", ""])
chk("parse_order_ttns: ТТН лише з блоку СВОГО замовлення; нема номера/ТТН → None; чужа ТТН сусіднього блоку не береться; кілька різних → None",
    _p["RT000900002"] == "20450000000011" and _p["RT000900001"] == "20450000000022" and _p["RT000000001"] is None and _p[""] is None and rc.parse_order_ttns("RT000900002 Новий", ["RT000900002"])["RT000900002"] is None
    and rc.parse_order_ttns("RT000900002 20450000000011 20450000000012", ["RT000900002"])["RT000900002"] is None)
chk("parse_order_ttns: не-ТТН 14 цифр (префікс не 20/59, «Сума 10000000000000 грн») НЕ приймається",
    rc.parse_order_ttns("RT000900002 Сума 10000000000000 грн Код 12345678901234", ["RT000900002"])["RT000900002"] is None and rc.parse_order_ttns("RT000900002 59000000000001", ["RT000900002"])["RT000900002"] == "59000000000001")

print("\nFAIL:" if F else "\nOK: усі перевірки пройдені", *F, sep="\n")
sys.exit(1 if F else 0)
