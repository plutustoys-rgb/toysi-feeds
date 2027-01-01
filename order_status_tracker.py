import os
import sys
from datetime import datetime, timedelta

from checkbox_client import create_receipt, CheckboxAPIError
from cod_amount import collected_cod_amount, fit_goods_to_total
from orders_db import (
    get_connection, get_active_toysi_orders, mark_checkbox_ettn_registered,
    mark_rozetka_ttn_pushed, mark_rozetka_processing_pushed, mark_prom_delivered_pushed,
    mark_prom_ttn_pushed, mark_eva_ttn_pushed, update_delivery_status,
    mark_rozetka_cancel_ticket_sent, mark_np_return_created, mark_np_return_dryrun_notified,
    mark_payment_confirmed, mark_cancelled, mark_discount_recorded, set_site_tg_state, _row_to_dict,
)
import site_order_status_notify
import telegram_triage
import nova_poshta
from orders_watcher import (
    update_prom_order_status, attach_prom_declaration_id, check_prom_order_status, PromAPIError,
)
import rozetka_client
import eva_orders_client
from telegram_notify import send_telegram_message, send_throttled_alert
from toysi_order_submit import (
    fetch_order_statuses,
    fetch_order_positions,
    describe_order_status,
    TERMINAL_ORDER_STATUSES,
    ToysiAPIError,
)
from competitor_pricing import record_observed_discounts, TOYSI_ASSEMBLY_FEE_PID

# Множина delivery_status, що враховуються як "неуспішні" для показника
# Prom "успішних замовлень" (P0-2, daily_report.py) — той самий набір тут,
# щоб алерт на кожне ОКРЕМЕ скасування (нижче) і 60-денний агрегат рахували
# одне й те саме.
_UNSUCCESSFUL_DELIVERY_STATUSES = {"cancelled", "returned"}

# Toysi-статуси «в дорозі», які НЕ скасовують факт доставки, уже встановлений авторитетним джерелом (EVA статус 7). Інакше щоциклу Toysi (60 «Відвантажено») відкочував delivered→shipped, а _maybe_sync_eva_status пропускав крок за застарілим знімком рядка: стан гойдався кожні 30 хв (живо 09.12.2026: eva_8-085944906, eva_8-085997286).
_IN_TRANSIT_STATUSES = {"processing", "assembling", "packed", "shipped"}


def _keep_eva_delivered(order: dict, new_status: str) -> str:
    """Для EVA: уже delivered (EVA 7 «Отримано») не відкочуємо Toysi-статусом «в дорозі»; cancelled/returned від Toysi проходять як завжди."""
    if order.get("platform") == "eva" and order.get("delivery_status") == "delivered" and new_status in _IN_TRANSIT_STATUSES:
        return "delivered"
    return new_status

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

"""
Крок 6 плану: пакетно опитує order_status для замовлень, уже переданих
Toysi (order_router.py), поки їхній статус не термінальний. Мапить числові
коди Toysi на власний delivery_status, зберігає ТТН, як тільки з'являється.

Фіскалізація Checkbox (2026-07-09, ПЕРЕРОБЛЕНО 2026-07-22): попередній
шлях через ЕТТН-прив'язку до Нової Пошти (_maybe_register_ettn,
checkbox_client.register_ettn) виявився СТРУКТУРНО непрацездатним для цієї
дропшип-моделі — підтверджено (не лише запідозрено): `InternetDocument.
getDocumentList` (наш власний NP_API_KEY, весь липень 2026) повертає 0
документів, бо ТТН для carrier=nova_poshta створює TOYSI під СВОЇМ
акаунтом НП, а офіційна інструкція Checkbox вимагає ВЛАСНОГО активного
контракту з Nova Pay для будь-якої ЕТТН-прив'язки. 5 реальних замовлень
без чеків (415858222/415965259/416114712/416236076/416856359) — пряме
свідчення цього провалу.

Новий шлях (_maybe_issue_receipt, checkbox_client.create_receipt) —
прямий чек продажу (POST /receipts/sell), ЗОВСІМ БЕЗ залежності від
Нової Пошти чи ТОГО, чиїм токеном створено ТТН:
  - payment_method="prepaid": тригер — payment_confirmed (гроші вже
    отримані, чекати доставки не треба), payment_type="CASHLESS".
  - payment_method="cod": тригер — nova_poshta.get_tracking_status(ttn)
    ["delivered"], ТОЙ САМИЙ сигнал, що вже підтверджує факт видачі
    посилки для _maybe_push_delivered_to_prom() нижче (PR #88) — гроші
    накладеного платежу фактично отримані саме в цей момент, не раніше.
    payment_type="CASH". Лише carrier=nova_poshta (Укрпошта не має
    автоматичного ТТН від Toysi взагалі — дивись orders_db.
    get_orders_awaiting_manual_ttn_entry(), ручний шлях, окремий від цього).

Прикріплення ТТН НАЗАД у Rozetka (2026-07-15, _maybe_push_ttn_to_rozetka):
щойно з'являється toysi_ttn для platform=rozetka — викликає
rozetka_client.update_order_status(order_id, status=61, ttn=ttn) —
status=61 «Заплановано передачу перевізникові» (звірено 2026-08-19:
apidoc status_order.61 + live status_available 26→61 напряму; раніше
помилково слали status=2 «Комплектується», куди ТТН не належить). Після
61 Rozetka сама веде трекінг доставки — ручних переходів не потрібно.

Prom ЕН (2026-07-17, _maybe_push_ttn_to_prom): ВИПРАВЛЕНО — попередній
докстрінг стверджував, що Prom Orders API "НЕ має ендпоінту прикріпити
ТТН" (code_report_2026-07-15_pt23.md); це виявилось неповним висновком.
Ендпоінт є — POST /delivery/save_declaration_id (не задокументований у
тому ж місці, що /orders/set_status, звідси й пропуск раніше) — живо
перевірено 2026-07-17 на реальному замовленні №415965259:
declaration_number у Prom справді заповнюється. Це РІВНО той виклик, що
Prom вимагає для активації "Дешевої доставки" Новою Поштою (офіційна
довідка support.prom.ua: "додайте ЕН не пізніше дня відправлення").
Раніше цей виклик не робився НІКОЛИ — тобто умова не виконувалась для
ЖОДНОГО замовлення за всю історію, незалежно від підписки клієнта.

Prom "delivered" (Auto-3, 2026-07-17, _maybe_push_delivered_to_prom): на
відміну від Rozetka, Prom Orders API не відстежує доставку автоматично
сам (підтверджено, code_report_2026-07-15_pt23.md). Тут ми самі опитуємо
nova_poshta.get_tracking_status(ttn) (TrackingDocument.getStatusDocuments
— реальний фізичний статус посилки від перевізника, окреме джерело від
toysi_ttn/delivery_status, які відображають лише СТАТУС ЗАМОВЛЕННЯ на
боці Toysi) і, щойно НП підтверджує фактичну видачу, самі викликаємо
orders_watcher.update_prom_order_status(order_id, status="delivered").
"""

_STATUS_TO_DELIVERY_STATUS = {
    0:   "processing",
    10:  "cancelled",
    20:  "processing",
    30:  "processing",
    40:  "assembling",
    50:  "packed",
    60:  "shipped",
    70:  "delivered",
    80:  "returned",
    503: "expired",
}


def _receipt_goods_from_order(order: dict) -> list:
    """order["items"] (toysi_code/name/qty/price) -> goods для
    checkbox_client.create_receipt()."""
    return [
        {
            "code": item.get("toysi_code", ""),
            "name": item.get("name", ""),
            "price": item.get("price", 0),
            "qty": item.get("qty", 1),
        }
        for item in order["items"]
    ]


def _alert_receipt_failed(order: dict, payment_type: str, err) -> None:
    """Фіскальний чек не видано — це НЕ може бути мовчазним (раніше — лише stderr, повтор кожен цикл без жодного сигналу; аудит PR #640). Telegram не частіше
    разу на добу на замовлення; текст самодіагностичний (що, чому, що робити). Помилка самого алерту не валить трекер."""
    try:
        send_throttled_alert(
            f"receipt_fail_{order.get('internal_order_id')}",
            f"🔴 Чек Checkbox НЕ видано для {order.get('internal_order_id')} ({payment_type}): {str(err)[:300]}\n"
            f"Трекер повторить спробу наступного циклу (~15 хв). Якщо повторюється — перевір тіло запиту/зміну в Checkbox; "
            f"для COD+НП сума чека має бути ЦІЛОЮ гривнею (cod_amount.py), ручний чек — у кабінеті Checkbox.",
            cooldown_sec=24 * 60 * 60,
        )
    except Exception as ae:  # noqa: BLE001 — сигнал best-effort
        print(f"[order_status_tracker] алерт про збій чека не надіслано: {ae}", file=sys.stderr)


