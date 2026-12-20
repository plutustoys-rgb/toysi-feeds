#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
site_order_api.py — HTTP-бекенд власного магазину plutustoys.com.ua (stdlib, без Flask,
як control_panel.py). Обслуговує СТАТИКУ сайту (site/) і API:

  GET  /api/np/city?q=<текст>                 → автокомпліт міста НП        → [{ref,name,area}]
  GET  /api/np/warehouse?city_ref=<ref>&q=<n> → автокомпліт відділення НП   → [{ref,description,number}]
  POST /api/order        {items:[{id,qty}], name, phone, email, city_name, warehouse_name,
                          np_city_ref, np_city_area, np_warehouse_number,
                          payment_method: "cod"|"prepaid"}
                         → створює замовлення (payment_confirmed=0) → {order_id,total,payment_method,liqpay}
                           cod  → liqpay=null, замовлення прийнято одразу (накладений платіж НП)
                           prepaid → liqpay={...} для редіректу (або null, якщо ключі не задані)
  POST /api/liqpay/callback  (data, signature)  → verify → mark_payment_confirmed → 200

MONEY-SAFETY:
- Ціни рахуються НА СЕРВЕРІ з site/index.json (id→pr) — ціни з кошика клієнта НЕ довіряються.
- payment_confirmed=0 на старті для ОБОХ способів. order_router: COD форвардиться одразу
  (накладений — гроші беруться при отриманні), prepaid форвардиться ЛИШЕ після підтвердженого
  колбека LiqPay (get_orders_ready_to_forward). Тестовий/несплачений prepaid закупівлю не запускає.
- payment_method невідоме/відсутнє → cod (консервативно; не запускає передоплатну гілку помилково).
- Колбек: підпис (verify_callback) + відсів sandbox-статусу в бою + оплата лише для success/sandbox (wait_accept та інші pending/reversed НЕ підтверджують, лише алерт) +
  валюта == UAH + звірка суми з перерахованою.
- Тест: ORDERS_DB_PATH=<тимчасова БД> ДО запуску (не бойова orders.db).

Конфіг (env): SITE_API_HOST/PORT, SITE_DIR (де index.json + сторінки), SITE_BASE_URL
(для result_url/server_url LiqPay). LiqPay-ключі — через liqpay_client (.env), sandbox за замовч.
"""
import hashlib
import os
import re
import sys
import json
import time
import secrets
import threading
from datetime import datetime, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import nova_poshta
import liqpay_client
import site_promo
import site_rejected_baskets
import site_order_guard
import reviews_db
from orders_db import DB_PATH, get_group_children, get_connection, init_db, insert_order, get_order, mark_payment_confirmed, set_liqpay_payment_id, assign_public_number, PUBLIC_NUMBER_RE

HOST = os.environ.get("SITE_API_HOST", "127.0.0.1")
PORT = int(os.environ.get("SITE_API_PORT", "8901"))
SITE_DIR = os.environ.get("SITE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "site"))
INDEX_PATH = os.path.join(SITE_DIR, "index.json")
BASE_URL = os.environ.get("SITE_BASE_URL", "https://plutustoys.com.ua").rstrip("/")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
COD_BREAKER_STATE_FILE = os.path.join(BASE_DIR, ".local_secrets", "site_cod_breaker_state.json")

MAX_QTY_PER_ITEM = 50
MAX_ITEMS = 100

# ── Гардрейли COD (CONSULTANT_CHANNEL.md 2026-09-13 → ескалював 2026-09-16 з «на розсуд» до
# необхідного: EVA-звірка КОДВ, 25 замовлень 01.08-05.09, 8/25=32% скасовано покупцем/відхилено —
# «кожне третє не доходить до грошей», а сайт форвардить COD у Toysi ОДРАЗУ, до оплати, платимо
# зворотну логістику наперед). Консультант НЕ пише код і не встановлює точні пороги — лише
# ризик+напрямок; конкретні числа нижче МОЇ, tunable через env, не звірені з живими продажами
# сайту (трафіку на сайті ще нема, WebSocket-канал 0 замовлень) — коли зʼявляться перші реальні
# COD-замовлення, звірити разом з Консультантом і КОДВ, чи пороги адекватні.
# Стеля суми COD-замовлення — «умовно 3 000 ₴» (Консультант, дослівно). Вище — лише передоплата.
SITE_COD_CEILING = int(os.environ.get("SITE_COD_CEILING", "3000"))
# Ліміт COD-замовлень з ОДНОГО телефону за 24 год — Консультант НЕ назвав число («рішення твоє»).
# 2 — обережний дефолт: блокує спам/накрутку одним номером, не заважає легітимному повторному
# замовленню того самого дня (напр. забув товар). Рахуємо ЛИШЕ COD — prepaid самообмежується
# оплатою наперед, той самий ризик там відсутній.
SITE_COD_PHONE_DAILY_LIMIT = int(os.environ.get("SITE_COD_PHONE_DAILY_LIMIT", "2"))
# Глобальний circuit-breaker COD (Консультант, CONSULTANT_CHANNEL.md 2026-09-18: "N=10,
# деградація на передоплату, не алерт") — на відміну від двох гальм вище (стеля суми, ліміт на
# телефон), рахує ВЕСЬ сайт, не одного клієнта: EVA-звірка КОДВ виміряла 32% скасувань COD
# (01.08-05.09, кожне замовлення перевірене окремо), а сайт форвардить COD у Toysi ДО оплати —
# кожне скасування коштує зворотну логістику. Триггер і скидання — МОЇ рішення (число N=10
# Консультанта), tunable/скидається через env, не звірено з живими продажами (трафіку нема).
SITE_COD_CIRCUIT_BREAKER_N = int(os.environ.get("SITE_COD_CIRCUIT_BREAKER_N", "10"))
# Сталий trip (не самоскидається за часом/вікном) — свідомо: "circuit breaker" означає розмикач,
# що лишається розімкненим, поки хтось свідомо не проглянув причину й не скинув. Скидання:
# SITE_COD_CIRCUIT_BREAKER_RESET_AFTER=<ISO-мітка> — лічильник рахує лише скасування ПІСЛЯ неї.
SITE_COD_CIRCUIT_BREAKER_RESET_AFTER = os.environ.get("SITE_COD_CIRCUIT_BREAKER_RESET_AFTER", "")
# Ті самі статуси, що order_status_tracker.py:_UNSUCCESSFUL_DELIVERY_STATUSES (P0-2 "неуспішні
# замовлення") — щоб не тримати другий паралельний список "що вважається відмовою".
_COD_UNSUCCESSFUL_STATUSES = {"cancelled", "returned"}
_NO_TELEGRAM = os.environ.get("AUDIT_NO_TELEGRAM") == "1"


_LIQPAY_STATUS_HINT = {
    "wait_accept": "кошти списані, але магазин ще не пройшов перевірку LiqPay (без активації за 60 днів платежі автоматично скасовуються)",
    "hold_wait": "сума заблокована на рахунку відправника (не списана)",
    "wait_secure": "платіж на перевірці LiqPay",
    "wait_compensation": "платіж успішний, буде зарахований у щодобовій проводці",
    "wait_card": "не встановлений спосіб відшкодування в одержувача (магазину)",
    "wait_lc": "акредитив: кошти списані, очікується підтвердження доставки товару",
    "wait_reserve": "кошти зарезервовані для проведення повернення за раніше поданою заявкою",
    "reversed": "платіж повернений",
}


def _mixed_group_hint(parent) -> str:
    """Для алерту LiqPay: якщо order_id платежу — БАТЬКІВСЬКИЙ номер змішаного кошика, назвати обидва дочірні замовлення (їх internal id не збігаються з номером у LiqPay). '' — не група або збій читання."""
    try:
        with get_connection() as conn:
            kids = mixed_children_rows(conn, str(parent or ""))
    except Exception:  # noqa: BLE001 — підказка не має валити алерт
        return ""
    if not kids:
        return ""
    parts = [f"site_{k['order_id']} ({'RT' if any(is_rt_id(i['toysi_code']) for i in k['items']) else 'Toysi'}, № {k.get('public_number') or '—'})" for k in kids]
    return " ЦЕ ЗМІШАНЕ замовлення: один платіж = дві частини — " + " і ".join(parts) + "; підтверджувати/повертати треба ОБИДВІ (див. mixed_order_lookup.py)."


def _alert_liqpay_status(res: dict) -> None:
    """Непідтверджений/повернений статус LiqPay: замовлення НЕ передаємо в Toysi й чек НЕ виписуємо (payment_confirmed лишається 0) — сповіщаємо власника,
    самодіагностично (що, чому, що робити). Тротлінг: раз на 12 год на пару замовлення+статус. Збій алерту не валить колбек."""
    if _NO_TELEGRAM:
        return
    status = res.get("status")
    oid = f"site_{res.get('order_id')}"
    extra = ("Якщо замовлення вже відправлене чи чек видано, потрібне повернення чека (kodv_return_receipt.py) і рішення по посилці."
             if status == "reversed" else
             "Замовлення НЕ підтверджено: у Toysi не передаємо, чек не виписуємо. Звір статус платежу в кабінеті LiqPay (LiqPay не документує повторну відправку колбека після активації магазину: не очікуй, що замовлення підтвердиться само).")
    extra += _mixed_group_hint(res.get("order_id"))
    try:
        from telegram_notify import send_throttled_alert
        send_throttled_alert(f"liqpay_status:{oid}:{status}",
                             f"💳 LiqPay: {oid} має статус {status} ({_LIQPAY_STATUS_HINT.get(status, 'див. документацію LiqPay')}). {extra}",
                             cooldown_sec=12 * 60 * 60)
    except Exception as e:  # noqa: BLE001
        print(f"[site_order_api] алерт LiqPay-статусу не надіслано (не критично): {e}", file=sys.stderr)


def _test_order_preview(order: dict, total) -> str:
    """Тестове (sandbox) замовлення НЕ йде в Toysi (рішення власника 12.10: «замість Тойсі направ тестове замовлення у Telegram до нас»): показуємо, ЩО пішло б у Toysi, —
    позиції, доставку, оплату. Без ПІБ/телефону/email (лише те, що потрібно перевірити: склад, місто/відділення, суму)."""
    try:
        lines = ["Що пішло б у Toysi (у Toysi НЕ передано):"]
        for it in (order.get("items") or [])[:10]:
            lines.append(f"• {str(it.get('name') or it.get('toysi_code') or '?')[:60]} × {it.get('qty')} · {it.get('price')} грн")
        if len(order.get("items") or []) > 10:
            lines.append(f"• … ще {len(order['items']) - 10} поз.")
        _dest = re.sub(r'\d{6,}', '…', str(order.get('np_branch') or '—')[:120])   # довгі числа (телефон) маскуємо
        lines.append(f"Доставка: {_dest}")
        lines.append(f"Оплата: {order.get('payment_method') or '—'} · разом {total} грн")
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001  # сповіщення не має валити колбек LiqPay (оплата вже зафіксована)
        print(f"[site_order_api] прев'ю тестового замовлення не побудовано: {type(e).__name__}", file=sys.stderr)
        return ""


_THANKS_ORDER_RE = re.compile(r"PT-\d{8}-\d{6}-[0-9a-f]{6}", re.ASCII)


def thanks_url(order_id, public_number=None) -> str:
    """Адреса повернення з LiqPay: /thanks.html?o=<номер замовлення>. Раніше номер жив лише в sessionStorage вкладки; при поверненні з оплати в іншій вкладці/вікні він губився, і сторінка «Дякуємо» не показувала ні номер, ні кнопку «Статус у Telegram»
    (власник 20.10). Номер у адресі — резервне джерело (фронт бере його, якщо в sessionStorage нема). Нерозпізнаний формат → без параметра."""
    oid = str(order_id or "")
    if not _THANKS_ORDER_RE.fullmatch(oid):
        return f"{BASE_URL}/thanks.html"
    pn = str(public_number or "")
    return f"{BASE_URL}/thanks.html?o={oid}" + (f"&n={pn}" if PUBLIC_NUMBER_RE.fullmatch(pn) else "")      # &n= — лише для ПОКАЗУ покупцю на сторінці подяки (ключ — довгий o)


def _notify_new_order(order: dict, total, test: bool = False, note: str = "") -> None:
    """Єдине повідомлення власнику в Telegram (режим «лише замовлення»): надходження замовлення сайту. Без персональних даних; збій не ламає прийом."""
    if _NO_TELEGRAM:
        return
    try:
        from orders_db import clean_customer_comment
        if order.get("public_number"):
            note = (f"{note} · " if note else "") + f"№ для клієнта {order['public_number']}"
        _cc = clean_customer_comment(order.get("customer_comment"))
        if _cc:
            note = (f"{note} · " if note else "") + f"Коментар покупця: {_cc}"
        if order.get("promo_code"):
            note = (f"{note} · " if note else "") + f"Знижка {order['promo_code']}: −{order.get('promo_discount_total')} грн"
        from telegram_notify import notify_new_order
        notify_new_order("site", order.get("order_id"), total, len(order.get("items") or []), order.get("payment_method", ""), test=test, note=note)
    except Exception as e:  # noqa: BLE001
        print(f"[site_order_api] сповіщення про нове замовлення не надіслано: {type(e).__name__}", file=sys.stderr)


def _notify(msg: str) -> None:
    if _NO_TELEGRAM:
        return
    try:
        from telegram_notify import send_telegram_message
        send_telegram_message(msg)
    except Exception as e:  # noqa: BLE001
        print(f"[site_order_api] Telegram не надіслано (не критично): {e}", file=sys.stderr)

# ── Ціни з боку сервера (site/index.json: [{id,n,pr,p}, ...]) — НЕ довіряємо кошику клієнта ──
def _own_code_version() -> str:
    """Перші 12 hex sha256 ВЛАСНОГО файлу, прочитаного при старті процесу (не при запиті): збіг із хешем файлу в репо = «новий код у пам'яті». Рестарт робить власник, і ззовні інакше не видно, чи він відбувся (запит Shopify-code/тестувальника 20.10)."""
    try:
        import hashlib
        with open(os.path.abspath(__file__), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:12]
    except Exception:  # noqa: BLE001
        return "unknown"


