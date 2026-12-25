# -*- coding: utf-8 -*-
"""epicentr_orders.py — автоматизація замовлень Епіцентр Маркетплейсу (Merchant API), етапи B–D з EPICENTR_INTEGRATION_PLAN.md. 25.12.2026.

ОДИН прогін (systemd oneshot, таймер кожні 5 хв — ліміт площадки на підтвердження наявності 30 хв / жорсткий 120 хв, далі Епіцентр сам скасовує й БЛОКУЄ компанію:
pravylarobotymarketpleysu.txt:30, statusyzamovlen.txt «Нове») робить по черзі:

  B. ПРИЙОМ (лише читання Епіцентру): list_orders(["new"]) → get_order → convert_epicentr_order → запис у orders.db (platform='epicentr', order_id = uuid, platform_order_number = людський №)
     + Telegram «🛒 Нове замовлення». Працює ЗАВЖДИ (ворота не потрібні): це читання + локальний запис. Збій одного замовлення не валить прогін (як poll_once).
  C. ПІДТВЕРДЖЕННЯ НАЯВНОСТІ: «Нове» → «Підтверджено продавцем» (change_status confirmed_by_merchant) — лише коли (1) автоматика ввімкнена (ворота нижче) і замовлення створене ПІСЛЯ дати воріт,
     (2) нема manual_reason (непідтримуваний перевізник/оплата/адреса/rt-kv позиції/під замовлення), (3) ЖИВИЙ каталог Toysi має усі позиції в потрібній кількості (fail-closed: нема каталогу → не підтверджуємо),
     (4) get_order: statusCode='new' і не скасовано, (5) get_allowed_statuses містить confirmed_by_merchant, (6) після зміни get_order підтверджує статус. Далі order_router.route_pending_orders
     (get_orders_ready_to_forward: epicentr_state ∈ підтверджені) форвардить у Toysi: накладений платіж — одразу; передоплата — коли paymentStatus=hold_set (кошти «заморожені» банком-еквайром, зараховуються
     НАМ на IBAN наступного робочого дня після отримання клієнтом — sposobyoplatytovarivoplatakartkoyunasayti.txt) → mark_payment_confirmed. Перед форвардом order_router._check_epicentr_not_cancelled (fail-closed).
  D. ТТН: коли Toysi (toysi_ttn, НП) або ми (ukrposhta_ttn, Укрпошта) мають ТТН → «Підтверджено продавцем» → «Підтверджено» (confirmed; API приймає ТТН лише в ньому) → PATCH shipment-number → перевірка get_order.
     Далі статуси: скасовано/закрито/повернено на Епіцентрі → локально mark_cancelled + алерт (дропшип: якщо вже в Toysi — скасувати/повернути в Toysi вручну; повернення їдуть Toysi).
  СТОРОЖ: замовлення «Нове»/manual, яке ще не підтверджене, вичікує ≥15/30/60/90 хв → «🟠 Епіцентр …» (проходить сито Telegram, telegram_triage ВИНЯТОК №5).

ВОРОТА (за замовчуванням ВИМКНЕНО = DRY-RUN: нічого не пишеться в Епіцентр; прийом і сторож працюють, рішення «підтвердив би/ТТН поставив би» логуються й потрапляють у сповіщення):
  EPICENTR_ORDERS_AUTO=<ISO-дата/час вмикання без часової зони> у .env VPS (ставить ЛИШЕ власник, як EVA_MIXED_AUTO); автоматика чіпає лише замовлення, створені НЕ раніше цієї дати.
  EPICENTR_AUTOCANCEL_OOS=1 — додатково дозволяє АВТОСКАСУВАННЯ зі статусу «Нове» (комісії нема, order_cancel2.txt) замовлення, чиєї позиції нема в Toysi, коли воно «Нове» ≥ AUTOCANCEL_MIN хв
     (інакше Епіцентр скасує сам і заблокує компанію). Скасування незворотне («Скасовано» не відновлюється) — тому окрема ворота.

НЕ ВЕРИФІКОВАНО без живого API (ВСІ звірено лише зі swagger/довідкою, жодного живого виклику): форма відповідей, settlement/office у /v7, чи приймає сервер reason_code=product_not_available (беремо значення з
OrderCancelReasonCodeEnum), код успіху PATCH ТТН, чи «Підтверджено» без дзвінка покупцю допустиме (довідка просить зателефонувати; поле skipCustomerContact у відповіді не розшифроване). Тому перші живі замовлення — dry-run.
"""
import os
import re
import sys
from datetime import datetime, timedelta

import epicentr_client as ec
import orders_db
from orders_db import (
    get_connection, init_db, insert_order, order_exists, set_epicentr_state, get_epicentr_orders,
    mark_cancelled, mark_payment_confirmed, update_delivery_status,
)
from telegram_notify import notify_new_order, send_telegram_message, send_throttled_alert

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PLATFORM = "epicentr"
GATE_ENV = "EPICENTR_ORDERS_AUTO"
AUTOCANCEL_ENV = "EPICENTR_AUTOCANCEL_OOS"
PREPAID_ENV = "EPICENTR_PREPAID_AUTO"

