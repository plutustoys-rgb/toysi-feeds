import os
import re
import sys
import time
from datetime import datetime, timedelta

import receipt_trigger
from orders_db import (
    get_connection, get_orders_ready_to_forward, mark_forwarded_to_toysi,
    mark_ukrposhta_shipment, update_delivery_status,
    mark_stock_alert_sent, clear_stock_alert, mark_rozetka_delivery_ttn,
    init_db, mark_rz_marking_sent, bump_rz_marking_attempt, get_rz_markings_to_retry, get_kv_orders_needing_receipt,
    mark_checkbox_ettn_registered, claim_receipt, release_receipt_claim, get_receipt_state, get_group_children,
    clean_customer_comment,
)
from parser import fetch_toysi_catalog
from toysi_order_submit import submit_order, toysi_internal_id
from meta_conversions_client import send_purchase_event
from nova_poshta import settlement_raion, warehouse_by_ref, count_cities_named
from ukrposhta_client import create_shipment_with_label, UkrposhtaAPIError
from telegram_notify import send_telegram_message, send_throttled_alert
from cod_amount import collected_cod_amount
import rozetka_client
import eva_orders_client
import epicentr_client
from orders_watcher import update_prom_order_status, check_prom_order_status, PromAPIError

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

"""
Крок 5 плану: маршрутизація замовлень з orders.db до Toysi.
Накладені (cod) — одразу. Передоплачені (prepaid) — лише коли
payment_confirmed=1 (виставляє bank_check.py). Обирає кандидатів через
orders_db.get_orders_ready_to_forward() — воно вже враховує обидва правила
і виключає замовлення з попередньою помилкою (status='toysi_error').

Укрпошта (2026-07-10): паралельний шлях для order["carrier"]=="ukrposhta".
Toysi не приймає наш API-ключ Укрпошти (політика компанії) — ТТН і PDF-
етикетку створюємо самі через ukrposhta_client.py ПЕРЕД тим, як передати
замовлення в Toysi (order_create). Toysi order_create НЕ приймає ТТН через
API (підтверджено емпірично 2026-07-10: поле "ttn" у запиті ігнорується,
order_status після цього повертає порожній TTN) — тож ТТН/етикетку далі
треба вручну внести в кабінет toysi.ua/lk (одна дія, без третьої особи —
дивись orders_db.get_orders_awaiting_manual_ttn_entry(), кандидат на
браузерну автоматизацію Фази 2).
"""

UKRPOSHTA_STICKERS_DIR = "ukrposhta_stickers"

# 11.10.2026 (аудит PR #671, Shopify-code): слово «відділення» — ЛИШЕ літери (раніше \w* з'їдало цифри: «відділення166» → №6).
_WAREHOUSE_RE = re.compile(r"(?:відділенн[а-яіїєґ]*|відд\.?|№)\s*№?\s*(\d+)", re.IGNORECASE)
# контекст ПЕРЕД збігом, що означає «це не відділення»: «кв.», «квартира», «оф.», «офіс», «буд.», «будинок», «під'їзд», «кімн.» (до 14 символів ліворуч)
_NOT_BRANCH_CTX_RE = re.compile(r"(?<![а-яіїєґА-ЯІЇЄҐ])(?:кв\.?|квартир\w*|оф\.?|офіс\w*|буд\.?|будин\w*|під.?їзд\w*|кімн?\.?|кімнат\w*)\s*$", re.IGNORECASE)
_CITY_PREFIX_RE = re.compile(r"^(м\.|с\.|смт\.?)\s*", re.IGNORECASE)
_CITY_SUFFIX_RE = re.compile(r"\s*\([^)]*\)\s*$")
# Витягує область із «(Xобл.)» — область для area_hint (розрізнення міст-тезок при
# NP-резолві). Опційний хвіст «, <район> р-н» ДОПУСКАЄТЬСЯ (EVA-адреси сіл несуть і
# район для логістики Toysi, напр. «Троїцьке (Одеська обл., Біляївський р-н)») — але
# в area_hint іде ЛИШЕ область (район find_city не вживає). Rozetka-формат «(Xобл.)»
# без хвоста лишається сумісним (хвіст опційний).
_CITY_AREA_RE = re.compile(r"\(([^)]*?)\s*обл\.?(?:\s*,[^)]*)?\)\s*$", re.IGNORECASE)


def _np_branch_remainder_after_city(np_branch: str) -> str:
    """Частина np_branch ПІСЛЯ міста+області (перший кома верхнього рівня, поза дужками) —
    та сама дужко-свідома логіка розрізу, що й parse_np_branch() (див. коментар там), винесена
    окремо для build_toysi_order(): коли shipping_city_name уже несе ПОВНУ інформацію
    місто+область (carrier=nova_poshta), shipping_address не повинен її дублювати — досить
    відділення+вулиці. Порожній np_branch чи без коми верхнього рівня → повертає рядок як є
    (безпечний фолбек — зайва інформація краще за втрачену)."""
    if not np_branch:
        return ""
    depth = 0
    cut = None
    for i, ch in enumerate(np_branch):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            cut = i
            break
    if cut is None:
        return np_branch.strip()
    return np_branch[cut + 1:].strip()


def parse_np_branch(np_branch: str) -> tuple:
    """
    Витягує (місто, запит_відділення, назва_області) з вільнотекстового
    np_branch (напр. "Київ, відділення №15" з мок-даних, або delivery_address
    з реального Prom).

    Перевірено на реальному замовленні №414634349: Prom для міст, чия назва
    збігається з назвою області, додає уточнення в дужках — "м. Київ
    (Київська обл.), №253 (до 30 кг на одне місце): вул. ...". Без відсікання
    цього суфіксу Нова Пошта не знаходить місто взагалі ("Місто не знайдено:
    Київ (Київська обл.)"). Але просто відкидати суфікс небезпечно: багато
    сіл/селищ мають ОДНАКОВУ назву в кількох областях (Миколаївка, Іванівка
    тощо), і без області getCities() може повернути геть інший населений
    пункт першим результатом. Тому область не відкидаємо, а повертаємо
    окремо — resolve_shipping()/find_city() використовують її, щоб серед
    кількох збігів обрати той, що з потрібної області.
    """
    if not np_branch:
        return "", "", ""

    # Перший збіг, що НЕ є номером квартири/офісу/будинку/під'їзду («кв. №162», «оф. 301», «під'їзд №1» — аудит #671, 11.10.2026):
    # на історії 183 замовлень усі справжні тексти відділень мають маркер «Відділення/Поштомат/№N (до X кг)» ПЕРШИМ, тож поведінка для них не змінюється.
    warehouse_query = ""
    for _m in _WAREHOUSE_RE.finditer(np_branch):
        if _NOT_BRANCH_CTX_RE.search(np_branch[max(0, _m.start() - 14):_m.start()]):
            continue
        warehouse_query = _m.group(1)
        break

    # city_part = усе до ПЕРШОЇ коми ВЕРХНЬОГО рівня (поза дужками). Проста
    # np_branch.split(",")[0] ламалась би на EVA-адресах сіл, де район додає кому
    # ВСЕРЕДИНІ дужок: «Троїцьке (Одеська обл., Біляївський р-н), Відділення №1» —
    # split дав би обрізане «Троїцьке (Одеська обл.» (без закритої дужки) → area_hint
    # і місто побиті. Дужко-свідомий розріз тримає всю гео-дужку в city_part.
    depth = 0
    cut = len(np_branch)
    for i, ch in enumerate(np_branch):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            cut = i
            break
    city_part = np_branch[:cut]
    area_match = _CITY_AREA_RE.search(city_part)
    area_hint = area_match.group(1).strip() if area_match else ""

    city = _CITY_PREFIX_RE.sub("", city_part).strip()
    city = _CITY_SUFFIX_RE.sub("", city).strip()
    return city, warehouse_query, area_hint


def _split_name(customer_name: str) -> tuple:
    """Toysi вимагає ім'я/прізвище окремо; customer_name у нас — один рядок.
    Припускає порядок «Ім'я Прізвище» (Prom, мок). Для площадок, де порядок інший,
    використовуй _split_recipient_name (нижче) — воно знає формат джерела."""
    parts = (customer_name or "").split(maxsplit=1)
    first_name = parts[0] if parts else "Клієнт"
    last_name = parts[1] if len(parts) > 1 else "Невідомо"
    return first_name, last_name


# Порядок ПІБ у customer_name залежить від ПЛОЩАДКИ (звірено в конвертерах orders_watcher та на
# живих замовленнях): Rozetka (_rozetka_customer_name) і EVA (_eva_customer_name) склеюють
# «Прізвище Ім'я По-батькові» — стандарт контакту Нової Пошти; Prom (orders_watcher:274) —
# «Ім'я Прізвище» (окремі client_first_name/client_last_name). Якщо розбирати всіх за одним
# порядком, отримувач Rozetka/EVA їде в CRM Toysi з переставленими Прізвище↔Ім'я, а по-батькові
# застрягає у прізвищі (реальний інцидент: замовлення Toysi 100449125 — «Олександр Юрійович» у
# полі «Фамилия», «Чечетенко» у полі «Имя»).
_SURNAME_FIRST_PLATFORMS = {"rozetka", "eva", "epicentr"}      # Епіцентр: epicentr_client._person_name склеює «Прізвище Ім'я По-батькові» (як EVA/Rozetka)
_PATRONYMIC_RE = re.compile(r"(?:ович|евич|йович|ьович|івна|ївна|ична|ич|ілліч)$", re.IGNORECASE)


def _split_recipient_name(customer_name: str, platform: str = "") -> tuple:
    """(first_name, last_name, middle_name) з урахуванням порядку ПІБ джерела.
    Rozetka/EVA — «Прізвище Ім'я По-батькові»; решта (Prom, мок, невідоме) — «Ім'я Прізвище»."""
    parts = (customer_name or "").split()
    if not parts:
        return "Клієнт", "Невідомо", ""
    # Сайт: форма просить «ім'я, прізвище», але покупці, що вказують по батькові, пишуть офіційним порядком «Прізвище Ім'я По-батькові» (Shopify-code 12.10: «Петренко Іван
    # Олексійович» йшло як ім'я «Петренко», прізвище «Іван Олексійович» — клас Toysi 100449125). Рівно 3 слова І останнє схоже на по-батькові → офіційний порядок;
    # 2 слова або інша кількість — як було (ім'я, прізвище).
    if platform in _SURNAME_FIRST_PLATFORMS or (platform == "site" and len(parts) == 3 and _PATRONYMIC_RE.search(parts[2])):
        last_name = parts[0]
        first_name = parts[1] if len(parts) > 1 else "Невідомо"
        middle_name = " ".join(parts[2:]) if len(parts) > 2 else ""
    else:
        first_name = parts[0]
        last_name = " ".join(parts[1:]) if len(parts) > 1 else "Невідомо"
        middle_name = ""
    return first_name, last_name, middle_name


def _normalize_phone_for_toysi(phone: str) -> str:
    """Toysi документує shipping_phone як "12 цифр з '380...'" — без "+" та
    без пробілів/дефісів. Реальний Prom order["phone"] прийшов у форматі
    "+380504287634" (з "+") — мок-дані (єдине джерело перевірки логіки до
    першого реального замовлення) завжди були без "+", тому це не спливало.
    Перевірено на реальному замовленні №414634349: Toysi відхилив саме з цієї
    причини (response_code=16, "Невірний телефон отримувача")."""
    return re.sub(r"\D", "", phone or "")