def _maybe_issue_receipt(conn, order: dict, ttn: str, delivery_status: str = None) -> None:
    """Видає фіскальний чек напряму (checkbox_client.create_receipt) —
    замінює колишню ЕТТН-прив'язку (_maybe_register_ettn, ЗАКРИТО
    2026-07-22, див. докстрінг файлу) — не залежить від того, чиїм
    токеном НП створено ТТН.

    Ідемпотентність — той самий прапорець checkbox_ettn_registered_at,
    що й раніше (перевикористано, не нова колонка): перевіряємо щоразу,
    коли умова тригера виконана, а прапорець ще не виставлено, щоб
    тимчасова мережева помилка природно повторилась на наступному циклі
    опитування, а не загубилась назавжди.

    Два незалежні тригери (перший, що спрацював — видає чек, більше не
    перевіряємо другий цього ж циклу):
    - payment_method="prepaid": payment_confirmed — гроші вже отримані.
    - payment_method="cod" + carrier=nova_poshta: get_tracking_status(ttn)
      ["delivered"] — гроші накладеного платежу отримані фактично зараз.

    Помилка тут (включно з НЕ-Checkbox винятком, напр. malformed order
    ["items"]) НЕ має зупиняти track_orders() для ІНШИХ замовлень у тому ж
    циклі опитування — тому ловимо широко (Exception), а не лише
    CheckboxAPIError."""
    if order.get("checkbox_ettn_registered_at"):
        return

    payment_method = order.get("payment_method")
    if payment_method == "prepaid":
        if not order.get("payment_confirmed"):
            return
        if order.get("platform") == "site":
            # Чек передоплати САЙТУ виписує ЛИШЕ order_router._ensure_site_prepaid_receipt (до форварду, з атомарним claim; рішення бухгалтера 12.10). Трекер тут нічого не робить:
            # інакше (а) після збою запису прапорця він би видав ДРУГИЙ чек, (б) у sandbox LiqPay (де роутер чек свідомо не видає) трекер видав би реальний чек на тестовий платіж (аудит #698).
            return
        payment_type = "CASHLESS"
    elif payment_method == "cod":
        # COD-чек CASH: гроші отримані у МОМЕНТ видачі. Сигнал видачі — РІЗНИЙ за перевізником:
        carrier = order.get("carrier", "nova_poshta")
        if carrier == "nova_poshta":
            if not ttn:
                return
            try:
                tracking = nova_poshta.get_tracking_status(ttn)
            except nova_poshta.NovaPoshtaAPIError as e:
                print(
                    f"[order_status_tracker] Не вдалось перевірити трекінг НП для видачі чека "
                    f"{order['internal_order_id']} (ТТН {ttn}): {e}",
                    file=sys.stderr,
                )
                return
            if not tracking or not tracking["delivered"]:
                return
        elif carrier == "rozetka_delivery":
            # RZ Delivery COD: сигнал «покупець забрав+оплатив» = order-статус Rozetka **6 «Виконано»**
            # (rozetka_client.is_order_done). ЗВІРЕНО АВТОРИТЕТНО (apidoc api_data.js + живо 2026-08-23):
            #  • delivery_status (Toysi-коди) застрягає на 'shipped' — ніколи не 'delivered' (PR #352 хибний);
            #  • is_order_paid теж хибний для COD — apidoc: payment_type='cash' має payment_status=null,
            #    Rozetka не трекає готівку на пункті платіжним статусом (PR #382 хибний);
            #  • правильний enum: 4 Доставляється → 5/76 чекає на пункті → **6 Виконано** (Rozetka сама
            #    ставить після видачі+оплати); живо: 903654095 (COD-отримано)=6, Кравчук 903992205=80 (у дорозі).
            # is_order_done=False на помилці/невідомо → чек не поспішає (безпечний дефалт, наступний цикл
            # опитування повторить). Ідемпотентність (checkbox_ettn_registered_at, вгорі функції) гарантує
            # один чек: prepaid/НП-гілки виставляють свій чек раніше й ставлять прапорець, тож дубля на
            # статусі 6 не буде — ця гілка кличеться лише для cod+rozetka_delivery.
            if not rozetka_client.is_order_done(order["order_id"]):
                return
        else:
            return  # інші перевізники (напр. укрпошта) — COD-чек поки не покрито
        payment_type = "CASH"
    else:
        return

    try:
        total_amount = sum(item.get("price", 0) * item.get("qty", 1) for item in order["items"])
        goods = _receipt_goods_from_order(order)
        if payment_type == "CASH" and order.get("carrier", "nova_poshta") == "nova_poshta":
            # НП збирає накладений платіж ЦІЛИМИ гривнями (відкидає копійки): сума чека = сума, яку ФАКТИЧНО отримано (cod_amount.py; запит головного бухгалтера
            # 06–07.10.2026). Рядки чека підганяються під цю суму до копійки, create_receipt перевіряє збіг goods↔total_amount як і раніше.
            total_amount = collected_cod_amount(total_amount)
            goods = fit_goods_to_total(goods, total_amount)
        result = create_receipt(
            goods=goods,
            payment_type=payment_type,
            total_amount=total_amount,
            order_id=order["internal_order_id"],
            customer_phone=order.get("phone"),  # авто-надсилання чека покупцю (Viber/SMS), КОДВ §7
        )
    except CheckboxAPIError as e:
        print(
            f"[order_status_tracker] Не вдалось видати чек Checkbox для "
            f"{order['internal_order_id']} ({payment_type}): {e}",
            file=sys.stderr,
        )
        _alert_receipt_failed(order, payment_type, e)
        return
    except Exception as e:
        print(
            f"[order_status_tracker] Неочікувана помилка при видачі чека для "
            f"{order['internal_order_id']}: {e}",
            file=sys.stderr,
        )
        _alert_receipt_failed(order, payment_type, e)
        return

    receipt_id = result.get("id") if isinstance(result, dict) else None
    mark_checkbox_ettn_registered(conn, order["internal_order_id"], receipt_id)
    print(f"[order_status_tracker] Чек Checkbox видано ({payment_type}): "
          f"{order['internal_order_id']} (receipt_id={receipt_id})")


# delivery_status Toysi, на яких доречно показати клієнту «Комплектується» (2) на Rozetka.
_ROZETKA_PROCESSING_DELIVERY_STATUSES = {"assembling", "packed"}


def _maybe_advance_rozetka_processing(conn, order: dict, delivery_status: str, ttn: str) -> None:
    """Гладкість статусу для клієнта: коли Toysi у стані assembling/packed і ТТН ще нема —
    виставляє на Rozetka 2 «Комплектується. Дані підтверджені» (перехід 26→2, звірено живо
    2026-08-19: status_available 26 містить 2, а 2 містить 61). Щоб клієнт бачив плавну
    прогресію 26→2→61, а не стрибок. Ідемпотентно (rozetka_processing_pushed_at); best-effort —
    помилка НЕ валить track_orders() для інших замовлень. Пропускаємо, якщо ТТН уже є (тоді
    одразу 61 через _maybe_push_ttn_to_rozetka) або крок 2 уже робили / ТТН уже слали."""
    if order.get("platform") != "rozetka":
        return
    if ttn:
        return
    if order.get("rozetka_processing_pushed_at") or order.get("rozetka_ttn_pushed_at"):
        return
    if delivery_status not in _ROZETKA_PROCESSING_DELIVERY_STATUSES:
        return

    try:
        rozetka_client.update_order_status(
            order["order_id"], status=rozetka_client.ORDER_STATUS_PROCESSING,
        )
    except rozetka_client.RozetkaAPIError as e:
        # code=1005 «Наступний статус недоступний» — замовлення вже НЕ на 26 (уже
        # комплектується/далі за потоком). Це НЕ транзиторно: ретраї не допоможуть,
        # тож ставимо прапорець, щоб не спамити цим виклик щоцикл. Інші (мережеві)
        # помилки — лишаємо без прапорця, щоб природно повторились наступного разу.
        if "code=1005" in str(e):
            mark_rozetka_processing_pushed(conn, order["internal_order_id"])
            return
        print(
            f"[order_status_tracker] Не вдалось виставити 'Комплектується' у Rozetka для "
            f"{order['internal_order_id']}: {e}",
            file=sys.stderr,
        )
        return
    except Exception as e:
        print(
            f"[order_status_tracker] Неочікувана помилка при виставленні 'Комплектується' у Rozetka для "
            f"{order['internal_order_id']}: {e}",
            file=sys.stderr,
        )
        return

    mark_rozetka_processing_pushed(conn, order["internal_order_id"])
    print(f"[order_status_tracker] Rozetka 'Комплектується' (2) виставлено: {order['internal_order_id']}")