CONFIRM_TARGET_MIN = 30          # ліміт площадки (робочий час)
CONFIRM_HARD_LIMIT_MIN = 120     # жорсткий: далі нагадування, +60 хв — скасування й блокування компанії
WATCH_STAGES_MIN = (15, 30, 60, 90)   # на яких відмітках сторож шле алерт (раз на відмітку на замовлення)
AUTOCANCEL_MIN = 75              # автоскасування «немає в Toysi» — не раніше (лишає 45 хв буфера до 120)
PAYMENT_WAIT_ALERT_MIN = 200     # оплата карткою «Очікується» до 3 год (довідка) — далі алерт
TTN_MAX_TRIES = 5                # спроб PATCH ТТН на замовлення (далі — людина)
MAX_NEW_PER_RUN = 50             # стеля нових замовлень за прогін (захист від аномалії API)

CARD_PROVIDERS = frozenset({"easypay", "monobank"})        # «Карткою на сайті»: еквайринг на наш IBAN, статус hold_set = кошти заморожені до отримання клієнтом
PAY_HOLD_OK = "hold_set"
PAY_DEAD = frozenset({"payment_canceled", "hold_canceled", "hold_unset"})
# Статуси Епіцентру (OrderStatusCodeEnum). DEAD — замовлення скасоване/відхилене продавцем: виконувати не можна. 'closed'/'completed' — УСПІШНЕ завершення (НЕ «мертве»).
DEAD_STATUSES = frozenset({"canceled", "canceled_by_merchant", "closed_merchant_rejection", "completed_merchant_rejection"})
RETURN_STATUSES = frozenset({"return_requested", "returned"})      # повернення покупцем після отримання (дропшип: посилка їде Toysi) — лише алерт + кінцевий стан
DONE_STATUSES = frozenset({"received", "completed", "closed"})
WINDOW_HOURS = 72                # new/manual старші за це не опитуємо (давно вирішені вручну)
_TTN_RE = re.compile(r"^\d{10,20}$")
SUPPLIER_PREFIXES = ("rt-", "kv-", "kvu-", "dropt-")       # позиції інших постачальників: у Toysi не існують, автоматично не підтверджуємо


# --------------------------------------------------------------------------- ворота / час

def gate_since():
    """None — вимкнено (dry-run); 'INVALID' — задано некоректно (= вимкнено + алерт); інакше ISO-рядок (як eva_mixed_auto.gate_since)."""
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


def live_for(order: dict) -> bool:
    """Чи дозволені записи в Епіцентр для ЦЬОГО замовлення: ворота відкриті і воно створене не раніше дати воріт."""
    since = gate_since()
    if since in (None, "INVALID"):
        return False
    return str(order.get("created_at") or "") >= since


def autocancel_enabled() -> bool:
    return os.environ.get(AUTOCANCEL_ENV, "").strip() == "1"


def prepaid_auto_enabled() -> bool:
    """Окрема ворота на ПЕРЕДОПЛАТУ карткою (рішення власника/бухгалтера, аудит PR #3002 V3): hold_set = кошти ЗАМОРОЖЕНІ банком, а не зараховані (зараховуються після «Завершено»). payment_confirmed=1 запускає форвард у Toysi
    (витрата депозиту) і фіскальний чек order_status_tracker. Без EPICENTR_PREPAID_AUTO=1 передоплата Епіцентру після hold_set лише сповіщає власника й у Toysi НЕ йде."""
    return os.environ.get(PREPAID_ENV, "").strip() == "1"


def _scrub(text) -> str:
    """Прибирає довгі числа (телефони/ТТН/номери) з тексту помилки API перед алертом/записом у БД (відповідь 400 може повторювати дані покупця)."""
    return re.sub(r"\d{7,}", "…", str(text))


def local_naive_iso(raw) -> str | None:
    """createdAt з API (ISO, зазвичай +00:00) → локальний наївний ISO (як datetime.now() у решті конвеєра; watchdog віднімає наївні дати)."""
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt.isoformat(timespec="seconds")


def age_minutes(order: dict, now: datetime) -> float:
    try:
        return (now - datetime.fromisoformat(str(order.get("created_at")))).total_seconds() / 60.0
    except (TypeError, ValueError):
        return 0.0


def _num(order: dict) -> str:
    return str(order.get("platform_order_number") or order.get("order_id") or "?")


def _total(items) -> float:
    return sum(float((i or {}).get("price") or 0) * int((i or {}).get("qty") or 1) for i in (items or []))


def _shipment(detail: dict) -> dict:
    a = (detail or {}).get("address")
    s = a.get("shipment") if isinstance(a, dict) else None
    return s if isinstance(s, dict) else {}


def _alert(key: str, text: str, cooldown_sec: int = 6 * 3600) -> None:
    """Алерт власнику, що не кидає виняток і не спамить (ключ+вікно). Усі тексти — з маркером «🟠 Епіцентр» (проходить сито Telegram)."""
    print(f"[epicentr_orders] {text}", file=sys.stderr)
    try:
        send_throttled_alert(key, text, cooldown_sec=cooldown_sec)
    except Exception as e:  # noqa: BLE001
        print(f"[epicentr_orders] алерт не надіслано: {type(e).__name__}", file=sys.stderr)


# --------------------------------------------------------------------------- політика конвертації (B)

