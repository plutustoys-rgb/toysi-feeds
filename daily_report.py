import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

import rozetka_client
from competitor_pricing import get_platform_commission, real_toysi_cost
from orders_db import get_connection, get_orders_awaiting_payment, init_db
from parser import fetch_toysi_catalog
from telegram_notify import send_telegram_message
from toysi_order_submit import fetch_order_positions

# Консоль Windows (cp1251) не показує emoji — не заважає systemd/journald на VPS,
# але без цього локальний тестовий запуск падає на print().
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

load_dotenv()

PROM_API_KEY     = os.environ.get("PROM_API_KEY", "")
ROZETKA_USERNAME = os.environ.get("ROZETKA_USERNAME", "")
EVA_MERCHANT_USERNAME = os.environ.get("EVA_MERCHANT_USERNAME", "")
EVA_MERCHANT_PASSWORD = os.environ.get("EVA_MERCHANT_PASSWORD", "")
ROZETKA_PASSWORD = os.environ.get("ROZETKA_PASSWORD", "")

LOOKBACK_HOURS = 24

# ВИПРАВЛЕНО 2026-08-18 (живий кабінет + дамп API): раніше алерт реагував на
# current_balance<500 і кричав «БАЛАНС НИЗЬКИЙ 0», хоча це ХИБНО. Розбір:
#   • current_balance/balance у /v1/balances/current — це операційний/РЕКЛАМНИЙ баланс
#     (Ліміти Реклами), у нас нормально 0, бо Rozetka-реклами не крутимо;
#   • реальний баланс магазину — «Гарантійний платіж (баланс)» = 1000₴ — у кабінеті,
#     і Seller API його НЕ віддає (немає такого поля у відповіді);
#   • справжній ризик блокування = count_days_to_lock (null = не рахує) + заборгованість.
# Тому тепер алертимо лише на РЕАЛЬНИЙ ризик (відлік до блокування), а current_balance=0
# не вважаємо тривогою.
ROZETKA_DAYS_TO_LOCK_WARN = 7   # відлік ≤ стільки днів до блокування → червоний алерт

# P0-2 (2026-07-17): Prom "показник успішних замовлень" (support.prom.ua/hc/
# uk/articles/4405624956573) — офіційно: 60-денне вікно, що ЗАКІНЧУЄТЬСЯ за
# 10 днів до сьогодні (не сьогодні), рахується лише за 8+ замовлень у цьому
# вікні; нижче 60% -> каталог ховають від покупців. За словами власниці — 2
# такі порушення за 6 місяців ведуть до ПОСТІЙНОЇ деактивації.
#
# Офіційна методика Prom ВИКЛЮЧАЄ зі знаменника: спам-замовлення/накрутки
# конкурентів, скасування за скаргою продавця, скасування САМИМ покупцем,
# і незабрані на відділенні. orders_db.py не розрізняє ХТО/ЧОМУ скасував
# (лише delivery_status) — тому це РАХУЄ КОЖНЕ cancelled/returned як
# "неуспішне", що структурно ЗАНИЖУЄ показник відносно офіційного числа
# Prom (тобто ця перевірка попереджає РАНІШЕ/СУВОРІШЕ, ніж реальний ризик
# від Prom, ніколи пізніше/м'якше) — свідомий компроміс, бо точної розбивки
# по ініціатору скасування в даних просто немає.
PROM_SUCCESS_WINDOW_DAYS = 60
PROM_SUCCESS_WINDOW_LAG_DAYS = 10
PROM_SUCCESS_MIN_ORDERS = 8
PROM_SUCCESS_OFFICIAL_THRESHOLD = 0.60   # нижче цього Prom ховає каталог
PROM_SUCCESS_WARN_THRESHOLD = 0.75       # наш власний "жовтий" поріг, раніше офіційного
PROM_SUCCESS_VIOLATION_WINDOW_DAYS = 182  # ~6 місяців
PROM_SUCCESS_VIOLATIONS_BEFORE_PERMANENT = 2

PROM_SUCCESS_STATE_FILE = Path(__file__).parent / "prom_success_rate_state.json"

# КОДВ-журнал (2026-07-20, пряме прохання власниці): постійний, накопичу-
# вальний облік для звірки з Книгою обліку доходів і витрат — окремо від
# Telegram-звіту вище (той — лише знімок останніх LOOKBACK_HOURS годин,
# цей — append-only історія по кожному РЕАЛЬНОМУ замовленню).
KODV_LEDGER_FILE = Path(__file__).parent / "kodv_ledger.jsonl"

# Ім'я отримувача, під яким власниця сама оформлює тестові замовлення на
# Prom/Rozetka для перевірки пайплайна — підтверджено власницею напряму
# (нема окремого прапорця/поля в orders_db, лише це ПІБ). Порівняння
# точне (==), не substring — щоб не зачепити реального клієнта з тим
# самим прізвищем/іменем випадково.
KODV_TEST_CUSTOMER_NAME = "Чечетенко Олександр Юрійович"

# Стани, що означають "не відбулось" — виключаються з журналу так само,
# як власниця просила ("скасовані/повернені"); "expired" (протерміноване
# на відділенні) додано тим самим принципом — це так само НЕ реалізований
# продаж, не лише два явно названі стани.
KODV_FAILED_DELIVERY_STATUSES = ("cancelled", "returned", "expired")
# 20.12.2026: СТОРНО (_append_kodv_reversal_entries) — лише по cancelled/returned. «expired» = Toysi через 40 днів віддає status 503
# (toysi_order_submit.py:57), order_status_tracker перетирає ним delivered/shipped; це НЕ факт повернення. Попередня версія сторнувала по
# «expired» усі замовлення на 39–41-й день (майже 200 записів станом на 20.12.2026; виміряно на VPS). Для ПЕРВИННОГО запису
# (_append_kodv_ledger_entries) «expired» лишається винятком: застаріле замовлення, яке досі не залоговане, нове в журнал не потрапляє.
KODV_REVERSAL_STATUSES = ("cancelled", "returned")