# P0-6 (2026-07-17): Prom-фід (generate_prom_feed*.py) регенерується й
# перезаливається кожні 4 год через GitHub Actions, тож клієнт міг
# оформити замовлення на товар, чий залишок у Toysi змінився вже ПІСЛЯ
# останньої синхронізації фіда — вікно застарілості до ~8 год (два цикли
# поспіль). Це структурно годує показник скасувань Prom (P0-2): ми
# передаємо в Toysi замовлення на товар, якого вже немає, Toysi/Нова
# Пошта згодом самі це виявляють, і це стає скасуванням, яке рахується
# ПРОТИ нас. Перевірка тут — ОСТАННІЙ живий погляд на залишок Toysi САМЕ
# в момент передачі (а не довіра фіду, яким клієнт користувався), ПЕРЕД
# тим, як ми підтверджуємо замовлення на маркетплейсі (_update_marketplace_
# status() нижче, викликається лише ПІСЛЯ успішної передачі Toysi).
#
# Toysi не має окремого API для перевірки залишку ОДНОГО товару — єдине
# джерело це весь каталог (fetch_toysi_catalog(), ~70МБ). Тому
# route_pending_orders() завантажує його ОДИН РАЗ на весь цикл (не на
# кожне замовлення) і передає сюди.
def _check_toysi_stock(order: dict, toysi_catalog: dict) -> tuple:
    """Повертає (є_в_наявності, опис) для ВСІХ позицій замовлення разом.
    Позиція, відсутня в поточному каталозі Toysi взагалі (не лише
    stock=0) — теж трактується як недоступна (могла зникнути з
    асортименту постачальника цілком, не лише скінчитись на складі)."""
    shortages = []
    for item in order["items"]:
        toysi_code = str(item.get("toysi_code") or "")
        needed_qty = item.get("qty", 1)
        cat_item = toysi_catalog.get(toysi_code)
        available = cat_item.get("stock", 0) if cat_item else 0
        if available < needed_qty:
            name = (cat_item or {}).get("name") or item.get("name") or toysi_code
            shortages.append(f"{name} (потрібно {needed_qty}, є {available})")
    if shortages:
        return False, "; ".join(shortages)
    return True, ""


# Назва перевізника для RZ-Delivery-замовлень у самому замовленні Toysi (не дефолт «Новая
# почта»). Маркування (@admtoys) Toysi КЛЕЇТЬ на посилку, а це поле визначає перевізника в
# їхній CRM — без нього авто-підтяжка конфліктувала: order каже НП, маркування — ROZETKA
# Delivery (інцидент 903719616 2026-08-20). Якщо Toysi очікує іншу точну назву в дропдауні —
# це єдине місце для правки (env-оверайд TOYSI_ROZETKA_CARRIER для швидкої зміни без деплою).
ROZETKA_DELIVERY_TOYSI_CARRIER = os.environ.get("TOYSI_ROZETKA_CARRIER", "Rozetka")

# Скільки разів пробувати надіслати RZ-Delivery-маркування (наклейку) перш ніж здатись і
# алертнути власника. Кожен прогін order_pipeline дає ЩОНАЙМЕНШЕ одну спробу (у ретрай-пасі);
# свіжопередане замовлення, чия перша спроба в route_order впала, того ж прогону отримає ще одну
# в ретрай-пасі — це прискорює відновлення/алерт і дубля НЕ дає. env-оверайд без деплою.
MAX_MARKING_ATTEMPTS = int(os.environ.get("RZ_MARKING_MAX_ATTEMPTS", "5"))


# Скільки чекати на CityRef Нової Пошти (throttling НП), перш ніж здатися й віддати Toysi
# текстову адресу замість подальшого відкладання форварду (власник 2026-09-17: «не треба
# алертів, роби так щоб цих багів не було» — замість сповіщення про здогад ЧЕКАЄМО на точні
# дані клієнта). Throttle НП історично минає за секунди (burst 4× → відновлення ~3с,
# інцидент 906260104); один пропущений цикл order_pipeline (~15 хв) — уже величезний запас,
# зазвичай вистачає одного.
# ⚠️ МЕЖА НАВМИСНО < STALE_ORDER_THRESHOLD_MINUTES=25 (service_watchdog.py) — інакше
# «замовлення все ще непередане» саме по собі спрацювало б як застрягле й вистрелило б ТИМ
# САМИМ Telegram-алертом, якого власник щойно відхилив (service_watchdog не знає ПРИЧИНИ
# затримки, лише вік). Даємо один повний зайвий цикл пайплайна (15 хв) понад типове
# відновлення throttle і все одно встигаємо форварднути ДО того, як спрацює сторонній вотчдог.
CITY_REF_WAIT_LIMIT = timedelta(minutes=20)


def _city_ref_wait_expired(order: dict) -> bool:
    """True — час здатися й віддати Toysi текстову адресу (без CityRef), а не відкладати
    форвард ще на цикл. Немає created_at (напр. синтетичний виклик поза orders.db) —
    вважаємо, що чекати нічого: build_toysi_order одразу повертає dict, а не None."""
    created_at = order.get("created_at")
    if not created_at:
        return True
    try:
        created = datetime.fromisoformat(created_at)
    except ValueError:
        return True
    return datetime.now() - created > CITY_REF_WAIT_LIMIT


# Текст, що вказує на ІНШОГО перевізника/самовивіз у полі «відділення» (аудит #671: «Укрпошта №9», «Justin №733» шлялись би як відділення НП)
_NON_NP_RE = re.compile(r"укрпошт|justin|джастін|meest|міст\s*експрес|самовивіз|rozetka\s*delivery|делів?[еі]рі|нова\s*лінія\b|ін-?тайм|in-?time", re.IGNORECASE)


def site_np_hold_reason(order: dict, toysi_order) -> str:
    """FAIL-CLOSED для замовлень САЙТУ через Нову Пошту (11.10.2026, перше реальне замовлення PT-20261010-142322-afbf46 пішло в Toysi як «адресна доставка»,
    бо клієнт вписав «369» руками). Повертає ПРИЧИНУ, чому замовлення НЕ можна передавати в Toysi автоматично, або "" (можна).
    Лише platform == "site" і carrier == nova_poshta. Для Prom/Rozetka/EVA поведінка не змінюється.
    Умови утримання: (а) у np_branch є інший перевізник/самовивіз; (б) немає ВАЛІДНОГО номера відділення (1–6 цифр), який дав сайт структурно
    (np_warehouse_number — або автокомпліт, або однозначний ручний ввід за PR #671); текстовий здогад з «кв. №162»/«під'їзд №1» довіри не має."""
    if order.get("platform") != "site" or order.get("carrier", "nova_poshta") != "nova_poshta":
        return ""
    branch = order.get("np_branch") or ""
    if _NON_NP_RE.search(branch):
        return f"у відділенні вказано іншого перевізника/самовивіз («{branch[:80]}»)"
    num = (order.get("np_warehouse_number") or "").strip()
    if not re.fullmatch(r"\d{1,6}", num, re.ASCII):
        return f"нема валідного номера відділення НП (np_branch=«{branch[:80]}»)"
    # Місто введено руками (довідник НП був недоступний на фронті): без CityRef і без області Toysi отримає лише назву, а для тезок («Іванівка»
    # у кількох областях) це відправка в чуже село (інцидент 906224962 Бородянський / EVA «Південне»→«Южное»). Утримуємо, лише якщо назва НЕ унікальна в довіднику НП
    # або НП недоступна (fail-closed; наступний цикл перевірить знову). Унікальне місто («Київ») і вибір з автокомпліту (np_city_ref) проходять.
    # ОБМЕЖЕННЯ (аудит 12.10, живий НП): НП дописує «(… р-н)» до всіх тезок, крім однієї «основної», тож «Південне»/«Миколаївка» дають рівно 1 збіг і цією перевіркою НЕ втримуються —
    # гарантія часткова (ловить, коли всі тезки з суфіксом → 0, або збігів >1); решту знімає лише вибір з автокомпліту.
    if not (order.get("np_city_ref") or "").strip():
        _city, _wh, _area = parse_np_branch(branch)
        if _city and not _area:
            try:
                _n = count_cities_named(_city)
            except Exception as e:  # noqa: BLE001
                return f"місто «{_city}» введено вручну без області, а довідник НП недоступний ({type(e).__name__}) — не можу виключити тезок"
            if _n != 1:
                return (f"місто «{_city}» введено вручну без області, у довіднику НП збігів за назвою: {_n} (тезки або не знайдено) — уточніть місто й область у клієнта")
    return ""