def prepare_order(detail: dict) -> dict:
    """GET /v7-відповідь → запис для orders.db. Поверх epicentr_client.convert_epicentr_order додає політику (прогалини 2–4 плану закрито за довідкою):
      • pay_on_delivery → cod; easypay/monobank → prepaid, payment_confirmed = (paymentStatus == hold_set); ІНШІ способи (pay_on_pickup, invoice, prepayment, кредит, розстрочки, невідомо) → manual;
      • перевізник не nova_poshta/ukrposhta → carrier='other' + manual (сирий slug у manual_reason; orders.db CHECK приймає 'other');
      • позиції rt-/kv-/dropt- (не Toysi) та «під замовлення» → manual;
      • замовлення не «new»/скасоване → manual (convert уже додає причину).
    epicentr_state: 'manual' якщо є причини, інакше 'new'. created_at — локальний наївний ISO."""
    conv = ec.convert_epicentr_order(detail)
    reasons = [conv["manual_reason"]] if conv.get("manual_reason") else []

    if conv["carrier"] not in ("nova_poshta", "ukrposhta"):
        conv["carrier"] = "other"

    pay = conv.get("epicentr_payment") or {}
    provider, pstatus = pay.get("provider"), pay.get("status")
    if provider == "pay_on_delivery":
        conv["payment_method"], conv["payment_confirmed"] = "cod", False
    elif provider in CARD_PROVIDERS:
        conv["payment_method"] = "prepaid"
        conv["payment_confirmed"] = (pstatus == PAY_HOLD_OK) and prepaid_auto_enabled()
    else:
        conv["payment_method"], conv["payment_confirmed"] = "prepaid", False
        reasons.append(f"спосіб оплати {provider!r} не автоматизовано (лише pay_on_delivery і картка easypay/monobank) — вручну")

    codes = [str(i.get("toysi_code") or "").strip().lower() for i in conv["items"]]
    if any(c.startswith(SUPPLIER_PREFIXES) for c in codes):
        reasons.append("є позиції не з Toysi (rt-/kv-/dropt-): автоматично не підтверджуємо")
    if conv.get("has_preorder_items"):
        reasons.append("є позиції «під замовлення»: автоматично не підтверджуємо")

    # --- адреса: Toysi отримує «Місто, Відділення №N» як ВИБІР КЛІЄНТА; без номера/міста замовлення пішло б «адресною доставкою невідомо куди» (клас інциденту EVA 8-081747967) → вручну
    shipment_city = str(((detail.get("settlement") or {}) if isinstance(detail.get("settlement"), dict) else {}).get("title") or "").strip()
    office = detail.get("office") if isinstance(detail.get("office"), dict) else {}
    if conv["carrier"] in ("nova_poshta", "ukrposhta") and not shipment_city:
        reasons.append("населений пункт отримувача не отримано (немає settlement.title) — вручну")
    if conv["carrier"] == "nova_poshta":
        if office.get("type") not in (0, None) or not re.search(r"Відділення №\d{1,6}\b", conv.get("np_branch") or ""):
            reasons.append("НП: немає номера звичайного відділення (поштомат/пункт/невідомо) — вручну")

    # --- сума: накладений платіж і чек рахуються як Σ price×qty (order_router/cod_amount); якщо Епіцентр показує іншу суму (знижка/бонуси/невідомо) — не гадаємо
    try:
        _sub = float(conv.get("epicentr_subtotal"))
        if abs(_sub - _total(conv["items"])) > 0.01:
            reasons.append(f"сума замовлення Епіцентру ({_sub}) ≠ Σ позицій ({_total(conv['items']):.2f}) — вручну")
    except (TypeError, ValueError):
        reasons.append("сума замовлення (subtotal) не отримана — вручну")

    _created = local_naive_iso(conv.get("created_at"))
    if _created is None:
        reasons.append("createdAt не розпізнано — вручну")
    conv["created_at"] = _created or datetime.now().isoformat(timespec="seconds")
    conv["platform_order_number"] = conv.get("epicentr_order_number") or ""
    conv["manual_reason"] = "; ".join(r for r in reasons if r) or None
    conv["epicentr_state"] = "manual" if conv["manual_reason"] else "new"
    return conv


# --------------------------------------------------------------------------- B: прийом

def ingest(conn, now: datetime, stats: dict) -> None:
    summaries = ec.list_orders(["new"])
    fresh = [o for o in summaries if isinstance(o, dict) and o.get("id") and not order_exists(conn, str(o["id"]), PLATFORM)]
    if len(fresh) > MAX_NEW_PER_RUN:
        _alert("epicentr_flood", f"🟠 Епіцентр: у списку «Нових» {len(fresh)} невідомих замовлень за один прогін (стеля {MAX_NEW_PER_RUN}) — беремо перші {MAX_NEW_PER_RUN}, решту наступним прогоном; перевірте кабінет.")
        fresh = fresh[:MAX_NEW_PER_RUN]
    for summary in fresh:
        oid = str(summary["id"])
        try:
            detail = ec.get_order(oid)
            conv = prepare_order(detail)
            if not insert_order(conn, conv):
                continue
            conn.commit()                       # не тримаємо write-lock під час мережі/сповіщення
            stats["ingested"] += 1
            order = orders_db.get_order(conn, f"{PLATFORM}_{oid}")
            print(f"[epicentr_orders] нове замовлення №{conv['platform_order_number']} збережено ({'manual' if conv['epicentr_state']=='manual' else 'new'})")
            _notify_new(order, conv)
        except Exception as e:  # noqa: BLE001 — одне погане замовлення не валить прогін (патерн poll_once)
            stats["errors"] += 1
            _alert(f"epicentr_ingest_fail:{oid}", f"🟠 Епіцентр: замовлення {oid[:8]} НЕ збережено ({type(e).__name__}: {_scrub(e)[:150]}) — прогін продовжено; перевірте в кабінеті, ліміт підтвердження 30 хв.", cooldown_sec=3600)


