"""
epicentr_client.py — клієнт Merchant API Епіцентр Маркетплейсу (ПІДГОТОВКА, не підключено).

СТАН (12.12.2026): модуль НЕ підключений до пайплайну (orders_watcher / order_router /
order_status_tracker / systemd / Windows-задачі його не імпортують) і ЖИВО НЕ ПЕРЕВІРЕНИЙ:
токена ще нема, пісочниці в Епіцентру немає (supportm: «robotazapi»). Усе нижче зібрано
за swagger.yaml (Merchant API v1.0.0) та сторінками бази знань; кожне місце, де swagger
мовчить, названо в docstring відповідної функції й у EPICENTR_INTEGRATION_PLAN.md.

Першоджерела (збережені дослівно): PlutusToys_avtonomiya/технічні_вимоги_маркетплейсів/
_першоджерела_2026-12-07/epicentr_supportm/ (swagger.yaml, robotazapi.txt,
zmina_statusu_zamovlennia____.txt, dodavannia_zmina_ta_vydalennia________.txt,
robota-z-endpointamy-api-onovlennia-tsin-ta-naiavnosti.txt, order_cancel2.txt).

Автентифікація: заголовок `Authorization: Bearer <токен>`; токен створює Адміністратор
компанії в кабінеті (Налаштування → Налаштування компанії → API), строку дії немає.
Токен береться ЛИШЕ з env EPICENTR_API_TOKEN (.env підхоплює load_dotenv, як в інших
клієнтах); він НІКОЛИ не друкується й не потрапляє в тексти помилок (див. _redact).
Базова адреса — env EPICENTR_API_BASE, дефолт https://merchant-api.epicentrm.com.ua
(у swagger.yaml базової адреси нема — з довідки supportm). Лише https.

Усі HTTP-запити йдуть через ОДНУ функцію `_request` (тести підмінюють тільки її або
`requests.request`). У ній: таймаут, ретраї (мережа/5xx/429), повага до ліміту
120 запитів / 120 с (клієнтський ковзний вікно + Retry-After), 401/403 — окрема помилка
без ретраїв.
"""
import json
import os
import re
import time
from collections import deque
from decimal import Decimal, InvalidOperation

import requests

try:  # як у решти клієнтів репо; відсутність dotenv не повинна валити імпорт
    from dotenv import load_dotenv
    load_dotenv()
except Exception:  # pragma: no cover
    pass

DEFAULT_BASE_URL = "https://merchant-api.epicentrm.com.ua"
REQUEST_TIMEOUT = 30            # секунд, на кожну спробу

# Ретраї: усього MAX_ATTEMPTS спроб (1 + 3 повтори) на мережу / 5xx / 429.
MAX_ATTEMPTS = 4
BACKOFF_BASE = 1.0              # с; 1, 2, 4 ...
BACKOFF_MAX = 30.0
RETRY_AFTER_MAX = 120.0         # стеля для Retry-After (вікно ліміту = 120 с)

# Ліміт API: не більше 120 запитів за 120 с (robota-z-endpointamy-api-...txt). Беремо 110 —
# запас на ручні запити з кабінету/інші процеси. Лічильник ЛИШЕ в межах процесу.
RATE_LIMIT_REQUESTS = 110
RATE_LIMIT_WINDOW = 120.0

# POST /v1/offers: 1..1000 позицій (swagger maxItems 1000; у таблиці помилок довідки
# помилково «більше 200» — суперечність довідки зі swagger, береться swagger).
OFFERS_BATCH_MAX = 1000

# Захист від зациклення курсорної пагінації (див. rozetka_client._MAX_ORDER_PAGES).
_MAX_ORDER_PAGES = 50
DEFAULT_PAGE_LIMIT = 25         # swagger: parameters.limit default 25

# swagger: BatchOfferUpdateItemInputModel.availability
AVAILABILITY_IN_STOCK = "in_stock"
AVAILABILITY_UNDER_THE_ORDER = "under_the_order"
AVAILABILITY_NOT_AVAILABLE = "not_available"
AVAILABILITY_VALUES = frozenset({AVAILABILITY_IN_STOCK, AVAILABILITY_UNDER_THE_ORDER,
                                 AVAILABILITY_NOT_AVAILABLE})