def build_toysi_order(order: dict) -> dict | None:
    """Перетворює запис orders_db на структуру для toysi_order_submit.submit_order().

    Повертає None, якщо замовлення ЩЕ НЕ готове до форварду: НП CityRef не резолвнувся ні при
    інжесті, ні при форварді, і час очікування (CITY_REF_WAIT_LIMIT) ще не вичерпано — route_order()
    тоді НЕ передає це замовлення ЦЬОГО циклу; наступний прогін order_pipeline (~15 хв) спробує
    знову (замовлення лишається серед get_orders_ready_to_forward(), forwarded_to_toysi_at не
    проставлений). Це навмисно: краще зачекати на ТОЧНІ дані клієнта, ніж здогадуватись."""
    city, warehouse_query, area_hint = parse_np_branch(order.get("np_branch", ""))

    shipping_fields = {}
    is_np = order.get("carrier", "nova_poshta") == "nova_poshta"
    city_ref = ""  # заповнюється нижче, якщо площадка дала CityRef напряму — читає й раіон-резолв
    # НАДІЙНІСТЬ ДОСТАВКИ (рішення власника 2026-09-13: «передавати Toysi точну адресу від
    # клієнта», «зроби надійно, щоб більше не повертались»). Toysi приймає shipping_warehouse_id
    # як НОМЕР відділення НП. № — це ВИБІР КЛІЄНТА: структурний з площадки (EVA/Rozetka/сайт —
    # np_warehouse_number) або розпарсений з вільного тексту адреси (Prom — parse_np_branch).
    # Беремо його ЯК Є й віддаємо Toysi НАПРЯМУ. МИ БІЛЬШЕ НЕ ПЕРЕШУКУЄМО відділення в НП
    # (getWarehouses) — саме той перешук по опису повертав ЧУЖЕ відділення (напр. «№3» збігалось
    # із «3» у «до 30 кг» опису №2 → посилка на №2; інцидент EVA 2026-09-13). Так відправити на
    # чуже відділення стає фізично неможливо: Toysi отримує рівно той номер, що обрав клієнт.
    # У НП резолвимо ЛИШЕ місто (назва→CityRef), і лише коли площадка не дала CityRef напряму.
    wh_number = (order.get("np_warehouse_number") or "").strip() or (warehouse_query or "").strip()
    if wh_number and not re.fullmatch(r"\d{1,6}", wh_number, re.ASCII):
        wh_number = ""   # не номер відділення НП (стіна цифр/сміття) — не передаємо як shipping_warehouse_id
    if is_np and city and wh_number:
        # ПЕРЕДАЄМО ВИБІР КЛІЄНТА НАПРЯМУ, БЕЗ пошуку/гадання в НП: номер відділення (з площадки
        # або розпарсений з тексту) + назва міста (shipping_city_name нижче) — обидва як їх дав
        # клієнт. shipping_city_id (CityRef) у Toysi ОПЦІОНАЛЬНИЙ (toysi_order_submit.py:120):
        # додаємо ЛИШЕ якщо площадка дала його НАПРЯМУ (np_city_ref — EVA структурно; Rozetka з
        # delivery.ref_id через warehouse_by_ref). find_city ПРИБРАНО: резолв міста за назвою слав
        # посилку в чуже однойменне село (Дмитрівка→Бородянський), а при збої НП ще й губив номер.
        # Тепер номер клієнта йде в Toysi ЗАВЖДИ (коли є місто+номер); CityRef — лише коли точний.
        shipping_fields["shipping_warehouse_id"] = wh_number
        city_ref = (order.get("np_city_ref") or "").strip()
        # 🔴 ФІКС (2026-09-26, живий інцидент EVA 8-081850129 — money/довіра-ризик, знайдений
        # наскрізним аудитом і підтверджений живим викликом NP API, НЕ вигаданий): np_city_ref
        # від ПЛОЩАДКИ не завжди є валідним NP CityRef для ТОГО САМОГО відділення. Живий доказ:
        # EVA дала city_id="e718a680-...", а nova_poshta.warehouse_by_ref(EVA-warehouse_id="303")
        # повернув city_ref="8d5a980d-..." — ІНШИЙ GUID для того самого відділення №303, той
        # самий опис/номер. Toysi не розпізнав хибний CityRef і показав загальну "Адресна
        # доставка" замість "Нова Пошта" (номер+текст усе одно довезли правильно — це НЕ
        # money-loss цього разу, але довіра до city_id площадки як джерела була помилковою).
        # Раніше ця верифікація запускалась ЛИШЕ коли city_ref від площадки був ПОРОЖНІМ
        # (ретрай-на-збій throttle, інцидент 906260104, 17.09) — тепер вона запускається ЗАВЖДИ,
        # коли є np_ref_id, і її результат ЗАВЖДИ ПЕРЕВАЖАЄ значення від площадки (не лише коли
        # площадка нічого не дала). Живий NP-довідник (getWarehouses за точним Ref) — єдине
        # авторитетне джерело CityRef; поле площадки — лише фолбек, якщо жива перевірка
        # недоступна (мережа/throttle), а не навпаки.
        if order.get("np_ref_id"):
            try:
                _wh = warehouse_by_ref(order["np_ref_id"])
            except Exception as e:  # noqa: BLE001 — верифікація best-effort, не валимо форвард
                _wh = None
                print(f"[order_router] Верифікація warehouse_by_ref для {order['internal_order_id']}: {e}",
                      file=sys.stderr)
            if _wh and _wh.get("city_ref") and _wh.get("number"):
                city_ref = _wh["city_ref"]  # ЗАВЖДИ переважає над np_city_ref площадки
                shipping_fields["shipping_warehouse_id"] = _wh["number"]  # звіряємо номер тим самим резолвом
        if city_ref:
            shipping_fields["shipping_city_id"] = city_ref
        elif order.get("np_ref_id") and not _city_ref_wait_expired(order):
            # ОБИДВІ спроби (інжест + форвард) не резолвнули CityRef, але час очікування ще не
            # вичерпано (< CITY_REF_WAIT_LIMIT від created_at) — НЕ здогадуємось текстом, а
            # ВІДКЛАДАЄМО форвард: повертаємо None, route_order() пропускає цей цикл, наступний
            # прогін order_pipeline спробує резолв ЗНОВУ (throttle НП минає за секунди-хвилини,
            # цикл — ~15 хв, величезний запас). Toysi отримає структурні дані клієнта, коли вони
            # будуть, а не наш текстовий здогад раніше часу (власник 2026-09-17).
            print(
                f"[order_router] {order['internal_order_id']}: CityRef ще не резолвнувся — "
                "відкладаю форвард до наступного циклу (чекаю точні дані клієнта, не здогадую).",
                file=sys.stderr,
            )
            return None
        # Інакше (city_ref так і не резолвнувся, час очікування вичерпано АБО np_ref_id
        # відсутній — Prom-текст) — форвардимо з тим, що маємо: warehouse_id структурно +
        # повний текст np_branch у shipping_address нижче. Це РЕАЛЬНІ дані клієнта (не
        # вигадка), просто без CityRef-структури.

    first_name, last_name, middle_name = _split_recipient_name(
        order.get("customer_name", ""), order.get("platform", ""))

    moneyback = 0.0
    if order["payment_method"] == "cod":
        moneyback = sum(item.get("price", 0) * item.get("qty", 1) for item in order["items"])
        if is_np:
            # НП приймає накладений платіж ЦІЛИМИ гривнями й відкидає копійки (підлога). Передаємо вже ціле число — Toysi/ТТН/чек Checkbox мають одну
            # суму (cod_amount.py; запит головного бухгалтера 06–07.10.2026: 39,23 в чеку проти 39,00 в НП). Укрпошта/RZ Delivery — без змін.
            moneyback = collected_cod_amount(moneyback)

    # РАЙОН — Toysi-менеджер звіряє його з ТТН для КОЖНОГО замовлення (пряме прохання
    # 2026-08-31, не лише EVA). Універсально для всіх площадок: район резолвиться з
    # (місто, область) через nova_poshta.settlement_raion — БЕЗ гадання (лише однозначний
    # збіг в області; EVA-адреси вже несуть район у np_branch/shipping_address окремо, #447).
    # Best-effort, лише НП: збій/неоднозначність → без району, як раніше.
    # 🔴 ФІКС (аудит 2026-09-25, наскрізна перевірка після інциденту 8-081747967): раніше тут
    # НЕ передавався settlement_ref, хоча city_ref (точний NP-реф населеного пункту, вище)
    # уже міг бути відомий — settlement_raion() без ref повертає "" щоразу, як є кілька
    # однойменних сіл В ОДНІЙ ОБЛАСТІ (власний приклад функції: Троїцьке, Одеська обл. —
    # Біляївський vs Любашівський р-н), навіть коли МИ вже маємо точний ref і неоднозначності
    # нема. EVA-інжест (orders_watcher._eva_delivery_address) це вже робив правильно — router
    # використовував менш точний шлях для ТОГО САМОГО поля, яке тепер керує маршрутизацією.
    raion = ""
    if city and order.get("carrier", "nova_poshta") == "nova_poshta":
        try:
            raion = settlement_raion(city, settlement_ref=city_ref, area_hint=area_hint)
        except Exception:  # noqa: BLE001 — район необов'язковий, не валимо передачу замовлення
            raion = ""

    # ЛОКАЦІЯ (місто + район, якщо однозначно, + область) — спільна для shipping_city ТА comment.
    loc = city
    if order.get("carrier", "nova_poshta") == "nova_poshta" and city:
        if raion:
            loc += f", {raion} р-н"
        if area_hint:
            loc += f", {area_hint} обл."

    # ЖИВИЙ апідок Toysi (toysi.ua/api-doc.php, звірено 2026-09-25) для shipping_city:
    # «Город доставки. Желательно с областью и районом, чтобы исключить ситуации, когда
    # город клиента может оказаться не тем, что у перевозчика» — дослівний опис інциденту
    # EVA 8-081747967 (2026-09-24, «Південне» Харківської обл. → «Южное» під Одесою).
    # СТАРИЙ код клав область/район ЛИШЕ в comment (вільний текст) — Toysi-менеджер живо
    # підтвердив «маршрутизація йде лише за містом», тобто вільний comment на маршрутизацію
    # НЕ впливає; попереднє припущення «в назву міста район класти не можна — зламає
    # Ref-матч перевізника» ніде в апідоку не підтверджене, тож приберене. Тепер shipping_city
    # несе ПОВНУ локацію (як і раніше — comment теж, для звірки менеджером).
    comment = f"Автоматично: {order['platform']} #{order['order_id']}"
    if order.get("carrier", "nova_poshta") == "nova_poshta" and loc:
        comment += f" · {loc}"
    # Коментар покупця (чекаут сайту) — ПЕРШИМ: toysi_order_submit обрізає comment до 500, тож обрізатись має автоматична частина, а не текст покупця (≤300).
    _cc = clean_customer_comment(order.get("customer_comment"))
    if _cc:
        comment = f"Коментар покупця: {_cc} · {comment}"

    return {
        "internal_order_id": toysi_internal_id(order["internal_order_id"]),
        "items": order["items"],
        "first_name": first_name,
        "last_name": last_name,
        "middle_name": middle_name,
        "phone": _normalize_phone_for_toysi(order.get("phone", "")),
        "shipping_city_name": loc or "Київ",  # Toysi вимагає непорожнє місто
        # ЗАВЖДИ кладемо np_branch клієнта в shipping_address, навіть коли є CityRef (раніше —
        # лише коли CityRef відсутній, «структурно однозначно» через #553). Інцидент EVA
        # 8-081747967 (2026-09-24): CityRef+номер+назва міста передались Toysi ПОВНІСТЮ коректно,
        # а ТТН все одно пішла в геть інше місто — структурний CityRef САМ ПО СОБІ не гарантує
        # коректний резолв на боці Toysi. Текст адреси — дешевий додатковий сигнал.
        # 🔴 ФІКС (2026-09-26, наскрізний аудит + живий приклад EVA 8-081850129): для NP-замовлень
        # shipping_city_name (loc, вище) ВЖЕ несе ПОВНЕ місто+область — дублювати їх ЩЕ РАЗ на
        # початку shipping_address не додає інформації, лише робить адресу в Toysi нечитабельною
        # (живий приклад: «г. Київ, Київська обл.. Склад #303. Київ (Київська обл.), Відділення
        # №303...» — місто+область двічі). Тому для carrier=nova_poshta лишаємо в shipping_address
        # ЛИШЕ частину ПІСЛЯ міста (відділення+вулиця) — саме те, чого shipping_city_name не несе.
        # Для НЕ-NP перевізників (ukrposhta/rozetka_delivery) shipping_city_name — ГОЛЕ місто (без
        # області, гейт вище), тож там лишаємо np_branch ПОВНІСТЮ — це єдине місце, де область
        # взагалі передається.
        "shipping_address": (
            _np_branch_remainder_after_city(order.get("np_branch", ""))
            if order.get("carrier", "nova_poshta") == "nova_poshta"
            else order.get("np_branch", "")
        ),
        "moneyback": moneyback,
        "comment": comment,
        **shipping_fields,
    }