"""
Крок 8 плану. Баланс Rozetka тепер підключено (Крок 7, 2026-07-15,
rozetka_client.get_balance()). Баланс Prom — НЕ вдалось: офіційний
публічний API Prom (public-api.docs.prom.ua) взагалі не має ендпоінту
балансу/фінансів серед своїх дев'яти розділів (Orders/Messages/Clients/
Products/Groups/Payment/Delivery/OrderStatus/Chat) — не питання
відсутнього ключа чи прав доступу, а структурна відсутність такого
методу в самому API. Показуємо це чесно в звіті нижче, а не мовчки
нулем. Усе інше з оригінального переліку Кроку 8 тепер доступне: нові
замовлення по платформах, виручка, скільки передано Toysi, скільки чекає
оплати, повернення/відмови, замовлення з помилками Toysi.
"""


def _source_label(platform: str) -> str:
    """Реальні дані для платформи є, лише якщо задано відповідні облікові
    дані — інакше orders_watcher.py досі повертає мок-замовлення (Крок 3
    плану)."""
    if platform == "prom":
        has_creds = bool(PROM_API_KEY)
    elif platform == "eva":
        has_creds = bool(EVA_MERCHANT_USERNAME and EVA_MERCHANT_PASSWORD)
    else:
        has_creds = bool(ROZETKA_USERNAME and ROZETKA_PASSWORD)
    return "реальні дані" if has_creds else "мок-дані (облікових даних ще немає)"


def _rozetka_balance_line() -> str:
    """Графа балансу Rozetka для щоденного звіту (Крок 7 плану) —
    rozetka_client.get_balance() (GET /v1/balances/current)."""
    if not (ROZETKA_USERNAME and ROZETKA_PASSWORD):
        return "\n\nБаланс Rozetka: ⚠️ ROZETKA_USERNAME/ROZETKA_PASSWORD не задані в .env — недоступно"

    try:
        balance = rozetka_client.get_balance()
    except rozetka_client.RozetkaAPIError as e:
        return f"\n\nБаланс Rozetka: ⚠️ не вдалось отримати ({e})"

    if not isinstance(balance, dict):
        return f"\n\nБаланс Rozetka: ⚠️ неочікуваний формат відповіді ({balance})"

    # Реальний ризик блокування — count_days_to_lock (несплата/заборгованість). null/відсутнє = безпечно.
    days = balance.get("count_days_to_lock")
    d = None
    if days is not None:
        try:
            d = int(days)
        except (TypeError, ValueError):
            d = None
    paid = balance.get("paid_month")
    ad_bal = balance.get("current_balance", balance.get("balance", 0))

    if d is not None and d <= ROZETKA_DAYS_TO_LOCK_WARN:
        return (
            f"\n\n🔴 ROZETKA: магазин заблокується через {d} дн — заборгованість/несплата, "
            f"поповни рахунок у кабінеті (Гарантійний платіж)"
        )
    # Норма: current_balance (рекламний) може бути 0 — це НЕ тривога. Гарантійний платіж,
    # що тримає магазин, цей API не віддає (див. rozetka.md) — перевіряти в кабінеті за потреби.
    paid_note = f", оплачено до {paid}" if paid else ""
    return f"\n\nБаланс Rozetka: ✅ активний{paid_note} (рекламний баланс {ad_bal}₴; гарантійний платіж — у кабінеті)"


def _prom_balance_line() -> str:
    """Prom НЕ має балансового ендпоінту в публічному API — структурна
    відсутність методу, не проблема ключа/прав. Позначено чесно, не нулем."""
    return (
        "\n\nБаланс Prom: ⚠️ недоступно через API — публічний API Prom "
        "(public-api.docs.prom.ua) не має жодного балансового/фінансового "
        "ендпоінту серед своїх розділів; перевіряти в кабінеті вручну."
    )


def _rozetka_validation_status_line() -> str:
    """
    Задача власниці 2026-07-15, п.4: "API-еквівалент інструмента 'Перевірка
    XML'" — GET /goods/errors + GET /goods/not-valid (rozetka_client.py) є
    саме цим: живий, поточний стан валідації каталогу на боці Rozetka,
    підтягується щоразу, коли будується цей звіт, без ручної перевірки
    кабінету. Кожен елемент goods/errors має blocked_reason.title (людський
    текст причини) — це й буде живим джерелом для стоп-списків категорій/
    брендів (Крок 3 задачі), коли з'являться облікові дані.
    """
    if not (ROZETKA_USERNAME and ROZETKA_PASSWORD):
        return "\n\nСтатус валідації Rozetka (goods/errors): ⚠️ облікових даних немає — недоступно"

    try:
        errors = rozetka_client.fetch_goods_errors()
        not_valid = rozetka_client.fetch_goods_not_valid()
    except rozetka_client.RozetkaAPIError as e:
        return f"\n\nСтатус валідації Rozetka (goods/errors): ⚠️ не вдалось отримати ({e})"

    if not errors and not not_valid:
        return "\n\nСтатус валідації Rozetka (goods/errors): ✅ 0 товарів з помилками, 0 невалідних"

    line = (
        f"\n\n⚠️ Статус валідації Rozetka (goods/errors): {len(errors)} товарів з помилками, "
        f"{len(not_valid)} невалідних — перевір деталі в кабінеті ('Товари з помилками'/'Невалідні товари')"
    )
    return line