def _notify_new(order: dict, conv: dict) -> None:
    items = conv.get("items") or []
    deadline = (datetime.fromisoformat(order["created_at"]) + timedelta(minutes=CONFIRM_TARGET_MIN)).strftime("%H:%M")
    if conv["epicentr_state"] == "manual":
        note = f"⚠️ ВРУЧНУ ({str(conv['manual_reason'])[:160]}); підтвердити в кабінеті до {deadline}"
    elif live_for(order):
        note = f"авто: підтвердимо наявність до {deadline}"
    else:
        note = f"DRY-RUN (автоматика вимкнена): підтвердьте наявність у кабінеті до {deadline}"
    notify_new_order("epicentr", conv["platform_order_number"], _total(items), len(items), conv["payment_method"], note=note)


# --------------------------------------------------------------------------- спільні кроки

class Ctx:
    """Контекст прогону: клієнт-функції (підміняються в тестах), каталог Toysi (завантажується ЛІНИВО й раз), поточний час."""

    def __init__(self, now: datetime):
        self.now = now
        self._catalog = None
        self._catalog_loaded = False

    def catalog(self) -> dict:
        if not self._catalog_loaded:
            self._catalog_loaded = True
            try:
                from parser import fetch_toysi_catalog
                self._catalog = fetch_toysi_catalog() or {}
            except Exception as e:  # noqa: BLE001
                print(f"[epicentr_orders] каталог Toysi не завантажено: {type(e).__name__}", file=sys.stderr)
                self._catalog = {}
        return self._catalog


def check_stock(order: dict, catalog: dict) -> tuple:
    import order_router
    return order_router._check_toysi_stock(order, catalog)


def refresh(conn, order: dict):
    """Живий стан із Епіцентру; оновлює epicentr_status/epicentr_pay_status. None — API недоступне (не вирішуємо нічого на сліпо)."""
    try:
        detail = ec.get_order(order["order_id"])
    except ec.EpicentrAPIError as e:
        print(f"[epicentr_orders] {order['internal_order_id']}: статус не отримано ({type(e).__name__})", file=sys.stderr)
        return None
    code = str(detail.get("statusCode") or "").strip()
    pstat = _shipment(detail).get("paymentStatus")
    if code != (order.get("epicentr_status") or "") or pstat != (order.get("epicentr_pay_status") or None):
        set_epicentr_state(conn, order["internal_order_id"], epicentr_status=code, epicentr_pay_status=pstat)
        conn.commit()
    return detail


def is_dead(detail: dict) -> bool:
    return str(detail.get("statusCode") or "").strip() in DEAD_STATUSES or detail.get("cancel") is not None


def handle_return(conn, order: dict, detail: dict, stats: dict) -> None:
    """«Запит на повернення»/«Повернено» (покупець після отримання): локально лише фіксуємо кінцевий стан (delivery_status не чіпаємо — його веде order_status_tracker за НП) і шлемо алерт: посилку приймає Toysi."""
    iid, code = order["internal_order_id"], str(detail.get("statusCode") or "?")
    set_epicentr_state(conn, iid, "closed", epicentr_status=code)
    conn.commit()
    _alert(f"epicentr_return:{iid}:{code}", f"🟠 Епіцентр №{_num(order)}: «{code}» — покупець повертає товар (дропшип: посилка йде Toysi, ТТН {order.get('toysi_ttn') or order.get('ukrposhta_ttn') or '?'}). "
           "Узгодьте повернення з Toysi; гроші покупцю повертає Епіцентр/еквайринг.", cooldown_sec=24 * 3600)


def handle_dead(conn, order: dict, detail: dict, stats: dict) -> None:
    """Замовлення скасовано/закрито/повернено на Епіцентрі: локально mark_cancelled + (якщо вже в Toysi) алерт — скасувати/повернути в Toysi вручну."""
    iid, code = order["internal_order_id"], str(detail.get("statusCode") or "?")
    forwarded = bool(order.get("forwarded_to_toysi_at"))
    mark_cancelled(conn, iid, f"Епіцентр: statusCode={code}")
    set_epicentr_state(conn, iid, "cancelled", epicentr_status=code)
    conn.commit()
    stats["cancelled"] += 1
    if forwarded:
        _alert(f"epicentr_dead:{iid}", f"🟠 Епіцентр №{_num(order)}: замовлення стало «{code}» ПІСЛЯ передачі в Toysi (№{order.get('toysi_order_id') or '?'}"
               f"{', ТТН ' + str(order.get('toysi_ttn')) if order.get('toysi_ttn') else ''}) — скасуйте/зупиніть у Toysi; повернення посилки йде Toysi.", cooldown_sec=24 * 3600)
    else:
        print(f"[epicentr_orders] {iid}: {code} до передачі в Toysi — позначено скасованим")


# --------------------------------------------------------------------------- C: підтвердження наявності

