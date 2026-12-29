import os
import re
import sys
import threading
import time

import requests
from dotenv import load_dotenv

load_dotenv()

NP_API_KEY  = os.environ.get("NP_API_KEY", "")
NP_API_URL  = "https://api.novaposhta.ua/v2.0/json/"
REQUEST_TIMEOUT = 15


class NovaPoshtaAPIError(Exception):
    """API явно відмовив обслуговувати запит (немає ключа, мережева помилка,
    невалідна відповідь, або success:false — зламаний/протермінований ключ,
    ліміт запитів, некоректний запит). На відміну від порожнього результату
    пошуку (місто/відділення дійсно не знайдено), це не нормальний стан —
    виклик вище має повідомити про проблему з API, а не "не знайдено".

    rejected=True — НП ЯВНО відхилила запит (відповідь success:false): дію вона не виконала. rejected=False (за замовчуванням) — результат дії невідомий
    (збій з'єднання/таймаут, не-JSON відповідь): запит міг дійти й виконатись. Це розрізнення потрібне створенню ТТН (автоповтор лише коли ТТН точно нема)."""
    rejected = False


def _call(model_name: str, called_method: str, method_properties: dict, api_key: str | None = None) -> list:
    api_key = api_key or NP_API_KEY
    if not api_key:
        raise NovaPoshtaAPIError(
            "не заданий NP_API_KEY. Безкоштовний ключ реєструється на novaposhta.ua "
            "(особистий кабінет -> Налаштування -> API). Окремий бізнес-акаунт НЕ потрібен. "
            "Додайте NP_API_KEY=... у .env"
        )

    payload = {
        "apiKey": api_key,
        "modelName": model_name,
        "calledMethod": called_method,
        "methodProperties": method_properties,
    }
    try:
        response = requests.post(NP_API_URL, json=payload, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        raise NovaPoshtaAPIError(f"помилка з'єднання: {e}") from e

    try:
        data = response.json()
    except ValueError:
        raise NovaPoshtaAPIError(f"невалідна відповідь (не JSON): {response.text[:300]}")

    if not data.get("success"):
        errors = data.get("errors") or data.get("errorCodes") or []
        _rej = NovaPoshtaAPIError(f"API повернув помилку: {errors}")
        _rej.rejected = True        # success:false — НП відмовила явно, дію не виконано
        raise _rej

    return data.get("data", [])


def find_city(city_name: str, area_hint: str = "", limit: int = 5) -> dict:
    """Шукає місто за назвою. Повертає {"ref":.., "name":..} найбільш релевантного збігу,
    або None, якщо міста дійсно немає в довіднику Нової Пошти.
    Піднімає NovaPoshtaAPIError, якщо сам запит до API не вдався (окрема причина від "не знайдено").

    area_hint — назва області (без "обл.", напр. "Київська"), якщо вона була
    в вихідній адресі. Багато сіл/селищ мають однакову назву в кількох
    областях (Миколаївка, Іванівка тощо) — без area_hint перший результат
    getCities може виявитись зовсім іншим населеним пунктом. Якщо area_hint
    задано, і серед результатів є збіг за AreaDescription — беремо його;
    інакше (як і раніше) — перший результат."""
    results = _call("Address", "getCities", {"FindByString": city_name, "Limit": str(limit)})
    if not results:
        return None
    top = results[0]
    if area_hint:
        area_hint_low = area_hint.strip().lower()
        for candidate in results:
            if area_hint_low in (candidate.get("AreaDescription") or "").lower():
                top = candidate
                break
    return {"ref": top.get("Ref"), "name": top.get("Description")}


def count_cities_named(city_name: str, limit: int = 20) -> int:
    """Скільки населених пунктів у довіднику НП мають ТОЧНО цю назву (Description, без регістру) — ознака тезок («Іванівка» у 20 областях).
    Піднімає NovaPoshtaAPIError, якщо запит не вдався (викликач сам вирішує, що робити: для fail-closed утримання — вважати неоднозначним)."""
    name = (city_name or "").strip().lower()
    if not name:
        return 0
    results = _call("Address", "getCities", {"FindByString": city_name.strip(), "Limit": str(limit)})
    return sum(1 for c in (results or []) if (c.get("Description") or "").strip().lower() == name)


def settlement_raion(city_name: str, settlement_ref: str = "", area_hint: str = "") -> str:
    """Район (`getSettlements.RegionsDescription`) населеного пункту. Потрібен, бо
    Toysi-менеджер звіряє район з ТТН для КОЖНОГО замовлення (пряме прохання
    2026-08-31), а `getCities`/`find_city` міст не містить сіл узагалі.

    Три режими (за спаданням надійності), усі БЕЗ гадання:
    - `settlement_ref` (точний Ref НП, напр. EVA `address.city_id`) → беремо ЙОГО
      збіг. Ref заданий+не знайдено → "" (не гадаємо). Найдетермінованіше.
    - без ref, з `area_hint` (область) → беремо район ЛИШЕ якщо в цій області РІВНО
      ОДИН збіг за точною назвою. Кілька («Троїцьке» в Одеській обл. є і в
      Біляївському, і в Любашівському) → "" (не гадаємо — хибний район менеджер
      звірить з ТТН, це гірше за відсутній). Для Rozetka/Prom (Ref нема, область є).
    - без ref і без унікальності → "".

    Best-effort: порожня назва / помилка API / нема однозначного збігу → "" (адреса
    лишається без району, не валимо конвертацію замовлення через НП)."""
    if not city_name:
        return ""
    try:
        results = _call("Address", "getSettlements", {"FindByString": city_name, "Limit": "50"})
    except NovaPoshtaAPIError:
        return ""
    if not results:
        return ""
    if settlement_ref:
        for s in results:
            if s.get("Ref") == settlement_ref:
                return (s.get("RegionsDescription") or "").strip()
        return ""
    # Без Ref — розрізняємо за областю, і ЛИШЕ якщо однозначно (рівно один збіг за
    # точною назвою в цій області). Інакше "" — детермінізм тримається на унікальності.
    name_low = city_name.strip().lower()
    matches = [s for s in results if (s.get("Description") or "").strip().lower() == name_low]
    if area_hint:
        ah = area_hint.strip().lower()
        matches = [s for s in matches if ah in (s.get("AreaDescription") or "").lower()]
    if len(matches) == 1:
        return (matches[0].get("RegionsDescription") or "").strip()
    return ""


def find_warehouse(city_ref: str, warehouse_query: str = "") -> dict:
    """
    Шукає відділення/поштомат у місті за CityRef.
    warehouse_query — номер відділення ("15") або частина адреси з тексту замовлення.
    Фільтрація виконується на нашій стороні (по Description/Number), а не через FindByString
    сервера — ця опція для getWarehouses непослідовна між версіями API Нової Пошти.
    Піднімає NovaPoshtaAPIError, якщо сам запит до API не вдався (окрема причина від "не знайдено").
    """
    warehouses = _call("AddressGeneral", "getWarehouses", {"CityRef": city_ref, "Limit": "500"})
    if not warehouses:
        return None

    if not warehouse_query:
        top = warehouses[0]
        return {"ref": top.get("Ref"), "description": top.get("Description"), "number": top.get("Number")}

    query = warehouse_query.strip().lower()

    # 1) ТОЧНИЙ номер має АБСОЛЮТНИЙ пріоритет — окремим повним проходом.
    # Раніше умова була `query == number OR query in description` в одному циклі:
    # для однозначного запиту (parse_np_branch дає голий \d+, напр. "3") підрядок
    # спрацьовував на РАНІШЕ розташованому відділенні, чий опис містить цю цифру
    # («Відділення №2 (до 30 кг…)» містить "3" у "30") → цикл віддавав №2 замість №3,
    # і Toysi створював ТТН не на те відділення (реальний інцидент EVA 2026-09-13,
    # замовляли №3 — прийшло на №2). Тому спершу точний номер по ВСІХ відділеннях.
    for wh in warehouses:
        if query == (wh.get("Number") or "").strip().lower():
            return {"ref": wh.get("Ref"), "description": wh.get("Description") or "", "number": (wh.get("Number") or "").strip()}

    # 2) Фолбек ПІДРЯДКОМ — лише для НЕЧИСЛОВОГО запиту (текст-фрагмент адреси,
    # напр. назва вулиці). Для суто числового запиту підрядок вимкнено — саме він
    # давав хибний збіг по цифрі в «до 30 кг»/номері будинку/індексі.
    if not query.isdigit():
        for wh in warehouses:
            description = wh.get("Description") or ""
            if query in description.lower():
                return {"ref": wh.get("Ref"), "description": description, "number": (wh.get("Number") or "").strip()}

    return None


def warehouse_by_ref(warehouse_ref: str) -> dict | None:
    """Точне відділення НП за його Ref — БЕЗ пошуку за назвою/номером. Повертає
    {city_ref, number, description} або None (нема ключа/помилка/не знайдено).

    Навіщо: площадки дають ТОЧНИЙ Ref відділення, яке обрав клієнт (Rozetka —
    delivery.ref_id). З нього getWarehouses(Ref=...) віддає рівно одне відділення з
    його CityRef і Number → передаємо Toysi напряму (shipping_city_id+shipping_warehouse_id),
    БЕЗ гадання міста за назвою. Це усуває клас «однойменних сіл» (інцидент 906224962:
    4 «Дмитрівки» в Київській обл. — посилка йшла в чуже село через find_city за назвою)."""
    ref = (warehouse_ref or "").strip()
    if not ref:
        return None
    # ЛОКАЛЬНИЙ КЕШ ПЕРШИЙ (nova_poshta_warehouse_cache.py, 2026-09-17) — за офіційною
    # рекомендацією НП (developers.novaposhta.ua/getWarehouses: "рекомендовано... оновлювати
    # довідник ЩОНОЧІ", а не запитувати живо на кожне замовлення). Кеш прибирає throttle-ризик
    # структурно для Ref, які вже в довіднику: читання локальне, мілісекунди, без мережі. Лише
    # коли Ref немає в кеші (нове відділення / кеш ще не синхронізовано вперше) — фолбек на
    # живий запит нижче, як і раніше. Локальний import — уникає циклічного імпорту (кеш-модуль
    # сам імпортує _call/NovaPoshtaAPIError з ЦЬОГО модуля).
    try:
        import nova_poshta_warehouse_cache as _wh_cache
        cached = _wh_cache.lookup_ref(ref)
        if cached:
            return cached
    except Exception as e:  # noqa: BLE001 — кеш best-effort, збій не має валити резолв
        print(f"[nova_poshta] Кеш відділень недоступний ({e}) — фолбек на живий запит", file=sys.stderr)
    # РЕТРАЙ на throttle НП: getWarehouses(Ref=) під навантаженням (пул опитує кілька НП-замовлень
    # щоцикл) віддає ПОРОЖНЄ/помилку на 2-3-му швидкому виклику (звірено живо 2026-09-17: burst 4×
    # → [ok, None, None, None], відновлення за ~3с). Без ретраю city_ref губився мовчки → адреса
    # падала в гадання за назвою → чуже село. Кілька спроб із паузою роблять клієнтський Ref надійним.
    for attempt in range(3):
        try:
            data = _call("AddressGeneral", "getWarehouses", {"Ref": ref})
        except NovaPoshtaAPIError:
            data = None
        if data:
            w = data[0]
            city_ref = w.get("CityRef")
            number = (w.get("Number") or "").strip()
            if city_ref and number:
                return {"city_ref": city_ref, "number": number,
                        "description": w.get("Description") or ""}
        if attempt < 2:
            time.sleep(1.5)
    return None


def city_by_ref(city_ref: str) -> dict | None:
    """Місто НП за CityRef: {name, area} (Description, AreaDescription) або None. Потрібне, щоб знайти це місто в списку кабінету RoyalToys (оформлення по ТТН RT, 23.12.2026)."""
    ref = (city_ref or "").strip()
    if not ref:
        return None
    for attempt in range(3):
        try:
            data = _call("Address", "getCities", {"Ref": ref})
        except NovaPoshtaAPIError:
            data = None
        if data:
            c = data[0]
            if c.get("Description"):
                return {"name": c.get("Description"), "area": c.get("AreaDescription") or ""}
        if attempt < 2:
            time.sleep(1.5)
    return None


def search_cities(query: str, limit: int = 8) -> list:
    """Список міст для АВТОКОМПЛІТУ на checkout (на відміну від find_city, що вертає один
    найкращий збіг для резолву). Кожен елемент — {ref, name, area}. Порожній запит → [].
    Піднімає NovaPoshtaAPIError, якщо запит до API не вдався."""
    if not (query or "").strip():
        return []
    results = _call("Address", "getCities", {"FindByString": query.strip(), "Limit": str(limit)})
    return [
        {"ref": c.get("Ref"), "name": c.get("Description"), "area": c.get("AreaDescription") or ""}
        for c in (results or [])
    ]


_WH_CACHE: dict = {}          # {city_ref: (час, список {ref, description, number})}: автокомпліт відділень (НЕ нічний SQLite-кеш nova_poshta_warehouse_cache.py — той для маршрутизації)
_WH_TTL = 6 * 3600            # відділення міняються рідко; свіжість 6 год достатня
_WH_LOCKS: dict = {}          # per-city замки: повільний промах одного міста не блокує інші
_WH_LOCKS_GUARD = threading.Lock()
_WH_REF = re.compile(r"^[0-9a-fA-F-]{10,40}$")
_TRANSIENT = ("many requests", "timed out", "timeout", "помилка з'єднання", "connection")


def _city_warehouses(city_ref: str) -> list:
    """Список відділень міста для автокомпліту з кешем (TTL 6 год), замком НА МІСТО (single-flight) і запасом на збій. 16.10 тестувальник: ~15% запитів /api/np/warehouse давали 502 — НП відповідала «To many requests» (кожне натискання клавіші тягло getWarehouses Limit=500) і разовий Read timeout.
    НП питаємо раз на місто за TTL; повтор (1,5 с) лише на тимчасових помилках («To many requests»/таймаут), не на детермінованих («City not found»); порожня відповідь = збій (НП під throttle віддає порожнє, звірено 17.09), у кеш НЕ пишемо; збій при наявному (навіть застарілому) кеші → віддаємо його, при цьому ставимо «негативний TTL» (ще ~60 с не довбаємо НП); без кешу → виняток."""
    now = time.time()
    hit = _WH_CACHE.get(city_ref)
    if hit and now - hit[0] < _WH_TTL:
        return hit[1]
    with _WH_LOCKS_GUARD:
        lock = _WH_LOCKS.setdefault(city_ref, threading.Lock())
    with lock:
        hit = _WH_CACHE.get(city_ref)
        if hit and time.time() - hit[0] < _WH_TTL:
            return hit[1]
        last = None
        for attempt in range(2):
            try:
                raw = _call("AddressGeneral", "getWarehouses", {"CityRef": city_ref, "Limit": "500"})
                data = [{"ref": w.get("Ref"), "description": w.get("Description") or "", "number": (w.get("Number") or "").strip()} for w in (raw or [])]
                if not data:
                    raise NovaPoshtaAPIError("порожня відповідь getWarehouses (throttle?)")
                _WH_CACHE[city_ref] = (time.time(), data)
                return data
            except NovaPoshtaAPIError as e:
                last = e
                if attempt == 0 and any(k in str(e).lower() for k in _TRANSIENT):
                    time.sleep(1.5)
                    continue
                break
        if hit:
            _WH_CACHE[city_ref] = (time.time() - _WH_TTL + 60, hit[1])      # негативний TTL: наступна спроба оновлення не раніше ніж через ~60 с
            print(f"[nova_poshta] getWarehouses {city_ref}: {last}; віддаю застарілий кеш", file=sys.stderr)
            return hit[1]
        raise last


def search_warehouses(city_ref: str, query: str = "", limit: int = 12) -> list:
    """Список відділень/поштоматів міста для АВТОКОМПЛІТУ. Кожен елемент — {ref, description, number}.
    query (частина назви/номер) фільтрує на нашому боці (як find_warehouse). Порожній city_ref → [].
    Піднімає NovaPoshtaAPIError, якщо запит до API не вдався і кешу нема."""
    if not (city_ref or "").strip():
        return []
    if not _WH_REF.match(city_ref.strip()):
        return []                                    # не GUID НП: не тягнемо НП і не тримаємо замок на сміття
    warehouses = _city_warehouses(city_ref.strip())
    q = (query or "").strip().lower()
    out = []
    for wh in (warehouses or []):
        number = wh.get("number") or ""
        description = wh.get("description") or ""
        if q and not (q == number or q in description.lower()):
            continue
        out.append({"ref": wh.get("ref"), "description": description, "number": number})
        if len(out) >= limit:
            break
    return out


def resolve_shipping(city_name: str, warehouse_query: str = "", area_hint: str = "") -> dict:
    """
    Повний резолв "назва міста + запит відділення" -> ідентифікатори для Toysi order_create.

    Примітка щодо мапінгу на поля Toysi (`shipping_city_id`, `shipping_warehouse_id`):
    Toysi документує shipping_warehouse_id як ціле число ("номер відділення перевізника"),
    тому сюди йде звичайний Number ("15"), а не GUID Ref Нової Пошти.
    shipping_city_id документований як рядок-ідентифікатор міста перевізника — сюди йде
    CityRef (GUID) Нової Пошти. Це best-effort мапінг за офіційним описом полів Toysi;
    перевір на першому тестовому замовленні (api_mode=test) і скоригуй за потреби.

    area_hint — назва області з вихідної адреси (якщо була), передається в
    find_city() для розрізнення однойменних населених пунктів у різних
    областях (див. докстрінг find_city).
    """
    try:
        city = find_city(city_name, area_hint=area_hint)
    except NovaPoshtaAPIError as e:
        print(f"[NovaPoshta] Проблема з API Нової Пошти (не з даними міста): {e}", file=sys.stderr)
        return None
    if not city:
        print(f"[NovaPoshta] Місто не знайдено: {city_name}", file=sys.stderr)
        return None

    try:
        warehouse = find_warehouse(city["ref"], warehouse_query)
    except NovaPoshtaAPIError as e:
        print(f"[NovaPoshta] Проблема з API Нової Пошти (не з даними відділення): {e}", file=sys.stderr)
        return None
    if not warehouse:
        print(f"[NovaPoshta] Відділення не знайдено: {city_name} / {warehouse_query}", file=sys.stderr)
        return None

    return {
        "city_name": city["name"],
        "shipping_city_id": city["ref"],
        "shipping_warehouse_id": warehouse["number"],
        "warehouse_ref": warehouse["ref"],
        "warehouse_description": warehouse["description"],
    }


# Vis-10/Auto-3 (2026-07-17): Prom не має жодного вбудованого механізму
# автоматичного трекінгу доставки (підтверджено — див. code_report_2026-07-
# 15_pt23.md) — статус замовлення в кабінеті Prom лишається "Прийнято" й
# після реальної фізичної видачі клієнту, доки хтось вручну не перемкне
# його на "Доставлено". Власниця обрала: власне відстеження через API
# самої Нової Пошти замість ручного/status Toysi.
#
# ВАЖЛИВО — це НЕ те саме джерело, що toysi_ttn/delivery_status у
# order_status_tracker.py: те поле відображає СТАТУС ЗАМОВЛЕННЯ на боці
# Toysi (order_status, коди 0-503 з fetch_order_statuses()), тут —
# ФІЗИЧНИЙ статус ПОСИЛКИ напряму від перевізника.
#
# TrackingDocument.getStatusDocuments — публічний, READ-ONLY метод трекінгу
# за номером ТТН: на відміну від checkbox_client.register_ettn() (де
# "СЕРЙОЗНИЙ АРХІТЕКТУРНИЙ РИЗИК" — чужий токен НП може не давати
# зареєструвати ЕТТН, бо це МУТАЦІЯ на чужому ресурсі), тут лише ЧИТАННЯ
# публічно доступного статусу відправлення за номером — той самий метод,
# яким користується публічний трекінг-віджет НП на будь-якому сайті, без
# прив'язки до того, чий акаунт створив саму накладну. Тому працездатність
# НЕ залежить від "чужого" акаунту Toysi, що реально створює ТТН (див.
# докстрінг order_status_tracker.py) — це не підтверджено живим викликом
# на момент написання, лише на основі документованої публічної природи
# методу, варто звірити на першому реальному ТТН.
def get_tracking_status(ttn: str) -> dict | None:
    """Повертає {"status": str, "status_code": str, "delivered": bool,
    "actual_delivery_date": str|None} для ТТН, або None, якщо ТТН не
    знайдено (посилку ще не створено/не відскановано перевізником — не
    помилка запиту). Піднімає NovaPoshtaAPIError на реальну проблему із
    самим запитом (мережа, ключ, невалідна відповідь).

    ВИПРАВЛЕНО (2026-07-28, живий інцидент — Checkbox видав фіскальний чек
    для замовлення (ТТН 20451496852253), яке фактично ще НЕ отримане
    клієнтом): попереднє припущення "ActualDeliveryDate заповнюється лише
    після фактичної видачі отримувачу" — СПРОСТОВАНО живими даними. Живий
    виклик для цього ТТН показав status_code="7" ("Прибув у відділення" —
    посилка щойно прибула, НЕ видана) з уже НЕПОРОЖНІМ ActualDeliveryDate.
    Нова Пошта, схоже, проставляє це поле вже в момент прибуття на
    відділення самовивозу, не в момент фактичної видачі.

    Вибірка 5 останніх виданих COD-чеків проти живого статусу НП
    (2026-07-28) підтвердила: НЕ системний збій (лише 1/5 показав цей
    патерн), але реально відтворюваний — тому delivered тепер визначається
    за ТЕКСТОМ статусу (чи містить "отримано", а не лише порожність дати) —
    підтверджено на 4/5 легітимних кейсах (status_code 9/11, обидва
    "Відправлення отримано..."), жоден з яких не мав слова "Прибув"."""
    results = _call("TrackingDocument", "getStatusDocuments", {
        "Documents": [{"DocumentNumber": ttn, "Phone": ""}],
    })
    if not results:
        return None
    info = results[0]
    status = info.get("Status", "")
    actual_delivery_date = (info.get("ActualDeliveryDate") or "").strip()
    delivered = bool(actual_delivery_date) and "отримано" in status.lower()
    based = str(info.get("LastCreatedOnTheBasisNumber") or "").strip()
    based_type = str(info.get("LastCreatedOnTheBasisDocumentType") or "").strip()
    return {
        "status": status,
        "status_code": str(info.get("StatusCode", "")),
        "delivered": delivered,
        "actual_delivery_date": actual_delivery_date or None,
        # № ЕН, створеної НП на підставі цієї (автоповернення/переадресація): 14 цифр або None. НЕ перевірено на живому поверненні (їх ще не було) — споживач лише повідомляє, рішення за людиною
        # аудит #927: ЕН «на підставі» буває і переадресацією/зміною даних — повернення лише якщо ТИП документа каже про повернення (return/поверн…); тип і номер віддаємо окремо для діагностики
        "return_ttn": based if (len(based) == 14 and based.isdigit() and based != str(ttn) and re.search(r"return|поверн", based_type, re.I)) else None,
        "based_ttn": based if (len(based) == 14 and based.isdigit() and based != str(ttn)) else None,
        "based_type": based_type[:40] or None,
    }


def get_tracking_batch(ttns: list) -> dict:
    """Статуси НП для кількох ТТН одним викликом (≤100 на запит): {ТТН: {status, status_code, return_ttn, based_ttn, based_type}}. ТТН, яких НП не знайшла, у результаті немає.
    Піднімає NovaPoshtaAPIError лише коли ВЕСЬ запит провалився; викликач (трекер) це ловить і пропускає цикл — не ламає основне опитування."""
    out = {}
    uniq = [str(t) for t in dict.fromkeys(ttns) if t]
    for i in range(0, len(uniq), 50):
        chunk = uniq[i:i + 50]
        for info in _call("TrackingDocument", "getStatusDocuments", {"Documents": [{"DocumentNumber": t, "Phone": ""} for t in chunk]}) or []:
            num = str(info.get("Number") or "")
            if not num:
                continue
            based = str(info.get("LastCreatedOnTheBasisNumber") or "").strip()
            based_type = str(info.get("LastCreatedOnTheBasisDocumentType") or "").strip()
            ok_based = len(based) == 14 and based.isdigit() and based != num
            out[num] = {"status": str(info.get("Status") or ""), "status_code": str(info.get("StatusCode") or ""),
                        "return_ttn": based if (ok_based and re.search(r"return|поверн", based_type, re.I)) else None,
                        "based_ttn": based if ok_based else None, "based_type": based_type[:40] or None}
    return out


def is_refusal(info: dict) -> bool:
    """Відмова одержувача / повернення: документ повернення (CargoReturn) АБО код 102/103 АБО текст статусу починається з «Відмов…»/«Відправлення повертається»; статус із «отримано/одержано» — НІКОЛИ (аудит #935 N1: «повернення коштів» ≠ відмова).
    Живі дані: 16 з 16 відмов у базі мають і код 102, і CargoReturn; хибних спрацювань на 142 ТТН — 0. Коди 104/111 (зміна адреси/невдала спроба) — НЕ відмова."""
    t = (info.get("status") or "").lower().strip()
    if info.get("return_ttn"):
        return True                                              # створено документ повернення (CargoReturn) — найсильніша ознака
    if "отримано" in t or "одержано" in t:
        return False                                             # вручено (напр. «…Одержано і створено ЄН повернення коштів») — не відмова, навіть якщо в тексті «повернення»
    return str(info.get("status_code") or "") in ("102", "103") or t.startswith("відмов") or t.startswith("відправлення повертається")


# --- Автоповернення при скасуванні покупцем (orderCargoReturn) ---------------
# Створення заявки на повернення в NP API виконує клієнт-ВІДПРАВНИК. Наш акаунт
# такі повернення СТВОРЮЄ (звірено живо 2026-09-05: AdditionalServiceGeneral.
# getReturnOrdersList нашим ключем повертає реальні повернення, отримувач — наш
# ФОП). Причина/підтип звірені живо через getReturnReasons(Subtypes). Модель і всі
# реф-и — через env, щоб правити без деплою, якщо НП змінить довідник.
# 🔴 КЛЮЧ ДЛЯ ПОВЕРНЕНЬ (17.11.2026, живе читання кабінету НП): ТТН Toysi лежать у кабінеті ФОП власника (контракт 1081695), а NP_API_KEY на VPS — ключ ІНШОГО акаунта («Приватна особа»),
# тому CheckPossibilityCreateReturn/orderCargoReturn по ТТН Toysi давали «Документ не належить даному користувачу» (37 із 40 ТТН). Операції з ТТН Toysi (перевірка/створення повернення) виконуємо
# ключем акаунта ФОП — змінна NP_FOP_API_KEY у .env VPS (ставить власник). Нема змінної → як раніше NP_API_KEY (зворотна сумісність). Довідники/трекінг/np_ttn лишаються на NP_API_KEY.
NP_FOP_API_KEY     = os.environ.get("NP_FOP_API_KEY", "").strip()
RETURN_MODEL       = os.environ.get("NP_RETURN_MODEL", "AdditionalServiceGeneral")
RETURN_REASON_REF  = os.environ.get("NP_RETURN_REASON_REF",  "49754eb2-a9e1-11e3-9fa0-0050568002cf")  # «Відмова від доставки»
RETURN_SUBTYPE_REF = os.environ.get("NP_RETURN_SUBTYPE_REF", "49754ec6-a9e1-11e3-9fa0-0050568002cf")  # «Відправник скасував доставку відправлення»
RETURN_PAYMENT     = os.environ.get("NP_RETURN_PAYMENT_METHOD", "Cash")
RETURN_ADDRESS_REF = os.environ.get("NP_RETURN_ADDRESS_REF", "")  # порожньо → НП повертає на дефолтну адресу відправника (наш ФОП)


def check_return_possibility(ttn: str) -> dict:
    """READ-ONLY: чи можливе повернення по ТТН (CheckPossibilityCreateReturn).
    Повертає {'possible': bool, 'error': str|None, 'data': raw}. API-помилку
    (напр. «Документ не належить даному користувачу») НЕ кидає — кладе в 'error',
    щоб викликач сам вирішив (лог+ескалація), а не завалив пайплайн інших замовлень."""
    try:
        data = _call(RETURN_MODEL, "CheckPossibilityCreateReturn", {"Number": str(ttn)}, api_key=NP_FOP_API_KEY or None)
        return {"possible": True, "error": None, "data": data}
    except Exception as e:  # NovaPoshtaAPIError від _call при API-помилці (ловимо широко — не кидаємо вгору)
        return {"possible": False, "error": str(e), "data": None}


def create_return_order(ttn: str, note: str = "", reason_ref: str = "",
                        subtype_ref: str = "", payment_method: str = "",
                        return_address_ref: str = "") -> dict:
    """РЕАЛЬНА дія: створює заявку на повернення (orderCargoReturn) по ТТН. Кликати
    ЛИШЕ коли викликач переконався (NP_RETURN_APPLY=1) — створює реальне повернення.
    Повертає {'number','ref'} (Number = НОВА зворотна ТТН, зберегти). КИДАЄ виняток
    при API-помилці — викликач мусить логувати повний текст + ескалювати (self-
    diagnosing), НЕ ковтати мовчки."""
    props = {
        "IntDocNumber": str(ttn),      # 24.12.2026: НП відповіла «IntDocNumber is incorrect» на IntDocumentNumber — назва параметра саме IntDocNumber
        "PaymentMethod": payment_method or RETURN_PAYMENT,
        "Reason": reason_ref or RETURN_REASON_REF,
        "SubtypeReason": subtype_ref or RETURN_SUBTYPE_REF,
        "OrderType": "orderCargoReturn",
        "Note": (note or "Скасування покупцем")[:50],      # 24.12.2026: довга примітка з «#», «—», дужками дала «Note is incorrect» — коротка проста
    }
    addr = return_address_ref or RETURN_ADDRESS_REF
    if addr:
        props["ReturnAddressRef"] = addr
    data = _call(RETURN_MODEL, "save", props, api_key=NP_FOP_API_KEY or None)
    rec = data[0] if isinstance(data, list) and data else (data if isinstance(data, dict) else {})
    return {"number": rec.get("Number"), "ref": rec.get("Ref")}


if __name__ == "__main__":
    result = resolve_shipping("Київ", "15")
    if result:
        print(f"Місто:     {result['city_name']}")
        print(f"city_id:   {result['shipping_city_id']}")
        print(f"warehouse: №{result['shipping_warehouse_id']} — {result['warehouse_description']}")
    else:
        print("Резолв не вдався (перевір NP_API_KEY у .env)")