CODE_VERSION = _own_code_version()
STARTED_AT = datetime.now().isoformat(timespec="seconds")

_price_lock = threading.Lock()
_price_cache = {"mtime": -1.0, "map": {}}


def price_map() -> dict:
    """id(str) → {'price':int,'name':str} із site/index.json, з кеш-рефрешем за mtime."""
    try:
        mtime = os.path.getmtime(INDEX_PATH)
    except OSError:
        return {}
    with _price_lock:
        if mtime != _price_cache["mtime"]:
            try:
                with open(INDEX_PATH, encoding="utf-8") as f:
                    data = json.load(f)
                _price_cache["map"] = {
                    str(p["id"]): {"price": int(p["pr"]), "name": p.get("n", ""), "dup": bool(p.get("dup"))}
                    for p in data if "id" in p and "pr" in p
                }
                _price_cache["mtime"] = mtime
            except Exception:
                pass  # лишаємо попередній кеш, якщо файл тимчасово битий
        return _price_cache["map"]


def _norm_phone(raw: str) -> str:
    """Нормалізує телефон у формат 380XXXXXXXXX (12 цифр). Порожній рядок, якщо не валідний."""
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("0") and len(digits) == 10:
        digits = "38" + digits
    if digits.startswith("380") and len(digits) == 12:
        return digits
    return ""


class OrderError(Exception):
    """Валідаційна помилка замовлення — повертаємо клієнту 400 з поясненням."""