def _create_ukrposhta_shipment(order: dict) -> dict:
    """Створює відправлення Укрпоштою через ukrposhta_client.py: ТТН + PDF-
    етикетка, збережена локально в UKRPOSHTA_STICKERS_DIR. Повертає None (без
    винятку), якщо не вдалось — виклик вище просто пропускає замовлення до
    наступного циклу, той самий підхід, що й для тимчасових помилок Toysi
    (should_retry у route_order())."""
    first_name, last_name, _ = _split_recipient_name(
        order.get("customer_name", ""), order.get("platform", ""))
    city, _, _ = parse_np_branch(order.get("np_branch", ""))

    moneyback = 0.0
    if order["payment_method"] == "cod":
        moneyback = sum(item.get("price", 0) * item.get("qty", 1) for item in order["items"])

    try:
        shipment = create_shipment_with_label(
            recipient_first_name=first_name,
            recipient_last_name=last_name,
            recipient_phone=_normalize_phone_for_toysi(order.get("phone", "")),
            recipient_city=city or "Київ",
            # TODO: Prom delivery_provider_data для Укрпошти може містити індекс
            # отримувача окремим полем — уточнити на першому реальному
            # замовленні з доставкою Укрпоштою (поки не було жодного).
            recipient_postcode="",
            cod_amount=moneyback,
        )
    except UkrposhtaAPIError as e:
        print(
            f"[order_router] Не вдалось створити відправлення Укрпоштою для "
            f"{order['internal_order_id']}: {e}",
            file=sys.stderr,
        )
        return None

    os.makedirs(UKRPOSHTA_STICKERS_DIR, exist_ok=True)
    sticker_path = os.path.join(UKRPOSHTA_STICKERS_DIR, f"{order['internal_order_id']}.pdf")
    with open(sticker_path, "wb") as f:
        f.write(shipment["sticker_pdf"])

    return {"ttn": shipment["ttn"], "sticker_path": sticker_path}


def _update_marketplace_status(order: dict) -> None:
    """
    Задача власниці 2026-07-15: клієнт бачив СТАРИЙ статус на маркетплейсі
    (наприклад, "Оплачено"/"Нове замовлення"), хоча замовлення вже реально
    передане в Toysi й в обробці — статус на самому маркетплейсі ніяк не
    оновлювався в момент forward. Викликається одразу ПІСЛЯ
    mark_forwarded_to_toysi(), лише для реальних (не test_mode) передач.

    Best-effort: помилка тут НЕ повинна відкочувати чи блокувати вже
    успішну передачу в Toysi — замовлення вже реально в обробці незалежно
    від того, чи вдалось оновити видимий клієнту статус. Наступний цикл
    order_status_tracker.py/route_pending_orders() тут нічого не
    повторює автоматично (це одноразова дія в момент forward, не
    ідемпотентний стан у orders_db) — якщо виклик не вдався, статус
    лишиться старим до ручної перевірки.

    ВИПРАВЛЕНО (знайдено власним тестом перед комітом): rozetka_client.
    _login() кидає голий RuntimeError, коли ROZETKA_USERNAME/
    ROZETKA_PASSWORD не задані в .env — НЕ RozetkaAPIError. Без широкого
    except Exception нижче це реально ВАЛИЛО Б route_order() цілком (не
    лише пропускало б оновлення статусу) для КОЖНОГО замовлення, доки
    власниця не додасть ці облікові дані — той самий клас бага, що вже
    закривали для _maybe_push_ttn_to_rozetka()/_maybe_register_ettn() у
    order_status_tracker.py.
    """
    try:
        if order["platform"] == "rozetka":
            # status=26 "Обробляється менеджером" — ПЕРШИЙ дозволений перехід з нового(1).
            # (Раніше слали status=2 "Комплектується" — Rozetka відхиляла code=1005
            # "Наступний статус недоступний", бо 2 з нового недосяжний: спершу 26, потім
            # 2. Звірено живо 2026-08-19 через ?expand=status_available.) ТТН і подальші
            # статуси додасться пізніше окремо (order_status_tracker.py), коли з'явиться
            # від Toysi.
            rozetka_client.update_order_status(order["order_id"], status=rozetka_client.ORDER_STATUS_MANAGER_PROCESSING)
        elif order["platform"] == "prom":
            update_prom_order_status(order["order_id"])
        elif order["platform"] == "epicentr":
            pass   # Епіцентр: наявність підтверджується ДО форварду (epicentr_orders.py, ліміт площадки 30/120 хв), тож тут статус не чіпаємо
        elif order["platform"] == "eva":
            # EVA-потік: 1 (Нове) -> 11 (Підтверджене продавцем). ТТН
            # прикріпиться пізніше окремо (order_status_tracker._maybe_push_ttn_to_eva,
            # статус 12 з tracking_number), коли з'явиться від Toysi — точно як
            # для Rozetka (status=2 зараз, ТТН потім).
            eva_orders_client.update_order_status(
                order["order_id"], status=eva_orders_client.EVA_STATUS_CONFIRMED_BY_SELLER
            )
    except (rozetka_client.RozetkaAPIError, PromAPIError, eva_orders_client.EvaAPIError) as e:
        print(
            f"[order_router] Не вдалось оновити статус на {order['platform']} для "
            f"{order['internal_order_id']}: {e}",
            file=sys.stderr,
        )
    except Exception as e:
        print(
            f"[order_router] Неочікувана помилка при оновленні статусу на {order['platform']} для "
            f"{order['internal_order_id']}: {e}",
            file=sys.stderr,
        )


# ВИПРАВЛЕНО (2026-07-17, реальний інцидент — замовлення №415858222):
# клієнтка скасувала замовлення на Prom, поки воно "зависло" непідхопленим
# автоматикою; ручне відновлення (вставка запису в orders.db + запуск
# order-router.service) відправило товар у Toysi, НЕ перевіривши, що
# клієнт тим часом скасував замовлення на Prom — небажана відправка,
# клієнтка сама сплатила доставку (субсидія "Дешева доставка" не
# спрацювала, бо ТТН не було зареєстровано в самому Prom).
_PROM_CANCELLED_STATUSES = {"canceled"}