def _load_prom_success_state() -> dict:
    if not PROM_SUCCESS_STATE_FILE.exists():
        return {"violations": []}
    try:
        return json.loads(PROM_SUCCESS_STATE_FILE.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {"violations": []}


def _save_prom_success_state(state: dict) -> None:
    PROM_SUCCESS_STATE_FILE.write_text(json.dumps(state), encoding="utf-8")


def _prom_success_rate_section(conn) -> str:
    """Графа для щоденного звіту + P0-2 alerting: див. коментар біля
    PROM_SUCCESS_* констант вище щодо методики й свідомих спрощень."""
    window_end = datetime.now() - timedelta(days=PROM_SUCCESS_WINDOW_LAG_DAYS)
    window_start = window_end - timedelta(days=PROM_SUCCESS_WINDOW_DAYS)

    rows = conn.execute(
        "SELECT delivery_status FROM orders WHERE platform = 'prom' AND created_at >= ? AND created_at < ?",
        (window_start.isoformat(timespec="seconds"), window_end.isoformat(timespec="seconds")),
    ).fetchall()

    total = len(rows)
    if total < PROM_SUCCESS_MIN_ORDERS:
        return (
            f"\n\nПоказник успішних замовлень Prom: недостатньо даних для розрахунку "
            f"({total} замовлень за 60-денне вікно, Prom рахує від {PROM_SUCCESS_MIN_ORDERS})"
        )

    unsuccessful = sum(1 for r in rows if r["delivery_status"] in ("cancelled", "returned"))
    success_rate = (total - unsuccessful) / total

    state = _load_prom_success_state()
    violations = [v for v in state.get("violations", [])
                  if (datetime.now() - datetime.fromisoformat(v)).days <= PROM_SUCCESS_VIOLATION_WINDOW_DAYS]

    alert_lines = []
    if success_rate < PROM_SUCCESS_OFFICIAL_THRESHOLD:
        today_iso = datetime.now().date().isoformat()
        if today_iso not in violations:
            violations.append(today_iso)
        violation_count = len(violations)
        alert_lines.append(
            f"\n\n🔴 ПОКАЗНИК УСПІШНИХ ЗАМОВЛЕНЬ PROM НИЖЧЕ ОФІЦІЙНОГО ПОРОГУ "
            f"({success_rate * 100:.0f}% < {PROM_SUCCESS_OFFICIAL_THRESHOLD * 100:.0f}%) — "
            f"каталог може бути прихований від покупців. Порушення за останні "
            f"{PROM_SUCCESS_VIOLATION_WINDOW_DAYS // 30} міс: {violation_count}."
        )
        if violation_count >= PROM_SUCCESS_VIOLATIONS_BEFORE_PERMANENT:
            alert_lines.append(
                f"\n🔴🔴 {violation_count}-ге порушення за півроку — за словами власниці, "
                "це поріг ПОСТІЙНОЇ деактивації каталогу Prom. Перевір негайно."
            )
    elif success_rate < PROM_SUCCESS_WARN_THRESHOLD:
        alert_lines.append(
            f"\n\n⚠️ Показник успішних замовлень Prom знижується: {success_rate * 100:.0f}% "
            f"(жовтий поріг {PROM_SUCCESS_WARN_THRESHOLD * 100:.0f}%, офіційний поріг блокування "
            f"{PROM_SUCCESS_OFFICIAL_THRESHOLD * 100:.0f}%)"
        )

    state["violations"] = violations
    _save_prom_success_state(state)

    base_line = (
        f"\n\nПоказник успішних замовлень Prom (60-денне вікно): {success_rate * 100:.0f}% "
        f"({total - unsuccessful}/{total}, {unsuccessful} скасовано/повернуто) — ОЦІНКА: рахує "
        "кожне скасування/повернення як неуспішне, тоді як офіційна методика Prom виключає "
        "скасування покупцем/незабрані/скарги продавця — реальний офіційний показник, "
        "найімовірніше, вищий за це число"
    )
    return base_line + "".join(alert_lines)


def _order_total(order_items: list) -> float:
    return sum(item.get("price", 0) * item.get("qty", 1) for item in order_items)


def _toysi_wholesale_cost(item: dict, catalog: dict) -> Optional[float]:
    """Оптова ціна Toysi (собівартість) для позиції замовлення — на відміну
    від item["price"], яка в orders_db це РОЗДРІБНА ціна клієнту. Кожна
    позиція замовлення сьогодні завжди від Toysi (item["toysi_code"]) —
    маршрутизація RoyalToys ще не існує (Фаза 2), тому іншого постачальника
    тут поки й не буває.

    item["toysi_code"] походить із product["sku"]/["external_id"] у відповіді
    Prom Orders API (orders_watcher.py) — тобто це те, що Prom повертає як
    ідентифікатор товару в замовленні, а не напряму offer/@id з нашого фіда.
    Перевірено емпірично на живому фіді Toysi (28 987 товарів, 2026-07-07):
    <vendorCode> завжди дорівнює offer/@id (0 розбіжностей) — і саме
    vendorCode ми публікуємо як <vendorCode> в prom_feed.xml (generate_prom_
    feed.py). Тобто внутрішнє зіставлення справне; єдине, що неможливо
    перевірити без живого замовлення — чи Prom дійсно повертає це саме
    значення як sku/external_id. Перше реальне передане замовлення варто
    звірити вручну."""
    cat_item = catalog.get(str(item.get("toysi_code") or ""))
    if not cat_item:
        return None
    cost = real_toysi_cost(cat_item)  # 2026-07-22: реальна собівартість з урахуванням знижки Toysi (фолбек, коли order_positions недоступний)
    return cost if cost > 0 else None


def _real_toysi_order_cost(toysi_order_id: str) -> Optional[float]:
    """Графа 6 КОДВ — РЕАЛЬНА собівартість ОДНОГО замовлення напряму з
    Toysi (2026-07-22, знахідка власниці, живо підтверджено): order_positions
    повертає "sum_with_discount" — фактичну суму замовлення з ПЕРСОНАЛЬНОЮ
    знижкою, яка ДІЯЛА САМЕ на момент цього замовлення (personal_discount
    змінювалась в часі 5%->15%) — на відміну від каталогу (parser.py), який
    дає лише ПОТОЧНУ базову оптову ціну товару без жодної знижки. Це й
    спричиняло розрив: наші записи рахували собівартість за каталогом
    (без знижки) замість реальної суми, що йде на списання з депозиту.

    Живо перевірено на 6 реальних замовленнях (100444982/100445579/100445626/
    100445701/100445756/100446076): сума sum_with_discount = 671.92₴ — ТОЧНО
    збігається з реальним списанням з депозиту, підтвердженим власницею.
    Фіксований збір Toysi "Збірка" (15₴/замовлення), про який власниця
    запитувала окремо, СВІДОМО НЕ додається тут: sum_with_discount САМ ПО
    СОБІ вже дає точний збіг без жодного додавання — отже "Збірка", якщо
    вона existує, або НЕ застосовується до цих конкретних (дрібних
    іграшкових) замовлень, або вже якимось чином відображена в наведеній
    сумі. Додавання +15₴/замовлення поверх уже точної суми дало б ПОМИЛКОВЕ
    завищення (761.92₴ замість підтверджених 671.92₴) — перевірено й
    відхилено, не просто не реалізовано.

    Повертає None, якщо order_positions недоступний (мережа/помилка/
    замовлення застаріло) — виклик має тоді впасти на catalog-based оцінку
    (той самий підхід graceful degradation, що вже є для cogs_catalog_unavailable
    вище)."""
    if not toysi_order_id:
        return None
    data = fetch_order_positions(toysi_order_id)
    if not data:
        return None
    try:
        return float(data["sum_with_discount"])
    except (KeyError, TypeError, ValueError):
        return None


def _cogs_for_forwarded_orders(conn, since: str, catalog: dict) -> tuple:
    """Графа 6 КОДВ: собівартість реалізованих і оплачених постачальнику
    товарів. `orders_db` не має окремого поля "оплата постачальнику
    підтверджена" (Toysi API не дає такого статусу) — тому як проксі
    використовуємо forwarded_to_toysi_at, як і решта звіту. За дропшип-
    моделлю (лист "Інструкція" КОДВ) розрив між передачею замовлення й
    оплатою постачальнику мінімальний, тож це ОЦІНКА для звірки з
    накладною Toysi, а не остаточна цифра графи 6.

    2026-07-22: для кожного замовлення СПОЧАТКУ пробуємо РЕАЛЬНУ суму через
    _real_toysi_order_cost() (order_positions, враховує персональну знижку,
    що діяла саме на момент ЦЬОГО замовлення) — набагато точніше за
    catalog-based оцінку нижче (поточна базова ціна БЕЗ жодної знижки).
    Catalog-based per-item підрахунок лишається ФОЛБЕКОМ лише коли
    order_positions недоступний (мережа/замовлення застаріло), щоб графа 6
    ніколи не залишалась порожньою через тимчасову недоступність API."""
    rows = conn.execute(
        "SELECT items, toysi_order_id FROM orders WHERE forwarded_to_toysi_at >= ?", (since,)
    ).fetchall()

    total_cost = 0.0
    items_priced = 0
    items_missing = 0
    orders_real = 0
    orders_estimated = 0
    for row in rows:
        real_cost = _real_toysi_order_cost(row["toysi_order_id"])
        if real_cost is not None:
            total_cost += real_cost
            orders_real += 1
            continue
        orders_estimated += 1
        for item in json.loads(row["items"]):
            cost = _toysi_wholesale_cost(item, catalog)
            if cost is None:
                items_missing += 1
                continue
            total_cost += cost * item.get("qty", 1)
            items_priced += 1

    return total_cost, items_priced, items_missing, orders_real, orders_estimated


def _estimated_commission(rows: list, catalog: dict) -> tuple:
    """Графа 9: ОЦІНКА комісії маркетплейсу за продаж. Prom Orders API не
    віддає фактичну суму комісії по замовленню (лише сама платформа знає
    остаточну ставку в момент виплати) — тому рахуємо per-позицію: виручка
    позиції × ставка категорії з competitor_pricing.py
    (PROM_CATEGORY_COMMISSION/PROM_COMMISSION_DEFAULT для Prom,
    ROZETKA_COMMISSION_DEFAULT для Rozetka) — та сама таблиця ставок, що й
    для ціноутворення (get_platform_commission). Категорія товару береться
    через toysi_code -> каталог Toysi (як і собівартість у
    _toysi_wholesale_cost); якщо товару немає в поточному каталозі,
    застосовується дефолтна ставка платформи без категорійного уточнення.
    Це РОЗРАХУНКОВА оцінка для щомісячної звірки з випискою маркетплейсу,
    не остаточна цифра."""
    commission_by_platform = {"prom": 0.0, "rozetka": 0.0, "eva": 0.0}
    items_priced = 0
    items_no_category = 0

    for row in rows:
        platform = row["platform"]
        if platform not in commission_by_platform:
            continue
        for item in json.loads(row["items"]):
            item_revenue = item.get("price", 0) * item.get("qty", 1)
            cat_item = catalog.get(str(item.get("toysi_code") or ""))
            category_name = cat_item.get("category_name") if cat_item else None
            if not category_name:
                items_no_category += 1
            rate = get_platform_commission(platform, category_name)
            commission_by_platform[platform] += item_revenue * rate
            items_priced += 1

    return commission_by_platform, items_priced, items_no_category


def _order_cogs_and_commission(items: list, platform: str, catalog: dict, toysi_order_id: str = None) -> tuple:
    """Те саме, що _cogs_for_forwarded_orders()/_estimated_commission() вище,
    але для ОДНОГО замовлення (для запису в kodv_ledger.jsonl).

    2026-07-22: cogs (графа 6) пробує РЕАЛЬНУ суму через
    _real_toysi_order_cost() (order_positions, з урахуванням персональної
    знижки на момент саме цього замовлення) — той самий фікс, що й
    _cogs_for_forwarded_orders(). Catalog-based per-item підрахунок —
    фолбек лише коли order_positions недоступний. Комісія (графа 9) — БЕЗ
    змін, той самий per-позиційний розрахунок за категорією (не стосується
    знахідки власниці про знижку/збірку Toysi)."""
    commission = 0.0
    for item in items:
        item_revenue = item.get("price", 0) * item.get("qty", 1)
        cat_item = catalog.get(str(item.get("toysi_code") or ""))
        category_name = cat_item.get("category_name") if cat_item else None
        commission += item_revenue * get_platform_commission(platform, category_name)

    real_cost = _real_toysi_order_cost(toysi_order_id)
    if real_cost is not None:
        return real_cost, commission

    cogs = 0.0
    for item in items:
        cost = _toysi_wholesale_cost(item, catalog)
        if cost is not None:
            cogs += cost * item.get("qty", 1)
    return cogs, commission


def _append_kodv_ledger_entries(conn, catalog: dict) -> int:
    """Дописує по одному JSON-рядку в KODV_LEDGER_FILE на кожне НОВЕ
    завершене замовлення — "завершене" тут те саме, що вже означає графа 6
    вище: forwarded_to_toysi_at IS NOT NULL (перевірене представниками
    supplier-boку, той самий проксі "оплачено постачальнику", що й
    _cogs_for_forwarded_orders()) — свідомо той самий критерій, не новий,
    щоб журнал узгоджувався з уже наявними графами 6/9 у Telegram-звіті.

    Ідемпотентність через kodv_logged_at (персистентна позначка в БД), НЕ
    через 24-годинне вікно LOOKBACK_HOURS — таймер (systemd, раз на добу)
    міг би пропустити цикл чи здвинутись (як уже сталось з update-feeds.yml
    на GitHub Actions), і вікно тоді або пропустило б замовлення, або
    задублювало б запис. `kodv_logged_at` гарантує рівно один запис на
    замовлення незалежно від точного часу запуску.

    Виключає: тестові замовлення власниці (KODV_TEST_CUSTOMER_NAME) і
    скасовані/повернені/протерміновані (KODV_FAILED_DELIVERY_STATUSES) —
    перевіряється в МОМЕНТ запису, не ретроактивно (якщо статус зміниться
    ПІСЛЯ того, як запис уже дописано, журнал це не побачить — той самий
    рівень точності, що й в графах 6/9 вище, звірка з випискою постачальника/
    маркетплейсу лишається за власницею).

    Повертає кількість дописаних записів."""
    rows = conn.execute(
        """SELECT * FROM orders
           WHERE forwarded_to_toysi_at IS NOT NULL
             AND kodv_logged_at IS NULL
             AND platform != 'epicentr'      -- 25.12.2026 (аудит PR #3002, блокер): get_platform_commission не знає 'epicentr' (комісія Епіцентру 5-25 % від категорії, ставки в коді немає) → ValueError валив би весь звіт; Епіцентр у журнал вносить бухгалтер за місячним звітом кабінету
             AND (customer_name IS NULL OR customer_name != ?)
             AND (delivery_status IS NULL OR delivery_status NOT IN (?, ?, ?))""",
        (KODV_TEST_CUSTOMER_NAME, *KODV_FAILED_DELIVERY_STATUSES),
    ).fetchall()

    if not rows:
        return 0
    if not catalog:
        # Каталог Toysi недоступний цього прогону — не пишемо часткові/нульові
        # графи 6/9 у постійний журнал; kodv_logged_at лишається NULL, тож ці
        # замовлення просто спробують знову на наступному щоденному прогоні.
        return 0

    lines = []
    now = datetime.now().isoformat(timespec="seconds")
    for row in rows:
        items = json.loads(row["items"])
        cogs, commission = _order_cogs_and_commission(items, row["platform"], catalog, row["toysi_order_id"])
        product = "; ".join(item.get("name", "") for item in items)[:200]
        entry = {
            "date": (row["forwarded_to_toysi_at"] or row["created_at"])[:10],
            "platform": row["platform"],
            "order_id": row["order_id"],
            "product": product,
            "revenue": round(_order_total(items), 2),
            "graph6_cogs": round(cogs, 2),
            "graph9_commission": round(commission, 2),
        }
        lines.append(json.dumps(entry, ensure_ascii=False))
        conn.execute(
            "UPDATE orders SET kodv_logged_at = ? WHERE internal_order_id = ?",
            (now, row["internal_order_id"]),
        )

    # ВИПРАВЛЕНО (2026-07-20, аудит PR #106 — code_report_2026-07-20_pt2.md):
    # явний conn.commit() ТУТ, до запису у файл — раніше позначка
    # kodv_logged_at лишалась лише в черзі транзакції аж до завершення
    # ЗОВНІШНЬОГО `with get_connection()` у build_report() (набагато пізніше,
    # після решти роботи звіту) — крах процесу МІЖ фізичним записом у
    # kodv_ledger.jsonl і тим комітом дав би ПОСТІЙНИЙ дублікат при
    # наступному прогоні (bо kodv_logged_at так і не збережеться). Тепер
    # вікно ризику — лише між цим commit() і f.write() нижче (набагато
    # вужче); найгірший наслідок такого рідкісного краху — один пропущений
    # запис (виявний звіркою кількості рядків файлу з кількістю замовлень
    # kodv_logged_at у БД), не мовчазний дублікат у git-історії журналу.
    conn.commit()

    with KODV_LEDGER_FILE.open("a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    return len(rows)


def _find_kodv_ledger_entry(order_id: str, platform: str) -> Optional[dict]:
    """Шукає ОРИГІНАЛЬНИЙ запис для order_id/platform у kodv_ledger.jsonl
    (лінійний прохід — журнал зростає повільно, по одному запису на
    замовлення, не варто заводити окремий індекс заради цього). Потрібен
    для сторно (_append_kodv_reversal_entries) — навмисно НЕ перераховуємо
    графу 6/9 заново за ПОТОЧНИМ каталогом Toysi: якщо собівартість товару
    змінилась з моменту оригінального запису, перерахунок дав би ІНШІ
    числа, і сума оригінал+сторно не дала б точний нуль для замовлення.
    Пропускає власні сторно-записи (type == "reversal"), щоб не знайти
    вже дописане сторно замість оригіналу."""
    if not KODV_LEDGER_FILE.exists():
        return None
    with KODV_LEDGER_FILE.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if (entry.get("order_id") == order_id and entry.get("platform") == platform
                    and entry.get("type") not in ("reversal", "reversal_void")):
                return entry
    return None


def _append_kodv_reversal_entries(conn) -> int:
    """Періодична звірка на ПІЗНІ повернення/скасування (2026-07-20, пряме
    прохання власниці): _append_kodv_ledger_entries() перевіряє
    delivery_status ЛИШЕ в момент запису — якщо статус стає
    returned/cancelled (KODV_REVERSAL_STATUSES; «expired» сюди НЕ входить —
    це лише «Toysi більше не віддає статус після 40 днів», не повернення,
    див. коментар біля KODV_REVERSAL_STATUSES) ПІСЛЯ того,
    як дохід уже потрапив у журнал, без цієї перевірки завищений дохід
    лишався б там назавжди непоміченим.

    Дописує компенсаційний запис ("type": "reversal") з ТОЧНО такими ж,
    але від'ємними сумами, що й в оригінальному записі (_find_kodv_
    ledger_entry) — не новий розрахунок за поточним каталогом. Позначає
    kodv_reversed_at (окрема від kodv_logged_at колонка), щоб те саме
    замовлення не сторнувалось повторно на кожному наступному прогоні.

    Якщо оригінальний запис не знайдено (файл журналу відсутній/
    пошкоджений, чи замовлення залоговане до впровадження цієї функції)
    — свідомо НЕ вигадує суму й НЕ позначає kodv_reversed_at, лишає для
    ручної перевірки власницею; спробує знайти знову наступного прогону
    (безпечний дефолт "не гадати без даних", той самий принцип, що й
    решта цього файлу)."""
    rows = conn.execute(
        f"""SELECT * FROM orders
            WHERE kodv_logged_at IS NOT NULL
              AND kodv_reversed_at IS NULL
              AND delivery_status IN ({','.join('?' * len(KODV_REVERSAL_STATUSES))})""",
        KODV_REVERSAL_STATUSES,
    ).fetchall()

    if not rows:
        return 0

    today = datetime.now().strftime("%Y-%m-%d")
    now = datetime.now().isoformat(timespec="seconds")
    lines = []
    reversed_ids = []
    skipped_missing_original = 0
    for row in rows:
        original = _find_kodv_ledger_entry(row["order_id"], row["platform"])
        if original is None:
            skipped_missing_original += 1
            continue
        entry = {
            "date": today,
            "platform": row["platform"],
            "order_id": row["order_id"],
            "product": original.get("product", ""),
            "revenue": -original.get("revenue", 0),
            "graph6_cogs": -original.get("graph6_cogs", 0),
            "graph9_commission": -original.get("graph9_commission", 0),
            "type": "reversal",
            "reason": row["delivery_status"],
        }
        lines.append(json.dumps(entry, ensure_ascii=False))
        reversed_ids.append(row["internal_order_id"])

    if skipped_missing_original:
        print(
            f"[daily_report] КОДВ: {skipped_missing_original} замовлень стали "
            "returned/cancelled ПІСЛЯ логування, але оригінальний запис "
            "у kodv_ledger.jsonl не знайдено — перевір вручну, спробує знову наступного разу.",
            file=sys.stderr,
        )

    if not lines:
        return 0

    # Той самий порядок, що й у _append_kodv_ledger_entries() (аудит PR #106):
    # commit() ДО запису у файл, щоб найгірший наслідок краху був пропущений
    # запис (виявний, безпечний повтор), не постійний дублікат сторно.
    for internal_order_id in reversed_ids:
        conn.execute(
            "UPDATE orders SET kodv_reversed_at = ? WHERE internal_order_id = ?",
            (now, internal_order_id),
        )
    conn.commit()

    with KODV_LEDGER_FILE.open("a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    return len(lines)


# Замовлення, що «мали б передатись у Toysi», але висять довше цього — сигнал
# застою пайплайна (не легітимне очікування оплати, яке рахується окремо).
_OPEN_STUCK_HOURS = 6
_OPEN_ORDERS_CAP = 15  # у Telegram-звіті показуємо стільки найстаріших, решту — числом


def _parse_created_dt(s):
    """Толерантний парс created_at (наш формат isoformat; з платформи можливі
    варіації). Повертає naive datetime або None."""
    if not s:
        return None
    s = str(s).strip()
    try:
        dt = datetime.fromisoformat(s)
        return dt.replace(tzinfo=None) if dt.tzinfo else dt
    except ValueError:
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(s[:19], fmt)
            except ValueError:
                continue
    return None


def _fmt_age(hours: float) -> str:
    if hours < 0:
        return "вік невідомий"
    h = int(hours)
    return f"{h}г" if h < 24 else f"{h // 24}д {h % 24}г"


def _open_orders_detail_section(conn) -> str:
    """Per-order деталізація ВІДКРИТИХ замовлень (ще не передані в Toysi, не
    скасовані) — на прохання власника 2026-08-07 «детальніше по кожному».
    READ-ONLY, автоматизацію не чіпає. Іде в ПРИВАТНИЙ Telegram-звіт, тож
    містить order_id (для звірки в кабінеті) — без імен/адрес/ТТН.

    Для кожного показує, ЧОГО замовлення чекає: оплати (prepaid ще не
    підтверджено — це норма, не застій), ручного підтвердження, помилки Toysi,
    чи «застрягло» (мало передатись, але висить довше _OPEN_STUCK_HOURS)."""
    rows = conn.execute(
        "SELECT order_id, platform, status, payment_method, payment_confirmed, "
        "created_at, items FROM orders "
        "WHERE forwarded_to_toysi_at IS NULL "
        "AND (delivery_status IS NULL OR delivery_status NOT IN ('cancelled', 'returned')) "
        "AND (status IS NULL OR status NOT IN "
        "('prom_cancelled_before_forward', 'eva_cancelled_before_forward', 'cancelled', 'sandbox_test'))"
    ).fetchall()
    if not rows:
        return "\n\n📦 Відкритих (не переданих у Toysi) замовлень немає."

    now = datetime.now()
    parsed = []
    for r in rows:
        created = _parse_created_dt(r["created_at"])
        age_h = (now - created).total_seconds() / 3600 if created else -1
        try:
            amount = _order_total(json.loads(r["items"]))
        except (ValueError, TypeError):
            amount = 0.0
        status, pm, pc = r["status"], r["payment_method"], r["payment_confirmed"]
        # Порядок важливий: awaiting_manual_confirmation ставиться саме на
        # prepaid+не підтверджено (bank_check.py), тож перевіряємо його ПЕРЕД
        # загальною prepaid-гілкою, інакше він ніколи не показався б окремо.
        if status == "toysi_error":
            reason = "🔴 помилка Toysi"
        elif status == "held_review":
            reason = "🛑 утримано (підозріле замовлення сайту), чекає рішення власника"
        elif status == "awaiting_manual_confirmation":
            reason = "очікує ручного підтвердження"
        elif pm == "prepaid" and not pc:
            reason = "очікує оплати (prepaid)"
        elif age_h < 0:
            # created_at не розпарсився — не стверджуємо ні «застрягло», ні «готове».
            reason = "стан невідомий (вік не визначено)"
        elif age_h >= _OPEN_STUCK_HOURS:
            reason = "🔴 застрягло (мало передатись)"
        else:
            reason = "готове до передачі"
        parsed.append((age_h, r["platform"], r["order_id"], amount, reason))

    parsed.sort(key=lambda x: x[0], reverse=True)  # найстаріші зверху
    stuck = sum(1 for p in parsed if "застрягло" in p[4] or "Toysi" in p[4])
    head = f"\n\n📦 Відкриті замовлення (не передані в Toysi): {len(parsed)}"
    if stuck:
        head += f" — 🔴 {stuck} потребують уваги"
    lines = [head]
    for age_h, platform, oid, amount, reason in parsed[:_OPEN_ORDERS_CAP]:
        lines.append(f"\n  • {platform} №{oid} — {amount:.2f} грн — {reason} ({_fmt_age(age_h)})")
    if len(parsed) > _OPEN_ORDERS_CAP:
        lines.append(f"\n  … і ще {len(parsed) - _OPEN_ORDERS_CAP} (показано {_OPEN_ORDERS_CAP} найстаріших)")
    return "".join(lines)


def _np_structure_line(conn, since: str, forwarded: int | None = None) -> str:
    """Рядок звіту: скільки замовлень НП за період мали порожній np_city_ref у базі при надходженні (роутер при передачі міг знайти місто за np_ref_id — тому це сигнал перевірити, не доказ помилки) — по площадках (20.10.2026: Prom віддавав лише текст, виявив менеджер Toysi; тепер це видно в звіті,
    а не зі скарги). Це ФАКТ, а не поріг: 0 = усе передано структурно."""
    rows = conn.execute(
        "SELECT platform, COUNT(*) FROM orders WHERE forwarded_to_toysi_at >= ? AND carrier = 'nova_poshta' AND COALESCE(np_city_ref, '') = '' GROUP BY platform ORDER BY platform",
        (since,),
    ).fetchall()
    if forwarded == 0:
        return f"\nАдреса НП у Toysi: за {LOOKBACK_HOURS} год передач не було."
    if not rows:
        return f"\nАдреса НП у Toysi: усі передані за {LOOKBACK_HOURS} год замовлення мали точне місто (CityRef) уже при надходженні."
    parts = ", ".join(f"{r[0]} {r[1]}" for r in rows)
    return (f"\n⚠️ Адреса НП у Toysi: без CityRef у базі при надходженні за {LOOKBACK_HOURS} год: {parts} — або площадка не віддала реф відділення, або НП не відповіла при надходженні "
            "(у другому випадку роутер міг знайти місто при передачі — звірити в CRM Toysi).")


def build_report() -> str:
    init_db()
    since = (datetime.now() - timedelta(hours=LOOKBACK_HOURS)).isoformat(timespec="seconds")

    with get_connection() as conn:
        new_rows = conn.execute(
            "SELECT platform, items FROM orders WHERE created_at >= ?", (since,)
        ).fetchall()

        forwarded_today = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE forwarded_to_toysi_at >= ?", (since,)
        ).fetchone()[0]
        np_structure_line = _np_structure_line(conn, since, forwarded_today)      # ВСЕРЕДИНІ with: після виходу з'єднання закрите (аудит #901)

        awaiting_bank_check = len(get_orders_awaiting_payment(conn))

        awaiting_manual = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE status = 'awaiting_manual_confirmation'"
        ).fetchone()[0]

        toysi_errors = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE status = 'toysi_error'"
        ).fetchone()[0]

        returns_cancellations = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE delivery_status IN ('returned', 'cancelled')"
        ).fetchone()[0]

        prom_success_section = _prom_success_rate_section(conn)

        open_orders_section = _open_orders_detail_section(conn)

        cogs = items_priced = items_missing = orders_real = orders_estimated = 0
        cogs_catalog_unavailable = False
        commission_by_platform = {"prom": 0.0, "rozetka": 0.0, "eva": 0.0}
        commission_items_priced = commission_items_no_category = 0
        commission_catalog_unavailable = False

        # Чи є взагалі замовлення, що очікують запису в КОДВ-журнал —
        # НЕЗАЛЕЖНО від 24-годинного вікна LOOKBACK_HOURS (kodv_logged_at,
        # не since, див. докстрінг _append_kodv_ledger_entries).
        kodv_pending = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE forwarded_to_toysi_at IS NOT NULL AND kodv_logged_at IS NULL"
        ).fetchone()[0]

        # Один запит каталогу на всі три графи (6, 9, КОДВ-журнал), якщо хоч
        # одній він потрібен — немає сенсу тягнути фід Toysi кілька разів за
        # один прогін звіту.
        toysi_catalog = fetch_toysi_catalog() if (forwarded_today or new_rows or kodv_pending) else None

        if forwarded_today:
            if toysi_catalog:
                cogs, items_priced, items_missing, orders_real, orders_estimated = \
                    _cogs_for_forwarded_orders(conn, since, toysi_catalog)
            else:
                # fetch_toysi_catalog() повертає {} і при відсутньому ключі, і при
                # timeout/HTTP/XML-помилці — 0.00 грн тут виглядав би як "витрат
                # немає", хоча насправді просто не вдалось порахувати.
                cogs_catalog_unavailable = True

        if new_rows:
            if toysi_catalog:
                commission_by_platform, commission_items_priced, commission_items_no_category = \
                    _estimated_commission(new_rows, toysi_catalog)
            else:
                commission_catalog_unavailable = True

        kodv_logged_count = _append_kodv_ledger_entries(conn, toysi_catalog) if kodv_pending else 0

        # Не залежить від toysi_catalog — сторно бере числа напряму з
        # оригінального запису (_find_kodv_ledger_entry), не перераховує.
        kodv_reversed_count = _append_kodv_reversal_entries(conn)

        # 19.12.2026 (запит бухгалтера): скасування ПІСЛЯ виданого чека → подія в kodv_cancel_events.jsonl (публікується в приватний репо, лаптоп-скрипт будить канал).
        # Best-effort: збій тут не повинен валити щоденний звіт і запис ledger.
        try:
            import kodv_cancel_events
            kodv_cancel_events.append_events(conn)
        except Exception as e:  # noqa: BLE001
            print(f"[daily_report] kodv_cancel_events: не записано ({type(e).__name__}: {str(e)[:120]})", file=sys.stderr)
        # 24.12.2026 (слово власника): повернена посилка дійшла (зворотна ТТН НП отримана) → подія для Аудитора кабінетів (повернути гроші покупцю). Best-effort.
        try:
            import np_return_events
            np_return_events.append_events(conn)
        except Exception as e:  # noqa: BLE001
            print(f"[daily_report] np_return_events: не записано ({type(e).__name__}: {str(e)[:120]})", file=sys.stderr)

    counts_by_platform = {}
    revenue_by_platform = {}
    for row in new_rows:
        items = json.loads(row["items"])
        counts_by_platform[row["platform"]] = counts_by_platform.get(row["platform"], 0) + 1
        revenue_by_platform[row["platform"]] = revenue_by_platform.get(row["platform"], 0) + _order_total(items)

    total_revenue = sum(revenue_by_platform.values())

    lines = [f"📋 Щоденний звіт PlutusToys — {datetime.now().strftime('%d.%m.%Y %H:%M')}\n"]
    lines.append(f"\nНових замовлень за останні {LOOKBACK_HOURS} год: {len(new_rows)}")

    for platform in ("prom", "rozetka", "eva"):
        count = counts_by_platform.get(platform, 0)
        revenue = revenue_by_platform.get(platform, 0)
        lines.append(f"\n  {platform.upper() if platform == 'eva' else platform.capitalize()}: "
                     f"{count} на {revenue:.2f} грн ({_source_label(platform)})")

    lines.append(f"\n\nВиручка нових замовлень за {LOOKBACK_HOURS} год: {total_revenue:.2f} грн")
    lines.append(
        "\n  (сума замовлень за собівартістю Toysi + націнка, як у полі \"price\" замовлення — "
        "не фактично отримані гроші, лише вартість оформлених замовлень)"
    )

    lines.append(f"\n\nПередано Toysi за {LOOKBACK_HOURS} год: {forwarded_today}")
    lines.append(np_structure_line)
    lines.append(f"\nОчікують перевірки оплати (prepaid, ще не підтверджено): {awaiting_bank_check}")
    lines.append(f"\nПозначено \"очікує ручного підтвердження\": {awaiting_manual}")

    lines.append(open_orders_section)
    try:    # облік відхилених кошиків сайту (змішаний Toysi+RT, RT+накладений): збій обліку не ламає звіт
        import site_rejected_baskets
        lines.append(site_rejected_baskets.report_line())
    except Exception as e:  # noqa: BLE001
        print(f"[daily_report] site_rejected_baskets: {type(e).__name__}", file=sys.stderr)

    if toysi_errors:
        lines.append(f"\n\n🔴 Замовлення з помилками Toysi (потребують уваги): {toysi_errors}")
    if returns_cancellations:
        lines.append(f"\n⚠️ Повернень/скасувань (поточний стан, не лише за добу): {returns_cancellations}")

    lines.append(_rozetka_balance_line())
    lines.append(_prom_balance_line())
    lines.append(_rozetka_validation_status_line())
    lines.append(prom_success_section)

    lines.append(f"\n\n📒 Дані для КОДВ за {LOOKBACK_HOURS} год (для граф 6/8/9):")

    if cogs_catalog_unavailable:
        lines.append(
            "\n\nГрафа 6 (собівартість реалізованих і оплачених товарів): "
            "⚠️ НЕ ПОРАХОВАНО — каталог Toysi не завантажився (ключ/timeout/помилка "
            f"XML), хоча за {LOOKBACK_HOURS} год передано {forwarded_today} замовлень. "
            "Це НЕ означає нульові витрати — порахуй вручну за накладною."
        )
    else:
        lines.append(f"\n\nГрафа 6 (собівартість реалізованих і оплачених товарів): {cogs:.2f} грн")
        if forwarded_today:
            lines.append(
                f"\n  ({orders_real} замовлень — РЕАЛЬНА сума з Toysi (order_positions, "
                f"з урахуванням персональної знижки на момент замовлення), {orders_estimated} — "
                f"оцінка за поточним прайсом Toysi без знижки (order_positions недоступний) "
                f"з {forwarded_today} переданих замовлень — \"передано постачальнику\" тут "
                "проксі для \"оплачено постачальнику\" (дропшип, розрив мінімальний), "
                "звір із фактичною накладною Toysi/RoyalToys)"
            )
            if items_missing:
                lines.append(
                    f"\n  ⚠️ {items_missing} позицій не знайдено в поточному каталозі Toysi — "
                    "не враховано в сумі, перевір вручну"
                )
        else:
            lines.append("\n  (сьогодні не було переданих Toysi замовлень)")

    if commission_catalog_unavailable:
        lines.append(
            "\n\nГрафа 9 (комісія Prom/Rozetka за продаж): ⚠️ НЕ ПОРАХОВАНО — "
            "каталог Toysi не завантажився (ключ/timeout/помилка XML), хоча за "
            f"{LOOKBACK_HOURS} год є {len(new_rows)} нових замовлень. "
            "Внести вручну з виписки/акту маркетплейсу."
        )
    elif new_rows:
        commission_prom = commission_by_platform.get("prom", 0.0)
        commission_rozetka = commission_by_platform.get("rozetka", 0.0)
        lines.append(
            f"\n\nГрафа 9 (комісія Prom/Rozetka за продаж, РОЗРАХУНКОВО — звірити з випискою): "
            f"Prom {commission_prom:.2f} грн, Rozetka {commission_rozetka:.2f} грн "
            f"(разом {commission_prom + commission_rozetka:.2f} грн)"
        )
        lines.append(
            f"\n  ({commission_items_priced} позицій оцінено за ставкою категорії з "
            "competitor_pricing.py — PROM_CATEGORY_COMMISSION/ROZETKA_COMMISSION_DEFAULT; "
            "Prom API не віддає фактичну комісію по замовленню, це ОЦІНКА для щомісячної "
            "звірки з випискою/актом маркетплейсу, не остаточна цифра)"
        )
        if commission_items_no_category:
            lines.append(
                f"\n  ⚠️ {commission_items_no_category} позицій без категорії в поточному каталозі "
                "Toysi — використано дефолтну ставку платформи замість категорійної"
            )
    else:
        lines.append(
            f"\n\nГрафа 9 (комісія Prom/Rozetka за продаж): нових замовлень за {LOOKBACK_HOURS} год немає."
        )
    lines.append(
        "\n\nГрафа 9 (інші сервісні платежі — Checkbox, хостинг VPS, Anthropic API тощо): "
        "автоматичного джерела даних немає, вносити вручну за вхідними документами."
    )
    lines.append(
        "\n\nГрафа 8 (ЄСВ, податки) — навмисно НЕ рахую, вноситься вручну з платіжок."
    )

    if kodv_pending:
        if kodv_logged_count:
            lines.append(f"\n\n📒 KODV-журнал: дописано {kodv_logged_count} нових записів у {KODV_LEDGER_FILE.name}.")
        else:
            lines.append(
                f"\n\n📒 KODV-журнал: {kodv_pending} замовлень очікують запису, "
                "але каталог Toysi не завантажився цього прогону — спробує знову наступного разу."
            )

    if kodv_reversed_count:
        lines.append(
            f"\n\n⚠️ KODV-журнал: {kodv_reversed_count} замовлень стали returned/cancelled "
            f"ПІСЛЯ того, як дохід уже залогований — дописано компенсаційні (сторно) записи."
        )

    return "".join(lines)


def send_daily_report() -> None:
    message = build_report()
    print(message)
    sent = send_telegram_message(message)
    if not sent:
        print("[daily_report] Не вдалося надіслати в Telegram (див. повідомлення вище)", file=sys.stderr)


if __name__ == "__main__":
    send_daily_report()