def _maybe_push_ttn_to_rozetka(conn, order: dict, ttn: str) -> None:
    """Прикріплює ТТН до замовлення на СТОРОНІ Rozetka (PUT /orders/{id},
    status=61 «Заплановано передачу перевізникові» + ttn) — щойно з'явився toysi_ttn і ще не передавали
    (rozetka_ttn_pushed_at IS NULL). Ідемпотентність — той самий підхід,
    що й _maybe_register_ettn() вище: перевіряємо прапорець щоразу, а не
    лише "у момент появи ttn", щоб тимчасова мережева помилка Rozetka
    природно повторилась на наступному циклі опитування, а не загубилась.

    order["order_id"] тут — це ID замовлення В САМІЙ Rozetka (не
    toysi_order_id) — саме те, що приймає rozetka_client.update_order_status().
    Помилка (включно з НЕ-RozetkaAPIError винятком) НЕ має зупиняти
    track_orders() для інших замовлень у тому самому циклі."""
    if not ttn:
        return
    if order.get("platform") != "rozetka":
        return
    if order.get("rozetka_ttn_pushed_at"):
        return

    try:
        rozetka_client.update_order_status(
            order["order_id"], status=rozetka_client.ORDER_STATUS_SCHEDULED_HANDOVER, ttn=ttn,
        )
    except rozetka_client.RozetkaAPIError as e:
        print(
            f"[order_status_tracker] Не вдалось передати ТТН у Rozetka для "
            f"{order['internal_order_id']} (ТТН {ttn}): {e}",
            file=sys.stderr,
        )
        return
    except Exception as e:
        print(
            f"[order_status_tracker] Неочікувана помилка при передачі ТТН у Rozetka для "
            f"{order['internal_order_id']} (ТТН {ttn}): {e}",
            file=sys.stderr,
        )
        return

    mark_rozetka_ttn_pushed(conn, order["internal_order_id"])
    print(f"[order_status_tracker] ТТН передано в Rozetka: {order['internal_order_id']} (ТТН {ttn})")


def _maybe_push_ttn_to_eva(conn, order: dict, ttn: str) -> None:
    """Прикріплює ТТН до замовлення на СТОРОНІ EVA (PATCH /orders/{id}/status,
    status=12 «Підтверджене покупцем» + tracking_number) — щойно з'явився
    toysi_ttn і ще не передавали (eva_ttn_pushed_at IS NULL). За потоком EVA
    (див. eva_orders_client): 1 -> 11 (accept, order_router) -> 12 (з ТТН, тут)
    -> EVA САМА виставляє 5 (Відправлено) з трекінгу перевізника.

    order["order_id"] — ID замовлення В САМІЙ EVA (не toysi_order_id), саме те,
    що приймає eva_orders_client.update_order_status(). Ідемпотентність і
    широкий except — той самий підхід, що _maybe_push_ttn_to_rozetka(): помилка
    (включно з НЕ-EvaAPIError) НЕ має зупиняти track_orders() для інших
    замовлень; прапорець перевіряється щоцикл, щоб тимчасова помилка природно
    повторилась наступного разу, а не загубилась."""
    if not ttn:
        return
    if order.get("platform") != "eva":
        return
    if order.get("eva_ttn_pushed_at"):
        return

    try:
        eva_orders_client.update_order_status(
            order["order_id"],
            status=eva_orders_client.EVA_STATUS_CONFIRMED_BY_BUYER,
            tracking_number=ttn,
        )
    except eva_orders_client.EvaAPIError as e:
        print(
            f"[order_status_tracker] Не вдалось передати ТТН у EVA для "
            f"{order['internal_order_id']} (ТТН {ttn}): {e}",
            file=sys.stderr,
        )
        return
    except Exception as e:
        print(
            f"[order_status_tracker] Неочікувана помилка при передачі ТТН у EVA для "
            f"{order['internal_order_id']} (ТТН {ttn}): {e}",
            file=sys.stderr,
        )
        return

    mark_eva_ttn_pushed(conn, order["internal_order_id"])
    print(f"[order_status_tracker] ТТН передано в EVA: {order['internal_order_id']} (ТТН {ttn})")


def _maybe_push_ttn_to_prom(conn, order: dict, ttn: str) -> None:
    """Прикріплює ЕН до замовлення на СТОРОНІ Prom (POST
    /delivery/save_declaration_id) — щойно з'явився toysi_ttn і ще не
    передавали (prom_ttn_pushed_at IS NULL). Викликається НЕЗАЛЕЖНО від
    підтвердження доставки (на відміну від _maybe_push_delivered_to_prom
    нижче) — саме швидкість тут важлива: офіційна вимога Prom для
    "Дешевої доставки" — ЕН має з'явитись НЕ ПІЗНІШЕ дня відправлення,
    тож чекати підтвердження видачі від НП (може бути через кілька днів)
    означало б систематично запізнюватись з кожним замовленням.

    Лише platform=prom + carrier=nova_poshta (Prom /delivery/save_declaration_id
    підтримує nova_poshta/ukrposhta/meest/rozetka_delivery — з наших двох
    carrier ми підтримуємо лише ці два, ukrposhta теж технічно підійде,
    якщо колись знадобиться).

    Ідемпотентність — той самий підхід, що й rozetka_ttn_pushed_at/
    prom_delivered_pushed_at: перевіряємо прапорець щоразу, а не лише "у
    момент появи ttn", щоб тимчасова мережева помилка природно
    повторилась на наступному циклі, а не загубилась назавжди. Prom сам
    повертає ідемпотентну відповідь при повторному ЕН
    (attach_prom_declaration_id() трактує це як success), тож подвійний
    виклик (напр. якщо прапорець з якоїсь причини не збігся з реальністю)
    не шкідливий.

    Помилка тут (включно з НЕ-PromAPIError винятком) НЕ має зупиняти
    track_orders() для інших замовлень у тому самому циклі."""
    if not ttn:
        return
    if order.get("platform") != "prom":
        return
    if order.get("carrier", "nova_poshta") not in ("nova_poshta", "ukrposhta"):
        return
    if order.get("prom_ttn_pushed_at"):
        return

    try:
        attach_prom_declaration_id(order["order_id"], ttn, delivery_type=order.get("carrier", "nova_poshta"))
    except PromAPIError as e:
        print(
            f"[order_status_tracker] Не вдалось передати ЕН у Prom для "
            f"{order['internal_order_id']} (ТТН {ttn}): {e}",
            file=sys.stderr,
        )
        return
    except Exception as e:
        print(
            f"[order_status_tracker] Неочікувана помилка при передачі ЕН у Prom для "
            f"{order['internal_order_id']} (ТТН {ttn}): {e}",
            file=sys.stderr,
        )
        return

    mark_prom_ttn_pushed(conn, order["internal_order_id"])
    print(f"[order_status_tracker] ЕН передано в Prom: {order['internal_order_id']} (ТТН {ttn})")