def _expected_total(raw):
    """Сума, яку ПОКАЗАВ покупцю кошик (ціле, грн); необов'язкове поле: нема/некоректне → None (поведінка як раніше, без перевірки). Ніколи не кидає виняток:
    приймаємо лише int, float із цілим значенням і рядок із 1–12 ASCII-цифр (юнікод-цифри '²', арабські, дуже довгі числа → None)."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if abs(raw) < 10**12 else None
    if isinstance(raw, float):
        return int(raw) if raw == raw and abs(raw) < 1e12 and raw.is_integer() else None
    if isinstance(raw, str) and re.fullmatch(r"[0-9]{1,12}", raw):
        return int(raw)
    return None


class DupShadow(Exception):
    """Позиція — «тінь»: RoyalToys-дубль товару Toysi у наявності (index.json dup=1, PR #920). Покупець бачить її сторінку без ціни й без «У кошик», тож у кошику її бути не повинно (застарілий localStorage / підроблений кошик).
    Замовлення НЕ створюється (склад і суми не змінюємо мовчки): клієнт отримує 409 {code: dup_shadow, lines:[{id, name, dup_of}]} — UI замінює позицію на близнюка Toysi."""

    def __init__(self, lines):
        super().__init__("dup_shadow")
        self.lines = lines


_dup_cache = {"mtime": -1.0, "map": {}}
DUP_MAP_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rt_dup_map.json")


def dup_twin(pid: str) -> str:
    """id товару Toysi — близнюка rt-тіні (з rt_dup_map.json {"rt-<id>": "<id Toysi>"}); порожньо, якщо невідомо."""
    try:
        mtime = os.path.getmtime(DUP_MAP_PATH)
        if mtime != _dup_cache["mtime"]:
            with open(DUP_MAP_PATH, encoding="utf-8") as f:
                data = json.load(f)
            _dup_cache["map"] = {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
            _dup_cache["mtime"] = mtime
    except Exception:  # noqa: BLE001
        return ""
    v = _dup_cache["map"].get(str(pid), "")
    return v if re.fullmatch(r"[0-9]{1,12}", v) else ""


class StockChanged(Exception):
    """Залишок Toysi за свіжим знімком (site/stock.json) менший за замовлене: замовлення НЕ створюється, клієнт отримує 409 {code: stock_changed, lines: [...]}."""

    def __init__(self, lines):
        super().__init__("stock_changed")
        self.lines = lines


# Товари партнера RoyalToys (id «rt-<id>», рішення власника 19.10.2026): лише передоплата (накладений ВИМКНЕНО: ТТН наша, повернення накладеного — нам), склад — fail-closed
# (нема свіжого знімка / ключа «rt-…» у ньому → «немає»), на відміну від Toysi, де невідомий залишок не блокує.
RT_PREFIX = "rt-"


def is_rt_id(pid) -> bool:
    return str(pid or "").strip().lower().startswith(RT_PREFIX)


KV_PREFIXES = ("kv-", "kvu-")


def is_kv_id(pid) -> bool:
    """Товар KIDDISVIT (17.11.2026): id «kv-<id>» або «kvu-<id>» («Уцінка», склади NTV)."""
    return str(pid or "").strip().lower().startswith(KV_PREFIXES)


def is_direct_id(pid) -> bool:
    """Товар партнера напряму (не Toysi): RoyalToys або KIDDISVIT — склад fail-closed (нема знімка/ключа → «немає»)."""
    return is_rt_id(pid) or is_kv_id(pid)


def is_zb_id(pid) -> bool:
    return str(pid or "").strip().lower().startswith("zb-")


def mixed_enabled() -> bool:
    """Прийом ЗМІШАНОГО кошика (Toysi + RoyalToys) з поділом на два замовлення (рішення власника 22.10.2026: вікно «кількома посилками» + одна оплата,
    два замовлення). За замовчуванням ВИМКНЕНО (SITE_MIXED_ORDERS=1 вмикає; зчитується на кожен запит, перезапуск не потрібен лише для тестів)."""
    return os.environ.get("SITE_MIXED_ORDERS", "0").strip() == "1"


def mixed_child_ids(parent: str) -> tuple:
    """(id замовлення Toysi, id замовлення RT) для змішаного кошика з батьківським номером `parent` (той, що йде в LiqPay і на сторінку подяки).
    Дочірні id ДЕТЕРМІНОВАНІ від батьківського (без нової колонки в orders): ті самі префікс «PT-ДАТА-ЧАС» + 6 hex від sha256(parent|T / parent|R) —
    формат збігається з ORDER_ID_RE, тож усе, що розпізнає номер замовлення сайту, працює й для них. Рядка з id `parent` у БД НЕМАЄ."""
    prefix = parent.rsplit("-", 1)[0]
    def h(tag):
        return hashlib.sha256(f"{parent}|{tag}".encode("utf-8")).hexdigest()[:6]
    return f"{prefix}-{h('T')}", f"{prefix}-{h('R')}"


def mixed_children_rows(conn, parent: str) -> list:
    """Дочірні замовлення змішаного кошика за батьківським номером (лише якщо РІВНО обидва існують; інакше []). Порядок: Toysi, RT."""
    if not ORDER_ID_RE.fullmatch(str(parent or "")):
        return []
    kids = get_group_children(conn, parent)           # основне джерело правди: колонка site_group_id (прописується при створенні)
    if len(kids) == 2 and sum(1 for k in kids if any(is_rt_id(i["toysi_code"]) for i in k["items"])) == 1:
        return sorted(kids, key=lambda k: any(is_rt_id(i["toysi_code"]) for i in k["items"]))      # Toysi, потім RT
    if kids:
        return []                                      # група є, але неповна/некоректна: fail-closed
    rows = [get_order(conn, f"site_{cid}") for cid in mixed_child_ids(parent)]        # запасний шлях: дочірні, створені до появи колонки
    return rows if all(rows) else []


def split_mixed_children(order: dict, total) -> tuple:
    """Із замовлення (items уже після знижки) робить [дочірнє Toysi, дочірнє RT] з власними сумами. Кидає OrderError, якщо суми не сходяться
    (fail-closed: краще відмовити, ніж взяти гроші за суму, що не збігається з частинами)."""
    toysi_items = [i for i in order["items"] if not is_rt_id(i["toysi_code"])]
    rt_items = [i for i in order["items"] if is_rt_id(i["toysi_code"])]
    if not toysi_items or not rt_items:
        raise OrderError("Кошик не змішаний")
    toysi_id, rt_id = mixed_child_ids(order["order_id"])
    children = []
    for cid, its in ((toysi_id, toysi_items), (rt_id, rt_items)):
        ct = sum(int(i["price"]) * int(i["qty"]) for i in its)
        child = dict(order)
        child["order_id"] = cid
        child["items"] = its
        disc = sum((int(i.get("list_price", i["price"])) - int(i["price"])) * int(i["qty"]) for i in its)
        if order.get("promo_code") and disc > 0:
            child["promo_discount_total"] = disc
        else:
            child.pop("promo_code", None)
            child.pop("promo_discount_total", None)
        children.append((child, ct))
    if sum(ct for _, ct in children) != int(total):
        raise OrderError("Не вдалося поділити замовлення: суми частин не збігаються із загальною")
    return tuple(children)


STOCK_FILE = os.path.join(SITE_DIR, "stock.json")
STOCK_MAX_AGE = timedelta(minutes=45)      # знімок пишеться кожні 15 хв (stock-snapshot.timer); 3 інтервали без оновлення = знімок застарів → перевірку пропускаємо (fail-open)
_stock_cache = {"mtime": None, "data": None}


def stock_snapshot():
    """({id: залишок}, datetime ts) зі свіжого знімка залишків, інакше (None, None). Збій читання/застарілий знімок = «невідомо» (політика Консультанта 13.10: збій перевірки залишку НЕ блокує замовлення)."""
    try:
        mtime = os.path.getmtime(STOCK_FILE)
        if mtime != _stock_cache["mtime"]:
            with open(STOCK_FILE, encoding="utf-8") as f:
                d = json.load(f)
            ts = datetime.fromisoformat(d["ts"])
            if ts.tzinfo is not None:            # знімок з поясом (+03:00) → локальний наївний час сервера, як datetime.now()
                ts = ts.astimezone().replace(tzinfo=None)
            _stock_cache["data"] = (d["s"], ts)
            _stock_cache["mtime"] = mtime
        s, ts = _stock_cache["data"]
        if not isinstance(s, dict) or datetime.now() - ts > STOCK_MAX_AGE:
            return None, None
        return s, ts
    except Exception:  # noqa: BLE001 — відсутній/пошкоджений файл
        return None, None


def check_stock(items: list) -> list:
    """Рядки, яких за свіжим знімком уже нема або менше, ніж замовлено: [{id, name, requested, available}]. Невідомий залишок (нема знімка/старий/id немає у знімку) → рядок НЕ чіпаємо."""
    snap, _ts = stock_snapshot()
    need = {}
    for it in items:
        need.setdefault(it["toysi_code"], {"name": it["name"], "requested": 0})["requested"] += it["qty"]
    if snap is None:
        snap = {}
        rt_only = True    # знімка нема/застарів: Toysi-рядки не чіпаємо (fail-open), rt- — вважаємо «немає» (fail-closed)
    else:
        rt_only = False
    bad = []
    for pid, v in need.items():
        if rt_only and not is_direct_id(pid):
            continue
        if pid not in snap:
            if is_direct_id(pid):
                bad.append({"id": pid, "name": v["name"], "requested": v["requested"], "available": 0})
            continue
        try:
            avail = int(snap[pid])
        except (TypeError, ValueError):
            if is_direct_id(pid):
                bad.append({"id": pid, "name": v["name"], "requested": v["requested"], "available": 0})
            continue
        if avail < v["requested"]:
            bad.append({"id": pid, "name": v["name"], "requested": v["requested"], "available": max(0, avail)})
    return bad


# Ручний ввід відділення (довідник НП мертвий або покупець не торкнувся підказки — ЦЕ ДОЗВОЛЕНО, див. assets/app.js
# initNpAutocomplete). Реальний інцидент 10.10.2026 (замовлення PT-20261010-142322-afbf46): покупець вписав голе «369» →
# np_branch «м. Київ, 369» → order_router.parse_np_branch (_WAREHOUSE_RE вимагає «відділення»/«відд.»/«№» ПЕРЕД цифрами) не
# витяг номер → shipping_warehouse_id не виставлено → Toysi прийняв замовлення як АДРЕСНУ доставку. Тому тут, ДО складання
# np_branch, розпізнаємо номер у ДВОХ однозначних випадках і віддаємо його так само, як при виборі з автокомпліту
# (np_warehouse_number):
#   1) у тексті лишається ЛИШЕ номер + службові слова («369», «№369», «НП 369», «Нової пошти 369», «369 відділення», «369-е відділення»);
#   2) у тексті РІВНО ОДНА група цифр, і вона впритул до слова-ключа відділення («відділення/відд./НП/Нова пошта/поштомат 369», ключ ПЕРЕД числом) або
#      «369 відділення…» (число НА ПОЧАТКУ, ключ одразу після) — тоді решта тексту (місто, «біля метро») номера не змінює.
# Усе інше (вулиця з номером будинку, кілька чисел, число не біля ключа, «0») НЕ вгадуємо. Голе 5-цифрове число без слова
# «поштомат» теж не беремо: це може бути поштовий індекс. Загальний _WAREHOUSE_RE у order_router навмисно вузький
# (для Prom-тексту «№3» збігалось з чужим відділенням) — його не змінюємо.
# Слова-ключі, що САМІ по собі означають «відділення/поштомат Нової пошти». Цифри ВПРИТУЛ до слова («відділення166», «Нова пошта279») допускаються: ключ не «з'їдає» цифри (літерний клас замість \w), інакше старий _WAREHOUSE_RE зрізав би цифри й слав №6 замість 166.
# Цілими словами: lookbehind (?<!\w) відсікає «автономер»,
# «мономер», «Новоселівка»; «Нова Поштова» вулиця НЕ збігається — форма «пошта» лише в закінченнях називного/родового/…).
_MANUAL_WH_BRANCH_KEYWORD = (
    r"(?<!\w)(?:в[іи]дд?[іи]ле?н[^\W\d_]*|відділ(?![^\W\d_])|відд\.?(?![^\W\d_])|отделен[^\W\d_]*|отд\.?(?![^\W\d_])|нп(?!\w)|н\.\s?п\.?"
    r"|нов(?:а|ої|ою|ую|ая|ой|ой)\s+п(?:ошта|ошти|ошті|оштою|ошту|очта|очты|очте|очтой|очту)(?![^\W\d_])|п[оo]чтомат[^\W\d_]*|поштомат[^\W\d_]*)"
)
# Службові символи/слова, які можуть стояти поруч із номером, коли в тексті НЕ лишається нічого іншого (правило 1): «№369», «#369», «N 369», «номер 369».
_MANUAL_WH_NOISE = _MANUAL_WH_BRANCH_KEYWORD + r"|[№#]|(?<!\w)номер(?!\w)|(?<!\w)n(?!\w)"
_MANUAL_WH_NOISE_RE = re.compile(_MANUAL_WH_NOISE, re.IGNORECASE)
_MANUAL_WH_ORDINAL_RE = re.compile(r"(?<=\d)\s*-?\s*(?:е|є)(?!\w)", re.IGNORECASE)          # «369-е відділення»
_MANUAL_WH_PUNCT_RE = re.compile(r"[^\w\s№#.]")                                                 # «369!», «(369)», ««369»», «-»
# Правило 2 — ТІЛЬКИ слова-ключі відділення (БЕЗ «#», «номер», «n» і голого «№»: «домофон #1234», «кв. №5», «будинок номер 5» — це адреса).
_MANUAL_WH_BEFORE_RE = re.compile(rf"{_MANUAL_WH_BRANCH_KEYWORD}\s*[№#]?\s*(\d+)(?!\d)", re.IGNORECASE)
_MANUAL_WH_AFTER_RE = re.compile(rf"^\s*(\d+)\s*{_MANUAL_WH_BRANCH_KEYWORD}", re.IGNORECASE)
# Інший перевізник у тексті («5 відділення Укрпошти», «Justin відділення 5») — номер не наш, нічого не вгадуємо.
_MANUAL_WH_OTHER_CARRIER_RE = re.compile(
    r"укр\.?\s*пошт|justin|джастін|meest|міст\s*експрес|делів|delivery|ін\s*тайм|intime|rozetka|розетка|самовивіз|самовывоз|(?<!\w)сат(?!\w)|(?<!\w)sat(?!\w)",
    re.IGNORECASE,
)


def _manual_warehouse_number(text: str):
    """Номер відділення/поштомата з ручного вводу (див. коментар вище) або None. «0», кілька чисел, число не біля ключа,
    інший перевізник → None; 5 цифр лише разом зі словом «поштомат»."""
    raw = text or ""
    if len(raw) > 300 or _MANUAL_WH_OTHER_CARRIER_RE.search(raw):
        return None
    norm = " ".join(_MANUAL_WH_ORDINAL_RE.sub(" ", _MANUAL_WH_PUNCT_RE.sub(" ", raw)).split())
    groups = re.findall(r"\d+", norm)
    if len(groups) != 1 or len(groups[0]) > 5:
        return None
    num = groups[0]
    only_digits = _MANUAL_WH_NOISE_RE.sub(" ", norm).strip(" \t.")
    if only_digits == num:
        ok = True                                                    # правило 1: лишився тільки номер
    else:
        before = _MANUAL_WH_BEFORE_RE.search(norm)
        after = _MANUAL_WH_AFTER_RE.search(norm)
        ok = bool((before and before.group(1) == num) or (after and after.group(1) == num))   # правило 2
    if not ok:
        return None
    value = int(num)
    if value <= 0:
        return None
    if len(num) == 5 and not re.search(r"поштомат", norm, re.IGNORECASE):
        return None                                                  # голе 5-цифрове — можливо індекс, не гадаємо
    return str(value)


def _manual_warehouse_label(original: str, number: str) -> str:
    """Текст відділення для np_branch: «Відділення №N» (формат, який знає parse_np_branch) + ОРИГІНАЛ покупця в дужках —
    щоб при суперечці з покупцем чи Toysi було видно, що саме він вписав (аудит #671: початковий текст не губимо)."""
    kind = "Поштомат №" if re.search(r"поштомат", original or "", re.IGNORECASE) else "Відділення №"
    shown = re.sub(r"[()«»\"\x00-\x1f]", " ", original or "")
    shown = " ".join(shown.split())[:40]
    return f"{kind}{number} (введено вручну: «{shown}»)"


def build_order(payload: dict) -> tuple:
    """Валідує вхід і будує dict замовлення. Повертає (order, total). Кидає OrderError."""
    pm = price_map()
    if not pm:
        raise OrderError("Каталог тимчасово недоступний, спробуйте пізніше")

    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise OrderError("Кошик порожній")
    if len(raw_items) > MAX_ITEMS:
        raise OrderError("Забагато позицій у замовленні")

    items, total = [], 0
    shadows = []
    for it in raw_items:
        it = it if isinstance(it, dict) else {}   # елемент не-обʼєкт → чиста валідаційна відмова, не 500
        pid = str(it.get("id", "")).strip()
        try:
            qty = int(it.get("qty", 0))
        except (TypeError, ValueError):
            qty = 0
        if pid not in pm:
            raise OrderError(f"Товар {pid} недоступний")
        if qty < 1 or qty > MAX_QTY_PER_ITEM:
            raise OrderError(f"Некоректна кількість для товару {pid}")
        if pm[pid].get("dup"):
            if not any(s_["id"] == pid for s_ in shadows):          # дубль id в кошику — одна лінія
                shadows.append({"id": pid, "name": pm[pid]["name"], "dup_of": dup_twin(pid)})
            continue
        total += pm[pid]["price"] * qty
        # price+name ОБОВʼЯЗКОВІ у позиції: order_router рахує COD moneyback як
        # sum(item["price"]*qty) (order_router.py:228) — без price COD-ТТН вийде на 0 ₴.
        items.append({"toysi_code": pid, "name": pm[pid]["name"], "qty": qty, "price": pm[pid]["price"]})
    if shadows:
        raise DupShadow(shadows)            # ДО перевірки складу й до будь-якого створення: замовлення не виникає
    if not items:
        raise OrderError("Кошик порожній")
    unavailable = check_stock(items)
    if unavailable:
        raise StockChanged(unavailable)

    name = (payload.get("name") or "").strip()
    if len(name) < 3 or len(name.split()) < 2:
        raise OrderError("Вкажіть імʼя та прізвище отримувача")
    phone = _norm_phone(payload.get("phone"))
    if not phone:
        raise OrderError("Вкажіть коректний номер телефону (+380…)")
    city = (payload.get("city_name") or "").strip()
    warehouse = (payload.get("warehouse_name") or "").strip()
    if not city or not warehouse:
        raise OrderError("Оберіть місто та відділення Нової Пошти")
    # Область обраного міста (НП AreaDescription, з автокомпліту фронта) — щоб Toysi не переплутав
    # однойменні населені пункти різних областей (інцидент EVA 8-081747967, 24.09.2026: «Південне»
    # Харківської обл. → «Южное» під Одесою; апідок Toysi прямо радить область/район У shipping_city).
    # Клієнт-подане значення — санітуємо (обмежена довжина, без дужок/переносів, що зламали б
    # "(Xобл.)"-формат, який parse_np_branch очікує).
    _area_raw = (payload.get("np_city_area") or "").strip()[:60]
    city_area = re.sub(r"[()\r\n]", "", _area_raw).strip()
    city_area = re.sub(r"\s*обл(?:асть|\.)?\s*$", "", city_area, flags=re.IGNORECASE).strip()

    # Email — ОПЦІЙНИЙ (рішення SMM: email опційне). Приймаємо, лише якщо схоже на валідний
    # (@ + крапка в домені); інакше тихо None — не блокуємо замовлення через кривий необовʼязковий
    # email. Зберігаємо в orders (колонка email) → далі для листа-підтвердження сайту.
    email_raw = (payload.get("email") or "").strip()
    email = email_raw if ("@" in email_raw and "." in email_raw.split("@")[-1]) else None

    # Спосіб оплати — з фронта: "cod" (накладений платіж НП) або "prepaid" (картка онлайн).
    # Default cod — консервативно й money-safe: невідомий/відсутній → накладений (forward одразу),
    # а не передоплата (яка форвардиться лише по payment_confirmed=1). order_router:
    # COD форвардиться одразу, prepaid — лише коли payment_confirmed=1.
    pay_raw = (payload.get("payment_method") or "").strip().lower()
    payment_method = "prepaid" if pay_raw == "prepaid" else "cod"
    rt_cnt = sum(1 for i in items if is_rt_id(i["toysi_code"]))
    if rt_cnt and rt_cnt != len(items) and not (mixed_enabled() and not any(is_zb_id(i["toysi_code"]) for i in items)):
        site_rejected_baskets.log_rejected(site_rejected_baskets.KIND_MIXED, items)   # облік відхилень (без ПІБ/адреси): рішення про поділ замовлень — за числом
        # змішаний кошик (Toysi + RoyalToys): у них різні постачальники/відправлення, а автоматичного поділу замовлення немає — оплачене замовлення зависло б. Просимо оформити окремо (fail-closed)
        raise OrderError("Товари партнера (RoyalToys) відправляються окремою посилкою: оформіть їх окремим замовленням від інших товарів")
    kv_cnt = sum(1 for i in items if is_kv_id(i["toysi_code"]))
    if kv_cnt and kv_cnt != len(items):
        # KIDDISVIT (17.11.2026): автоматичного поділу на ТРИ замовлення (Toysi + RoyalToys + KIDDISVIT) нема — змішаний кошик з kv- відхиляємо ЗАВЖДИ (навіть коли SITE_MIXED_ORDERS=1): оплачене замовлення зависло б
        site_rejected_baskets.log_rejected(site_rejected_baskets.KIND_MIXED, items)
        raise OrderError("Товари партнера відправляються окремою посилкою: оформіть їх окремим замовленням від інших товарів")
    if kv_cnt and payment_method != "prepaid":
        site_rejected_baskets.log_rejected(site_rejected_baskets.KIND_RT_COD, items)
        raise OrderError("Товари партнера відправляються лише за повною передоплатою: оберіть оплату карткою онлайн")
    if payment_method != "prepaid" and any(is_rt_id(i["toysi_code"]) for i in items):
        site_rejected_baskets.log_rejected(site_rejected_baskets.KIND_RT_COD, items)
        # fail-closed: у кошику товар партнера RoyalToys — накладений платіж не приймаємо (і невідомий/відсутній спосіб теж), лише картка онлайн
        raise OrderError("Товари партнера відправляються лише за повною передоплатою: оберіть оплату карткою онлайн")

    # Структурні реф-поля НП з автокомпліту фронта: якщо клієнт ОБРАВ місто/відділення зі
    # списку — маємо точний CityRef + № відділення → order_router віддасть Toysi їх НАПРЯМУ,
    # без пошуку в НП (як EVA). Порожні (ручний ввід без вибору) → None → форвард парсить
    # np_branch текстом, як раніше. Валідуємо формат: ref — GUID-подібний, № — цифри.
    _cref = (payload.get("np_city_ref") or "").strip()
    np_city_ref = _cref if re.fullmatch(r"[0-9a-fA-F-]{10,}", _cref) else None
    _wnum = (payload.get("np_warehouse_number") or "").strip()
    np_warehouse_number = _wnum if _wnum.isdigit() else None
    # Ручний ввід («369», «№369», «відд. 369»…) без вибору з автокомпліту: рефа нема, а голе число order_router не розпізнає
    # (див. _manual_warehouse_number) → виставляємо № відділення самі; текст — «Відділення №N (введено вручну: «оригінал»)».
    if np_warehouse_number is None:
        _manual_num = _manual_warehouse_number(warehouse)
        if _manual_num:
            np_warehouse_number = _manual_num
            warehouse = _manual_warehouse_label(warehouse, _manual_num)

    order_id = "PT-" + time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    customer_comment = _clean_comment(payload.get("comment"))
    order = {
        "order_id": order_id,
        "platform": "site",
        "status": "new",
        "payment_method": payment_method,   # cod=накладений (forward одразу) | prepaid=картка (forward по payment_confirmed=1)
        "payment_confirmed": 0,
        "customer_name": name,
        "phone": phone,
        "email": email,
        # людський рядок (фолбек, якщо рефів нема) — "(Xобл.)" одразу після міста, той самий
        # формат, що й Prom/Rozetka, щоб order_router.parse_np_branch витяг area_hint коректно.
        "np_branch": f"{city} ({city_area} обл.), {warehouse}" if city_area else f"{city}, {warehouse}",
        "np_city_ref": np_city_ref,            # точний CityRef НП (автокомпліт) → Toysi напряму
        "np_warehouse_number": np_warehouse_number,  # точний № відділення (автокомпліт) → Toysi напряму
        "items": items,
        "carrier": "nova_poshta",
        "customer_comment": customer_comment,   # коментар покупця (≤300, очищений); Код зберігає в orders.customer_comment і додає в comment для Toysi
        "attribution": _clean_attribution(payload.get("attribution")),   # звідки прийшов покупець (gclid/utm); зберігається після створення (UPDATE нижче)
    }
    return order, total


ATTR_KEYS = ("gclid", "gbraid", "wbraid", "fbclid", "msclkid", "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "landing", "referrer", "ga_cid", "ga_sid")
# GA4 client_id (з cookie _ga: «<число>.<число>») і session_id (з cookie _ga_<ID>) для серверного purchase (Measurement Protocol, 20.12.2026): лише цифрові ідентифікатори, не персональні дані; будь-що інше відкидаємо.
GA_ID_RE = {"ga_cid": re.compile(r"[0-9]{6,12}\.[0-9]{6,12}"), "ga_sid": re.compile(r"[0-9]{9,11}")}
ATTR_MAX_LEN = 200


def _clean_attribution(raw):
    """Мітки джерела замовлення (gclid/utm_*/landing/referrer) із тіла запиту → JSON-рядок або None. Лише білий список ключів, рядки ≤200 без керуючих символів;
    landing — лише ШЛЯХ (без query/якоря), referrer — лише ХОСТ: персональні дані в query не зберігаємо. Нічого не вигадуємо: нема міток — None (не «direct»). Ніколи не кидає виняток."""
    try:
        if not isinstance(raw, dict):
            return None
        out = {}
        for k in ATTR_KEYS:
            v = raw.get(k)
            if isinstance(v, bool) or not isinstance(v, (str, int)):
                continue
            s = _COMMENT_CTRL_RE.sub(" ", str(v)).strip()
            if k == "landing":
                s = s.split("?")[0].split("#")[0]
                if not s.startswith("/"):
                    continue
            elif k == "referrer":
                from urllib.parse import urlparse
                s = (urlparse(s).hostname or "") if "//" in s else re.split(r"[/?#]", s)[0]
                if "@" in s or ":" in s:   # не хост (e-mail/логін/порт) — не зберігаємо
                    continue
            s = s[:ATTR_MAX_LEN]
            if k in GA_ID_RE and not GA_ID_RE[k].fullmatch(s):
                continue
            if s:
                out[k] = s
        return json.dumps(out, ensure_ascii=False, sort_keys=True) if out else None
    except Exception:  # noqa: BLE001
        return None


MAX_COMMENT_LEN = 300
_COMMENT_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")


def _clean_comment(raw) -> str:
    """Коментар покупця: лише рядок; керуючі символи й розриви рядків → пробіл, пробіли стиснуто, обрізано до MAX_COMMENT_LEN. Невалідний тип (не рядок) → порожньо.
    Це текст для людини (менеджер Toysi, власник): без HTML-довіри — екранування робить споживач (Telegram тощо)."""
    if not isinstance(raw, str):
        return ""
    s = _COMMENT_CTRL_RE.sub(" ", raw)
    s = " ".join(s.split())
    return s[:MAX_COMMENT_LEN].strip()


def _promo_code_allowed(conn, phone: str) -> bool:
    """PLUTUS5: 1 використання на телефон. Рахуємо замовлення сайту з promo_code=PLUTUS5, не скасовані; передоплатні НЕОПЛАЧЕНІ (покупець не дійшов до оплати) не рахуються."""
    since = (datetime.now() - timedelta(hours=24)).isoformat(timespec="seconds")
    row = conn.execute(
        """SELECT 1 FROM orders WHERE platform = 'site' AND promo_code = ? AND phone = ? AND (status IS NULL OR status NOT LIKE '%cancel%')
             AND (payment_method != 'prepaid' OR payment_confirmed = 1 OR created_at >= ?) LIMIT 1""",
        (site_promo.LABEL_CODE, phone, since),
    ).fetchone()
    return row is None


def _clean_code(code) -> str:
    """Нерядковий промокод (число/об'єкт) не має валити запит 500: це просто «нема коду»."""
    return code.strip() if isinstance(code, str) else ""


PROMO_MESSAGES = {
    "unknown": "Такого промокоду не існує.",
    "used": "Цей промокод уже використано з цього номера телефону.",
    "not_applicable": "Промокод дійсний, але до цього кошика знижка не застосовується (товари дешеві, або діє більша автоматична знижка).",
    "unavailable": "Знижки тимчасово недоступні, спробуйте пізніше.",
}


def quote_promo(items: list, code, phone, strict: bool = False) -> dict:
    """Розрахунок знижки для кошика БЕЗ створення замовлення (читання БД: ліміт по телефону). items: [{toysi_code, qty, price}] каталожні. Повертає (res, new_items, new_total).
    strict=True (шлях /api/order): збій перевірки ліміту → код недоступний (fail-closed); quote для UI толерантний (показує знижку, а замовлення все одно перевірить)."""
    code = _clean_code(code)
    allowed = True
    if code and phone:
        try:
            with get_connection() as conn:
                allowed = _promo_code_allowed(conn, phone)
        except Exception as e:  # noqa: BLE001
            print(f"[site_order_api] promo limit check: {e}", file=sys.stderr)
            if strict:
                return {"applied": None, "lines": {}, "discount_total": 0, "code_status": "unavailable", "costs_available": True}, items, sum(int(i["price"]) * int(i["qty"]) for i in items)
    _rt = [is_rt_id(i["toysi_code"]) for i in items]
    res = site_promo.compute(items, site_promo.load_cost_map(), code, allowed, mixed=(any(_rt) and not all(_rt)))        # змішаний (Toysi+RT): TWO10 не діє — рішення Консультанта 23.10
    new_items, new_total = site_promo.apply_to_items(items, res)
    return res, new_items, new_total


def _check_cod_ceiling(payment_method: str, total: int) -> None:
    """Стеля суми COD (Консультант 13.09). Вище стелі не відмовляємо в купівлі повністю —
    просимо передоплату, як і для будь-якого дорогого замовлення."""
    if payment_method == "cod" and total > SITE_COD_CEILING:
        raise OrderError(
            f"Накладений платіж доступний до {SITE_COD_CEILING} ₴. "
            "Оформіть, будь ласка, замовлення передоплатою карткою."
        )


def _check_cod_phone_limit(conn, phone: str) -> None:
    """Забагато COD-замовлень з одного телефону за 24 год → відмова (клієнт може оформити
    передоплатою). Рахує ЛИШЕ COD-замовлення сайту (SITE_COD_PHONE_DAILY_LIMIT вище)."""
    since = (datetime.now() - timedelta(hours=24)).isoformat(timespec="seconds")
    row = conn.execute(
        "SELECT COUNT(*) FROM orders WHERE platform='site' AND payment_method='cod' "
        "AND phone=? AND created_at>=?",
        (phone, since),
    ).fetchone()
    if row and row[0] >= SITE_COD_PHONE_DAILY_LIMIT:
        raise OrderError(
            "Забагато замовлень накладеним платежем з цього номера за останню добу. "
            "Оформіть, будь ласка, наступне замовлення передоплатою карткою."
        )


def _cod_circuit_breaker_count(conn) -> int:
    """Скільки COD-замовлень САЙТУ загалом скасовано/повернено — ГЛОБАЛЬНО, не по телефону
    (на відміну від _check_cod_phone_limit). `delivery_status` оновлює order_status_tracker.py
    (VPS) для всіх платформ однаково — сайт нового окремого джерела не потребує."""
    params = ["site"] + sorted(_COD_UNSUCCESSFUL_STATUSES)
    placeholders = ",".join("?" * len(_COD_UNSUCCESSFUL_STATUSES))
    sql = (
        f"SELECT COUNT(*) FROM orders WHERE platform=? AND payment_method='cod' "
        f"AND delivery_status IN ({placeholders})"
    )
    if SITE_COD_CIRCUIT_BREAKER_RESET_AFTER:
        sql += " AND created_at >= ?"
        params.append(SITE_COD_CIRCUIT_BREAKER_RESET_AFTER)
    row = conn.execute(sql, params).fetchone()
    return row[0] if row else 0


def _cod_breaker_already_alerted(count: int) -> bool:
    """Антиспам для Telegram-алерту (файл стану, той самий патерн, що plutus_seller_watchdog.py —
    жодної таблиці orders.db для цього не заводимо, це не грошові дані)."""
    try:
        with open(COD_BREAKER_STATE_FILE, encoding="utf-8") as f:
            return json.load(f).get("alerted_count") == count
    except (OSError, ValueError):
        return False


def _cod_breaker_mark_alerted(count: int) -> None:
    try:
        os.makedirs(os.path.dirname(COD_BREAKER_STATE_FILE), exist_ok=True)
        with open(COD_BREAKER_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"alerted_count": count}, f)
    except OSError:
        pass


def _check_cod_circuit_breaker(conn) -> None:
    """Глобальний circuit-breaker: N=10 скасованих/повернених COD-замовлень САЙТУ загалом →
    COD ЗАКРИТО для ВСІХ наступних замовлень (не лише цього телефону), поки хтось свідомо не
    скине (SITE_COD_CIRCUIT_BREAKER_RESET_AFTER). Перший заблокований запит після спрацювання
    шле Telegram-алерт ОДИН раз (доки count не зміниться — нове скасування)."""
    count = _cod_circuit_breaker_count(conn)
    if count < SITE_COD_CIRCUIT_BREAKER_N:
        return
    if not _cod_breaker_already_alerted(count):
        _notify(
            f"🔴 Circuit-breaker COD спрацював: {count} скасованих/повернених COD-замовлень "
            f"сайту (поріг {SITE_COD_CIRCUIT_BREAKER_N}). COD закрито для ВСІХ нових замовлень "
            f"сайту, доки хтось свідомо не скине через SITE_COD_CIRCUIT_BREAKER_RESET_AFTER."
        )
        _cod_breaker_mark_alerted(count)
    raise OrderError(
        "Накладений платіж тимчасово недоступний на сайті. "
        "Оформіть, будь ласка, замовлення передоплатою карткою."
    )


def recompute_total(items: list) -> int:
    """Перераховує суму збережених items (для звірки з колбеком LiqPay)."""
    pm = price_map()
    total = 0
    for it in items or []:
        pid = str(it.get("toysi_code", ""))
        qty = int(it.get("qty", 0))
        if pid in pm:
            total += pm[pid]["price"] * qty
    return total


# ── Підтвердження ОПЛАТИ для аналітики (21.10.2026, SEO/власник): thanks.html питає, чи замовлення передплачене й ОПЛАЧЕНЕ (колбек LiqPay), і лише тоді шле GA4 purchase + конверсію Google Ads.
# Віддаємо мінімум: paid, сума, валюта, позиції (id/назва/ціна/к-сть) — БЕЗ ПІБ/телефону/адреси. Номер замовлення PT-YYYYMMDD-HHMMSS-<6 hex> — єдиний «ключ», тож: невідоме/некоректне = ті самі {"paid": false}
# (існування не розкриваємо) + ліміт запитів на IP.
ORDER_ID_RE = re.compile(r"PT-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")
PAID_RATE_LIMIT = int(os.environ.get("SITE_PAID_RATE_LIMIT", "30"))       # запитів на IP за вікно
PAID_RATE_WINDOW_S = 60


def paid_purchase_payload(order) -> dict:
    """Відповідь /api/order/paid для замовлення (dict з orders_db) або None. paid=True ЛИШЕ для сайтового ПЕРЕДПЛАЧЕНОГО замовлення з підтвердженою оплатою (payment_confirmed=1), не тестового (sandbox_test),
    не скасованого. Сума = site_charged_total (зафіксована при оформленні = те, що реально списано LiqPay; callback звіряє саме її); немає (давні) → сума позицій. COD сюди НЕ потрапляє (його purchase іде зі сторінки одразу)."""
    no = {"paid": False}
    if not order or order.get("platform") != "site" or order.get("payment_method") != "prepaid" or not order.get("payment_confirmed"):
        return no
    st = (order.get("status") or "").lower()
    if st == "sandbox_test" or st == site_order_guard.HOLD_STATUS or "cancel" in st or order.get("cancelled_at"):      # утримане як підозріле — не слати GA4 purchase
        return no
    items = []
    for it in order.get("items") or []:
        try:
            items.append({"id": str(it["toysi_code"]), "name": str(it.get("name") or ""), "price": float(it.get("price") or 0), "qty": int(it.get("qty") or 1)})
        except (KeyError, TypeError, ValueError):
            return no
    if not items:
        return no
    value = order.get("site_charged_total")
    if value is None:
        value = sum(i["price"] * i["qty"] for i in items)
    try:
        value = float(value)
    except (TypeError, ValueError):
        return no
    if value <= 0:
        return no
    return {"paid": True, "currency": "UAH", "value": value, "items": items}


def paid_purchase_payload_group(kids) -> dict:
    """/api/order/paid для змішаного кошика: paid=True ЛИШЕ коли ОБИДВІ частини оплачені (кожна проходить paid_purchase_payload); сума = сума частин,
    позиції — обʼєднані (GA4 purchase бачить одну покупку на всю оплату)."""
    parts = [paid_purchase_payload(k) for k in kids]
    if not parts or not all(x.get("paid") for x in parts):
        return {"paid": False}
    return {"paid": True, "currency": "UAH", "value": sum(x["value"] for x in parts), "items": [it for x in parts for it in x["items"]]}


def _mark_browser_paid(oid: str):
    """Хто шле GA4 purchase для оплаченого замовлення: True = браузер (мітка ga_browser_paid_at поставлена зараз або була раніше), False = сервер уже відправив/захопив (ga_mp_sent_at) - браузер GA4 пропускає,
    None = мітку записати НЕ вдалося (збій/блокування БД) - відповідь 503, браузер перепитає. Рішення атомарне (один UPDATE з умовою ga_mp_sent_at IS NULL). Короткий timeout (2 с, а не 90 с): GET не має висіти на блокуванні запису."""
    try:
        import sqlite3
        conn = sqlite3.connect(DB_PATH, timeout=2)
        try:
            cur = conn.execute("UPDATE orders SET ga_browser_paid_at = ? WHERE internal_order_id = ? AND ga_browser_paid_at IS NULL AND ga_mp_sent_at IS NULL",
                               (datetime.now().replace(microsecond=0).isoformat(), f"site_{oid}"))
            conn.commit()
            if cur.rowcount == 1:
                return True
            row = conn.execute("SELECT ga_browser_paid_at FROM orders WHERE internal_order_id = ?", (f"site_{oid}",)).fetchone()
            return bool(row and row[0])
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        print(f"[site_order_api] ga_browser_paid_at не записано: {type(e).__name__}", file=sys.stderr)
        return None


class RateLimiter:
    """Ковзне вікно «N запитів за T секунд на ключ» (у пам'яті процесу; перезапуск скидає — для захисту від добору номерів цього досить). Словник обмежений, старі ключі чистяться."""

    def __init__(self, limit: int, window_s: int, max_keys: int = 5000):
        self.limit, self.window, self.max_keys = limit, window_s, max_keys
        self._hits = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            if len(self._hits) > self.max_keys:
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] > self.window]:
                    self._hits.pop(k, None)
                if len(self._hits) > self.max_keys:
                    self._hits.clear()
            q = [t for t in self._hits.get(key, []) if now - t < self.window]
            if len(q) >= self.limit:
                self._hits[key] = q
                return False
            q.append(now)
            self._hits[key] = q
            return True