def _cancel_oos(conn, order: dict, shortage: str, stats: dict) -> None:
    body = ec.make_cancel_reason("order.cancel_reason.product_not_available", "product_not_available",
                                 "Товару немає в наявності")
    ec.change_status(order["order_id"], ec.STATUS_CANCELED, reason=body)
    mark_cancelled(conn, order["internal_order_id"], f"Епіцентр: автоскасування (немає в Toysi: {shortage[:150]})")
    set_epicentr_state(conn, order["internal_order_id"], "cancelled", epicentr_status="canceled")
    conn.commit()
    stats["autocancelled"] += 1
    _alert(f"epicentr_autocancel:{order['internal_order_id']}", f"🟠 Епіцентр №{_num(order)}: АВТОСКАСОВАНО зі статусу «Нове» (немає в Toysi: {shortage[:150]}) — комісії нема.", cooldown_sec=24 * 3600)


def shortage_is_certain(order: dict, catalog: dict) -> bool:
    """Автоскасування (незворотне) лише коли КОЖНА нестача — це код, ПРИСУТНІЙ у каталозі Toysi з відомим числовим залишком, меншим за потрібний. Код, якого в каталозі нема (інший артикул?), або залишок невідомий — не підстава скасовувати."""
    found = False
    for item in order.get("items") or []:
        entry = catalog.get(str(item.get("toysi_code") or ""))
        need = int(item.get("qty") or 1)
        if entry is None:
            return False
        stock = entry.get("stock")
        if isinstance(stock, bool) or not isinstance(stock, (int, float)):
            return False
        if stock < need:
            found = True
    return found


def step_confirm(conn, order: dict, ctx: Ctx, stats: dict) -> None:
    """Стан 'new': підтвердити наявність (live) або лише вирішити «підтвердив би» (dry-run). Ніколи не кидає винятку назовні (ловить виклик)."""
    iid = order["internal_order_id"]
    detail = refresh(conn, order)
    if detail is None:
        return
    if is_dead(detail):
        return handle_dead(conn, order, detail, stats)
    if str(detail.get("statusCode") or "") in RETURN_STATUSES:
        return handle_return(conn, order, detail, stats)
    code = str(detail.get("statusCode") or "").strip()
    if code != "new":
        # хтось (власник у кабінеті) уже обробив: у live — підхоплюємо як підтверджене, інакше лише фіксуємо статус
        if code in ("confirmed_by_merchant", "confirmed") and live_for(order):
            set_epicentr_state(conn, iid, code, epicentr_confirmed_at=ctx.now.isoformat(timespec="seconds"), epicentr_error=None)
            conn.commit()
            print(f"[epicentr_orders] {iid}: у кабінеті вже «{code}» — підхоплено")
        return
    pay_status = _shipment(detail).get("paymentStatus")
    if pay_status in PAY_DEAD:
        set_epicentr_state(conn, iid, "manual", epicentr_error=f"оплата {pay_status}: чекаємо рішення Епіцентру/скасування")
        conn.commit()
        _alert(f"epicentr_paydead:{iid}", f"🟠 Епіцентр №{_num(order)}: статус оплати «{pay_status}» — автоматика зупинена; скасуйте/опрацюйте в кабінеті.")
        return

    if not live_for(order) and str(order.get("epicentr_error") or "").startswith("DRY-RUN:"):
        return      # вердикт dry-run уже зафіксовано: не качаємо каталог Toysi (~70 МБ) кожні 5 хв заради того самого
    # --- перевірки наявності (read-only), потім рішення
    catalog = ctx.catalog()
    if not catalog:
        set_epicentr_state(conn, iid, epicentr_error="каталог Toysi недоступний — наявність НЕ підтверджено (fail-closed)")
        conn.commit()
        return
    ok, shortage = check_stock(order, catalog)
    if not ok:
        set_epicentr_state(conn, iid, epicentr_error=f"немає в Toysi: {shortage[:200]}")
        conn.commit()
        _alert(f"epicentr_oos:{iid}", f"🟠 Епіцентр №{_num(order)}: НЕ підтверджую — немає в Toysi ({shortage[:160]}). Скасуйте в кабінеті зі статусу «Нове» (комісії нема; причина «Немає в наявності») "
               f"до {CONFIRM_HARD_LIMIT_MIN} хв, інакше Епіцентр скасує сам і заблокує компанію.", cooldown_sec=3 * 3600)
        if live_for(order) and autocancel_enabled() and age_minutes(order, ctx.now) >= AUTOCANCEL_MIN:
            if shortage_is_certain(order, catalog):
                _cancel_oos(conn, order, shortage, stats)
            else:
                _alert(f"epicentr_oos_uncertain:{iid}", f"🟠 Епіцентр №{_num(order)}: автоскасування НЕ виконано — позиції немає в каталозі Toysi за цим кодом або залишок невідомий (можливо, артикул Епіцентру ≠ код Toysi); скасуйте/підтвердіть вручну.", cooldown_sec=3 * 3600)
        return
    try:
        allowed = ec.get_allowed_statuses(order["order_id"])
    except ec.EpicentrAPIError as e:
        print(f"[epicentr_orders] {iid}: allowed-statuses недоступні ({type(e).__name__})", file=sys.stderr)
        return
    if ec.STATUS_CONFIRMED_BY_MERCHANT not in allowed:
        set_epicentr_state(conn, iid, epicentr_error=f"перехід confirmed_by_merchant недоступний (allowed={allowed})")
        conn.commit()
        _alert(f"epicentr_notallowed:{iid}", f"🟠 Епіцентр №{_num(order)}: перехід у «Підтверджено продавцем» зараз недоступний (доступні: {allowed}) — перевірте в кабінеті.")
        return
    if not live_for(order):
        verdict = "DRY-RUN: наявність Toysi OK, перехід confirmed_by_merchant доступний — підтвердив би"
        if verdict != (order.get("epicentr_error") or ""):
            set_epicentr_state(conn, iid, epicentr_error=verdict)
            conn.commit()
        print(f"[epicentr_orders] {iid}: {verdict}")
        return

    # --- запис у Епіцентр
    ec.change_status(order["order_id"], ec.STATUS_CONFIRMED_BY_MERCHANT)
    after = ec.get_order(order["order_id"])
    new_code = str((after or {}).get("statusCode") or "")
    if new_code in ("confirmed_by_merchant", "confirmed"):
        set_epicentr_state(conn, iid, "confirmed_by_merchant" if new_code == "confirmed_by_merchant" else "confirmed",
                           epicentr_status=new_code, epicentr_confirmed_at=ctx.now.isoformat(timespec="seconds"), epicentr_error=None)
        conn.commit()
        stats["confirmed"] += 1
        print(f"[epicentr_orders] {iid}: наявність підтверджено ({age_minutes(order, ctx.now):.0f} хв після створення)")
    else:
        # swagger: change-status відповідає 202 (можливо асинхронно): статус ще не встиг змінитись. НЕ алертимо одразу — наступний прогін перечитає живий статус і підхопить («у кабінеті вже …»);
        # якщо так і не зміниться — сторож (15/30/60/90 хв) підніме тривогу з цим записом.
        set_epicentr_state(conn, iid, epicentr_error=f"change_status прийнято, але статус {new_code!r} — чекаємо застосування")
        conn.commit()
        print(f"[epicentr_orders] {iid}: після change_status статус {new_code!r} — перевірю наступним прогоном")