def _prom_date_from(order: dict):
    """date_from для check_prom_order_status(): початок КАЛЕНДАРНОГО ДНЯ перед created_at замовлення (див. докстрінг _check_prom_not_cancelled); None — немає/нерозбірливий created_at. Винесено без зміни логіки (22.11.2026: те саме вікно потрібне конвеєру RT)."""
    created_at = order.get("created_at")
    if created_at:
        try:
            created_date = datetime.fromisoformat(created_at).date()
            return (datetime(created_date.year, created_date.month, created_date.day) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return None
    return None


def _check_prom_not_cancelled(conn, order: dict) -> bool:
    """Живий запит до Prom Orders API ПЕРЕД будь-яким форвардом у Toysi —
    єдина точка виклику всередині route_order(), тож автоматично
    покриває ОБИДВА шляхи, про які йде мова в задачі: звичайний цикл
    (route_pending_orders() -> route_order()) і safety-net
    (service_watchdog.check_unforwarded_orders(), що викликає route_order()
    напряму, P0-6) — а також ручне відновлення (insert в orders.db +
    перезапуск order-router.service, який зрештою так само доходить до
    route_pending_orders()).

    Лише для platform="prom" — Rozetka ще не активна в проді (статус
    реєстрації "Підготовка"), еквівалентної перевірки там поки немає;
    додати за тим самим патерном, коли Rozetka реально стане активною.

    date_from для check_prom_order_status() — початок КАЛЕНДАРНОГО ДНЯ
    перед датою створення замовлення (є в orders.db), не сама
    дата/час створення з невеликим запасом — ПЕРЕВІРЕНО ЖИВО
    (2026-07-17, реальне замовлення №415858222): 2-годинний запас від
    known created_at виявився недостатнім (замовлення НЕ знайшлось у
    вужчому вікні, хоча знайшлось з денним запасом) — найімовірніше,
    orders.db зберігає created_at як момент, коли МИ вперше побачили
    замовлення (наступний цикл опитування), а не точний date_created
    Prom, тож малий запас відносно НАШОГО timestamp ризикує почати
    вікно ПІЗНІШЕ за реальний Prom-timestamp. Початок попереднього дня —
    надійний запас проти цього класу розбіжності, і досі знаходить
    конкретне замовлення за 1-2 сторінки (перевірено), а не сканує весь
    нещодавній список.

    Повертає True (можна продовжувати форвард), якщо живий статус НЕ
    "canceled", АБО якщо перевірити не вдалось (мережа/немає ключа/не
    знайдено у вікні) — той самий fail-open принцип, що й
    _check_toysi_stock() нижче: тимчасова недоступність перевірки не
    повинна зупиняти весь конвеєр лише через відсутність підтвердження.

    Повертає False (форвард НЕ відбувається) лише коли Prom ЖИВО й
    ПОЗИТИВНО підтверджує скасування — ескалює в Telegram і позначає
    status='prom_cancelled_before_forward', щоб get_orders_ready_to_
    forward() більше не повертав це замовлення на кожному циклі (той
    самий фільтр-виняток, що вже діє для 'toysi_error')."""
    if order.get("platform") != "prom":
        return True

    date_from = _prom_date_from(order)

    live_status = check_prom_order_status(order["order_id"], date_from=date_from)
    if live_status not in _PROM_CANCELLED_STATUSES:
        return True

    message = (
        f"🛑 {order['internal_order_id']} (Prom #{order['order_id']}): замовлення СКАСОВАНО на Prom "
        f"(живий статус: {live_status}), поки воно чекало передачі в Toysi.\n"
        f"Клієнт: {order.get('customer_name') or '?'}\n"
        "Форвард у Toysi ЗУПИНЕНО автоматично. Відправити все одно вручну, чи залишити скасованим?"
    )
    print(f"[order_router] {message}", file=sys.stderr)
    send_telegram_message(message)
    update_delivery_status(conn, order["internal_order_id"], status="prom_cancelled_before_forward")
    return False


_EVA_CANCELLED_STATUSES = {9, 10}  # 9=скасовано покупцем, 10=скасовано продавцем (eva_orders_client)


def _check_eva_not_cancelled(conn, order: dict) -> bool:
    """Живий запит до EVA Merchant API ПЕРЕД форвардом у Toysi — ДЗЕРКАЛО
    _check_prom_not_cancelled() під EVA (2026-08-01, пряме прохання власника
    «адаптуй Prom-конвейєр під єву»; gap-аналіз показав, що це єдиний
    Prom-крок без EVA-еквівалента).

    Покупець EVA може скасувати замовлення (статус 9) поки воно чекало
    передачі; без цієї перевірки ми б відправили в Toysi вже скасоване
    замовлення — реальні гроші/доставка (той самий клас інциденту, що
    №415858222 на Prom). Лише platform="eva".

    Fail-open — той самий принцип, що _check_prom_not_cancelled()/
    _check_toysi_stock(): якщо живий статус перевірити не вдалось
    (мережа/API), форвард ПРОДОВЖУЄТЬСЯ — тимчасова недоступність не
    блокує весь конвеєр. Повертає False (форвард ЗУПИНЕНО) лише коли EVA
    ЖИВО й ПОЗИТИВНО підтверджує скасування (статус 9/10); тоді ескалює в
    Telegram і позначає 'eva_cancelled_before_forward', щоб
    get_orders_ready_to_forward() більше не повертав це замовлення щоцикл
    (той самий фільтр-виняток, що вже діє для 'prom_cancelled_before_forward')."""
    if order.get("platform") != "eva":
        return True

    try:
        live = eva_orders_client.get_order(order["order_id"])
    except eva_orders_client.EvaAPIError as e:
        print(
            f"[order_router] EVA-статус {order['internal_order_id']} перевірити не вдалось "
            f"(fail-open, форвард продовжується): {e}",
            file=sys.stderr,
        )
        return True

    if (live or {}).get("status") not in _EVA_CANCELLED_STATUSES:
        return True

    message = (
        f"🛑 {order['internal_order_id']} (EVA #{order['order_id']}): замовлення СКАСОВАНО на EVA "
        f"(живий статус: {(live or {}).get('status')}), поки воно чекало передачі в Toysi.\n"
        f"Клієнт: {order.get('customer_name') or '?'}\n"
        "Форвард у Toysi ЗУПИНЕНО автоматично."
    )
    print(f"[order_router] {message}", file=sys.stderr)
    send_telegram_message(message)
    update_delivery_status(conn, order["internal_order_id"], status="eva_cancelled_before_forward")
    return False


def _check_epicentr_not_cancelled(conn, order: dict) -> bool:
    """Живий запит до Merchant API Епіцентру ПЕРЕД форвардом у Toysi (25.12.2026) — дзеркало _check_eva_not_cancelled, АЛЕ fail-CLOSED: недоступність API / невідомий
    статус = форвард ВІДКЛАДАЄТЬСЯ до наступного циклу (відправка в Toysi — реальні гроші, а скасоване на Епіцентрі замовлення форвардити не можна; затримка на цикл дешевша).
    Блокує (і позначає 'epicentr_cancelled_before_forward', щоб get_orders_ready_to_forward не повертав його щоцикл), коли statusCode — скасований/закритий/повернений або cancel != null.
    Лише platform='epicentr'."""
    if order.get("platform") != "epicentr":
        return True
    try:
        live = epicentr_client.get_order(order["order_id"])
    except epicentr_client.EpicentrAPIError as e:
        print(f"[order_router] Епіцентр-статус {order['internal_order_id']} перевірити не вдалось (fail-closed, форвард відкладено): {type(e).__name__}", file=sys.stderr)
        try:
            send_throttled_alert(f"epicentr_status_check:{order['internal_order_id']}",
                                 f"🟠 Епіцентр {order['internal_order_id']}: не вдалось перевірити статус перед передачею в Toysi ({type(e).__name__}) — форвард відкладено до наступного циклу.",
                                 cooldown_sec=3 * 60 * 60)
        except Exception:  # noqa: BLE001
            pass
        return False
    code = str((live or {}).get("statusCode") or "").strip()
    if code in _EPICENTR_DEAD_STATUSES or (live or {}).get("cancel") is not None:
        message = (
            f"🟠 Епіцентр {order['internal_order_id']} (№{order.get('platform_order_number') or order['order_id']}): замовлення СКАСОВАНО/ЗАКРИТО на Епіцентрі "
            f"(statusCode={code or '?'}), поки воно чекало передачі в Toysi.\nФорвард у Toysi ЗУПИНЕНО автоматично."
        )
        print(f"[order_router] {message}", file=sys.stderr)
        send_telegram_message(message)
        update_delivery_status(conn, order["internal_order_id"], status="epicentr_cancelled_before_forward")
        return False
    if not code:
        print(f"[order_router] Епіцентр {order['internal_order_id']}: у відповіді немає statusCode (fail-closed, форвард відкладено)", file=sys.stderr)
        return False
    return True


# Статуси Епіцентру, за яких замовлення НЕ можна передавати в Toysi (OrderStatusCodeEnum swagger; довідка statusyzamovlen): скасовано / відмова продавця / повернено (успішні closed/completed сюди НЕ входять).
_EPICENTR_DEAD_STATUSES = {"canceled", "canceled_by_merchant", "closed_merchant_rejection", "completed_merchant_rejection", "returned", "return_requested"}


def _check_rozetka_not_cancelled(conn, order: dict) -> bool:
    """Дзеркало _check_prom_not_cancelled()/_check_eva_not_cancelled() для
    Rozetka. Докстрінг Prom-гейта прямо позначав цей TODO: «Лише для prom —
    Rozetka ще не активна... додати за тим самим патерном, коли Rozetka реально
    стане активною». Вона активна (живі COD-замовлення), тож гейт потрібен.

    Живий rozetka_client.get_order_status() ПЕРЕД форвардом; якщо статус —
    скасувальний код (ROZETKA_CANCELLED_STATUSES, звірено apidoc/rozetka.md),
    форвард зупиняється, ескалація в Telegram, статус = 'rozetka_cancelled_
    before_forward' (той самий фільтр-виняток get_orders_ready_to_forward(),
    що вже діє для prom/eva).

    Fail-open — той самий принцип, що prom/eva: get_order_status() повертає
    None (не знайдено/None у відповіді) або кидає RozetkaAPIError (мережа/токен)
    → True (не блокуємо конвеєр через тимчасову недоступність перевірки).
    Повертає False лише коли Rozetka ЖИВО й ПОЗИТИВНО підтверджує скасування."""
    if order.get("platform") != "rozetka":
        return True

    try:
        live_status = rozetka_client.get_order_status(order["order_id"])
    except rozetka_client.RozetkaAPIError as e:
        print(
            f"[order_router] Не вдалось перевірити статус Rozetka #{order['order_id']} "
            f"перед форвардом ({e}) — fail-open, продовжуємо форвард.",
            file=sys.stderr,
        )
        return True

    if live_status is None or live_status not in rozetka_client.ROZETKA_CANCELLED_STATUSES:
        return True

    message = (
        f"🛑 {order['internal_order_id']} (Rozetka #{order['order_id']}): замовлення СКАСОВАНО на Rozetka "
        f"(живий статус: {live_status}), поки воно чекало передачі в Toysi.\n"
        f"Клієнт: {order.get('customer_name') or '?'}\n"
        "Форвард у Toysi ЗУПИНЕНО автоматично."
    )
    print(f"[order_router] {message}", file=sys.stderr)
    send_telegram_message(message)
    update_delivery_status(conn, order["internal_order_id"], status="rozetka_cancelled_before_forward")
    return False


def _maybe_send_rz_delivery_marking(conn, order: dict) -> bool:
    """RZ-Delivery-замовлення (carrier='rozetka_delivery') → створити ТТН (робить ПРОДАВЕЦЬ, не
    Toysi) + маркування в Toysi через юзербот, щоб постачальник здав посилку на пункт Rozetka.
    BEST-EFFORT, НІКОЛИ не піднімає виняток (як send_purchase_event — збій не валить order flow).

    Гейт «тестове на мій номер, наступні на Toysi» = env MARKING_TEST_MODE: '1' (ДЕФОЛТ) → на
    TEST_TARGET (номер власника, звірка); '0' → у реальний Toysi-чат (@admtoys). Один перемикач
    у .env, не щоразу. Юзербот-сесія й таргети — на VPS (telegram_userbot_client)."""
    if order.get("carrier") != "rozetka_delivery":
        return False
    iid = order["internal_order_id"]
    # Лічимо спробу ще ДО відправки — щоб при падінні (виняток/збій) спроба зарахувалась і
    # ретрай-пас рухався до ліміту, а не крутив нескінченно.
    attempts = bump_rz_marking_attempt(conn, iid)
    # Крок 1: створити RZ-Delivery-ТТН. Для RZ Delivery ТТН робить ПРОДАВЕЦЬ (МИ) через api-seller
    # (`create_delivery_ttn`) — Toysi не має доступу до нашого кабінета й на пункті не оформлює
    # (уточнення власника + Toysi 2026-08-20; контракт звірено на живій ТТН RMP-835110782).
    # Best-effort: збій створення ТТН не валить order flow і не блокує маркування.
    # ⚠️ ЗАХИСТ ВІД ДУБЛЯ реального відправлення: якщо ТТН уже створена (rozetka_delivery_ttn у
    # БД) — НЕ створюємо повторно, беремо збережену (аналог ukrposhta_ttn).
    ttn = order.get("rozetka_delivery_ttn")
    if not ttn:
        try:
            is_cod = order.get("payment_method") == "cod"
            cost = (sum(it.get("price", 0) * it.get("qty", 1) for it in (order.get("items") or []))
                    if is_cod else 0.0)
            resp = rozetka_client.create_delivery_ttn(order["order_id"], has_paid=not is_cod, cost=cost)
            ttn = rozetka_client.extract_delivery_ttn(resp)
            if ttn:
                mark_rozetka_delivery_ttn(conn, order["internal_order_id"], ttn)
            print(f"[order_router] RZ Delivery ТТН для {order['internal_order_id']}: "
                  f"{ttn or ('створено без track_num — ' + str(resp)[:150])}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 — best-effort, ТТН можна створити вручну/наступного разу
            print(f"[order_router] RZ Delivery ТТН НЕ створено (не критично) для "
                  f"{order.get('internal_order_id')}: {e}", file=sys.stderr)
    # Крок 2: маркування (з ТТН, якщо створилась) у Toysi. sent відстежуємо для прапорця/ретраю/алерту.
    sent = False
    try:
        import telegram_userbot_client
        test_mode = os.environ.get("MARKING_TEST_MODE", "1").strip() != "0"
        items = "; ".join(
            f"{it.get('qty', 1)}×{it.get('name', '')} (код {it.get('toysi_code', '')})"
            for it in (order.get("items") or [])
        )
        # Номер замовлення Toysi ВЕДЕ підпис — щоб їхні логісти зіставили наклейку з замовленням
        # (пряме прохання Toysi 2026-08-21). Далі — наш Rozetka-номер і ТТН (номер перевізника).
        toysi_no = order.get("toysi_order_id")
        # Друкований RMP-номер для наклейки+підпису. Self-heal: якщо збережений/створений ttn —
        # кур'єрський (723-...), беремо канонічний RMP із замовлення (інакше друк падає code 1005).
        print_ttn = rozetka_client.printable_delivery_ttn(order["order_id"], ttn) if ttn else None
        # Номер замовлення Toysi ВЕДЕ підпис — щоб їхні логісти зіставили наклейку з замовленням
        # (пряме прохання Toysi 2026-08-21). Далі — наш Rozetka-номер і ТТН (RMP).
        base = ((f"🟢 ROZETKA Delivery — Ваше замовлення №{toysi_no}\n" if toysi_no
                 else "🟢 ROZETKA Delivery\n")
                + f"(наш Rozetka-№ {order['internal_order_id']})\n"
                + (f"ТТН: {print_ttn}\n" if print_ttn else "")
                + f"Товар: {items}\n"
                f"Пункт видачі: {order.get('np_branch', '')}\n"
                f"Отримувач: {order.get('customer_name', '')}, тел {order.get('phone', '')}\n")
        file_caption = base + "Наклейка ТТН — у файлі. Дякую!"
        dest = "тест (номер власника)" if test_mode else "РЕАЛЬНИЙ Toysi (@admtoys)"
        # Крок 2а: наклейка (PDF) — САМ СЕНС маркування (Toysi клеїть її на посилку; доступу до
        # нашого кабінета Rozetka вони не мають, самі роздрукувати не можуть). Тож маркування
        # вважаємо надісланим (sent=True) ЛИШЕ коли РЕАЛЬНО пішов файл. Якщо файл не пішов —
        # НЕ шлемо текст (він без наклейки не дієвий, а раніше ще й брехливо казав «у файлі»):
        # лишаємо sent=False → ретрай-пас допробує файл наступного циклу, а на вичерпанні спроб
        # спрацює _alert_marking_failed (алерт НАМ, не Toysi). Це закриває інцидент 100451689.
        sent_file = False
        if print_ttn:
            try:
                pdf = rozetka_client.fetch_delivery_label(print_ttn)
                _fname = (f"zamovlennia_{toysi_no}_ttn_{print_ttn}.pdf" if toysi_no
                          else f"rozetka_ttn_{print_ttn}.pdf")   # номер Toysi у назві — для матчингу логістами
                telegram_userbot_client.send_marking_file(
                    pdf, filename=_fname, caption=file_caption, to_toysi=not test_mode)
                sent_file = True
                print(f"[order_router] RZ Delivery наклейка-PDF {order['internal_order_id']} "
                      f"({print_ttn}) → {dest}: надіслано файлом", file=sys.stderr)
            except Exception as e:  # noqa: BLE001 — не шлемо текст-брехню; ретрай допробує файл
                print(f"[order_router] RZ Delivery наклейку-PDF не надіслано (буде ретрай, "
                      f"без тексту) для {order.get('internal_order_id')} ({print_ttn}): {e}",
                      file=sys.stderr)
        sent = sent_file
    except Exception as e:  # noqa: BLE001 — best-effort, не валимо order flow
        print(f"[order_router] RZ Delivery маркування не надіслано (не критично) для "
              f"{order.get('internal_order_id')}: {e}", file=sys.stderr)
    # Надійність: успіх → прапорець (ретрай більше не чіпає); вичерпані спроби без успіху → алерт РАЗ
    # (attempts дорівнює MAX рівно на одному проході, бо get_rz_markings_to_retry далі його не бере).
    if sent:
        mark_rz_marking_sent(conn, iid)
    elif attempts >= MAX_MARKING_ATTEMPTS:
        _alert_marking_failed(order, attempts, ttn)
    return sent


SITE_RECEIPT_HEADER = "PlutusToys · plutustoys.com.ua"   # шапка чека онлайн-оплати: назва магазину (власник 13.10)


def _receipt_ref(order) -> str:
    """Номер замовлення для алертів про чек: довгий internal id (+ короткий для покупця, якщо є) — у footer чека тепер КОРОТКИЙ."""
    oid = order.get("internal_order_id")
    pn = order.get("public_number")
    return f"{oid} (№ для клієнта {pn})" if pn else str(oid)


def _receipt_search_hint(order) -> str:
    """Як людині знайти чек у Checkbox: footer «замовлення <короткий номер або довгий>», номер платежу LiqPay, сума й дата. Без цього «чека не знайдено» → хибне зняття claim → дубль фіскального чека."""
    shown = order.get("public_number") or order.get("order_id")
    pid = (order.get("liqpay_payment_id") or "").strip()
    return f"footer «замовлення {shown}»" + (f", «LiqPay payment_id {pid}»" if pid else "") + ", а також за сумою й датою оплати"


def _ensure_site_prepaid_receipt(conn, order: dict, test_mode: bool = False, include_eva: bool = False, include_prom: bool = False, include_all: bool = False) -> bool:
    """Фіскальний чек ПРРО Checkbox SELL/CASHLESS на передоплату. ЧЕК ВИДАЄТЬСЯ ЛИШЕ КОЛИ ПОСИЛКУ ПЕРЕДАНО ПЕРЕВІЗНИКУ (рішення власника 01.01.2027, receipt_trigger); до того функція
    повертає True без чека і замовлення йде постачальнику. Перевірки суми/групи/claim виконуються завжди. True — можна рухатись далі (не наш випадок / чек уже є / видано щойно / ще не
    відправлено); False — чек виписати не можна (money-safety, чужий claim, збій Checkbox) + алерт. Текст чека: номер платежу LiqPay і номер замовлення; сума = позиції замовлення, для сайту
    мусить збігатися з site_charged_total (None = fail-closed).
    ЗАХИСТ ВІД ДУБЛЯ РЕАЛЬНОГО ЧЕКА (аудит #698): (1) стан читається ЗІ СВІЖОЇ БД, не зі знімка order (знімок міг бути зроблений
    до 70-МБ фетчу каталогу, коли паралельний процес уже видав чек); (2) АТОМАРНИЙ claim (orders.receipt_claim_at) перед викликом Checkbox: другий процес отримує False; (3) claim знімається ЛИШЕ
    коли відомо, що чек НЕ створено (відмова до POST або HTTP 4xx); при невідомому результаті (таймаут/обрив/5xx/нечитабельна відповідь — `maybe_created`) claim ЛИШАЄТЬСЯ й іде алерт
    «звір у кабінеті Checkbox»: другого чека автоматично не буде; (4) збій запису прапорця ПІСЛЯ успішного чека не губить чек: ретрай + алерт, замовлення продовжує шлях (чек є).
    ЗМІШАНИЙ кошик (два замовлення з однаковим site_group_id — Toysi і RT — під одну оплату): ОДИН чек на всю оплату з позиціями обох частин; claim і прапорець — на ПЕРШІЙ частині групи, id чека й прапорець копіюються на другу.
    Sandbox LiqPay: реальний фіскальний чек на тестовий платіж не видається (SITE_RECEIPT_IN_SANDBOX=1 вмикає свідомо)."""
    platforms = ("site",) + (("eva",) if include_eva else ()) + (("prom",) if include_prom else ()) + (("eva", "prom", "rozetka", "epicentr") if include_all else ())
    if test_mode or order.get("platform") not in platforms or order.get("payment_method") != "prepaid" or not order.get("payment_confirmed"):
        return True        # include_eva/include_prom=True ЛИШЕ з конвеєра RT (rt_order_runner): звичайні EVA/Prom-замовлення з Toysi, як і раніше, отримують чек від трекера ПІСЛЯ форварду (аудит #938 B1; Prom+RT — 22.11.2026)
    oid = order["internal_order_id"]
    is_eva = order.get("platform") != "site"                # будь-який маркетплейс: той самий безпечний шлях (claim, невідомий результат → без другого чека), без LiqPay-специфіки (змінна історично зветься is_eva)
    import liqpay_client
    if not is_eva and liqpay_client.LIQPAY_SANDBOX and os.environ.get("SITE_RECEIPT_IN_SANDBOX", "0") != "1":
        print(f"[order_router] LiqPay у sandbox: реальний фіскальний чек для {oid} НЕ видається (SITE_RECEIPT_IN_SANDBOX=1 вмикає)", file=sys.stderr)
        return True

    def _alert(key_suffix: str, text: str) -> None:
        try:
            send_throttled_alert(f"site_prepaid_receipt:{oid}:{key_suffix}", text, cooldown_sec=6 * 60 * 60)
        except Exception as ae:  # noqa: BLE001
            print(f"[order_router] алерт про чек не надіслано: {type(ae).__name__}", file=sys.stderr)

    # ЗМІШАНИЙ кошик (два замовлення — Toysi і RT — під ОДНУ оплату LiqPay; рішення власника 23.10.2026: «покупцю чек один»): ОДИН фіскальний чек на всю оплату з позиціями ОБОХ частин.
    # Стан і claim чека живуть на ПЕРШІЙ частині групи (rid_oid), хто б із двох замовлень не дійшов сюди першим: це гарантує рівно один чек (атомарний claim на одному рядку).
    group = None
    rid_oid = oid
    _group_note = ""
    gid = None if is_eva else order.get("site_group_id")
    if gid:
        kids = get_group_children(conn, gid)
        if len(kids) != 2 or not all(k.get("payment_confirmed") for k in kids):
            print(f"[order_router] Чек змішаної оплати НЕ видано для {oid}: група {gid} неповна або не всі частини оплачені (частин {len(kids)})", file=sys.stderr)
            _alert("group", f"🔴 Чек змішаного замовлення {_receipt_ref(order)}: група {gid} неповна або не всі її частини оплачені (знайдено частин: {len(kids)}) — чек НЕ видано (money-safety), замовлення не передається. "
                            "Розбери вручну (mixed_order_lookup.py).")
            return False
        group = kids
        rid_oid = kids[0]["internal_order_id"]
        _gsum = sum(float(k.get("site_charged_total") or 0) for k in kids)
        _group_note = (f" [ЗМІШАНЕ замовлення: чек на ВСЮ оплату {_gsum:g} грн; claim і прапорець чека — на рядку {rid_oid} (№ для клієнта {kids[0].get('public_number') or '—'}); "
                       f"LiqPay payment_id {(kids[0].get('liqpay_payment_id') or '—')}]")

    registered_at, claim_at = get_receipt_state(conn, rid_oid)    # свіже читання БД
    ref = _receipt_ref(order) + _group_note
    if registered_at:
        order["checkbox_ettn_registered_at"] = registered_at
        if rid_oid != oid:                                         # друга частина групи: чек уже виданий на всю оплату — копіюємо прапорець і id чека на цей рядок
            row = conn.execute("SELECT checkbox_receipt_id FROM orders WHERE internal_order_id = ?", (rid_oid,)).fetchone()
            _own_reg, _ = get_receipt_state(conn, oid)
            if not _own_reg:
                mark_checkbox_ettn_registered(conn, oid, (row[0] if row else None))
                conn.commit()
        return True
    if claim_at:                                                    # чек уже виписує інший процес, або результат невідомий
        _alert("claim", f"🔴 Чек на онлайн-оплату {ref}: claim виписування взято {claim_at}, але прапорця «чек видано» нема. Або чек виписує інший процес зараз, або результат невідомий "
                        "(таймаут/обрив). Другий чек автоматично НЕ видається. Звір у кабінеті Checkbox, чи є чек (шукай за " + _receipt_search_hint(group[0] if group else order) + "); якщо є, проставити checkbox_ettn_registered_at, "
                        "якщо нема, зняти receipt_claim_at (для групи — на рядку " + rid_oid + "), але СПЕРШУ зачекай один цикл (~15 хв): це може бути паралельний процес.")
        return False

    try:
        from checkbox_client import create_receipt
        from order_status_tracker import _receipt_goods_from_order
        goods = [g for k in (group or [order]) for g in _receipt_goods_from_order(k)]
        total = round(sum(float(g["price"]) * g.get("qty", 1) for g in goods), 2)
        if is_eva:
            if total <= 0:
                raise ValueError("сума позицій EVA-замовлення ≤ 0: чек НЕ видано (money-safety)")
            _market = {"eva": "EVA", "prom": "Prom", "rozetka": "Rozetka", "epicentr": "Epicentr"}[order.get("platform")]
            footer = f"{_market} замовлення {order.get('order_id')}"
        else:
            charged = order.get("site_charged_total")
            if group:
                _parts = [k.get("site_charged_total") for k in group]
                charged = None if any(x is None for x in _parts) else sum(float(x) for x in _parts)      # сума ОДНОЇ оплати = сума зафіксованих сум обох частин
            if charged is None:
                raise ValueError("немає зафіксованої при оформленні суми (site_charged_total): чек НЕ видано (money-safety)")
            if abs(total - float(charged)) > 0.01:
                raise ValueError(f"сума позицій {total} ≠ зафіксована при оформленні {charged}: чек НЕ видано (money-safety), розберіть вручну")
            _main = group[0] if group else order                 # для групи — перша частина: її номер бачить покупець (сторінка подяки/бот)
            pid = (_main.get("liqpay_payment_id") or "").strip()
            # у чеку покупець бачить ТОЙ САМИЙ номер, що на сторінці подяки й у боті — короткий PT-NNNNNN (власник 21.10.2026); старі замовлення без нього — довгий. Машинний ключ чека (order_id=oid) лишається довгим.
            footer = (f"LiqPay payment_id {pid}; " if pid else "") + f"замовлення {_main.get('public_number') or _main.get('order_id')}"
    except Exception as e:  # noqa: BLE001 — до claim: чек точно не створювався
        print(f"[order_router] Чек онлайн-оплати НЕ видано для {oid}: {type(e).__name__}: {e}", file=sys.stderr)
        _alert("prep", f"🔴 Чек Checkbox на онлайн-оплату НЕ видано для {_receipt_ref(order)}: {str(e)[:300]}. Замовлення постачальнику не передається. "
                       "Наступний цикл (~15 хв) повторить; якщо повторюється, розберіть суму/дані замовлення.")
        return False

    # 01.01.2027 (власник): чек лише коли посилку вже передано перевізнику — не за замороженою сумою. Ще не передано →
    # True (замовлення йде далі), чек видасть прохід receipt_trigger.issue_due_prepaid_receipts.
    if not any(receipt_trigger.parcel_handed_over(o) for o in (group or [order])):
        return True

    if not claim_receipt(conn, rid_oid):
        return False                                                # інший процес виграв claim між читанням і UPDATE
    conn.commit()                                                   # claim має бути видимий іншим процесам ДО виклику Checkbox
    try:
        result = create_receipt(goods=goods, payment_type="CASHLESS", total_amount=total, order_id=rid_oid,
                                customer_phone=order.get("phone"), footer=footer, customer_email=order.get("email"),
                                header=(None if is_eva else SITE_RECEIPT_HEADER))
    except Exception as e:  # noqa: BLE001
        print(f"[order_router] Чек онлайн-оплати НЕ видано для {oid}: {type(e).__name__}: {e}", file=sys.stderr)
        if getattr(e, "maybe_created", False):
            _alert("unknown", f"🔴 Чек на онлайн-оплату {ref}: відповідь Checkbox не отримано чи нечитабельна ({str(e)[:200]}); чек МІГ бути створений. Автоматичного повтору НЕ буде (щоб не було дубля "
                              "фіскального чека): звір у кабінеті Checkbox (шукай за " + _receipt_search_hint(group[0] if group else order) + "); якщо чек є, проставити checkbox_ettn_registered_at, якщо нема, зняти receipt_claim_at.")
        else:
            release_receipt_claim(conn, rid_oid)
            conn.commit()
            _alert("fail", f"🔴 Чек Checkbox на онлайн-оплату НЕ видано для {ref}: {str(e)[:300]}. Посилку вже передано перевізнику, а фіскального чека нема. "
                           "Наступний цикл (~15 хв) повторить; якщо повторюється, перевір зміну/ключ Checkbox; ручний чек у кабінеті Checkbox, далі позначити checkbox_ettn_registered_at.")
        return False

    receipt_id = result.get("id") if isinstance(result, dict) else None
    for attempt in range(3):                                        # чек ВЖЕ видано: прапорець мусить записатися (ретрай), інакше наступний цикл не знатиме про чек
        try:
            mark_checkbox_ettn_registered(conn, rid_oid, receipt_id)
            if rid_oid != oid:
                mark_checkbox_ettn_registered(conn, oid, receipt_id)        # чек на всю групу: id чека й прапорець — на обох частинах
            conn.commit()
            break
        except Exception as me:  # noqa: BLE001
            print(f"[order_router] прапорець чека для {oid} не записано (спроба {attempt + 1}): {type(me).__name__}: {me}", file=sys.stderr)
            time.sleep(0.5)
    else:
        _alert("flag", f"🔴 Чек на онлайн-оплату {ref} ВИДАНО (receipt_id={receipt_id}), але прапорець у БД не записано (БД заблокована?). Другий чек не буде видано (claim лишився). "
                       f"Проставити checkbox_ettn_registered_at/checkbox_receipt_id вручну.")
    order["checkbox_ettn_registered_at"] = "set"
    print(f"[order_router] Чек Checkbox (CASHLESS) видано (посилку передано перевізнику): {oid} (receipt_id={receipt_id})")
    return True


def _has_rt_items(order: dict) -> bool:
    return any(str((it or {}).get("toysi_code") or "").strip().lower().startswith("rt-") for it in (order.get("items") or []))


def _has_kv_items(order: dict) -> bool:
    """Позиції KIDDISVIT (id «kv-…» / «kvu-…» — «Уцінка»): окремий постачальник, у Toysi не існують."""
    return any(str((it or {}).get("toysi_code") or "").strip().lower().startswith(("kv-", "kvu-")) for it in (order.get("items") or []))


def _has_legacy_dropt_items(order: dict) -> bool:
    # Захист ІСТОРИЧНИХ замовлень: постачальника прибрано 16.11.2026, але в БД можуть лишитись замовлення з id «dropt-…» — у Toysi їх не передаємо ніколи.
    return any(str((it or {}).get("toysi_code") or "").strip().lower().startswith("dropt-") for it in (order.get("items") or []))


def _site_still_routable(conn, order: dict) -> bool:
    """Замовлення САЙТУ перечитується з БД безпосередньо перед передачею: власник міг скасувати його в панелі (orders_admin.act) або воно утримане як підозріле (site_order_guard, status 'held_review')
    ПІСЛЯ того, як get_orders_ready_to_forward віддав кандидата (аудит #2716, п.2). Збій читання = не блокуємо (як було до цього)."""
    if order.get("platform") != "site":
        return True
    try:
        row = conn.execute("SELECT status, cancelled_at FROM orders WHERE internal_order_id = ?", (order.get("internal_order_id"),)).fetchone()
    except Exception:  # noqa: BLE001
        return True
    if row is None:
        return True
    if row[0] in ("cancelled", "held_review") or row[1]:
        print(f"[order_router] {order.get('internal_order_id')}: скасовано/утримано — НЕ передаю (status={row[0]})")
        return False
    return True


def route_order(conn, order: dict, test_mode: bool = False, toysi_catalog: dict = None) -> None:
    if not _ensure_site_prepaid_receipt(conn, order, test_mode):
        return
    if not _site_still_routable(conn, order):
        return
    if not _check_prom_not_cancelled(conn, order):
        return
    if not _check_eva_not_cancelled(conn, order):
        return
    if not _check_rozetka_not_cancelled(conn, order):
        return
    if not _check_epicentr_not_cancelled(conn, order):
        return

    # P0-6: якщо викликач не передав каталог (напр. service_watchdog.py's
    # check_unforwarded_orders(), який викликає route_order() напряму) —
    # завантажуємо самі, щоб перевірка діяла незалежно від того, звідки
    # прийшов виклик. Порожній каталог (мережева помилка/немає ключа) не
    # блокує передачу — best-effort: краще ризикнути застарілим
    # припущенням "в наявності", ніж зупинити весь конвеєр через
    # тимчасову недоступність фіда Toysi.
    if _has_legacy_dropt_items(order):
        print(f"[order_router] {order['internal_order_id']}: історична позиція «dropt-…» (постачальника прибрано) — НЕ передається в Toysi, обробка вручну")
        return
    if _has_kv_items(order):
        # KIDDISVIT (17.11.2026): позиції «kv-…»/«kvu-…» у Toysi не існують — автоформард неможливий. Поки нема раннера KIDDISVIT, шлях — вручну (замовлення в B2B-кабінеті + наша ТТН); панель покаже «оплачено, нікуди не передано».
        print(f"[order_router] {order['internal_order_id']}: містить kv-позиції (KIDDISVIT) — НЕ передається в Toysi, обробка вручну (кабінет B2B)", file=sys.stderr)
        return
    if _has_rt_items(order):
        # Позиції партнера RoyalToys (id «rt-…») у Toysi не існують: автоформард неможливий (Toysi відхилив би або взяв чужий код). Шлях — вручну:
        # замовлення в кабінеті RoyalToys + наша ТТН (np_ttn). Лишаємо в черзі; watchdog нагадає, якщо застрягло.
        print(f"[order_router] {order['internal_order_id']}: містить rt-позиції (RoyalToys) — НЕ передається в Toysi, обробка вручну (кабінет RoyalToys + np_ttn)", file=sys.stderr)
        return

    if toysi_catalog is None:
        toysi_catalog = fetch_toysi_catalog()

    if toysi_catalog:
        in_stock, shortage_detail = _check_toysi_stock(order, toysi_catalog)
        if not in_stock:
            if not order.get("stock_alert_sent_at"):
                message = (
                    f"⚠️ {order['internal_order_id']}: живий залишок Toysi зараз "
                    f"недостатній — {shortage_detail}. Замовлення НЕ передано в Toysi, "
                    "спробуємо знову наступного циклу (можливо, тимчасово)."
                )
                print(f"[order_router] {message}", file=sys.stderr)
                if send_telegram_message(message):
                    mark_stock_alert_sent(conn, order["internal_order_id"])
            else:
                print(
                    f"[order_router] {order['internal_order_id']}: залишок Toysi досі "
                    f"недостатній ({shortage_detail}) — алерт вже надсилався, повторюємо мовчки",
                    file=sys.stderr,
                )
            return
        elif order.get("stock_alert_sent_at"):
            clear_stock_alert(conn, order["internal_order_id"])

    if test_mode:
        # Toysi документує api_mode=test буквально: "заказ не будет обрабатываться
        # менеджером" — не списує депозит, не потрапляє в "Історію замовлень",
        # ефемерний (авто-видалення через 41 день чи одразу при повторній передачі
        # з тим самим internal_order_id в реальному режимі). Реальний випадок
        # (замовлення №414634349, 2026-07-08): продакшн-виклик мовчки йшов у
        # test_mode за замовчуванням тижнями — Toysi відповідав response_code=1,
        # "успіх" виглядав правдоподібно, але жодне замовлення реально не
        # створювалось. Тому test_mode тепер за замовчуванням False, а якщо його
        # все ж передали True — сигналимо голосно, а не мовчки.
        warning = (
            f"⚠️ order_router: {order['internal_order_id']} передається в Toysi з "
            "test_mode=True — Toysi НЕ створить реальне замовлення (не спише депозит, "
            "не з'явиться в Історії замовлень). Якщо це не навмисний ручний тест — "
            "перевір виклик route_order()/route_pending_orders()."
        )
        print(warning, file=sys.stderr)
        if not send_telegram_message(warning):
            print("[order_router] Не вдалося надіслати попередження про test_mode у Telegram", file=sys.stderr)

    carrier = order.get("carrier", "nova_poshta")
    ukrposhta_shipment = None
    if carrier == "ukrposhta":
        # ТТН/етикетку створюємо ДО передачі в Toysi — якщо Укрпошта API
        # недоступне (чи UKRPOSHTA_API_KEY ще не задано), немає сенсу
        # реєструвати замовлення в Toysi, яке нічим відправити.
        ukrposhta_shipment = _create_ukrposhta_shipment(order)
        if ukrposhta_shipment is None:
            return

    _hold = site_np_hold_reason(order, None)
    if _hold:
        # НЕ передаємо в Toysi (там воно стане «адресною доставкою» невідомо куди): лишаємо в черзі, алертимо власника (тротлінг 6 год на замовлення).
        # Звільнити: виправити np_branch/np_warehouse_number у orders.db (або скасувати замовлення) — наступний цикл підхопить.
        _msg = (f"🛑 {order['internal_order_id']}: замовлення сайту НЕ передано в Toysi — {_hold}. "
                "Уточніть відділення НП у клієнта (телефон у замовленні) і виправіть np_branch/np_warehouse_number, або скасуйте (оплачену передоплату — з поверненням коштів).")
        print(f"[order_router] {_msg}", file=sys.stderr)
        try:
            send_throttled_alert(f"site_np_hold:{order['internal_order_id']}", _msg, cooldown_sec=6 * 60 * 60)
        except Exception as e:  # noqa: BLE001
            print(f"[order_router] алерт про утримання не надіслано: {type(e).__name__}", file=sys.stderr)
        return

    toysi_order = build_toysi_order(order)
    if toysi_order is None:
        # НП CityRef ще не резолвнувся, час очікування не вичерпано (build_toysi_order сама
        # залогувала причину) — замовлення лишається неформардженим, наступний цикл
        # order_pipeline (route_pending_orders) спробує знову.
        return
    if carrier == "ukrposhta":
        # Прийнято Toysi без помилки (перевірено емпірично 2026-07-10), але
        # НЕ створює реальне відправлення на боці Toysi — Укрпошта в них не
        # інтегрована. Це лише інформативне поле для замовлення в їхній системі.
        toysi_order["shipping_carrier_name"] = "Укрпошта"
    elif carrier == "rozetka_delivery":
        # RZ Delivery: перевізник у замовленні = ROZETKA Delivery, а не дефолт «Новая почта»
        # (щоб авто-підтяжка Toysi не конфліктувала з маркуванням @admtoys). Місто вже
        # передається в build_toysi_order (shipping_city_name з np_branch, напр. «Київ»).
        toysi_order["shipping_carrier_name"] = ROZETKA_DELIVERY_TOYSI_CARRIER
    result = submit_order(toysi_order, test_mode=test_mode)

    if result["accepted"] and test_mode:
        # Не позначаємо forwarded_to_toysi_at/status='forwarded_to_supplier' — це
        # передбачило б, що order_status_tracker.py/watchdog починають відстежувати
        # РЕАЛЬНЕ виконання замовлення, якого в test_mode не існує.
        print(
            f"[order_router] Тестова відправка {order['internal_order_id']} прийнята "
            f"Toysi (toysi_order_id={result.get('toysi_order_id')}, api_mode=test) — "
            "НЕ позначено як передане, це не реальне замовлення",
            file=sys.stderr,
        )
    elif result["accepted"]:
        toysi_id = result.get("toysi_order_id")
        mark_forwarded_to_toysi(conn, order["internal_order_id"], str(toysi_id) if toysi_id is not None else "")
        _update_marketplace_status(order)
        # Meta Conversions API — подія Purchase у момент передачі в Toysi (STATUS.md
        # найновіше-13/14). Best-effort: send_purchase_event() ніколи не піднімає виняток
        # і тихо no-op'ить без META_DATASET_ID/META_CONVERSIONS_API_TOKEN у .env. Той самий
        # момент і той самий принцип «не ламати order flow», що й _update_marketplace_status.
        send_purchase_event(order)
        # Прокидаємо номер замовлення Toysi в order — маркування RZ Delivery має його показати, щоб
        # логісти Toysi зіставили наклейку з їхнім замовленням (пряме прохання Toysi 2026-08-21).
        if toysi_id is not None:
            order["toysi_order_id"] = toysi_id
        _maybe_send_rz_delivery_marking(conn, order)   # RZ Delivery → ТТН + маркування (best-effort)
        dup_note = " (дублікат — вже існував у Toysi)" if result["is_duplicate"] else ""
        if ukrposhta_shipment:
            mark_ukrposhta_shipment(
                conn, order["internal_order_id"], ukrposhta_shipment["ttn"], ukrposhta_shipment["sticker_path"],
            )
            print(
                f"[order_router] Укрпошта: {order['internal_order_id']} -> ТТН "
                f"{ukrposhta_shipment['ttn']}, передано Toysi (toysi_order_id={toysi_id}){dup_note} — "
                "ЧЕКАЄ РУЧНОГО внесення ТТН/етикетки в toysi.ua/lk"
            )
        else:
            print(
                f"[order_router] Передано Toysi: {order['internal_order_id']} -> "
                f"toysi_order_id={toysi_id}{dup_note}"
            )
    elif result["should_retry"]:
        print(
            f"[order_router] Тимчасова помилка, спробуємо в наступному циклі: "
            f"{order['internal_order_id']} — {result['message']}",
            file=sys.stderr,
        )
        # response_code=5 ("Невірний auth_user або auth_key") тепер should_retry
        # (див. toysi_order_submit.submit_order) — замовлення лишається в черзі й
        # переспробується щоцикл. Але без алерту цей ретрай тихий: замовлення
        # доїде в Toysi лише коли хтось помітить і полагодить ключ. Самодіагностований
        # throttled-алерт (1/3год) — щоб конфіг-проблема з TOYSI_API_KEY не ховала
        # живе замовлення (інцидент 904194938, 2026-08-25). Код 3 (звичайний
        # тимчасовий збій Toysi) не алертимо — він розсмоктується сам.
        if result.get("response_code") == 5:
            send_throttled_alert(
                "toysi_submit_auth",
                f"🔴 Toysi відхиляє авторизацію (response_code=5) при передачі "
                f"{order['internal_order_id']}. Замовлення в черзі, але НЕ доїде в Toysi, "
                "поки не полагодять TOYSI_API_KEY/TOYSI_AUTH_USER у .env на VPS "
                "(значення — toysi.ua → API, або відновити з .env.bak).",
            )
    else:
        update_delivery_status(conn, order["internal_order_id"], status="toysi_error")
        print(
            f"[order_router] ПОМИЛКА даних замовлення {order['internal_order_id']}: "
            f"response_code={result['response_code']} — {result['message']}",
            file=sys.stderr,
        )


def _alert_marking_failed(order: dict, attempts: int, ttn: str) -> None:
    """Самодіагностичний алерт власнику: замовлення передано в Toysi, але наклейку не вдалось
    надіслати за MAX_MARKING_ATTEMPTS спроб. Каже ЙМОВІРНУ причину + готову ручну команду
    (правило власника: запобіжник має сам казати, чому впав і що робити). Best-effort."""
    iid = order.get("internal_order_id")
    toysi_no = order.get("toysi_order_id")
    # Друкований RMP-номер для ручної команди (raw ttn може бути кур'єрським → друк відхилив би 1005).
    try:
        ttn = rozetka_client.printable_delivery_ttn(order.get("order_id"), ttn) or ttn
    except Exception:  # noqa: BLE001 — алерт best-effort, лишаємо як є
        pass
    msg = (
        f"🚨 RZ Delivery: наклейку для {iid} (Toysi №{toysi_no or '?'}, ТТН {ttn or '—'}) "
        f"НЕ надіслано за {attempts} спроб. Замовлення В Toysi передано, але маркування не пішло.\n"
        f"Ймовірна причина: відпала сесія юзербота (перезалогінь `telegram_userbot_login.py` на VPS) "
        f"або Rozetka не віддала етикетку.\n"
    )
    if ttn:
        msg += (
            f"Надіслати вручну на VPS:\n"
            f"/opt/plutustoys/venv/bin/python3 -c \"import rozetka_client, telegram_userbot_client as tg; "
            f"t='{ttn}'; tg.send_marking_file(rozetka_client.fetch_delivery_label(t), "
            f"filename='zamovlennia_{toysi_no}_ttn_'+t+'.pdf', "
            f"caption='ROZETKA Delivery №{toysi_no}, ТТН '+t, to_toysi=True)\""
        )
    try:
        send_telegram_message(msg)
    except Exception as e:  # noqa: BLE001 — алерт best-effort, не валимо цикл
        print(f"[order_router] алерт про непереслане маркування не надіслано: {e}", file=sys.stderr)


def _retry_pending_rz_markings(conn) -> None:
    """Допослати RZ-Delivery-маркування, що передались у Toysi, але наклейка ще не пішла (напр.
    сесія юзербота падала в момент передачі). Кожен прогін пайплайна — ще одна спроба, до ліміту;
    алерт вилітає з _maybe_send_rz_delivery_marking на вичерпанні спроб. Закриває тиху втрату наклейки."""
    pending = get_rz_markings_to_retry(conn, MAX_MARKING_ATTEMPTS)
    if not pending:
        return
    print(f"[order_router] RZ Delivery: {len(pending)} непересланих маркувань — ретрай", file=sys.stderr)
    for order in pending:
        _maybe_send_rz_delivery_marking(conn, order)


def _issue_kv_receipts(conn, test_mode: bool = False) -> None:
    """Фіскальні чеки передоплати для KIDDISVIT-замовлень сайту (kv-/kvu-): вони не йдуть у route_order() (get_orders_ready_to_forward їх виключає), тож чек виписується ТУТ — тим самим безпечним шляхом
    (_ensure_site_prepaid_receipt: claim, невідомий результат → без другого чека, money-safety суми). Збій одного замовлення не валить цикл (алерт усередині)."""
    try:
        orders = get_kv_orders_needing_receipt(conn)
    except Exception as e:  # noqa: BLE001
        print(f"[order_router] чеки KIDDISVIT: запит не вдався ({type(e).__name__}: {str(e)[:160]}) — пропущено цикл", file=sys.stderr)
        return
    for order in orders:
        try:
            _ensure_site_prepaid_receipt(conn, order, test_mode)
            conn.commit()
        except Exception as e:  # noqa: BLE001
            print(f"[order_router] чек KIDDISVIT {order.get('internal_order_id')}: збій {type(e).__name__}: {str(e)[:160]}", file=sys.stderr)


def route_pending_orders(test_mode: bool = False) -> None:
    init_db()  # гарантувати наявність колонок (міграція ідемпотентна) навіть при standalone-запуску
    with get_connection() as conn:
        candidates = get_orders_ready_to_forward(conn)
        if candidates:
            # P0-6: один живий фетч каталогу Toysi на весь цикл, не на кожне
            # замовлення окремо — той самий каталог, свіжий на момент ЦЬОГО
            # прогону order_pipeline.py, а не кешована копія з генерації фіда.
            toysi_catalog = fetch_toysi_catalog()
            for order in candidates:
                route_order(conn, order, test_mode=test_mode, toysi_catalog=toysi_catalog)
        else:
            print("[order_router] Немає замовлень, готових до передачі")
        # Ретрай непересланих RZ-Delivery-маркувань — біжить НЕЗАЛЕЖНО від наявності нових замовлень
        # (раніше при порожньому candidates був ранній return, і ретрай не мав би шансу).
        _retry_pending_rz_markings(conn)
        _issue_kv_receipts(conn, test_mode)      # чеки передоплати KIDDISVIT-замовлень (у route_order вони не потрапляють)


if __name__ == "__main__":
    route_pending_orders()