_PAID_LIMITER = RateLimiter(PAID_RATE_LIMIT, PAID_RATE_WINDOW_S)
_REVIEW_LIMITER = RateLimiter(int(os.environ.get("SITE_REVIEW_RATE_LIMIT", "20")), 60)      # POST api/review/form|review: запитів на IP за хвилину
# 05.12.2026: тест на проникнення з чужої IP (curl, ~15 запитів/хв) створив 4 замовлення й бив по /api/np/*; на POST /api/order і GET /api/np/* ліміту на IP не було.
# Пороги з виміряного (журнал Apache 29.11–05.12, без атакуючого): законний максимум на IP — 2 POST /api/order за хвилину, 5 GET /api/np/* за хвилину,
# найбільше POST /api/order з одного IP за 7 діб — 5. Ліміти ≥2× законного максимуму: 5/хв і 10/год на замовлення, 30/хв на NP-підказки.
_ORDER_LIMITER = RateLimiter(int(os.environ.get("SITE_ORDER_RATE_LIMIT", "5")), 60)
_ORDER_HOUR_LIMITER = RateLimiter(int(os.environ.get("SITE_ORDER_RATE_LIMIT_HOUR", "10")), 3600)
_NP_LIMITER = RateLimiter(int(os.environ.get("SITE_NP_RATE_LIMIT", "30")), 60)
# 05.12.2026 (слабке місце після тесту на проникнення): POST /api/promo/quote був без ліміту. Виміряно: журнал Apache 08.11–05.12
# (≈1,39 млн рядків, access_log + тижневі копії) — усього 3 запити до /api/promo/quote, усі з IP атакуючого 91.245.7.9, жодного законного
# (сторінки сайту цей ендпоінт не викликають). Законний максимум на IP = 0 → 20/хв на IP не зачепить жодного виміряного покупця.
_QUOTE_LIMITER = RateLimiter(int(os.environ.get("SITE_QUOTE_RATE_LIMIT", "20")), 60)