# --------------------------------------------------------------------------- оплата / синхронізація / ТТН

def step_payment(conn, order: dict, ctx: Ctx, stats: dict) -> None:
    """Підтверджене, але передоплачене й ще не оплачене: чекаємо hold_set (кошти заморожені еквайром) → mark_payment_confirmed (тоді order_router форвардить)."""
    detail = refresh(conn, order)
    if detail is None:
        return
    if is_dead(detail):
        return handle_dead(conn, order, detail, stats)
    if str(detail.get("statusCode") or "") in RETURN_STATUSES:
        return handle_return(conn, order, detail, stats)
    pstat = _shipment(detail).get("paymentStatus")
    iid = order["internal_order_id"]
    if pstat == PAY_HOLD_OK and not prepaid_auto_enabled():
        _alert(f"epicentr_prepaid_decision:{iid}", f"🟠 Епіцентр №{_num(order)}: передоплата карткою заморожена (hold_set), але автопередачу передоплати в Toysi вимкнено ({PREPAID_ENV}≠1) — потрібне рішення власника/бухгалтера "
               "(гроші зараховуються лише після отримання клієнтом; фіскальний чек і витрата депозиту Toysi). Замовлення чекає.", cooldown_sec=24 * 3600)
    elif pstat == PAY_HOLD_OK:
        if mark_payment_confirmed(conn, iid):
            conn.commit()
            stats["paid"] += 1
            print(f"[epicentr_orders] {iid}: оплата карткою заморожена (hold_set) — передоплату підтверджено")
    elif pstat in PAY_DEAD:
        set_epicentr_state(conn, iid, "manual", epicentr_error=f"оплата {pstat}")
        conn.commit()
        _alert(f"epicentr_paydead:{iid}", f"🟠 Епіцентр №{_num(order)}: оплата «{pstat}» після підтвердження наявності — у Toysi НЕ передаємо; опрацюйте в кабінеті (скасування/зміна способу оплати).")
    elif age_minutes(order, ctx.now) >= PAYMENT_WAIT_ALERT_MIN:
        _alert(f"epicentr_paywait:{iid}", f"🟠 Епіцентр №{_num(order)}: оплата карткою все ще «{pstat}» через {age_minutes(order, ctx.now):.0f} хв (довідка: до 3 год) — у Toysi не передано.", cooldown_sec=12 * 3600)


def _ttn_for(order: dict) -> str:
    raw = order.get("ukrposhta_ttn") if order.get("carrier") == "ukrposhta" else order.get("toysi_ttn")
    return str(raw or "").strip()