# swagger: schemas.OrderStatus (шлях change-status/to/{orderStatus}). УВАГА: у відповідях
# (OrderStatusCodeEnum) є ще `received`, у шляху зміни статусу його НЕМАЄ.
STATUS_NEW = "new"
STATUS_CONFIRMED_BY_MERCHANT = "confirmed_by_merchant"   # Підтверджено продавцем
STATUS_CONFIRMED = "confirmed"                           # Підтверджений
STATUS_SENT = "sent"                                     # Відправлено
STATUS_DELIVERED = "delivered"                           # Готовий до видачі
STATUS_COMPLETED = "completed"
STATUS_CLOSED = "closed"
STATUS_CANCELED = "canceled"                             # Скасовано
STATUS_RETURNED = "returned"
STATUS_RETURN_REQUESTED = "return_requested"
STATUS_CANCELED_BY_MERCHANT = "canceled_by_merchant"     # лише перегляд (order_cancel2.txt)
STATUS_COMPLETED_MERCHANT_REJECTION = "completed_merchant_rejection"
STATUS_CLOSED_MERCHANT_REJECTION = "closed_merchant_rejection"
ORDER_STATUSES = frozenset({
    STATUS_NEW, STATUS_CONFIRMED_BY_MERCHANT, STATUS_CONFIRMED, STATUS_SENT, STATUS_DELIVERED,
    STATUS_COMPLETED, STATUS_CLOSED, STATUS_CANCELED, STATUS_RETURNED, STATUS_RETURN_REQUESTED,
    STATUS_CANCELED_BY_MERCHANT, STATUS_COMPLETED_MERCHANT_REJECTION,
    STATUS_CLOSED_MERCHANT_REJECTION,
})
# Довідка (zmina_statusu_zamovlennia____.txt): «Відправлено» вручну НЕ ставиться — його
# виставляє система за трекінгом ТТН; order_cancel2.txt: «Скасовано продавцем» — лише
# перегляд. Клієнт відмовляється їх слати (дзеркало eva_orders_client: 5/7 read-only).
STATUSES_NOT_SETTABLE = frozenset({STATUS_SENT, STATUS_CANCELED_BY_MERCHANT})
# Скасування потребує причини (OrderCancelWriteModel: required reason_code + translationKey).
STATUSES_NEED_REASON = frozenset({STATUS_CANCELED})

# swagger: OrderCancelWriteModel.translationKey (повний enum, 40 значень).
CANCEL_TRANSLATION_KEYS = frozenset({
    "order.cancel_reason.order_not_actual",
    "order.cancel_reason.product_not_available",
    "order.cancel_reason.price_differs",
    "order.cancel_reason.delivery_not_available",
    "order.cancel_reason.customer_refused_at_office",
    "order.cancel_reason.product_not_available_from_seller",
    "order.customer_cancel_reason.customer_failed_to_contact",
    "order.customer_cancel_reason.customer_failed_to_contact_merchant",
    "order.customer_cancel_reason.customer_price_obsoleted",
    "order.customer_cancel_reason.customer_found_cheaper",
    "order.customer_cancel_reason.customer_shop_pickup_preferred_delivery_price_too_high",
    "order.customer_cancel_reason.customer_delivery_speed_too_slow",
    "order.customer_cancel_reason.customer_delivery_type_is_not_suitable",
    "order.customer_cancel_reason.customer_product_characteristics_are_not_suitable",
    "order.customer_cancel_reason.customer_several_packages_delivery_payment_is_not_suitable",
    "order.customer_cancel_reason.customer_credit_card_payment_is_preferred",
    "order.customer_cancel_reason.customer_get_loan_is_preferred_payment_type",
    "order.customer_cancel_reason.customer_account_payment_with_vat_is_preferred",
    "order.customer_cancel_reason.customer_account_payment_without_vat_is_preferred",
    "order.customer_cancel_reason.customer_order_duplicate",
    "order.customer_cancel_reason.customer_epic_warranty_is_preferred",
    "order.customer_cancel_reason.customer_changed_mind",
    "order.customer_cancel_reason.customer_canceled_at_delivery_office",
    "order.customer_cancel_reason.customer_no_payment",
    "order.customer_cancel_reason.customer_prepayment_required",
    "order.customer_cancel_reason.customer_long_cc_confirmation",
    "order.customer_cancel_reason.customer_long_merchant_confirmation",
    "order.customer_cancel_reason.customer_dissatisfied_with_the_shipping_cost",
    "order.customer_cancel_reason.customer_test",
    "order.customer_cancel_reason.customer_bought_elsewhere_as_a_gift",
    "order.customer_cancel_reason.customer_not_timely_confirmation_of_the_availability_of_goods",
    "order.customer_cancel_reason.customer_requires_advance_payment_which_is_not_indicated_on_the_website",
    "order.merchant_cancel_reason.merchant_product_is_not_available",
    "order.merchant_cancel_reason.merchant_price_obsoleted",
    "order.merchant_cancel_reason.merchant_product_is_defective",
    "order.customer_cancel_reason.customer_wanted_to_check_product",
    "order.customer_cancel_reason.customer_shop_pickup_preferred_delivery_speed_too_slow",
    "order.customer_cancel_reason.customer_other_reason",
    "order.customer_cancel_reason.customer_not_completed_within_the_specified_time",
    "order.customer_cancel_reason.customer_too_late_contact",
})

# Перевізники, для яких PATCH shipment-number дозволений (dodavannia_zmina_...txt).
SHIPMENT_NUMBER_CARRIERS = ("nova_poshta", "ukrposhta")