class Handler(SimpleHTTPRequestHandler):
    server_version = "PlutusToysSiteAPI/1.0"

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=SITE_DIR, **kw)

    def log_message(self, fmt, *args):
        # тихий лог у stderr (systemd journal), без спаму статикою
        pass

    # ── утиліти відповіді ──
    def _json(self, code: int, obj, no_store: bool = False):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if no_store:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _text(self, code: int, text: str):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 1_000_000:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return {}

    def _read_form(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 1_000_000:
            return {}
        raw = self.rfile.read(length).decode("utf-8", "replace")
        return {k: v[0] for k, v in parse_qs(raw).items()}

    # ── GET: статика + NP-автокомпліт ──
    def do_GET(self):
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            return super().do_GET()   # статика сайту з SITE_DIR
        if site_order_guard.is_blocked_ip(self._client_ip()):
            return self._json(403, {"error": "доступ заборонено"}, no_store=True)      # блок IP зондувальників (site_order_guard.py)
        q = parse_qs(parsed.query)
        if parsed.path == "/api/version":
            return self._json(200, {"code_version": CODE_VERSION, "started_at": STARTED_AT})        # без секретів: 12 hex хешу власного файлу + час старту процесу
        if parsed.path == "/api/order/paid":
            return self._handle_order_paid(q)
        if parsed.path in ("/api/np/city", "/api/np/warehouse") and not _NP_LIMITER.allow(self._client_ip()):
            return self._json(429, {"error": "забагато запитів"}, no_store=True)
        try:
            if parsed.path == "/api/np/city":
                # limit 50: у «Іванівка» 37 збігів, «Михайлівка» 40 — з 8 покупець зі свого села його не бачив би (аудит #682); випадайка скролиться (.ac max-height)
                cities = nova_poshta.search_cities((q.get("q") or [""])[0], limit=50)
                return self._json(200, {"cities": cities})
            if parsed.path == "/api/np/warehouse":
                city_ref = (q.get("city_ref") or [""])[0]
                whs = nova_poshta.search_warehouses(city_ref, (q.get("q") or [""])[0])
                return self._json(200, {"warehouses": whs})
        except nova_poshta.NovaPoshtaAPIError as e:
            # внутрішні подробності НП («FindByString is not specified» тощо) — лише в лог, не покупцеві (тестувальник 12.10); «не задано параметр» = порожній результат, не збій НП
            print(f"[site_order_api] {self.command} {self.path}: NP: {e}", file=sys.stderr)
            if "is not specified" in str(e) and ("FindByString" in str(e) or "CityRef" in str(e)):
                return self._json(200, {"cities": []} if parsed.path == "/api/np/city" else {"warehouses": []})
            return self._json(502, {"error": "Нова Пошта тимчасово недоступна"})
        except Exception as e:
            print(f"[site_order_api] {self.command} {self.path}: {e}", file=sys.stderr)
            return self._json(500, {"error": "внутрішня помилка"})
        return self._json(404, {"error": "невідомий ендпоінт"})

    # ── POST: замовлення + колбек LiqPay ──
    def do_POST(self):
        parsed = urlparse(self.path)
        if site_order_guard.is_blocked_ip(self._client_ip()):
            return self._json(403, {"error": "доступ заборонено"}, no_store=True)      # блок IP зондувальників (site_order_guard.py); LiqPay-колбек приходить з їхніх IP, не з блок-листа
        if parsed.path == "/api/promo/quote":
            if not _QUOTE_LIMITER.allow(self._client_ip()):
                return self._json(429, {"error": "забагато запитів"}, no_store=True)
            return self._handle_promo_quote()
        if parsed.path == "/api/order":
            _ip = self._client_ip()      # ліміт тут, а не в _handle_order: тести викликають _handle_order напряму без HTTP-заголовків
            _why = site_order_guard.request_block_reason(self.headers)      # замовлення лише зі сторінки сайту в браузері (виміряно: 15/15 законних так, 27/27 curl — ні)
            if _why:
                print(f"[site_order_api] ГАРД замовлень: {_why} (ip {_ip}, режим {site_order_guard.guard_mode()})", file=sys.stderr)
                if site_order_guard.guard_mode() == "enforce":
                    return self._json(403, {"error": "Оформіть замовлення на сайті plutustoys.com.ua у браузері або зателефонуйте нам."}, no_store=True)
            if not _ORDER_LIMITER.allow(_ip) or not _ORDER_HOUR_LIMITER.allow(_ip):
                return self._json(429, {"error": "забагато запитів, спробуйте за кілька хвилин"}, no_store=True)
            return self._handle_order()
        if parsed.path == "/api/liqpay/callback":
            return self._handle_callback()
        if parsed.path == "/api/review/form":
            return self._handle_review_form()
        if parsed.path == "/api/review":
            return self._handle_review_submit()
        return self._json(404, {"error": "невідомий ендпоінт"})

    # ── відгуки покупців (контракт: site/REVIEWS_CONTRACT.md; логіка й БД: reviews_db.py). Токен приходить ЛИШЕ в тілі POST (не в URL/Referer/логах Apache) і ніколи не друкується ──
    def _handle_review_form(self):
        """POST /api/review/form {"t": токен} → 200 {product_id, product_name} | 404 (нема/використаний/прострочений — причини не розрізняємо) | 429."""
        if not _REVIEW_LIMITER.allow(self._client_ip()):
            return self._json(429, {"error": "забагато запитів"}, no_store=True)
        p = self._read_json()
        token = p.get("t") if isinstance(p, dict) else None            # тіло не-об'єкт JSON ([1], "x", null) → 404, а не обрив з'єднання (аудит #1108)
        try:
            with get_connection() as conn:
                info = reviews_db.form_info(conn, token)
        except Exception as e:  # noqa: BLE001
            print(f"[site_order_api] review/form: {type(e).__name__}", file=sys.stderr)
            return self._json(500, {"error": "внутрішня помилка"}, no_store=True)
        if not info:
            return self._json(404, {"error": "посилання недійсне"}, no_store=True)
        return self._json(200, {"product_id": info["product_id"], "product_name": ((price_map() or {}).get(info["product_id"]) or {}).get("name") or ""}, no_store=True)

    def _handle_review_submit(self):
        """POST /api/review {t, rating, text, author_name} → 200 {ok} | 400 поля (токен НЕ спалюється) | 404 недійсний | 409 уже використаний | 429."""
        if not _REVIEW_LIMITER.allow(self._client_ip()):
            return self._json(429, {"error": "забагато запитів"}, no_store=True)
        p = self._read_json()
        if not isinstance(p, dict):
            p = {}
        try:
            with get_connection() as conn:
                st, rid = reviews_db.submit(conn, p.get("t"), p.get("rating"), p.get("text"), p.get("author_name"))
        except reviews_db.ReviewError as e:
            return self._json(400, {"error": "перевірте оцінку й текст", "field": str(e)}, no_store=True)
        except Exception as e:  # noqa: BLE001
            print(f"[site_order_api] review/submit: {type(e).__name__}", file=sys.stderr)
            return self._json(500, {"error": "внутрішня помилка"}, no_store=True)
        if st == "invalid":
            return self._json(404, {"error": "посилання недійсне"}, no_store=True)
        if st == "used":
            return self._json(409, {"error": "посилання вже використане"}, no_store=True)
        return self._json(200, {"ok": True}, no_store=True)

    def _client_ip(self) -> str:
        """IP клієнта за Apache-проксі, інакше адреса сокета. Лише ключ для ліміту запитів. БЕРЕМО ОСТАННІЙ елемент X-Forwarded-For: його дописує наш Apache (mod_proxy_http додає адресу з'єднання в кінець),
        а ПЕРШІ елементи може підробити зовнішній клієнт (тоді ліміт обходиться, а чужий ключ можна «вибити»; аудит #951)."""
        xff = (self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip()
        return xff[:64] or (self.client_address[0] if self.client_address else "?")

    def _handle_order_paid(self, q):
        """GET /api/order/paid?o=PT-… → {"paid": false} | {"paid": true, currency, value, items} (див. paid_purchase_payload). Майже лише читання (єдиний запис - мітка ga_browser_paid_at / server_reported для серверного GA4 purchase, див. _mark_browser_paid); без ПІБ/телефону/адреси; no-store."""
        if not _PAID_LIMITER.allow(self._client_ip()):
            return self._json(429, {"error": "забагато запитів"}, no_store=True)
        oid = (q.get("o") or [""])[0].strip()
        if not ORDER_ID_RE.fullmatch(oid):
            return self._json(200, {"paid": False}, no_store=True)
        try:
            with get_connection() as conn:
                order = get_order(conn, f"site_{oid}")
                kids = [] if order else mixed_children_rows(conn, oid)
        except Exception as e:  # noqa: BLE001
            print(f"[site_order_api] order/paid помилка: {type(e).__name__}", file=sys.stderr)
            return self._json(500, {"error": "внутрішня помилка"}, no_store=True)
        if kids:
            return self._json(200, paid_purchase_payload_group(kids), no_store=True)
        payload = paid_purchase_payload(order)
        if payload.get("paid"):
            owner = _mark_browser_paid(oid)
            if owner is None:
                return self._json(503, {"error": "спробуйте ще раз"}, no_store=True)      # мітку не записано (блокування БД): браузер перепитає (pollPaid: !r.ok -> again) і не шле purchase "наосліп"; не вдасться за ~3 хв - сервер відправить сам
            if owner is False:
                payload = dict(payload, server_reported=True)      # серверний GA4 purchase (ga4_mp_purchase) уже відправлено: браузер GA4 не шле (Meta/Ads шле як раніше)
        return self._json(200, payload, no_store=True)

    def _handle_promo_quote(self):
        """POST /api/promo/quote {items:[{id,qty}], promo_code?, phone?} → розрахунок знижки для UI (без створення замовлення). Нічого не пише в БД."""
        payload = self._read_json()
        try:
            pm = price_map()
            raw = payload.get("items")
            if not pm or not isinstance(raw, list) or not raw or len(raw) > MAX_ITEMS:
                raise OrderError("Кошик порожній або каталог тимчасово недоступний")
            items = []
            for it in raw:
                it = it if isinstance(it, dict) else {}
                pid = str(it.get("id", "")).strip()
                try:
                    qty = int(it.get("qty", 0))
                except (TypeError, ValueError):
                    qty = 0
                if pid not in pm or qty < 1 or qty > MAX_QTY_PER_ITEM:
                    raise OrderError(f"Некоректна позиція {pid}")
                items.append({"toysi_code": pid, "name": pm[pid]["name"], "qty": qty, "price": pm[pid]["price"]})
            phone = _norm_phone(payload.get("phone") or "")
            res, new_items, new_total = quote_promo(items, payload.get("promo_code"), phone)       # _clean_code всередині
        except OrderError as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            print(f"[site_order_api] promo quote: {e}", file=sys.stderr)
            return self._json(500, {"error": "внутрішня помилка"})
        return self._json(200, {
            "applied": res["applied"], "code_status": res["code_status"], "message": PROMO_MESSAGES.get(res["code_status"], ""),
            "discount_total": res["discount_total"], "list_total": sum(i["price"] * i["qty"] for i in items), "total": new_total,
            "lines": [{"id": i["toysi_code"], "qty": i["qty"], "list_price": i["list_price"], "unit_price": i["price"]} for i in new_items]})

    def _handle_order(self):
        payload = self._read_json()
        try:
            order, total = build_order(payload)
            code = _clean_code(payload.get("promo_code"))
            res, new_items, new_total = quote_promo(order["items"], code, order.get("phone"), strict=True)
            if code and res["code_status"] in ("unknown", "used", "not_applicable", "unavailable"):
                # покупець ввів код, але знижки НЕ буде: не створюємо замовлення, щоб сума не стала сюрпризом (UI показує причину й пропонує продовжити без коду)
                return self._json(400, {"code": "promo_" + res["code_status"], "error": PROMO_MESSAGES[res["code_status"]]})
            if res["applied"]:
                order["items"], total = new_items, new_total
                order["promo_code"] = res["applied"]
                order["promo_discount_total"] = res["discount_total"]
            _exp = _expected_total(payload.get("expected_total"))
            if _exp is not None and _exp != total:
                # ціни змінились між кошиком і оформленням (ребілд сайту, акція почалась/закінчилась, Toysi підняв ціну): НЕ створюємо замовлення й НЕ списуємо суму, якої покупець не бачив
                return self._json(409, {"code": "price_changed", "error": "Ціни в кошику змінились: перевірте оновлену суму.", "expected_total": _exp, "total": total,
                                        "lines": [{"id": i["toysi_code"], "name": i["name"], "qty": i["qty"], "price": i["price"]} for i in order["items"]]})
            _check_cod_ceiling(order["payment_method"], total)
            _hold_why = site_order_guard.suspicious_order_reason(order)
            if _hold_why:
                order["status"] = site_order_guard.HOLD_STATUS      # утримати: order_router не передасть (orders_db.get_orders_ready_to_forward), власник вирішує в панелі
        except DupShadow as e:
            return self._json(409, {"code": "dup_shadow", "error": "Цей товар уже є на іншій сторінці (Toysi): оновіть кошик.", "lines": e.lines})
        except StockChanged as e:
            # НЕ створюємо замовлення: UI (Shopify-code) показує «щойно закінчилось», прибирає/зменшує лише ці рядки й просить підтвердити решту
            return self._json(409, {"code": "stock_changed", "error": "Деяких товарів уже немає в такій кількості: оновіть кошик.", "lines": e.lines})
        except OrderError as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:
            print(f"[site_order_api] {self.command} {self.path}: {e}", file=sys.stderr)
            return self._json(500, {"error": "внутрішня помилка"})

        children = None
        if any(is_rt_id(i["toysi_code"]) for i in order["items"]) and any(not is_rt_id(i["toysi_code"]) for i in order["items"]):
            if not mixed_enabled() or order["payment_method"] != "prepaid":
                return self._json(400, {"error": "Змішане замовлення поки недоступне: оформіть товари окремими замовленнями"})   # страховка: build_order уже відсік, сюди не доходить
            try:
                children = split_mixed_children(order, total)
                if order.get("status") == site_order_guard.HOLD_STATUS:
                    for _c, _ct in children:
                        _c["status"] = site_order_guard.HOLD_STATUS
            except OrderError as e:
                print(f"[site_order_api] split: {e}", file=sys.stderr)
                return self._json(400, {"error": str(e)})
        try:
            with get_connection() as conn:
                if order.get("promo_code") == site_promo.LABEL_CODE:
                    conn.execute("BEGIN IMMEDIATE")      # блокування запису: перевірка ліміту й вставка атомарні (проти гонки двох замовлень з одним телефоном)
                    if not _promo_code_allowed(conn, order["phone"]):
                        conn.rollback()
                        return self._json(400, {"code": "promo_used", "error": PROMO_MESSAGES["used"]})
                if order["payment_method"] == "cod":
                    _check_cod_circuit_breaker(conn)   # глобальний гейт — перед per-телефон
                    _check_cod_phone_limit(conn, order["phone"])
                if children:
                    # ЗМІШАНИЙ: два замовлення в ОДНІЙ транзакції (або обидва, або жодного); `order` лишається «батьківським» номером для LiqPay/сторінки подяки
                    created = True
                    for child, ctotal in children:
                        if not insert_order(conn, child):
                            created = False
                            break
                        conn.execute("UPDATE orders SET site_charged_total=?, site_group_id=? WHERE internal_order_id=?", (ctotal, order["order_id"], f"site_{child['order_id']}"))
                        if order.get("attribution"):
                            conn.execute("UPDATE orders SET attribution=? WHERE internal_order_id=?", (order["attribution"], f"site_{child['order_id']}"))
                        child["public_number"] = assign_public_number(conn, f"site_{child['order_id']}")
                    if not created:
                        conn.rollback()
                    else:
                        order["public_number"] = children[0][0].get("public_number") or children[1][0].get("public_number")
                else:
                    created = insert_order(conn, order)
                    if created:
                        # фіксуємо виставлену суму для звірки з колбеком (стійко до дрейфу цін у каталозі)
                        conn.execute(
                            "UPDATE orders SET site_charged_total=? WHERE internal_order_id=?",
                            (total, f"site_{order['order_id']}"),
                        )
                        if order.get("attribution"):
                            conn.execute("UPDATE orders SET attribution=? WHERE internal_order_id=?", (order["attribution"], f"site_{order['order_id']}"))
                        order["public_number"] = assign_public_number(conn, f"site_{order['order_id']}")      # короткий номер для покупця (None — лишається довгий)
                if created:
                    conn.commit()
        except OrderError as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:
            print(f"[site_order_api] insert_order помилка: {e}", file=sys.stderr)
            return self._json(500, {"error": "не вдалося зберегти замовлення"})
        if not created:
            return self._json(409, {"error": "замовлення вже існує"})
        if order.get("status") == site_order_guard.HOLD_STATUS:
            _notify(f"🛑 Підозріле замовлення сайту УТРИМАНО (нікуди не передано): {order.get('public_number') or order['order_id']}, {total} ₴, {order['payment_method']} — {_hold_why}. "
                    "Справжнє — відпустіть, фейк — скасуйте: панель → Замовлення.")
        elif order["payment_method"] == "cod":
            _notify_new_order(order, total)     # передоплата — після підтвердження оплати в колбеку (неоплачене не є «надходженням»)

        resp = {"order_id": order["order_id"], "total": total,
                "payment_method": order["payment_method"]}
        if order.get("public_number"):
            resp["public_number"] = order["public_number"]
        if children:
            resp["parcels"] = [{"order_id": c["order_id"], "public_number": c.get("public_number"), "kind": ("rt" if is_rt_id(c["items"][0]["toysi_code"]) else "toysi"),
                                "total": ct} for c, ct in children]
        if order["payment_method"] == "cod":
            # Накладений платіж — онлайн-оплата не потрібна; замовлення прийнято одразу.
            resp["liqpay"] = None
            resp["message"] = "Замовлення прийнято. Оплата при отриманні на Новій Пошті."
            return self._json(200, resp)
        # prepaid: форма LiqPay, якщо ключі задані; інакше — фронт покаже, що онлайн-оплата недоступна
        _mp = liqpay_client.mode_problem() if liqpay_client.is_configured() else ""
        if _mp:
            print(f"[site_order_api] ⚠️ LiqPay: чекаут НЕ побудовано: {_mp}", file=sys.stderr)
            _notify(f"💳 LiqPay: чекаут для site_{order['order_id']} НЕ побудовано: {_mp}. Виправ LIQPAY_* у .env на VPS і перезапусти site-order-api.")
            _notify_new_order(order, total, note="ОЧІКУЄ ОПЛАТУ, чекаут LiqPay недоступний (розбіжність режиму/ключів): звʼяжіться з покупцем")   # єдиний канал, що доходить у Telegram за режимом «лише замовлення»
        if liqpay_client.is_configured() and not _mp:
            desc = f"Замовлення {order.get('public_number') or order['order_id']} на PlutusToys" + (" (2 посилки)" if children else "")
            ck = liqpay_client.build_checkout(
                order_id=order["order_id"], amount=total, description=desc,
                result_url=thanks_url(order["order_id"], order.get("public_number")),
                server_url=f"{BASE_URL}/api/liqpay/callback",
            )
            resp["liqpay"] = {"action_url": ck["action_url"], "data": ck["data"],
                              "signature": ck["signature"], "sandbox": ck["sandbox"]}
        else:
            resp["liqpay"] = None
            resp["message"] = ("Замовлення прийнято. Онлайн-оплату (LiqPay) ще не підключено — "
                               "менеджер звʼяжеться для підтвердження.")
        return self._json(200, resp)

    def _confirm_mixed_group(self, conn, res, kids):
        """Колбек LiqPay для ЗМІШАНОГО кошика: один платіж за обидві частини. Сума колбека має дорівнювати СУМІ зафіксованих сум обох дочірніх
        (fail-closed, як і для звичайного). Обидва підтверджуються разом; кожен далі йде СВОЇМ ланцюжком (Toysi / RT)."""
        expected = 0
        for k in kids:
            e = k.get("site_charged_total")
            expected += recompute_total(k["items"]) if e is None else e
        amount = res.get("amount")
        if amount is not None and abs(float(amount) - float(expected)) > 0.01:
            return self._text(400, f"amount mismatch: got {amount}, expected {expected}")
        is_test = res["status"] == "sandbox"
        fresh = []
        for k in kids:
            internal = f"site_{k['order_id']}"
            if mark_payment_confirmed(conn, internal):
                fresh.append(k)
            set_liqpay_payment_id(conn, internal, (res.get("data") or {}).get("payment_id"))
            if is_test:
                conn.execute("UPDATE orders SET status = 'sandbox_test' WHERE internal_order_id = ? AND forwarded_to_toysi_at IS NULL", (internal,))
        conn.commit()
        if fresh and not is_test and any((k.get("status") in (site_order_guard.HOLD_STATUS, "cancelled")) or k.get("cancelled_at") for k in fresh):
            # як у звичайному колбеку: оплачене УТРИМАНЕ/СКАСОВАНЕ замовлення не має виглядати як звичайне надходження (аудит #2716, повторний, п.3)
            _notify(f"🛑 ОПЛАЧЕНО, але змішане замовлення {fresh[0].get('public_number') or fresh[0]['order_id']} ({expected} ₴) УТРИМАНЕ як підозріле або СКАСОВАНЕ: до постачальників НЕ піде. "
                    "Потрібне рішення: справжнє — відпустіть у панелі; фейк/скасоване — повернення коштів LiqPay (Код).")
            return self._text(200, "ok")
        for k in fresh:
            part = "RT" if any(is_rt_id(i["toysi_code"]) for i in k["items"]) else "Toysi"
            ktotal = k.get("site_charged_total")
            ktotal = recompute_total(k["items"]) if ktotal is None else ktotal
            _notify_new_order(k, ktotal, test=is_test, note=f"ЗМІШАНЕ замовлення: посилка {part} (оплата одна, {expected} грн за обидві)" + ((" · " + _test_order_preview(k, ktotal)) if is_test else ""))
        return self._text(200, "ok")

    def _handle_callback(self):
        form = self._read_form()
        data, signature = form.get("data", ""), form.get("signature", "")
        res = liqpay_client.verify_callback(data, signature)
        if not res["valid"]:
            return self._text(400, "invalid signature")
        # захист: sandbox-статус не приймаємо у бойовому режимі
        if res["status"] == "sandbox" and not liqpay_client.LIQPAY_SANDBOX:
            return self._text(400, "sandbox status rejected in production")
        if not res["paid"]:
            if res.get("pending") or res.get("reversed"):
                _alert_liqpay_status(res)
            return self._text(200, f"ok (status={res['status']})")  # не оплачено — просто підтверджуємо прийом
        # валюта: чекаут будується в UAH; інша (або відсутня) = розбіжність, не підтверджуємо (money-safety, як і суму нижче)
        if str(res.get("currency") or "").upper() != liqpay_client.CURRENCY:
            return self._text(400, f"currency mismatch: got {res.get('currency')}, expected {liqpay_client.CURRENCY}")

        internal = f"site_{res['order_id']}"
        try:
            with get_connection() as conn:
                order = get_order(conn, internal)
                if not order:
                    kids = mixed_children_rows(conn, res["order_id"])
                    if kids:
                        return self._confirm_mixed_group(conn, res, kids)
                    return self._text(404, "order not found")
                # звіряємо із зафіксованою при оформленні сумою (стійко до дрейфу цін);
                # фолбек на перерахунок для давніх замовлень без site_charged_total
                expected = order.get("site_charged_total")
                if expected is None:
                    expected = recompute_total(order["items"])
                amount = res.get("amount")
                if amount is not None and abs(float(amount) - float(expected)) > 0.01:
                    # сума не збігається — НЕ підтверджуємо (money-safety), лишаємо для розбору
                    return self._text(400, f"amount mismatch: got {amount}, expected {expected}")
                newly_confirmed = mark_payment_confirmed(conn, internal)  # ідемпотентно; 1 лише при атомарному переході 0→1
                set_liqpay_payment_id(conn, internal, (res.get("data") or {}).get("payment_id"))   # для тексту чека (номер платежу LiqPay)
                is_test = res["status"] == "sandbox"
                if is_test:
                    # ТЕСТОВИЙ платіж (пісочниця): гроші не рухались, тож замовлення НЕ має йти в Toysi й під фіскальний чек (раніше sandbox-оплата підтверджувалась і форвардилась як справжня)
                    conn.execute("UPDATE orders SET status = 'sandbox_test' WHERE internal_order_id = ? AND forwarded_to_toysi_at IS NULL", (internal,))
                conn.commit()
                _held_or_cancelled = (order.get("status") in (site_order_guard.HOLD_STATUS, "cancelled")) or bool(order.get("cancelled_at"))
                if newly_confirmed and _held_or_cancelled and not is_test:
                    _notify(f"🛑 ОПЛАЧЕНО, але замовлення {order.get('public_number') or order['order_id']} ({expected} ₴) {'УТРИМАНЕ як підозріле' if order.get('status') == site_order_guard.HOLD_STATUS else 'СКАСОВАНЕ'}: до Toysi НЕ піде. "
                            "Потрібне рішення: справжнє — відпустіть у панелі; фейк/скасоване — повернення коштів LiqPay (Код).")
                elif newly_confirmed:
                    _notify_new_order(order, expected, test=is_test, note=_test_order_preview(order, expected) if is_test else "")   # перше підтвердження оплати = надходження передоплаченого замовлення
        except Exception as e:
            print(f"[site_order_api] callback помилка: {e}", file=sys.stderr)
            return self._text(500, "internal error")
        return self._text(200, "ok")


def run():
    init_db()  # гарантуємо схему/міграції (site-платформа) на цільовій orders.db
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    mode = "SANDBOX" if liqpay_client.LIQPAY_SANDBOX else "LIVE"
    configured = "ключі є" if liqpay_client.is_configured() else "БЕЗ ключів (заглушка)"
    _mp = liqpay_client.mode_problem()
    print(f"[site_order_api] http://{HOST}:{PORT}  SITE_DIR={SITE_DIR}  LiqPay={mode} ({configured})" + (f"  ⚠️ РОЗБІЖНІСТЬ РЕЖИМУ/КЛЮЧІВ: {_mp}" if _mp else ""))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()


if __name__ == "__main__":
    run()