def step_ttn(conn, order: dict, ctx: Ctx, stats: dict) -> None:
    """Передано в Toysi і є ТТН: «Підтверджено» → PATCH ТТН → перевірка. Лише live; dry-run лише фіксує «поставив би»."""
    iid = order["internal_order_id"]
    ttn = _ttn_for(order)
    if not ttn or order.get("carrier") not in ec.SHIPMENT_NUMBER_CARRIERS:
        return
    if not _TTN_RE.match(ttn):
        set_epicentr_state(conn, iid, epicentr_error=f"ТТН {ttn[:30]!r} має неочікуваний формат — не передаю")
        conn.commit()
        return
    if not live_for(order):
        print(f"[epicentr_orders] {iid}: DRY-RUN — поставив би ТТН {ttn} (confirmed → shipment-number)")
        return
    detail = refresh(conn, order)
    if detail is None:
        return
    if is_dead(detail):
        return handle_dead(conn, order, detail, stats)
    if str(detail.get("statusCode") or "") in RETURN_STATUSES:
        return handle_return(conn, order, detail, stats)
    code = str(detail.get("statusCode") or "")
    cur = str(_shipment(detail).get("number") or "").strip()
    _pushed = str(order.get("epicentr_ttn_pushed_at") or "")
    if (not cur and _pushed and int(order.get("epicentr_ttn_tries") or 0) >= 1
            and (ctx.now - datetime.fromisoformat(_pushed)).total_seconds() < 15 * 60):
        return      # PATCH уже прийнято (202), номер ще не відобразився — чекаємо до 15 хв, не дублюємо запит
    if cur == ttn:
        set_epicentr_state(conn, iid, "ttn_set", epicentr_ttn_pushed_at=ctx.now.isoformat(timespec="seconds"), epicentr_error=None)
        conn.commit()
        return
    if cur:
        set_epicentr_state(conn, iid, "manual", epicentr_error=f"на Епіцентрі вже інша ТТН ({cur[:20]}); потрібне DELETE — вручну")
        conn.commit()
        _alert(f"epicentr_ttn_conflict:{iid}", f"🟠 Епіцентр №{_num(order)}: на замовленні вже інша ТТН ({cur[:20]}), у нас {ttn} — автоматично не міняю (потрібно видалити стару в кабінеті).")
        return
    if int(order.get("epicentr_ttn_tries") or 0) >= TTN_MAX_TRIES:
        # ліміт спроб вичерпано, а номер так і не застосовано (перевірку cur == ttn вище вже пройдено) — не мовчимо
        set_epicentr_state(conn, iid, "manual", epicentr_error=f"ТТН не застосована після {TTN_MAX_TRIES} спроб")
        conn.commit()
        _alert(f"epicentr_ttn_exhausted:{iid}", f"🟠 Епіцентр №{_num(order)}: ТТН {ttn} не застосувалась після {TTN_MAX_TRIES} спроб (запити приймаються, номера на замовленні нема) — внесіть вручну в кабінеті. "
               "Часта причина — телефон отримувача в ТТН ≠ телефон замовлення.", cooldown_sec=24 * 3600)
        return
    tries = int(order.get("epicentr_ttn_tries") or 0) + 1
    try:
        if code == "confirmed_by_merchant":
            if ec.STATUS_CONFIRMED not in ec.get_allowed_statuses(order["order_id"]):
                raise ec.EpicentrAPIError("перехід у «Підтверджено» недоступний (оплата очікується/скасована?)")
            ec.change_status(order["order_id"], ec.STATUS_CONFIRMED)
            set_epicentr_state(conn, iid, "confirmed", epicentr_status="confirmed")
            conn.commit()
        elif code != "confirmed":
            raise ec.EpicentrAPIError(f"статус {code!r}: ТТН приймається лише в «Підтверджено»")
        ec.set_shipment_number(order["order_id"], ttn)
        after = ec.get_order(order["order_id"])
        if str(_shipment(after).get("number") or "").strip() != ttn:
            # PATCH прийнято (2xx), але номер ще не видно (202 = асинхронно?): фіксуємо спробу й момент, наступні прогони перевірять (до 15 хв), потім повторять
            set_epicentr_state(conn, iid, epicentr_ttn_tries=tries, epicentr_ttn_pushed_at=ctx.now.isoformat(timespec="seconds"), epicentr_error="ТТН відправлено, чекаємо застосування")
            conn.commit()
            return
    except ec.EpicentrAPIError as e:
        set_epicentr_state(conn, iid, epicentr_ttn_tries=tries, epicentr_error=f"ТТН: {_scrub(e)[:200]}")
        conn.commit()
        stats["errors"] += 1
        _alert(f"epicentr_ttn_fail:{iid}:{tries}", f"🟠 Епіцентр №{_num(order)}: ТТН {ttn} не записалась (спроба {tries}/{TTN_MAX_TRIES}): {_scrub(e)[:200]}. "
               "Часта причина — телефон отримувача в ТТН ≠ телефон замовлення.", cooldown_sec=24 * 3600)
        return
    set_epicentr_state(conn, iid, "ttn_set", epicentr_ttn_tries=tries, epicentr_ttn_pushed_at=ctx.now.isoformat(timespec="seconds"), epicentr_error=None)
    conn.commit()
    stats["ttn"] += 1
    print(f"[epicentr_orders] {iid}: ТТН {ttn} записано на Епіцентр")


def step_sync(conn, order: dict, ctx: Ctx, stats: dict) -> None:
    """Підтверджені/з ТТН: підхопити скасування/завершення з Епіцентру."""
    detail = refresh(conn, order)
    if detail is None:
        return
    if is_dead(detail):
        return handle_dead(conn, order, detail, stats)
    if str(detail.get("statusCode") or "") in RETURN_STATUSES:
        return handle_return(conn, order, detail, stats)
    code = str(detail.get("statusCode") or "")
    if code in DONE_STATUSES:
        set_epicentr_state(conn, order["internal_order_id"], "closed", epicentr_status=code)
        conn.commit()


# --------------------------------------------------------------------------- сторож