def _maybe_push_delivered_to_prom(conn, order: dict, ttn: str) -> None:
    """Auto-3 (2026-07-17): щойно Нова Пошта підтверджує ФАКТИЧНУ видачу
    посилки (nova_poshta.get_tracking_status(ttn)["delivered"]) — викликає
    orders_watcher.update_prom_order_status(order_id, status="delivered"),
    щоб клієнт бачив реальний стан у кабінеті Prom, а не застряглий
    "Прийнято" (Prom не робить цього сам, підтверджено — Vis-10). Лише
    platform=prom + carrier=nova_poshta (Укрпошта немає цього API взагалі;
    той самий carrier-гейт, що й _maybe_register_ettn вище).

    Ідемпотентність — prom_delivered_pushed_at, той самий підхід, що й
    rozetka_ttn_pushed_at: перевіряємо прапорець щоразу (не лише "у момент
    появи ttn"), щоб тимчасова мережева помилка природно повторилась на
    наступному циклі, а не загубилась назавжди.

    Не критично (на гроші не впливає — Prom-оплата гейтована підтвердженням
    покупця, не статусом замовлення, Vis-10) — тому будь-яка помилка тут
    (мережа НП, помилка Prom API, неочікуваний виняток) лише логується,
    ніколи не зупиняє track_orders() для інших замовлень у тому самому
    циклі."""
    if not ttn:
        return
    if order.get("platform") != "prom":
        return
    if order.get("carrier", "nova_poshta") != "nova_poshta":
        return
    if order.get("prom_delivered_pushed_at"):
        return

    try:
        tracking = nova_poshta.get_tracking_status(ttn)
    except nova_poshta.NovaPoshtaAPIError as e:
        print(
            f"[order_status_tracker] Не вдалось перевірити трекінг НП для "
            f"{order['internal_order_id']} (ТТН {ttn}): {e}",
            file=sys.stderr,
        )
        return
    except Exception as e:
        print(
            f"[order_status_tracker] Неочікувана помилка трекінгу НП для "
            f"{order['internal_order_id']} (ТТН {ttn}): {e}",
            file=sys.stderr,
        )
        return

    if not tracking or not tracking["delivered"]:
        return

    try:
        update_prom_order_status(order["order_id"], status="delivered")
    except PromAPIError as e:
        print(
            f"[order_status_tracker] Не вдалось передати статус \"delivered\" у Prom для "
            f"{order['internal_order_id']} (ТТН {ttn}): {e}",
            file=sys.stderr,
        )
        return
    except Exception as e:
        print(
            f"[order_status_tracker] Неочікувана помилка при передачі статусу \"delivered\" у Prom для "
            f"{order['internal_order_id']} (ТТН {ttn}): {e}",
            file=sys.stderr,
        )
        return

    mark_prom_delivered_pushed(conn, order["internal_order_id"])
    print(f"[order_status_tracker] Статус \"delivered\" передано в Prom: "
          f"{order['internal_order_id']} (ТТН {ttn}, НП: {tracking['status']})")


def _maybe_ticket_rozetka_cancelled(conn, order: dict) -> None:
    """Пост-форвард захист від «купили й відправили скасоване». Замовлення вже
    передане в Toysi (форвард відбувся), АЛЕ покупець скасував його на Rozetka.
    Toysi API НЕ має методу скасування (лише order_create + order_status), тож
    автоматично зняти замовлення через API ми не можемо — натомість шлемо запит
    на скасування ПРЯМО В ЧАТ МЕНЕДЖЕРА Toysi тим самим каналом, що й RZ-Delivery
    маркування: telegram_userbot_client.send_marking(). Гейт MARKING_TEST_MODE
    (той самий, що для маркування): '1' (ДЕФОЛТ) → на номер власника (перевірка
    формату), '0' → реальний чат Toysi. Текст — звернення до Toysi, готове як є.

    Живий rozetka_client.get_order_status(); якщо скасувальний код
    (ROZETKA_CANCELLED_STATUSES) і тікет ще не слався — send_marking у Toysi +
    короткий FYI власнику + позначка rozetka_cancel_ticket_sent_at (ідемпотентно).
    Мітка ставиться ЛИШЕ на УСПІШНІЙ відправці (send_marking кидає UserbotError
    при збої сесії/цілі/мережі) — інакше наступний цикл повторить спробу.
    Best-effort: RozetkaAPIError/None → тихо виходимо, не валимо основне
    відстеження Toysi-статусів інших замовлень. Лише platform='rozetka'."""
    if order.get("platform") != "rozetka":
        return
    if order.get("rozetka_cancel_ticket_sent_at"):
        return

    try:
        live_status = rozetka_client.get_order_status(order["order_id"])
    except rozetka_client.RozetkaAPIError as e:
        print(
            f"[order_status_tracker] Не вдалось перевірити скасування Rozetka #{order['order_id']} "
            f"(тікет): {e}",
            file=sys.stderr,
        )
        return

    if live_status is None or live_status not in rozetka_client.ROZETKA_CANCELLED_STATUSES:
        return

    # Скасовано в КАБІНЕТІ Rozetka ПІСЛЯ форварда. Якщо посилку вже відправлено (є ТТН) —
    # створюємо зворотну ТТН НП (ми — юридичний відправник), не чекаючи, поки Toysi відобразить
    # статус. Ідемпотентно + dry-run-гейт усередині _create_np_return; якщо ТТН ще нема (не
    # відвантажено) — там ранній вихід, і нижче лишається тікет Toysi на скасування.
    _create_np_return(conn, order, order.get("toysi_ttn"),
                      reason=f"Rozetka #{order.get('order_id')} — покупець скасував у кабінеті")

    toysi_id = order.get("toysi_order_id")
    # Тон повідомлення — звернення ДО Toysi (готове до пересилання менеджеру
    # постачальника): перша строка одразу проситься переслати, без внутрішньої
    # лексики «тікет/вручну». Другий рядок — компактна прив'язка до Rozetka-
    # замовлення для орієнтації власника.
    message = (
        f"Доброго дня! Просимо скасувати замовлення #{toysi_id}, поки воно ще не "
        f"відвантажене — покупець скасував його з нашого боку. Дякуємо!\n"
        f"Rozetka #{order['order_id']} · {order.get('customer_name') or '?'}"
    )
    print(f"[order_status_tracker] {message}", file=sys.stderr)

    # Канал до Toysi — той самий юзербот, що шле RZ-Delivery маркування, з тим
    # самим гейтом MARKING_TEST_MODE ('1' дефолт → номер власника; '0' → Toysi).
    test_mode = os.environ.get("MARKING_TEST_MODE", "1").strip() != "0"
    dest = "мій номер (тест)" if test_mode else "чат Toysi"
    try:
        import telegram_userbot_client
        sent = bool(telegram_userbot_client.send_marking(message, to_toysi=not test_mode))
    except Exception as e:  # noqa: BLE001 — send_marking кидає UserbotError; збій → ретрай наступним циклом
        print(
            f"[order_status_tracker] Запит на скасування Rozetka #{order['order_id']} "
            f"(Toysi #{toysi_id}) → {dest}: НЕ надіслано ({e}). Ретрай наступним циклом.",
            file=sys.stderr,
        )
        return

    if not sent:
        return

    mark_rozetka_cancel_ticket_sent(conn, order["internal_order_id"])
    # FYI власнику в алерти (send_marking у тест-режимі йде на його ж номер, але
    # у бойовому — в чат Toysi, тож окремий запис у канал алертів для видимості).
    send_telegram_message(
        f"↪️ Запит на скасування Rozetka #{order['order_id']} (Toysi #{toysi_id}, "
        f"{order.get('customer_name') or '?'}) надіслано → {dest}."
    )