class EpicentrAPIError(Exception):
    """Запит до Merchant API Епіцентру не вдався (мережа, не-JSON, HTTP 4xx/5xx, відсутній
    токен). `status` — HTTP-код, якщо був. Текст ніколи не містить токена."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class EpicentrAuthError(EpicentrAPIError):
    """HTTP 401/403 — токен відсутній/недійсний/без прав. НЕ ретраїться."""


class EpicentrNotFoundError(EpicentrAPIError):
    """HTTP 404 (напр. requestId старший за 14 діб або чужий, orderId не знайдено)."""


class EpicentrValidationError(ValueError):
    """Вхідні дані не пройшли локальну валідацію ДО відправлення (запит не йшов)."""


# --------------------------------------------------------------------------- токен/URL

def _get_token() -> str:
    token = (os.environ.get("EPICENTR_API_TOKEN") or "").strip()
    if not token:
        raise EpicentrAPIError(
            "EPICENTR_API_TOKEN не задано (env/.env). Токен створює Адміністратор у кабінеті "
            "Епіцентру: Налаштування → Налаштування компанії → API."
        )
    if re.search(r"\s", token):
        # Значення з пробілом/переносом у заголовку — це або помилка вставки, або ін'єкція
        # заголовка. Значення в текст помилки НЕ потрапляє.
        raise EpicentrAPIError("EPICENTR_API_TOKEN містить пробіли або переноси рядків — перевір .env")
    return token


def _base_url() -> str:
    base = (os.environ.get("EPICENTR_API_BASE") or DEFAULT_BASE_URL).strip().rstrip("/")
    if not base.lower().startswith("https://"):
        raise EpicentrAPIError("EPICENTR_API_BASE має починатися з https:// (токен не шлемо відкритим каналом)")
    return base


def _redact(text) -> str:
    """Прибирає токен (і будь-який `Bearer ...`) з тексту, що піде у помилку/лог."""
    out = str(text)
    token = (os.environ.get("EPICENTR_API_TOKEN") or "").strip()
    if token:
        out = out.replace(token, "***")
    return re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", out)


# --------------------------------------------------------------------------- ліміт запитів

_sleep = time.sleep            # підміняється в тестах
_monotonic = time.monotonic    # підміняється в тестах
_request_times = deque()       # монотонні позначки останніх запитів (лише цей процес)


def _throttle() -> None:
    """Не даємо перевищити RATE_LIMIT_REQUESTS за RATE_LIMIT_WINDOW с (ковзне вікно)."""
    while True:
        now = _monotonic()
        while _request_times and now - _request_times[0] >= RATE_LIMIT_WINDOW:
            _request_times.popleft()
        if len(_request_times) < RATE_LIMIT_REQUESTS:
            _request_times.append(now)
            return
        _sleep(max(RATE_LIMIT_WINDOW - (now - _request_times[0]), 0.0) + 0.05)


def _retry_delay(attempt: int, response=None) -> float:
    """Пауза перед повтором. Для 429 поважаємо Retry-After (секунди), інакше експонента."""
    if response is not None and response.status_code == 429:
        raw = (getattr(response, "headers", None) or {}).get("Retry-After")
        try:
            if raw is not None:
                return min(max(float(raw), 0.0), RETRY_AFTER_MAX)
        except (TypeError, ValueError):
            pass
    return min(BACKOFF_BASE * (2 ** attempt), BACKOFF_MAX)


# --------------------------------------------------------------------------- єдина точка HTTP

def _request(method: str, path: str, *, params=None, json_body=None, headers=None):
    """Єдина точка HTTP-викликів. Повертає розпарсений JSON (dict/list) або None для порожнього
    тіла (202/204). Помилки: EpicentrAuthError (401/403, без ретраю), EpicentrNotFoundError
    (404), EpicentrAPIError (решта 4xx; 5xx/429/мережа — після MAX_ATTEMPTS спроб).

    Ретрай POST/PATCH на 5xx/мережі безпечний для наших викликів: /v1/offers ідемпотентний 30 хв
    (swagger), change-status/shipment-number повторно дають 4xx, а не подвійну дію."""
    token = _get_token()
    url = f"{_base_url()}{path}"
    req_headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    if json_body is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    label = f"{method} {path}"

    last_problem = ""
    for attempt in range(MAX_ATTEMPTS):
        _throttle()
        response = None
        try:
            response = requests.request(
                method, url, headers=req_headers, params=params,
                data=(json.dumps(json_body) if json_body is not None else None),
                timeout=REQUEST_TIMEOUT,
            )
        except requests.exceptions.RequestException as e:
            last_problem = f"помилка з'єднання: {_redact(e)[:200]}"
        else:
            status = response.status_code
            if status in (401, 403):
                raise EpicentrAuthError(
                    f"{label}: HTTP {status} — токен недійсний або без прав ({_redact(response.text)[:200]})",
                    status=status)
            if status == 404:
                raise EpicentrNotFoundError(f"{label}: HTTP 404 — {_redact(response.text)[:300]}", status=404)
            if status == 429 or status >= 500:
                last_problem = f"HTTP {status} — {_redact(response.text)[:200]}"
            elif status >= 400:
                raise EpicentrAPIError(f"{label}: HTTP {status} — {_redact(response.text)[:500]}", status=status)
            else:
                if not response.content:
                    return None
                try:
                    return response.json()
                except ValueError:
                    raise EpicentrAPIError(
                        f"{label}: HTTP {status}, відповідь не JSON: {_redact(response.text)[:200]}", status=status)
        if attempt < MAX_ATTEMPTS - 1:
            _sleep(_retry_delay(attempt, response))
    code = getattr(response, "status_code", None)
    raise EpicentrAPIError(f"{label}: не вдалося за {MAX_ATTEMPTS} спроб ({last_problem})", status=code)


# --------------------------------------------------------------------------- утиліти

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _path_id(value, what: str = "id") -> str:
    """Ідентифікатор для підстановки в шлях (uuid замовлення / requestId): лише безпечні символи."""
    s = str(value if value is not None else "").strip()
    if not _ID_RE.match(s):
        raise EpicentrValidationError(f"некоректний {what}: {s[:40]!r}")
    return s


def _decimal_price(value, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise EpicentrValidationError(f"{field}: має бути число, отримано {value!r}")
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        raise EpicentrValidationError(f"{field}: не число: {value!r}")
    if not d.is_finite():
        raise EpicentrValidationError(f"{field}: не скінченне число: {value!r}")
    if d <= 0:
        raise EpicentrValidationError(f"{field}: має бути більше нуля, отримано {value!r}")
    if d.normalize().as_tuple().exponent < -2:
        raise EpicentrValidationError(
            f"{field}: більше 2 знаків після коми ({value!r}) — округли до копійок перед відправкою")
    return d


def _chunks(seq, size):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


# --------------------------------------------------------------------------- ціни/наявність

def validate_offer_item(item: dict) -> dict:
    """Валідує одну позицію POST /v1/offers за swagger (BatchOfferUpdateItemInputModel) і правилами
    довідки; повертає НОВИЙ чистий dict для тіла запиту. Кидає EpicentrValidationError.

    Вхід (форма API): {"sku": "...", "productId": 123, "availability": "in_stock",
    "prices": {"price": 1299.99, "oldPrice": 1499.99}}.
    Правила: потрібен productId (int ≥1) або sku (непорожній рядок; має збігатися з «Артикул»);
    потрібна availability і/або prices.price; price > 0, ≤2 знаків після коми; oldPrice лише
    разом з price і строго > price; `oldPrice: None` відкидається (поведінку «очистити стару
    ціну» swagger не описує — НЕ верифіковано)."""
    if not isinstance(item, dict):
        raise EpicentrValidationError(f"позиція має бути об'єктом, отримано {type(item).__name__}")
    out = {}
    pid = item.get("productId")
    sku = item.get("sku")
    if pid is not None:
        if isinstance(pid, bool) or not isinstance(pid, int) or pid < 1:
            raise EpicentrValidationError(f"productId: має бути ціле ≥1, отримано {pid!r}")
        out["productId"] = pid
    if sku is not None:
        if not isinstance(sku, str) or not sku.strip():
            raise EpicentrValidationError(f"sku: має бути непорожній рядок, отримано {sku!r}")
        out["sku"] = sku  # без strip: має ПОВНІСТЮ збігатися з «Артикул»
    if not out:
        raise EpicentrValidationError("потрібен productId або sku")
    avail = item.get("availability")
    if avail is not None:
        if avail not in AVAILABILITY_VALUES:
            raise EpicentrValidationError(f"availability: {avail!r} не з {sorted(AVAILABILITY_VALUES)}")
        out["availability"] = avail
    prices = item.get("prices")
    if prices is not None:
        if not isinstance(prices, dict) or not prices:
            raise EpicentrValidationError("prices: має бути непорожній об'єкт (порожній — помилка всього запиту)")
        if "price" not in prices or prices.get("price") is None:
            raise EpicentrValidationError("prices.price: обов'язкова (oldPrice без price не приймається)")
        price = _decimal_price(prices["price"], "prices.price")
        out_prices = {"price": float(price)}
        old = prices.get("oldPrice")
        if old is not None:
            old_d = _decimal_price(old, "prices.oldPrice")
            if old_d <= price:
                raise EpicentrValidationError(
                    f"prices.oldPrice ({old}) має бути строго більшою за price ({prices['price']})")
            out_prices["oldPrice"] = float(old_d)
        out["prices"] = out_prices
    if "availability" not in out and "prices" not in out:
        raise EpicentrValidationError("потрібні availability і/або prices.price")
    return out


def push_offers_full(items) -> list:
    """Те саме, що push_offers, але повертає повні відповіді (BatchOfferUpdateModel: total, items з
    status enqueued/skipped/forbidden, requestId) — по одній на пачку. Усі позиції валідуються
    ДО першого запиту (або всі пішли, або жодна). Якщо пачка N впала — EpicentrAPIError з
    атрибутом `partial_request_ids` (вже прийняті пачки)."""
    items = list(items or [])
    if not items:
        raise EpicentrValidationError("порожній список позицій")
    clean = []
    for idx, it in enumerate(items):
        try:
            clean.append(validate_offer_item(it))
        except EpicentrValidationError as e:
            raise EpicentrValidationError(f"позиція #{idx}: {e}") from None
    responses = []
    for chunk in _chunks(clean, OFFERS_BATCH_MAX):
        try:
            resp = _request("POST", "/v1/offers", json_body={"items": chunk})
            if not isinstance(resp, dict) or not resp.get("requestId"):
                raise EpicentrAPIError("POST /v1/offers: у відповіді немає requestId")
        except EpicentrAPIError as e:
            e.partial_request_ids = [r["requestId"] for r in responses]
            raise
        responses.append(resp)
    return responses


def push_offers(items) -> list:
    """POST /v1/offers: оновлення цін/наявності пачками ≤1000. Повертає список requestId (по
    одному на пачку, у порядку відправлення). Асинхронно: результат — get_offers_update_result.
    Ліміт 120 запитів/120 с; ідентичний запит ідемпотентний 30 хв (swagger). Оновлення ціни
    відхиляється для товару в акції (batch_update.price.product_in_promotion) — це видно лише
    в результаті по requestId, не в HTTP-коді. Передавай ТІЛЬКИ змінені позиції."""
    return [r["requestId"] for r in push_offers_full(items)]


def get_offers_update_result(request_id) -> dict:
    """GET /v1/offers/update-results/{requestId} — статуси позицій (enqueued/processed/skipped/
    forbidden). Доступно 14 діб; після цього/для чужого — 404 (EpicentrNotFoundError)."""
    return _request("GET", f"/v1/offers/update-results/{_path_id(request_id, 'requestId')}") or {}


# --------------------------------------------------------------------------- замовлення

_FILTER_MAP = {
    "created_from": "filter[createdAt][from]",
    "created_to": "filter[createdAt][to]",
    "updated_from": "filter[updatedAt][from]",
    "updated_to": "filter[updatedAt][to]",
    "number": "filter[number]",
    "external_id": "filter[externalId]",
    "phone": "filter[phone]",
    "payment_provider": "filter[paymentProvider]",
    "payment_status": "filter[paymentStatus]",
    "shipment_provider": "filter[shipmentProvider]",
    "has_pre_order_items": "filter[hasPreOrderItems]",
    "search": "filter[search]",
}


def list_orders(status_codes=None, *, sort=None, limit: int = DEFAULT_PAGE_LIMIT,
                max_pages: int = _MAX_ORDER_PAGES, **filters) -> list:
    """GET /v4/oms/orders — усі замовлення за фільтром з курсорною пагінацією. Повертає список
    OrdersGridItemModel (КОРОТКІ записи; повні дані — get_order).

    status_codes — напр. ["new"] → `filter[statusCode][]=new`. filters (ключі _FILTER_MAP):
    created_from/to, updated_from/to (формат дати з swagger — `2020-10-09`; час у UTC),
    number, external_id, phone, payment_provider, payment_status, shipment_provider,
    has_pre_order_items (0/1), search. sort — напр. ["-createdAt"] (`sort[]`).

    Пагінація: перша сторінка без cursor, далі cursor = `next` з відповіді. Зупинка: порожня
    сторінка / немає `next` / `next` == поточному або вже бачений / `current` == `last` / усі
    id сторінки вже були. Якщо вичерпано max_pages — EpicentrAPIError з `partial_orders`
    (мовчки обрізати список замовлень не можна). НЕ ВЕРИФІКОВАНО без живого API: що саме
    лежить у `next` на останній сторінці (стопи вище це покривають)."""
    if limit < 1:
        raise EpicentrValidationError("limit має бути ≥1")
    unknown = set(filters) - set(_FILTER_MAP)
    if unknown:
        raise EpicentrValidationError(f"невідомі фільтри: {sorted(unknown)}")
    base_params = {"limit": limit}
    if status_codes:
        base_params["filter[statusCode][]"] = list(status_codes)
    for key, value in filters.items():
        if value is not None:
            base_params[_FILTER_MAP[key]] = value
    if sort:
        base_params["sort[]"] = list(sort)

    orders, seen_ids, seen_cursors = [], set(), set()
    cursor = None
    for _page in range(max_pages):
        params = dict(base_params)
        if cursor:
            params["cursor"] = cursor
        page = _request("GET", "/v4/oms/orders", params=params)
        if not isinstance(page, dict):
            raise EpicentrAPIError("GET /v4/oms/orders: відповідь не об'єкт")
        batch = page.get("items") or []
        new_items = [o for o in batch if isinstance(o, dict) and o.get("id") not in seen_ids]
        if not batch or not new_items:
            return orders
        for o in new_items:
            seen_ids.add(o.get("id"))
        orders.extend(new_items)
        nxt, cur, last = page.get("next"), page.get("current"), page.get("last")
        if cur is not None and cur == last:
            return orders
        if not nxt or nxt == cur or nxt in seen_cursors or nxt == cursor:
            return orders
        if cur:
            seen_cursors.add(cur)
        cursor = nxt
    err = EpicentrAPIError(f"GET /v4/oms/orders: перевищено {max_pages} сторінок — пагінація не завершилась")
    err.partial_orders = orders
    raise err


def get_order(order_id, lang: str = "uk", with_products: bool = False) -> dict:
    """GET /v7/oms/orders/{orderId} — повні дані замовлення (OmsOrderDetailsV7ResponseModel).
    lang — заголовок Accept-Language (uk|ru|en, swagger). with_products — `_enables[]=products`
    (додає в items[].product розгорнуту картку; для форварду не потрібно)."""
    if lang not in ("uk", "ru", "en"):
        raise EpicentrValidationError(f"lang: uk|ru|en, отримано {lang!r}")
    params = {"_enables[]": "products"} if with_products else None
    return _request("GET", f"/v7/oms/orders/{_path_id(order_id, 'orderId')}",
                    params=params, headers={"Accept-Language": lang}) or {}


def get_allowed_statuses(order_id) -> list:
    """GET /v2/oms/orders/{orderId}/allowed-statuses — коди статусів, на які можна перевести
    замовлення ЗАРАЗ. swagger: {total, items:[{code,title}]}; довідка показує одиночний об'єкт —
    розбираємо обидві форми. Повертає список рядків-кодів."""
    data = _request("GET", f"/v2/oms/orders/{_path_id(order_id, 'orderId')}/allowed-statuses")
    if isinstance(data, dict) and "items" in data:
        data = data["items"]
    if isinstance(data, dict):
        data = [data]
    return [d["code"] for d in (data or []) if isinstance(d, dict) and d.get("code")]


def make_cancel_reason(translation_key: str, reason_code: str, comment: str = None) -> dict:
    """Тіло скасування (OrderCancelWriteModel). translationKey — з CANCEL_TRANSLATION_KEYS.
    reason_code у swagger — довільний `string` (приклад «Some reason»); яке значення очікує
    сервер (напр. `product_not_available` з OrderCancelReasonCodeEnum чи інший код) —
    НЕ ВЕРИФІКОВАНО, тому задається викликом явно, без вгадування."""
    if translation_key not in CANCEL_TRANSLATION_KEYS:
        raise EpicentrValidationError(f"translationKey не з enum swagger: {translation_key!r}")
    if not isinstance(reason_code, str) or not reason_code.strip():
        raise EpicentrValidationError("reason_code обов'язковий")
    body = {"reason_code": reason_code, "translationKey": translation_key}
    if comment:
        body["comment"] = str(comment)
    return body


def change_status(order_id, status: str, reason: dict = None) -> None:
    """POST /v2/oms/orders/{orderId}/change-status/to/{status} (202). Тіло лише для скасування
    (reason = make_cancel_reason(...)); для інших статусів тіла нема. Перед викликом бажано
    get_allowed_statuses: перехід залежить від поточного статусу, з `new` не можна
    перестрибнути проміжні, `confirmed` недоступний при payment_waiting/payment_canceled,
    `canceled` не відновлюється (довідка zmina_statusu_zamovlennia). `sent` і
    `canceled_by_merchant` клієнт НЕ відправляє (довідка: виставляються системою).
    Суперечність довідки: FAQ у robotazapi.txt каже «Відправлено — вказати ТТН у тілі», а
    swagger/довідка статусів — що sent вручну не ставиться; ТТН іде через set_shipment_number."""
    if status not in ORDER_STATUSES:
        raise EpicentrValidationError(f"статус {status!r} не з OrderStatus swagger")
    if status in STATUSES_NOT_SETTABLE:
        raise EpicentrValidationError(f"статус {status!r} вручну не ставиться (виставляє система)")
    body = None
    if status in STATUSES_NEED_REASON:
        if not isinstance(reason, dict) or not reason.get("reason_code") or not reason.get("translationKey"):
            raise EpicentrValidationError("для скасування потрібна причина (make_cancel_reason)")
        body = reason
    elif reason is not None:
        raise EpicentrValidationError("причина приймається лише для скасування")
    _request("POST", f"/v2/oms/orders/{_path_id(order_id, 'orderId')}/change-status/to/{status}",
             json_body=body)


def set_shipment_number(order_id, ttn: str) -> None:
    """PATCH /v1/oms/orders/{orderId}/shipment-number {"number": ttn}. Лише перевізники
    nova_poshta/ukrposhta (Meest/ЦВЗ/поштомати — через створення накладної, не цей метод);
    ЛИШЕ у статусі `confirmed` («Підтверджено»); телефон отримувача в ТТН має збігатися з
    телефоном покупця/отримувача; вже додану ТТН спершу треба видалити (DELETE — тут не
    реалізовано). Помилки приходять як HTTP 400 з message. Успіх: swagger 202, довідка 201 —
    приймаємо будь-який 2xx. Передумови клієнт НЕ перевіряє (їх знає лише API)."""
    number = str(ttn if ttn is not None else "").strip()
    if not number or re.search(r"\s", number):
        raise EpicentrValidationError(f"некоректний номер ТТН: {number[:30]!r}")
    _request("PATCH", f"/v1/oms/orders/{_path_id(order_id, 'orderId')}/shipment-number",
             json_body={"number": number})


# --------------------------------------------------------------------------- конвертація

_PREPAID = "prepaid"
_COD = "cod"
# Типи пункту (DeliverySettlementOfficeTypeModel) → ярлик для np_branch. Ярлик ВАЖЛИВИЙ:
# order_router/Toysi за «№N» без типу візьмуть відділення замість поштомата (клас інциденту EVA).
_OFFICE_LABEL = {0: "Відділення", 1: "Поштомат", 4: "Поштомат", 5: "Пересувне відділення",
                 98: "Центр видачі замовлень", 99: "Поштомат Епіцентр"}


def _clean(v) -> str:
    return str(v).strip() if v is not None else ""


def _person_name(p: dict) -> str:
    """«Прізвище Ім'я По-батькові» — як EVA/Rozetka (стандарт контакту Нової Пошти).
    УВАГА при підключенні: order_router._SURNAME_FIRST_PLATFORMS має отримати "epicentr"."""
    return " ".join(x for x in (_clean(p.get("lastName")), _clean(p.get("firstName")),
                                _clean(p.get("patronymic"))) if x)


def _strip_suffix(text: str, pattern: str) -> str:
    return re.sub(pattern, "", _clean(text), flags=re.IGNORECASE).strip()


def _epicentr_branch_text(order: dict) -> str:
    """Людський рядок адреси з приєднаних `settlement` та `office` (swagger: «Optional property
    joined from delivery-service» — чи приходять вони за замовчуванням, НЕ ВЕРИФІКОВАНО).
    Формат — як у _eva_delivery_address: «Місто (Xобл., Y р-н), Відділення №N». Без них — ''."""
    settlement = order.get("settlement") if isinstance(order.get("settlement"), dict) else {}
    office = order.get("office") if isinstance(order.get("office"), dict) else {}
    city = _clean(settlement.get("title"))
    region = _strip_suffix(settlement.get("region"), r"\s*обл(?:асть|\.)?\s*$")
    district = _strip_suffix(settlement.get("district"), r"\s*(?:район|р-н\.?)\s*$")
    geo = ", ".join(x for x in ((f"{region} обл." if region else ""), (f"{district} р-н" if district else "")) if x)
    city_out = f"{city} ({geo})" if city and geo else city
    label = _OFFICE_LABEL.get(office.get("type"), "Відділення")
    number = _clean(office.get("number"))
    if number:
        place = f"{label} №{number}"
    else:
        place = _clean(office.get("title"))
    return ", ".join(p for p in (city_out, place) if p)


def _qty(raw):
    try:
        d = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None
    return int(d) if d == d.to_integral_value() and d >= 1 else None


def convert_epicentr_order(order: dict) -> dict:
    """ЧИСТА функція (без мережі/БД): відповідь GET /v7/oms/orders/{id}
    (OmsOrderDetailsV7ResponseModel) → dict у форматі `_convert_eva_order` (вхід normalize_order),
    platform="epicentr". Для замовлення, яке ще не можна безпечно форвардити, ставить
    `manual_reason` (текст) — пайплайн має тримати такі замовлення на ручну обробку.

    ПРОГАЛИНИ — swagger.yaml не дає відповіді; НЕ вгадано, значення безпечні:
    1. toysi_code = items[].sku. Припущення, що «Артикул» картки на Епіцентрі = код Toysi
       (як offer id у фіді EVA). Картки створюються вручну/імпортом — артикул задаємо ми.
       Не верифіковано; productId/offerId — внутрішні id Епіцентру, у Toysi не годяться.
    2. Адреса НП: swagger дає лише settlementId/officeId (внутрішні uuid Епіцентру) та НЕОБОВ'ЯЗКОВІ
       приєднані `settlement`/`office` (title/region/district/number/type). Чи збігаються id з
       NP Ref і чи `office.number` = № відділення НП — невідомо ⇒ np_city_ref=None,
       np_ref_id=None, np_warehouse_number=None (щоб build_toysi_order НЕ взяв невірний номер
       без перевірки), np_branch — текст «Місто (обл., р-н), Відділення/Поштомат №N» для
       текстового розбору order_router. Нема settlement/office ⇒ np_branch='' + manual_reason.
    3. Спосіб оплати: у swagger лише enum PaymentProvider без опису. «pay_on_delivery» → cod
       (за назвою); усе інше (pay_on_pickup, easypay, monobank, invoice, prepayment, кредит,
       розстрочки, None) → prepaid. payment_confirmed ЗАВЖДИ False: семантика `payed`/
       paymentStatus (hold_set тощо) і те, чи гроші за передоплату йдуть нам, а не Епіцентру,
       не описані — передоплату автоматично не форвардимо. Сирі значення — в epicentr_payment.
    4. Перевізник: лише provider nova_poshta/ukrposhta мапляться; meest/cvz_epicentr/
       parcel_box_epicentr/pickup/courier_delivery/mwl* → carrier = сирий slug +
       manual_reason (orders_db CHECK carrier приймає лише nova_poshta/ukrposhta/
       rozetka_delivery — замовлення таке не вставиться, це навмисний гучний збій).
    5. Отримувач: isAlternateRecipient=True → recipient, інакше покупець (address.*); якщо
       обране ім'я порожнє — інше. Чи заповнений recipient, коли isAlternateRecipient=False, —
       невідомо.
    6. items[].ratio (коефіцієнт/фасування) — сенс не описаний: ratio≠1 або нецілий quantity ⇒
       manual_reason. Позиції під замовлення (hasPreOrderItems) — прапор has_preorder_items.
    7. order_id = `id` (uuid, потрібен API); людський `number` — в epicentr_order_number
       (normalize_order його відкидає; для показу в Telegram потрібна колонка — див. план).
    8. Повна адреса (вулиця/будинок) для НП-відділення не потрібна; для courier_delivery/mwl+
       поля house/street/zipCode є, але ці перевізники не підтримуються.
    Статус завжди "new" (як EVA), АЛЕ якщо statusCode≠«new» або є cancel — додається manual_reason
    (замовлення не нове/скасоване); так само для ціни позиції ≤0/відсутньої і порожнього sku.
    Скасування перед форвардом додатково перевіряє окремий крок через get_order → statusCode/cancel
    (epicentr_status/epicentr_cancelled)."""
    address = order.get("address") if isinstance(order.get("address"), dict) else {}
    shipment = address.get("shipment") if isinstance(address.get("shipment"), dict) else {}
    recipient = address.get("recipient") if isinstance(address.get("recipient"), dict) else {}
    reasons = []

    # отримувач
    if address.get("isAlternateRecipient") is True:
        people = (recipient, address)
    else:
        people = (address, recipient)
    name = next((n for n in (_person_name(p) for p in people) if n), "")
    phone = next((_clean(p.get("phone")) for p in people if _clean(p.get("phone"))), "")
    if not name:
        reasons.append("ім'я отримувача порожнє")
    if not phone:
        reasons.append("телефон отримувача порожній")

    # перевізник
    provider = _clean(shipment.get("provider"))
    if provider in ("nova_poshta", "ukrposhta"):
        carrier = provider
    else:
        carrier = provider or "unknown"
        reasons.append(f"перевізник {carrier!r} не підтримується пайплайном (лише nova_poshta/ukrposhta) — вручну")

    # оплата
    pay_provider = _clean(shipment.get("paymentProvider"))
    payment_method = _COD if pay_provider == "pay_on_delivery" else _PREPAID

    # статус: конвертер не вирішує, чи можна форвардити, але скасоване/не-нове замовлення не має
    # виглядати «безпечним» (аудит PR #2759, прогалина б). Нове = statusCode «new» і cancel порожнє.
    status_code = _clean(order.get("statusCode"))
    if status_code != "new" or order.get("cancel") is not None:
        reasons.append(f"замовлення не нове або скасоване (statusCode={status_code!r}, cancel={'так' if order.get('cancel') is not None else 'ні'}) — не форвардити без перевірки")

    # адреса
    np_branch = _epicentr_branch_text(order)
    if not np_branch:
        reasons.append("адресу відділення не отримано (немає settlement/office) — звірити в кабінеті")

    # позиції
    items = []
    for it in (order.get("items") or []):
        if not isinstance(it, dict):
            continue
        qty = _qty(it.get("quantity"))
        ratio = it.get("ratio")
        try:
            ratio_ok = ratio is None or Decimal(str(ratio)) == 1
        except (InvalidOperation, ValueError):
            ratio_ok = False
        if qty is None or not ratio_ok:
            reasons.append(f"позиція {_clean(it.get('sku'))!r}: quantity={it.get('quantity')!r}, ratio={ratio!r} — перевірити вручну")
        try:
            price = float(it.get("price") or 0)
        except (TypeError, ValueError):
            price = 0.0
        if price <= 0:
            # ціна позиції — основа накладеного платежу (order_router рахує Σ price*qty): 0/відсутня
            # не має мовчки йти далі як «безпечне» значення (аудит PR #2759, прогалина а)
            reasons.append(f"позиція {_clean(it.get('sku'))!r}: ціна відсутня або ≤0 ({it.get('price')!r}) — перевірити вручну")
        if not _clean(it.get("sku")):
            reasons.append(f"позиція {_clean(it.get('title'))!r}: порожній sku (артикул) — код Toysi невідомий")   # прогалина в
        items.append({
            "toysi_code": _clean(it.get("sku")),
            "name": _clean(it.get("title")),
            "qty": qty if qty is not None else 1,
            "price": price,
        })
    if not items:
        items = [{"toysi_code": "", "name": "⚠️ items Епіцентру порожній/незнайомого формату — перевір вручну",
                  "qty": 1, "price": 0.0}]
        reasons.append("порожній список позицій")

    return {
        "order_id": str(order["id"]),
        "platform": "epicentr",
        "status": "new",
        "payment_method": payment_method,
        "payment_confirmed": False,
        "customer_name": name,
        "phone": phone,
        "np_branch": np_branch,
        "np_city_ref": None,
        "np_warehouse_number": None,
        "np_ref_id": None,
        "carrier": carrier,
        "items": items,
        # --- додаткові ключі (normalize_order їх відкидає; для майбутнього підключення) ---
        "manual_reason": "; ".join(reasons) if reasons else None,
        "epicentr_order_number": _clean(order.get("number")),
        "epicentr_status": _clean(order.get("statusCode")),
        "epicentr_cancelled": order.get("cancel") is not None,
        "epicentr_payment": {"provider": pay_provider or None, "status": shipment.get("paymentStatus"),
                             "payed": order.get("payed")},
        "epicentr_subtotal": order.get("subtotal"),
        "epicentr_settlement_id": shipment.get("settlementId"),
        "epicentr_office_id": shipment.get("officeId"),
        "has_preorder_items": bool(order.get("hasPreOrderItems")),
        "created_at": order.get("createdAt"),
    }