def step_watchdog(order: dict, ctx: Ctx) -> None:
    """Не підтверджене «Нове»/manual: алерти на відмітках 15/30/60/90 хв (раз на відмітку). Живий статус уже звірено (refresh) — сюди лише те, що ще «new» на Епіцентрі."""
    age = age_minutes(order, ctx.now)
    stage = max((s for s in WATCH_STAGES_MIN if age >= s), default=None)
    if stage is None:
        return
    mode = ("авто (але підтвердження не вдалось)" if live_for(order) and order.get("epicentr_state") == "new" else
            "ВРУЧНУ" if order.get("epicentr_state") == "manual" else "DRY-RUN")
    hint = str(order.get("epicentr_error") or order.get("cancel_reason") or "")[:200]
    left = CONFIRM_HARD_LIMIT_MIN - int(age)
    _alert(f"epicentr_unconfirmed:{order['internal_order_id']}:{stage}",
           f"🟠 Епіцентр №{_num(order)}: НЕ підтверджено вже {int(age)} хв (ціль {CONFIRM_TARGET_MIN}, жорсткий ліміт {CONFIRM_HARD_LIMIT_MIN}; лишилось ~{max(left, 0)} хв — далі Епіцентр скасує й заблокує компанію). "
           f"Режим: {mode}. {hint}", cooldown_sec=24 * 3600)


# --------------------------------------------------------------------------- прогін

def run_once(now: datetime | None = None) -> dict:
    now = now or datetime.now()
    stats = {"ingested": 0, "confirmed": 0, "paid": 0, "ttn": 0, "cancelled": 0, "autocancelled": 0, "errors": 0}
    init_db()
    ctx = Ctx(now)
    since = gate_since()
    if since == "INVALID":
        _alert("epicentr_gate_invalid", f"🟠 Епіцентр: {GATE_ENV} задано некоректно (потрібен ISO без часової зони, напр. 2026-12-26T09:00) — працюю як DRY-RUN.", cooldown_sec=24 * 3600)
    with get_connection() as conn:
        try:
            ingest(conn, now, stats)
        except ec.EpicentrAuthError as e:
            _alert("epicentr_auth", f"🟠 Епіцентр: API відхиляє токен ({type(e).__name__}) — замовлення НЕ читаються, ліміт підтвердження 30 хв! Перевірте EPICENTR_API_TOKEN у .env VPS.", cooldown_sec=3 * 3600)
            stats["errors"] += 1
            return stats
        except ec.EpicentrAPIError as e:
            _alert("epicentr_api_down", f"🟠 Епіцентр: список замовлень не отримано ({str(e)[:160]}) — повторю за 5 хв.", cooldown_sec=3 * 3600)
            stats["errors"] += 1

        window = (now - timedelta(hours=WINDOW_HOURS)).isoformat(timespec="seconds")
        for o in get_epicentr_orders(conn, ("new", "manual")):
            if str(o.get("created_at") or "") < window:
                continue
            _guard(step_confirm if o.get("epicentr_state") == "new" else step_manual_poll, conn, o, ctx, stats)
            fresh = orders_db.get_order(conn, o["internal_order_id"])
            # сторож лише для того, що на Епіцентрі ще «Нове» (або статус невідомий): якщо власник уже підтвердив/скасував у кабінеті — замовкаємо
            if fresh and fresh.get("epicentr_state") in ("new", "manual") and (fresh.get("epicentr_status") in ("", None, "new")):
                step_watchdog(fresh, ctx)
        for o in get_epicentr_orders(conn, ("confirmed_by_merchant", "confirmed")):
            if o["payment_method"] == "prepaid" and not o["payment_confirmed"]:
                _guard(step_payment, conn, o, ctx, stats)
            elif o.get("forwarded_to_toysi_at"):
                _guard(step_ttn, conn, o, ctx, stats)
                fresh = orders_db.get_order(conn, o["internal_order_id"])
                if fresh and fresh.get("epicentr_state") in ("confirmed_by_merchant", "confirmed"):
                    _guard(step_sync, conn, fresh, ctx, stats)
            else:
                _guard(step_sync, conn, o, ctx, stats)
        for o in get_epicentr_orders(conn, ("ttn_set",)):
            _guard(step_sync, conn, o, ctx, stats)
    print(f"[epicentr_orders] прогін: {stats}")
    return stats


def step_manual_poll(conn, order: dict, ctx: Ctx, stats: dict) -> None:
    """manual: лише живий статус (власник міг обробити сам → сторож замовкне; скасовано → mark_cancelled). Нічого не пишемо в Епіцентр."""
    detail = refresh(conn, order)
    if detail is not None and is_dead(detail):
        handle_dead(conn, order, detail, stats)
    elif detail is not None and str(detail.get("statusCode") or "") in RETURN_STATUSES:
        handle_return(conn, order, detail, stats)


def _guard(fn, conn, order, ctx, stats) -> None:
    """Ізоляція: збій одного замовлення/кроку → лог + алерт (раз на год), прогін триває."""
    try:
        fn(conn, order, ctx, stats)
    except ec.EpicentrAuthError:
        raise
    except Exception as e:  # noqa: BLE001
        stats["errors"] += 1
        _alert(f"epicentr_step_fail:{order.get('internal_order_id')}", f"🟠 Епіцентр №{_num(order)}: крок {fn.__name__} впав ({type(e).__name__}: {str(e)[:150]}) — прогін продовжено.", cooldown_sec=3600)


def main() -> int:
    try:
        stats = run_once()
    except ec.EpicentrAuthError:
        return 1
    return 1 if stats.get("errors") else 0


if __name__ == "__main__":
    sys.exit(main())