def _create_np_return(conn, order: dict, ttn: str, reason: str) -> None:
    """ЯДРО автоповернення НП: якщо посилку вже відправлено (є ТТН) — створити зворотну
    ТТН НП, щоб власник не оформляв її вручну. Викликається з БУДЬ-ЯКОГО джерела
    скасування: Toysi-статус «скасовано» АБО скасування покупцем у КАБІНЕТІ маркетплейсу
    (`reason` пояснює джерело у FYI/нотатці). Створення повернення виконує клієнт-
    ВІДПРАВНИК; юридичний відправник наших дропшип-посилок — МИ (ФОП), Toysi лише фізично
    передає нашим NP-API (уточнення власника 2026-09-16), тож наш ключ це вміє (звірено
    живо: nova_poshta.getReturnOrdersList повертає наші реальні повернення).

    ⚙️ ГЕЙТ БЕЗПЕКИ `NP_RETURN_APPLY`: '0' (ДЕФОЛТ) → DRY-RUN: лише read-only перевірка
    можливості (CheckPossibilityCreateReturn) + FYI власнику, БЕЗ створення реальної
    зворотної посилки. Так на ПЕРШОМУ реальному скасуванні ми побачимо, чи проходить
    виклик нашим ключем, без ризику. '1' → реально створює зворотну ТТН.

    Ідемпотентно (`np_return_created_at`) — бот опитує щоцикл, без мітки плодив би реальні
    зворотні посилки (= гроші). Best-effort + self-diagnosing: будь-яка помилка НП → повний
    лог + Telegram-FYI, НЕ валить відстеження інших замовлень і мітку НЕ ставить (ретрай
    наступним циклом). Стосується всіх площадок (Prom/EVA/Rozetka) — ТТН НП спільна."""
    if not ttn:
        return
    if order.get("np_return_created_at"):
        return  # вже створено (мітка з БД, крос-цикл) — не дублюємо реальне повернення
    # ⚠️ ГРОШІ (аудит #539): обидва тригери (кабінетне скасування Rozetka + Toysi-статус
    # 'cancelled') можуть спрацювати на ОДИН order-dict в ОДНОМУ циклі track_orders. Мітка
    # np_return_created_at, яку ставить перший виклик, іде лише в БД — in-memory dict у циклі
    # НЕ перечитується, тож другий виклик не побачив би її й створив ДРУГУ реальну зворотну
    # ТТН. Транзієнтний прапорець на самому dict закриває це вікно (і заразом дедуп dry-run FYI).
    if order.get("_np_return_handled"):
        return
    order["_np_return_handled"] = True

    apply = os.environ.get("NP_RETURN_APPLY", "0").strip() == "1"
    # DRY-RUN шле FYI лише РАЗ на замовлення (np_return_dryrun_notified_at). Інакше, поки
    # скасоване-але-ВІДПРАВЛЕНЕ замовлення лишається активним (кабінетний скас не потрапив у
    # delivery_status) і APPLY=0, FYI спамив би щоцикл (скарга власника на шум 2026-09-16).
    # Реального повернення не стосується — та ідемпотентність окрема (np_return_created_at).
    if not apply and order.get("np_return_dryrun_notified_at"):
        return

    internal_id = order.get("internal_order_id")
    label = (f"{internal_id} (Toysi #{order.get('toysi_order_id')}, "
             f"{order.get('platform', '?')}, ТТН {ttn})")
    poss = nova_poshta.check_return_possibility(ttn)

    if not apply:
        # DRY-RUN: показуємо власнику РАЗ, чи можливе повернення — БЕЗ створення.
        verdict = "можливе ✅" if poss["possible"] else f"НЕ можливе — {poss['error']}"
        msg = (f"🧪 Автоповернення НП (dry-run, створення вимкнено NP_RETURN_APPLY=0): "
               f"{reason} · {label}. Перевірка: повернення {verdict}.")
        print(f"[order_status_tracker] {msg}", file=sys.stderr)
        send_telegram_message(msg)
        mark_np_return_dryrun_notified(conn, internal_id)
        conn.commit()
        return

    if not poss["possible"]:
        msg = f"🚨 Автоповернення НП {label}: перевірка не пройшла — {poss['error']}. Оформи вручну."
        print(f"[order_status_tracker] {msg}", file=sys.stderr)
        send_telegram_message(msg)
        return

    try:
        # 24.12.2026 (живий збій EVA 8-087390867): без адреси повернення НП вимагала нову адресу (RecipientSettlement/Street/BuildingNumber) —
        # беремо Ref адреси відправника з відповіді CheckPossibilityCreateReturn (поле Ref першого елемента) і шлемо як ReturnAddressRef.
        _d = poss.get("data")
        _addr = str(((_d[0] if isinstance(_d, list) and _d else _d) or {}).get("Ref") or "") if isinstance(_d, (list, dict)) else ""
        res = nova_poshta.create_return_order(
            ttn, note="Скасування покупцем", return_address_ref=_addr)
    except Exception as e:  # noqa: BLE001 — self-diagnosing: ескалюємо, не мовчимо; ретрай наступним циклом
        msg = f"🚨 Автоповернення НП {label} НЕ створено: {e}. Оформи вручну."
        print(f"[order_status_tracker] {msg}", file=sys.stderr)
        send_telegram_message(msg)
        return

    return_ttn = res.get("number") or ""
    if not return_ttn:
        send_telegram_message(f"🚨 Автоповернення НП {label}: НП не повернув номер зворотної ТТН ({res}). Перевір вручну.")
        return  # мітку НЕ ставимо — щоб не вважати створеним без номера
    mark_np_return_created(conn, internal_id, return_ttn)
    # ГРОШІ: комітимо мітку НЕГАЙНО (не чекаючи батч-коміту в кінці track_orders) — інакше
    # непойманий виняток на ПІЗНІШОМУ замовленні того ж циклу відкотив би мітку → наступний
    # цикл створив би ДУБЛЬ реальної зворотної посилки (аудит #486). Реальне повернення в НП
    # уже створене, тож мітка мусить пережити будь-який подальший збій циклу.
    conn.commit()
    send_telegram_message(f"↩️ Автоповернення НП створено для {label}: зворотна ТТН {return_ttn}.")


def _maybe_create_np_return(conn, order: dict, delivery_status: str, ttn: str) -> None:
    """Тригер автоповернення від Toysi-СТАТУСУ: коли Toysi веде замовлення як
    «скасовано» (delivery_status='cancelled', код 10). Ядро — _create_np_return.
    Джерело скасування в кабінеті маркетплейсу обробляється окремо (див.
    _maybe_ticket_rozetka_cancelled) — там частіше й раніше видно скасування покупцем."""
    if delivery_status != "cancelled":
        return
    _create_np_return(conn, order, ttn,
                      reason=f"Toysi-статус «скасовано» — {order.get('internal_order_id')}")


# ── Дозбір автоповернення НП (24.12.2026) ─────────────────────────────────────
# Чому: get_active_toysi_orders виключає delivery_status 'cancelled' — після скасування покупцем
# замовлення більше не опитується. Тригер _create_np_return спрацьовує ЛИШЕ в тому циклі, коли
# скасування вперше помічене. Якщо в цей момент повернення не створилось (NP_RETURN_APPLY був 0,
# збій НП, ключ не того акаунта) — ретраю не було: посилка їхала до покупця (живий кейс
# EVA 8-087390867: dry-run «не належить користувачу», далі замовлення вже не опитувалось).
# Дозбір щоцикл добирає скасовані відправлені замовлення БЕЗ створеного повернення — лише за
# вікно NP_RETURN_CATCHUP_DAYS і лише поки посилка ще в дорозі/у відділенні (НП-код у дозволеному
# наборі; вручена/відмова/повернення/«ще не передано» — ні). Працює ЛИШЕ при NP_RETURN_APPLY=1
# (у dry-run нічого не робить — FYI там уже було). Реальне створення — той самий
# _create_np_return (перевірка можливості + ідемпотентність np_return_created_at).
NP_RETURN_CATCHUP_DAYS = 4
_NP_CATCHUP_PLATFORMS = ("eva", "prom", "rozetka")
# 4 передано в відділення міста відправлення, 5 прямує, 6 у місті отримувача, 7/8 у відділенні/поштоматі,
# 101 на шляху до одержувача, 111 невдала доставка, 112 дата доставки перенесена.
_NP_CATCHUP_CODES = {"4", "5", "6", "7", "8", "101", "111", "112"}


orders_db_mark_created = mark_np_return_created


def _catchup_np_returns(conn, now=None) -> dict:
    """Дозбір автоповернення (див. коментар вище). Повертає лічильники для журналу. Best-effort:
    помилка по одному замовленню не зупиняє решту; помилка НП-трекінгу → пропуск до наступного циклу."""
    out = {"candidates": 0, "created": 0, "skipped_status": 0, "not_possible": 0, "errors": 0}
    if os.environ.get("NP_RETURN_APPLY", "0").strip() != "1":
        out["skipped"] = "NP_RETURN_APPLY!=1"
        return out
    since = ((now or datetime.now()) - timedelta(days=NP_RETURN_CATCHUP_DAYS)).isoformat(timespec="seconds")
    marks = ",".join("?" for _ in _NP_CATCHUP_PLATFORMS)
    rows = conn.execute(
        f"""SELECT * FROM orders
            WHERE platform IN ({marks})
              AND toysi_ttn IS NOT NULL AND toysi_ttn != ''
              AND (delivery_status = 'cancelled' OR status = 'cancelled')
              AND np_return_created_at IS NULL
              AND NOT (toysi_order_id IS NULL AND COALESCE(rt_state, '') IN ('manual', 'returned'))
              AND cancelled_at IS NOT NULL AND cancelled_at >= ?""",
        (*_NP_CATCHUP_PLATFORMS, since),
    ).fetchall()
    for r in rows:
        order = _row_to_dict(r)
        ttn = str(order.get("toysi_ttn") or "").strip()
        iid = order.get("internal_order_id")
        if order.get("np_return_alert_kind") == "catchup_create_failed2":      # «2»: збої до 24.12.2026 15:30 (кривi параметри НП, мітка catchup_create_failed) ретраїмо після виправлення
            out["skipped_failed_before"] = out.get("skipped_failed_before", 0) + 1
            continue
        out["candidates"] += 1
        try:
            info = nova_poshta.get_tracking_status(ttn)
            # Захист від ДУБЛЯ реального повернення (аудит #2984): якщо НП вже має документ повернення
            # на підставі цієї ТТН (оформлено вручну або create пройшов, а мітка в БД ні) — не створюємо
            # другий, а лише фіксуємо номер у БД. Будь-який інший документ «на підставі» (переадресація
            # тощо) — теж пропуск: гроші важливіші за автоматику, далі вирішує людина.
            if (info or {}).get("return_ttn"):
                orders_db_mark_created(conn, iid, info["return_ttn"])
                conn.commit()
                out["already_has_return"] = out.get("already_has_return", 0) + 1
                continue
            if (info or {}).get("based_ttn"):
                out["skipped_based_doc"] = out.get("skipped_based_doc", 0) + 1
                continue
            code = str((info or {}).get("status_code") or "")
            if code not in _NP_CATCHUP_CODES:
                out["skipped_status"] += 1
                continue
            poss = nova_poshta.check_return_possibility(ttn)
            if not poss.get("possible"):
                out["not_possible"] += 1
                if order.get("np_return_alert_kind") != "catchup_not_possible":   # алерт РАЗ на замовлення
                    send_telegram_message(
                        f"🚨 Автоповернення НП {iid} (ТТН {ttn}): скасовано покупцем, посилка ще в дорозі, "
                        f"але повернення неможливе — {poss.get('error')}. Оформи вручну.")
                    conn.execute("UPDATE orders SET np_return_alert_kind = 'catchup_not_possible' WHERE internal_order_id = ?", (iid,))
                    conn.commit()
                continue
            _create_np_return(conn, order, ttn,
                              reason=f"{str(order.get('platform')).upper()} #{order.get('order_id')} — скасовано покупцем, дозбір")
            created = conn.execute("SELECT np_return_created_at FROM orders WHERE internal_order_id = ?", (iid,)).fetchone()
            if created and created[0]:
                out["created"] += 1
            else:
                # _create_np_return уже алертив «НЕ створено…Оформи вручну» — далі автоматично не ретраїмо
                # (без цього алерт і спроба повторювались би щоцикл усі 4 доби; гроші — рішення за людиною).
                conn.execute("UPDATE orders SET np_return_alert_kind = 'catchup_create_failed2' WHERE internal_order_id = ?", (iid,))
                conn.commit()
                out["create_failed"] = out.get("create_failed", 0) + 1
        except Exception as e:  # noqa: BLE001 — не валимо решту; ретрай наступним циклом
            out["errors"] += 1
            print(f"[order_status_tracker] дозбір автоповернення {iid}: {type(e).__name__}: {e}", file=sys.stderr)
    return out


_PROM_CANCELLED_STATUSES = {"canceled"}   # дзеркало order_router._PROM_CANCELLED_STATUSES
_EVA_CANCELLED_STATUSES = {9, 10}         # 9=скасовано покупцем, 10=продавцем (order_router/eva_orders_client)


def _maybe_return_prom_eva_cancelled(conn, order: dict) -> None:
    """Пост-форвард: покупець скасував у КАБІНЕТІ Prom/EVA вже ПІСЛЯ передачі в Toysi
    (посилка може бути в дорозі). Дзеркало _maybe_ticket_rozetka_cancelled для Prom/EVA —
    живий статус кабінету; якщо скасовано і є ТТН → зворотна ТТН НП (_create_np_return,
    dry-run/ідемпотентно). ЧИСТА детекція, БЕЗ пре-форвардних міток 'prom/eva_cancelled_
    before_forward' (замовлення вже передане — тут вони хибні). Fail-open: помилка API → тихо
    виходимо, ретрай наступним циклом. Лише platform prom/eva з ТТН і без вже-створеного повернення."""
    platform = order.get("platform")
    ttn = order.get("toysi_ttn")
    if platform not in ("prom", "eva") or not ttn:
        return
    if order.get("np_return_created_at"):
        return

    if platform == "prom":
        date_from = None
        created_at = order.get("created_at")
        if created_at:
            try:
                d = datetime.fromisoformat(created_at).date()
                date_from = (datetime(d.year, d.month, d.day) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
            except ValueError:
                date_from = None
        try:
            live = check_prom_order_status(order["order_id"], date_from=date_from)
        except PromAPIError as e:  # fail-open — не валимо трекінг інших замовлень
            print(f"[order_status_tracker] Prom-статус скасування {order['internal_order_id']} "
                  f"не зчитано (fail-open): {e}", file=sys.stderr)
            return
        cancelled = live in _PROM_CANCELLED_STATUSES
    else:  # eva
        try:
            live = eva_orders_client.get_order(order["order_id"])
        except eva_orders_client.EvaAPIError as e:  # fail-open
            print(f"[order_status_tracker] EVA-статус скасування {order['internal_order_id']} "
                  f"не зчитано (fail-open): {e}", file=sys.stderr)
            return
        cancelled = (live or {}).get("status") in _EVA_CANCELLED_STATUSES

    if not cancelled:
        return
    _create_np_return(conn, order, ttn,
                      reason=f"{platform.upper()} #{order.get('order_id')} — покупець скасував у кабінеті")


def _maybe_sync_eva_status(conn, order: dict) -> None:
    """Читає АВТОРИТЕТНИЙ статус із самої EVA назад у orders.db. Раніше трекер лише ПУШив у
    EVA (ТТН), але НЕ читав назад → дві сліпі зони (звірено живо 2026-09-17 на 15 COD-замовленнях):
      • статус 7 (Отримано) — накладений видано+оплачено на пункті → payment_confirmed=1 +
        delivery_status='delivered'. Без цього orders.db не бачив реалізацію EVA-COD (9 з 15
        COD були отримані, а стояли payment_confirmed=0 → realized-виручка занижувалась).
      • статус 9/10 (Скасовано покупцем/продавцем) → mark_cancelled (раніше висіли
        'forwarded_to_supplier' як активні; 4 з 15 були скасовані на EVA, а ми не знали).

    Fail-open: помилка EVA API → тихо виходимо, ретрай наступним циклом (як
    _maybe_return_prom_eva_cancelled). Ідемпотентно: перед записом звіряємо поточний стан,
    а вже врегульовані (наш cancelled / delivered+оплачено) НЕ смикають EVA API щоцикл.
    Лише platform=eva. NP-повернення ВІДПРАВЛЕНОЇ скасованої посилки лишається окремим
    ідемпотентним тригером (_maybe_return_prom_eva_cancelled) — цю функцію не дублює."""
    if order.get("platform") != "eva":
        return
    # Уже врегульоване в нас → не смикаємо EVA API щоцикл (економія + без зайвих записів).
    if order.get("status") == "cancelled":
        return
    if order.get("delivery_status") == "delivered" and order.get("payment_confirmed"):
        return
    try:
        live = eva_orders_client.get_order(order["order_id"]) or {}
    except eva_orders_client.EvaAPIError as e:  # fail-open — не валимо трекінг інших замовлень
        print(f"[order_status_tracker] EVA-статус {order['internal_order_id']} не зчитано "
              f"(fail-open): {e}", file=sys.stderr)
        return
    st = live.get("status")
    iid = order["internal_order_id"]
    if st == eva_orders_client.EVA_STATUS_RECEIVED:            # 7 — отримано (COD оплачено на пункті)
        if order.get("delivery_status") == "returned":         # посилка вже повертається/повернена — «delivered» не пишемо, інакше np_returns_watch її загубить
            return
        if not order.get("payment_confirmed"):
            mark_payment_confirmed(conn, iid)
        if order.get("delivery_status") != "delivered":
            update_delivery_status(conn, iid, delivery_status="delivered")
        print(f"[order_status_tracker] EVA {iid}: статус 7 (Отримано) → оплачено+доставлено")
    elif st in _EVA_CANCELLED_STATUSES:                        # 9/10 — скасовано покупцем/продавцем
        mark_cancelled(conn, iid,
                       f"EVA статус {st} — скасовано {'покупцем' if st == 9 else 'продавцем'}",
                       **({"keep_returned": True} if order.get("delivery_status") == "returned" else {}))
        print(f"[order_status_tracker] EVA {iid}: статус {st} → cancelled")


def _sync_eva_rt_orders(conn) -> None:
    """EVA-замовлення без Toysi (постачальник RoyalToys) не потрапляють у get_active_toysi_orders, тож статус 9/10 з EVA до них не доходив:
    скасоване лишалось 'new' з payment_confirmed=1 і рахувалось живим оплаченим (звірка бухгалтера 01.01.2027). Беремо лише ті, з якими
    RT-конвеєр уже закінчив (rt_state manual/returned): поки замовлення в черзі, на скасування реагує сам rt_order_runner.
    Статус 7 теж застосовується (оплачено+доставлено). Якщо скасоване, а RoyalToys ще не показує повернення, — один алерт 🚨 (журнал → health_check, тобто Коду): гроші могли вже
    списатись з балансу. Best-effort: збій одного не зупиняє трекер."""
    rows = conn.execute(
        "SELECT * FROM orders WHERE platform = 'eva' AND toysi_order_id IS NULL "
        "AND COALESCE(status, '') != 'cancelled' AND rt_state IN ('manual', 'returned')"
    ).fetchall()
    for row in rows:
        order = _row_to_dict(row)
        try:
            _maybe_sync_eva_status(conn, order)
            now_status = conn.execute("SELECT status FROM orders WHERE internal_order_id = ?", (order["internal_order_id"],)).fetchone()[0]
            if now_status == "cancelled" and order.get("rt_state") != "returned" and order.get("rt_cabinet_status") != "Повернення":
                send_telegram_message(
                    f"🚨 {order['internal_order_id']}: EVA — скасовано. RoyalToys {order.get('rt_order_ref') or '(без номера)'} повернення не показує — "
                    "перевірте, чи замовлення не оплачене з балансу і чи не треба просити гроші назад.")
        except Exception as e:  # noqa: BLE001
            print(f"[order_status_tracker] EVA-статус {order.get('internal_order_id')} (RT) пропущено: {type(e).__name__}", file=sys.stderr)


def _maybe_record_observed_discount(conn, order: dict) -> None:
    """Знімає РЕАЛЬНУ знижку Toysi для КОЖНОГО toysi_code цього замовлення з
    order_positions і кладе в персистентний per-SKU кеш (competitor_pricing.
    TOYSI_OBSERVED_DISCOUNT_FILE) — наскрізний аудит 2026-09-27 ("ми торгуєм зі
    збитком", живий інцидент EVA 8-081895735, «Курчатко» −2.30₴/шт): виняток зі
    стандартної 15%-знижки НЕ категорійний і НЕ брендовий, а per-SKU (живий доказ:
    один бренд+категорія+країна, різні SKU — 15% і 5% одночасно, competitor_pricing.py
    коментар над TOYSI_OBSERVED_DISCOUNT_FILE). Toysi API не дає цей % ДО замовлення —
    структурне обмеження (той самий висновок, що вже задокументований над
    real_toysi_cost() з 2026-07-22), тому єдиний спосіб дізнатись — після факту, тут.

    Ідемпотентно (discount_recorded_at) — знімаємо РІВНО раз на замовлення, доступно
    вже на першому циклі опитування (order_positions віддає ціни одразу після
    forward, не чекає оплати/відвантаження — перевірено живо на 5+ щойно
    форвардженних замовленнях). Best-effort: мережева/API помилка НЕ валить
    track_orders() для інших замовлень (той самий підхід, що й усі інші _maybe_*)."""
    if order.get("discount_recorded_at"):
        return
    toysi_order_id = order.get("toysi_order_id")
    if not toysi_order_id:
        return
    try:
        positions = fetch_order_positions(toysi_order_id)
    except Exception as e:  # noqa: BLE001 — best-effort, не валимо реальний трекінг
        print(f"[order_status_tracker] Знижку для {order['internal_order_id']} не знято "
              f"(fail-open, ретрай наступним циклом): {e}", file=sys.stderr)
        return
    if not positions:
        return
    prices = positions.get("positions_price") or {}
    discounted = positions.get("positions_discount_price") or {}
    updates = {}
    for pid, price_raw in prices.items():
        if pid == TOYSI_ASSEMBLY_FEE_PID:  # "Збірка" — не товар, знижка на неї не діє ніколи
            continue
        try:
            price = float(price_raw)
            disc = float(discounted.get(pid, price_raw))
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue
        updates[pid] = {
            "pct": round((price - disc) / price, 4),
            "observed_at": datetime.now().isoformat(timespec="seconds"),
            "source_order": order["internal_order_id"],
        }
    if updates:
        record_observed_discounts(updates)
    mark_discount_recorded(conn, order["internal_order_id"])


def _np_refusals(active: list) -> dict:
    """internal_order_id → {status, ttn, return_ttn} для відправлених замовлень, яких НП вже позначила відмовою/поверненням (власник 20.10: «детектити відмови і повернення»). Причина: Toysi про відмову ПІСЛЯ відправки не оновлює статус
    (живе: 2 тихі відмови на 206 замовлень — site 10.10, Prom 15.09), а трекер раніше питав НП лише «delivered». Збій НП → порожньо (основне опитування не ламаємо)."""
    cand = [o for o in active if o.get("toysi_ttn") and (o.get("carrier") or "nova_poshta") == "nova_poshta" and o.get("delivery_status") in ("shipped", "packed")]
    if not cand:
        return {}
    try:
        info = nova_poshta.get_tracking_batch([o["toysi_ttn"] for o in cand])
    except Exception as e:  # noqa: BLE001
        print(f"[order_status_tracker] НП-перевірка відмов пропущена: {type(e).__name__}", file=sys.stderr)
        return {}
    out = {}
    for o in cand:
        x = info.get(str(o["toysi_ttn"]))
        if x and nova_poshta.is_refusal(x):
            out[o["internal_order_id"]] = {"status": x["status"], "ttn": str(o["toysi_ttn"]), "return_ttn": x.get("return_ttn")}
    return out


def _site_np_info(statuses: dict, by_toysi_id: dict, orders_by_internal_id: dict) -> dict:
    """{ТТН: запис НП} для замовлень САЙТУ через НП з ТТН і нефінальним site_tg_state — ОДИН пакетний запит на цикл (site_order_status_notify: «отримано» береться з НП,
    бо Toysi код 70 «Доставлено» поки не повертає). Збій НП → порожній словник: повідомлення про Toysi-стани йдуть, НП-стани — наступного циклу."""
    ttns = []
    for toysi_id, internal_id in by_toysi_id.items():
        o = orders_by_internal_id.get(internal_id) or {}
        t = (statuses.get(toysi_id) or {}).get("TTN")
        if o.get("platform") == "site" and t and (o.get("carrier") or "nova_poshta") == "nova_poshta" and o.get("site_tg_state") not in site_order_status_notify.FINAL_STATES:
            ttns.append(str(t))
    if not ttns:
        return {}
    try:
        return nova_poshta.get_tracking_batch(ttns)
    except Exception as e:  # noqa: BLE001
        print(f"[order_status_tracker] НП-статуси для сповіщень сайту пропущено: {type(e).__name__}", file=sys.stderr)
        return {}


def _site_received_by_np(order: dict, delivery_status: str, ttn, site_np: dict) -> bool:
    """Замовлення САЙТУ вручено одержувачу за НП: нефінальний Toysi-статус (processing/assembling/packed/shipped) + ТТН + текст НП «отримано/одержано» без документа повернення/відмови,
    АБО вже зафіксований стан сповіщення received (щоб наступні цикли не відкочували delivered назад у shipped від Toysi). Лише platform='site'."""
    if order.get("platform") != "site" or delivery_status not in ("processing", "assembling", "packed", "shipped"):
        return False
    if order.get("site_tg_state") == "received":
        return True
    info = site_np.get(str(ttn)) if ttn else None
    return site_order_status_notify.np_delivered(info)


def _save_site_state(conn, internal_id: str, state: str) -> None:
    """Стан сповіщення пишемо й КОМІТИМО одразу: якщо будь-який пізніший _maybe_* у циклі кине виняток, відкат не поверне стан назад і повідомлення не піде вдруге."""
    set_site_tg_state(conn, internal_id, state)
    conn.commit()


def _retry_site_final_notifications(conn) -> None:
    """Скасовані/повернені замовлення САЙТУ вже не в get_active_toysi_orders, тож якщо Telegram не прийняв ❌/↩️ у циклі зміни статусу — повторюємо тут, поки стан не стане фінальним."""
    try:
        rows = conn.execute(
            "SELECT * FROM orders WHERE platform = 'site' AND delivery_status IN ('cancelled', 'returned') "
            "AND (site_tg_state IS NULL OR site_tg_state NOT IN ('cancelled', 'returned', 'received'))").fetchall()
        only = telegram_triage.orders_only_enabled()
        for r in rows:
            o = _row_to_dict(r)
            iid = o["internal_order_id"]
            site_order_status_notify.maybe_notify(o, o.get("toysi_order_id"), o.get("delivery_status"), o.get("toysi_ttn"), None,
                                                  send_telegram_message, lambda st, _i=iid: _save_site_state(conn, _i, st), only)
    except Exception as e:  # noqa: BLE001
        print(f"[order_status_tracker] повтор сповіщень site (скасовано/повернуто) не вдався: {type(e).__name__}: {e}", file=sys.stderr)


def track_orders() -> None:
    with get_connection() as conn:
        # 17.12.2026: БЕЗ довгої транзакції. sqlite3 відкриває транзакцію на першому UPDATE і тримає блокування запису до виходу з get_connection();
        # у циклі нижче між UPDATE-ами стоять мережеві виклики (Prom/Rozetka/EVA/НП, таймаути десятки секунд). Коли Prom з VPS недоступний, прогін
        # тривав хвилини й тримав блокування довше за BUSY_TIMEOUT_S (90 с) → order-pipeline падав «database is locked» у bank_check і не доходив
        # до order_router (журнал VPS 09:26/09:56/10:26 17.12). isolation_level=None: кожен запис комітиться одразу, блокування не живе під час HTTP.
        # Усі записи трекера ідемпотентні (прапорці *_pushed_at, delivery_status), тож часткове виконання безпечне; явні conn.commit() нижче лишаються нешкідливими.
        conn.isolation_level = None
        _retry_site_final_notifications(conn)
        _sync_eva_rt_orders(conn)
        active = get_active_toysi_orders(conn)
        if not active:
            print("[order_status_tracker] Немає активних замовлень для відстеження")
            return
        np_refused = _np_refusals(active)

        by_toysi_id = {str(o["toysi_order_id"]): o["internal_order_id"] for o in active}
        orders_by_internal_id = {o["internal_order_id"]: o for o in active}

        try:
            statuses = fetch_order_statuses(list(by_toysi_id.keys()))
        except (RuntimeError, ToysiAPIError) as e:
            print(f"[order_status_tracker] {e}", file=sys.stderr)
            return
        site_np = _site_np_info(statuses, by_toysi_id, orders_by_internal_id)

        for toysi_id, internal_id in by_toysi_id.items():
            info = statuses.get(toysi_id)
            if info is None:
                print(
                    f"[order_status_tracker] {internal_id} (Toysi #{toysi_id}): "
                    f"не знайдено у відповіді (можливо, застаріло >40 днів)",
                    file=sys.stderr,
                )
                continue

            status_code = int(info.get("status", 0))
            ttn = info.get("TTN") or None
            delivery_status = _STATUS_TO_DELIVERY_STATUS.get(status_code, f"unknown_{status_code}")

            order = orders_by_internal_id[internal_id]
            was_unsuccessful = order["delivery_status"] in _UNSUCCESSFUL_DELIVERY_STATUSES if order["delivery_status"] else False
            refusal = np_refused.get(internal_id) if delivery_status in ("shipped", "packed") else None
            if refusal:
                delivery_status = "returned"          # НП каже «відмова/повернення», Toysi ще ні: далі спрацьовують наявні механізми returned (КОДВ-сторно в daily_report, виключення з опитування)
            if not refusal and _site_received_by_np(order, delivery_status, ttn, site_np):
                delivery_status = "delivered"      # замовлення САЙТУ: Toysi код 70 не повертає → «доставлено» береться з НП (інакше покупець ніколи не отримає права на відгук: reviews_db.eligible_order вимагає delivered)
            delivery_status = _keep_eva_delivered(order, delivery_status)
            update_delivery_status(conn, internal_id, toysi_ttn=ttn, delivery_status=delivery_status)
            if refusal and not was_unsuccessful:
                send_telegram_message(
                    f"⚠️ Замовлення {internal_id} (Toysi #{toysi_id}, {order.get('platform', '?')}): відмова/повернення за Новою Поштою — «{refusal['status']}», ТТН {refusal['ttn']}"
                    + (f", ТТН повернення {refusal['return_ttn']}" if refusal.get("return_ttn") else "")
                    + ". Статус у базі виставлено returned (відкат лише вручну); сторно для КОДВ готується автоматично, товар на поверненні — перевірте в «Взаєморозрахунках» Toysi."
                )
            elif delivery_status in _UNSUCCESSFUL_DELIVERY_STATUSES and not was_unsuccessful:
                # Одразу, а не лише в щоденному звіті (P0-2) — власниця
                # прямо просила алерт на КОЖНЕ скасування, не лише
                # агрегований 60-денний показник раз на добу.
                send_telegram_message(
                    f"⚠️ Замовлення {internal_id} (Toysi #{toysi_id}, {order.get('platform', '?')}): "
                    f"{'скасовано' if delivery_status == 'cancelled' else 'повернення'} "
                    f"({describe_order_status(status_code)})"
                )

            order["toysi_ttn"] = ttn
            site_order_status_notify.maybe_notify(
                order, toysi_id, delivery_status, ttn, site_np.get(str(ttn)) if ttn else None,
                send_telegram_message, lambda st, _i=internal_id: _save_site_state(conn, _i, st), telegram_triage.orders_only_enabled())
            if delivery_status == "delivered" and order.get("platform") == "site":      # 15.11 (слово власника: «відправляйте клієнту напряму, якщо він підписався на нашого бота»): прохання про відгук КЛІЄНТУ в боті сайту; власнику нічого; best-effort, не кидає
                import review_link_notify
                review_link_notify.notify_for_internal_id(conn, internal_id, review_link_notify.customer_sender())
            _maybe_issue_receipt(conn, order, ttn, delivery_status)
            _maybe_advance_rozetka_processing(conn, order, delivery_status, ttn)
            _maybe_push_ttn_to_rozetka(conn, order, ttn)
            _maybe_push_ttn_to_prom(conn, order, ttn)
            _maybe_push_ttn_to_eva(conn, order, ttn)
            _maybe_push_delivered_to_prom(conn, order, ttn)
            # Пост-форвард: покупець міг скасувати на Rozetka вже ПІСЛЯ передачі
            # в Toysi (Toysi цього не знає й веде замовлення далі) — тікет адміну
            # на ручне скасування в Toysi, поки не відвантажене.
            _maybe_ticket_rozetka_cancelled(conn, order)
            # Автоповернення НП: покупець скасував ВІДПРАВЛЕНУ посилку → створити зворотну ТТН
            # (dry-run за дефолтом, NP_RETURN_APPLY=1 вмикає реальне створення). Ідемпотентно.
            _maybe_create_np_return(conn, order, delivery_status, ttn)
            # Вхідна синхронізація EVA-статусу назад у orders.db: 7(Отримано)→оплачено+доставлено,
            # 9/10(Скасовано)→cancelled. Закриває сліпі зони COD-реалізації й скасувань покупцем EVA.
            # ДО _maybe_return_prom_eva_cancelled: спершу проставляємо стан, далі окремий тригер
            # (ідемпотентно) створює NP-повернення для скасованої ВІДПРАВЛЕНОЇ посилки того ж циклу.
            _maybe_sync_eva_status(conn, order)
            # Post-forward кабінетне скасування Prom/EVA (Rozetka вже в _maybe_ticket_rozetka_cancelled).
            _maybe_return_prom_eva_cancelled(conn, order)
            # Per-SKU знижка Toysi (аудит 2026-09-27, "ми торгуєм зі збитком") — незалежно від
            # статусу доставки, доступно одразу після forward.
            _maybe_record_observed_discount(conn, order)

            ttn_note = f", ТТН: {ttn}" if ttn else ""
            terminal_note = " [термінальний, більше не опитуємо]" if status_code in TERMINAL_ORDER_STATUSES else ""
            print(
                f"[order_status_tracker] {internal_id} (Toysi #{toysi_id}): "
                f"{describe_order_status(status_code)}{ttn_note}{terminal_note}"
            )


if __name__ == "__main__":
    # Гарантувати наявність колонок (міграція ідемпотентна) навіть якщо tracker
    # запускається раніше за order_router після деплою — інакше mark_rozetka_
    # cancel_ticket_sent() впав би «no such column» на щойно доданій колонці.
    from orders_db import init_db
    init_db()
    track_orders()
    # Дозбір автоповернення НП для скасованих відправлених замовлень (24.12.2026): трекер їх більше не опитує.
    try:
        with get_connection() as _cc:
            print(f"[order_status_tracker] дозбір автоповернення НП: {_catchup_np_returns(_cc)}")
    except Exception as _e:  # noqa: BLE001
        print(f"[order_status_tracker] дозбір автоповернення НП пропущено: {type(_e).__name__}: {_e}", file=sys.stderr)
    # Контроль зворотних посилок після відмови (13.12.2026): зворотна ТТН існує і доїхала до постачальника.
    # Best-effort: збій не ламає трекер.
    try:
        import np_returns_watch
        with get_connection() as _c:
            print(f"[order_status_tracker] контроль повернень НП: {np_returns_watch.run(_c, send_telegram_message)}")
    except Exception as _e:  # noqa: BLE001
        print(f"[order_status_tracker] контроль повернень НП пропущено: {type(_e).__name__}: {_e}", file=sys.stderr)
