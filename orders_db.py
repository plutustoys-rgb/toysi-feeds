import json
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Optional

# ORDERS_DB_PATH дозволяє ізолювати тести на тимчасовій БД (інакше вони пишуть у бойову
# orders.db — реальний клас «тест-дані в проді»). Default — незмінний, тож прод-поведінка
# та сама. Env читається на імпорті; тест має ставити ORDERS_DB_PATH ДО import orders_db.
DB_PATH = os.environ.get("ORDERS_DB_PATH", "orders.db")

# Скільки секунд чекати, поки інший процес відпустить запис у orders.db. sqlite3.connect за замовчуванням чекає лише 5 с
# і кидає «database is locked». ЖИВИЙ ВИПАДОК 16-17.11.2026: order-status-tracker (таймер 30 хв, 25-33 с на одному
# з'єднанні з HTTP усередині) зсунувся на ту саму секунду, що й order-pipeline (:24:01/:54:01) → pipeline тричі впав у
# bank_check.update_delivery_status (23:24, 23:54, 00:24). 90 с > найдовший відомий прогін трекера (~35 с).
BUSY_TIMEOUT_S = float(os.environ.get("ORDERS_DB_BUSY_TIMEOUT_S", "90"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    internal_order_id     TEXT PRIMARY KEY,   -- "{platform}_{order_id}", захист від дублів між Rozetka/Prom
    order_id              TEXT NOT NULL,
    platform              TEXT NOT NULL CHECK (platform IN ('rozetka', 'prom', 'eva', 'site', 'epicentr')),
    status                TEXT NOT NULL DEFAULT 'new',
    payment_method        TEXT NOT NULL CHECK (payment_method IN ('cod', 'prepaid')),
    payment_confirmed     INTEGER NOT NULL DEFAULT 0,
    customer_name         TEXT,
    phone                 TEXT,
    email                 TEXT,               -- опційний email покупця (лише web-замовлення сайту; накладений
                                               -- платіж НП/маркетплейси email не дають — там NULL). Для листа-
                                               -- підтвердження/відгуку сайту (SMM 2026-09-04: провести email через pipeline)
    np_branch             TEXT,
    np_city_ref           TEXT,               -- NP CityRef (GUID), якщо площадка передала структурно (EVA city_id); інакше NULL
    np_warehouse_number   TEXT,               -- точний № відділення НП з площадки (EVA warehouse_number) — віддається Toysi
                                               -- НАПРЯМУ, без повторного пошуку в НП (усуває баг «3→2» від find_warehouse; 2026-09-13)
    np_ref_id             TEXT,               -- сирий Ref відділення НП з Rozetka (delivery.ref_id), ЗАВЖДИ persisted, навіть
                                               -- якщо warehouse_by_ref не резолвнувся при інжесті (throttling НП) — щоб
                                               -- build_toysi_order міг спробувати резолв ЩЕ РАЗ при форварді, іншим моментом
                                               -- часу (інцидент 906260104, 2026-09-17: єдина спроба на інжесті впала під throttle,
                                               -- city_ref/warehouse_id загубились НАЗАВЖДИ, бо Ref ніде не зберігався для ретраю)
    items                 TEXT NOT NULL,      -- JSON: [{"toysi_code":.., "name":.., "qty":.., "price":..}, ...]
    created_at            TEXT NOT NULL,
    forwarded_to_toysi_at TEXT,
    toysi_order_id        TEXT,               -- номер замовлення, який повернув Toysi order_create
    toysi_ttn             TEXT,               -- ТТН зі СТОРОНИ Toysi (order_status) — для НП заповнюється
                                               -- автоматично; для Укрпошти лише ПІСЛЯ ручного внесення в lk
    delivery_status       TEXT,
    delivered_at          TEXT,               -- коли delivery_status уперше став 'delivered' (для запиту
                                               -- відгуків у потрібний момент — заявка SMM); стемпиться раз
    rozetka_delivery_ttn  TEXT,               -- RZ-Delivery-ТТН, яку МИ створили (create_delivery_ttn) —
                                               -- захист від ДУБЛЯ реального відправлення: якщо вже є, не
                                               -- створюємо повторно (аналог ukrposhta_ttn)
    carrier               TEXT NOT NULL DEFAULT 'nova_poshta' CHECK (carrier IN ('nova_poshta', 'ukrposhta', 'rozetka_delivery', 'other')),
    ukrposhta_ttn         TEXT,               -- ТТН, яку МИ створили через ukrposhta_client.py (до внесення в Toysi)
    ukrposhta_sticker_path TEXT,              -- локальний шлях до PDF-етикетки Укрпошти
    checkbox_ettn_registered_at TEXT,         -- коли зареєстровано ЕТТН у Checkbox (order_status_tracker.py) —
                                               -- захист від повторної реєстрації (= дубль РЕАЛЬНОГО фіскального чека)
    checkbox_receipt_id   TEXT,               -- id чека з відповіді Checkbox — для звірки/ручного пошуку
    rozetka_ttn_pushed_at TEXT,                -- коли ТТН передано НАЗАД у Rozetka через OrderUpdateStatus
                                               -- (order_status_tracker.py) — захист від повторного PUT /orders/{id}
                                               -- на кожному циклі опитування (Rozetka сама починає трекінг після
                                               -- першого прикріплення ТТН, повторний виклик зайвий, не шкідливий,
                                               -- але марний мережевий запит щоразу)
    rozetka_processing_pushed_at TEXT,         -- коли на Rozetka виставлено 2 «Комплектується» (гладкість статусу
                                               -- для клієнта: 26→2→61, коли Toysi у стані assembling/packed) —
                                               -- захист від повторного PUT status=2 щоцикл (той самий патерн ідемпот.)
    prom_delivered_pushed_at TEXT,             -- коли статус "delivered" передано в Prom (Auto-3, 2026-07-17,
                                               -- order_status_tracker.py, за живим трекінгом Нової Пошти,
                                               -- TrackingDocument.getStatusDocuments) — захист від повторного
                                               -- POST /orders/set_status на кожному циклі опитування
    prom_ttn_pushed_at    TEXT,               -- коли ЕН передано в Prom через POST /delivery/save_declaration_id
                                               -- (order_status_tracker.py, 2026-07-17) — до цього фіксу ЕН у Prom
                                               -- не реєструвався НІКОЛИ (declaration_number завжди лишався null),
                                               -- що унеможливлювало "Дешеву доставку" Новою Поштою для КОЖНОГО
                                               -- замовлення; захист від повторного POST щоцикл опитування
    eva_ttn_pushed_at     TEXT,               -- коли ТТН передано в EVA через PATCH /orders/{id}/status
                                               -- (status=12 + tracking_number, order_status_tracker.py, 2026-08-01);
                                               -- захист від повторного PATCH щоцикл опитування
    rozetka_cancel_ticket_sent_at TEXT,        -- коли надіслано тікет адміну, що Rozetka-замовлення скасовано
                                               -- покупцем ПІСЛЯ форварду в Toysi (Toysi API не має автоскасування —
                                               -- потрібне ручне; order_status_tracker._maybe_ticket_rozetka_cancelled);
                                               -- захист від повторного тікета щоцикл опитування
    np_return_created_at  TEXT,                -- коли створено зворотну ТТН НП при скасуванні покупцем
                                               -- (order_status_tracker._maybe_create_np_return); ідемпотентність
    promo_code            TEXT,                -- застосована знижка сайту: PLUTUS5 (промокод) або TWO10 (авто −10% за дві різні позиції); NULL = без знижки
    promo_discount_total  REAL,                -- сума знижки по замовленню, грн (ціни в items уже ПІСЛЯ знижки; items[].list_price = каталожна)
    refund_receipt_claim_at TEXT,              -- claim виписування чека ПОВЕРНЕННЯ (site_refund_receipts): лишається, якщо результат невідомий
    refund_receipt_at     TEXT,                -- коли чек повернення створено (або знайдено вже існуючий)
    refund_receipt_id     TEXT,                -- id чека повернення Checkbox
    refund_checked_at     TEXT,                -- остання перевірка статусу платежу в LiqPay (не частіше разу на годину)
    customer_comment      TEXT,                -- коментар покупця з чекауту сайту (≤300, очищений clean_customer_comment); йде в comment Toysi
    np_return_ttn         TEXT,                -- номер створеної зворотної ТТН НП
    np_return_dryrun_notified_at TEXT,         -- коли в DRY-RUN уже слали FYI про потрібне повернення
                                               -- (NP_RETURN_APPLY=0) — щоб не спамити щоцикл, поки не ввімкнено
    cancelled_at          TEXT,                -- коли замовлення позначено скасованим (аудит скасувань)
    cancel_reason         TEXT,                -- ЧОМУ/звідки скасування (кабінет+статус) — для аудиту/КОДВ
    UNIQUE (order_id, platform)
);

CREATE INDEX IF NOT EXISTS idx_orders_status ON orders (status);
CREATE INDEX IF NOT EXISTS idx_orders_payment_confirmed ON orders (payment_confirmed);
"""


@contextmanager
def get_connection(db_path: str = DB_PATH):
    conn = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_S)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    """ALTER TABLE ADD COLUMN, ідемпотентно. CREATE TABLE IF NOT EXISTS у SCHEMA
    НЕ чіпає таблицю, яка вже існує (на VPS orders.db вже містить реальні
    замовлення) — тож нові колонки, додані до SCHEMA заднім числом, самі
    собою на існуючій БД не з'являться. Виклик нижче — щоб додавання
    carrier/ukrposhta_* (2026-07-10) не впало з "no such column" на вже
    розгорнутій БД."""
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _migrate_platform_allow_eva(conn: sqlite3.Connection) -> None:
    """Додає 'eva' до CHECK-обмеження колонки `platform` на ІСНУЮЧІЙ orders.db.

    SQLite не вміє ALTER-ити CHECK — тому обережна перебудова таблиці зі збереженням
    ТОЧНОГО DDL живої таблиці: беремо CREATE-SQL із sqlite_master і змінюємо ЛИШЕ
    список платформ у CHECK (усі колонки — включно з доданими _ensure_column — типи,
    дефолти, UNIQUE, CHECK(carrier) лишаються недоторканими). Дані копіюються за
    ЯВНИМ списком реальних колонок таблиці.

    Ідемпотентна: якщо 'eva' вже дозволено (свіжа БД зі SCHEMA, або міграція вже
    пройшла) — нічого не робить. Атомарна через SAVEPOINT — money-БД, тож при будь-якій
    помилці стан відкочується до ДО-міграційного, без часткової перебудови."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='orders'"
    ).fetchone()
    if not row or not row[0]:
        return  # таблиці ще нема — свіжий SCHEMA (executescript вище) створив її вже з 'eva'
    old_sql = row[0]
    # Ідемпотентність, прив'язана САМЕ до платформного CHECK (NIT аудиту pt7): скануємо
    # список платформ у CHECK, а не весь DDL — інакше майбутня колонка з літералом 'eva'
    # (назва/дефолт/коментар) хибно пропустила б міграцію.
    _plat = re.search(r"platform\s+IN\s*\(([^)]*)\)", old_sql)
    if _plat and "'eva'" in _plat.group(1):
        return  # 'eva' уже в платформному CHECK

    new_sql = re.sub(
        r"platform\s+IN\s*\(\s*'rozetka'\s*,\s*'prom'\s*\)",
        "platform IN ('rozetka', 'prom', 'eva')",
        old_sql, count=1,
    )
    if new_sql == old_sql:
        # Патерн CHECK не знайдено — НЕ ризикуємо сліпою перебудовою money-БД.
        raise RuntimeError(
            "orders_db міграція EVA: у DDL таблиці orders не знайдено "
            "CHECK(platform IN ('rozetka','prom')) — перевір схему вручну."
        )
    # Тимчасова назва нової таблиці — замінюємо ЛИШЕ перше входження назви таблиці.
    new_table_sql = re.sub(r"\borders\b", "orders_eva_migration_tmp", new_sql, count=1)

    cols = [r[1] for r in conn.execute("PRAGMA table_info(orders)")]
    col_list = ", ".join(f'"{c}"' for c in cols)

    conn.execute("SAVEPOINT eva_platform_migrate")
    try:
        conn.execute(new_table_sql)
        conn.execute(
            f"INSERT INTO orders_eva_migration_tmp ({col_list}) "
            f"SELECT {col_list} FROM orders"
        )
        conn.execute("DROP TABLE orders")
        conn.execute("ALTER TABLE orders_eva_migration_tmp RENAME TO orders")
        # Індекси належали старій таблиці (зникли з DROP) — відновлюємо ті самі, що в SCHEMA.
        conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_status ON orders (status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_payment_confirmed ON orders (payment_confirmed)")
    except Exception:
        conn.execute("ROLLBACK TO eva_platform_migrate")
        conn.execute("RELEASE eva_platform_migrate")
        raise
    conn.execute("RELEASE eva_platform_migrate")


def _migrate_platform_allow_site(conn: sqlite3.Connection) -> None:
    """Додає 'site' до CHECK колонки `platform` на ІСНУЮЧІЙ orders.db (замовлення з власного
    сайту plutustoys.com.ua). Той самий безпечний rebuild-підхід, що _migrate_platform_allow_eva
    (SQLite не ALTER-ить CHECK): беремо живий DDL із sqlite_master, змінюємо ЛИШЕ список платформ
    у CHECK, копіюємо дані за явним списком колонок. Викликається ПІСЛЯ _migrate_platform_allow_eva,
    тож на вході очікуємо CHECK(platform IN ('rozetka','prom','eva')). Ідемпотентна (якщо 'site'
    уже дозволено — нічого не робить) + атомарна через SAVEPOINT (money-БД)."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='orders'"
    ).fetchone()
    if not row or not row[0]:
        return  # таблиці ще нема — свіжий SCHEMA уже містить 'site'
    old_sql = row[0]
    # Ідемпотентність, прив'язана САМЕ до платформного CHECK (як у eva-міграції).
    _plat = re.search(r"platform\s+IN\s*\(([^)]*)\)", old_sql)
    if _plat and "'site'" in _plat.group(1):
        return  # 'site' уже в платформному CHECK

    new_sql = re.sub(
        r"platform\s+IN\s*\(\s*'rozetka'\s*,\s*'prom'\s*,\s*'eva'\s*\)",
        "platform IN ('rozetka', 'prom', 'eva', 'site')",
        old_sql, count=1,
    )
    if new_sql == old_sql:
        # Патерн CHECK не знайдено — НЕ ризикуємо сліпою перебудовою money-БД.
        raise RuntimeError(
            "orders_db міграція SITE: у DDL таблиці orders не знайдено "
            "CHECK(platform IN ('rozetka','prom','eva')) — перевір схему вручну."
        )
    new_table_sql = re.sub(r"\borders\b", "orders_site_migration_tmp", new_sql, count=1)

    cols = [r[1] for r in conn.execute("PRAGMA table_info(orders)")]
    col_list = ", ".join(f'"{c}"' for c in cols)

    conn.execute("SAVEPOINT site_platform_migrate")
    try:
        conn.execute(new_table_sql)
        conn.execute(
            f"INSERT INTO orders_site_migration_tmp ({col_list}) "
            f"SELECT {col_list} FROM orders"
        )
        conn.execute("DROP TABLE orders")
        conn.execute("ALTER TABLE orders_site_migration_tmp RENAME TO orders")
        # Індекси належали старій таблиці (зникли з DROP) — відновлюємо ті самі, що в SCHEMA.
        conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_status ON orders (status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_payment_confirmed ON orders (payment_confirmed)")
    except Exception:
        conn.execute("ROLLBACK TO site_platform_migrate")
        conn.execute("RELEASE site_platform_migrate")
        raise
    conn.execute("RELEASE site_platform_migrate")


def _migrate_carrier_allow_rozetka_delivery(conn: sqlite3.Connection) -> None:
    """Додає 'rozetka_delivery' до CHECK колонки `carrier` на ІСНУЮЧІЙ orders.db.

    Причина (інцидент 2026-08-20): RZ-Delivery-замовлення мають carrier='rozetka_delivery',
    а старий CHECK дозволяв лише nova_poshta/ukrposhta → insert_order падав IntegrityError,
    що валило ВЕСЬ poll_once (пайплайн лежав, жодне замовлення не оброблялось з 12:54).

    Той самий безпечний rebuild-підхід, що _migrate_platform_allow_eva (SQLite не ALTER-ить
    CHECK): беремо живий DDL із sqlite_master, змінюємо ЛИШЕ список carrier у CHECK, копіюємо
    дані за явним списком колонок. Ідемпотентна (якщо 'rozetka_delivery' уже дозволено —
    нічого не робить) + атомарна через SAVEPOINT (money-БД)."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='orders'"
    ).fetchone()
    if not row or not row[0]:
        return
    old_sql = row[0]
    _carr = re.search(r"carrier\s+IN\s*\(([^)]*)\)", old_sql)
    if _carr and "'rozetka_delivery'" in _carr.group(1):
        return  # уже дозволено (свіжий SCHEMA або міграція пройшла)

    new_sql = re.sub(
        r"carrier\s+IN\s*\(\s*'nova_poshta'\s*,\s*'ukrposhta'\s*\)",
        "carrier IN ('nova_poshta', 'ukrposhta', 'rozetka_delivery')",
        old_sql, count=1,
    )
    if new_sql == old_sql:
        raise RuntimeError(
            "orders_db міграція RZ Delivery: у DDL orders не знайдено "
            "CHECK(carrier IN ('nova_poshta','ukrposhta')) — перевір схему вручну."
        )
    new_table_sql = re.sub(r"\borders\b", "orders_carrier_migration_tmp", new_sql, count=1)

    cols = [r[1] for r in conn.execute("PRAGMA table_info(orders)")]
    col_list = ", ".join(f'"{c}"' for c in cols)

    conn.execute("SAVEPOINT carrier_migrate")
    try:
        conn.execute(new_table_sql)
        conn.execute(
            f"INSERT INTO orders_carrier_migration_tmp ({col_list}) "
            f"SELECT {col_list} FROM orders"
        )
        conn.execute("DROP TABLE orders")
        conn.execute("ALTER TABLE orders_carrier_migration_tmp RENAME TO orders")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_status ON orders (status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_payment_confirmed ON orders (payment_confirmed)")
    except Exception:
        conn.execute("ROLLBACK TO carrier_migrate")
        conn.execute("RELEASE carrier_migrate")
        raise
    conn.execute("RELEASE carrier_migrate")


def _migrate_epicentr_checks(conn: sqlite3.Connection) -> None:
    """Епіцентр (25.12.2026): додає 'epicentr' до CHECK(platform) і 'other' до CHECK(carrier) на ІСНУЮЧІЙ orders.db
    ('other' = перевізник, якого конвеєр не веде: Meest, поштомат, самовивіз, курʼєр — такі замовлення лише облікуються й сповіщають власника, у Toysi НЕ йдуть).
    Той самий безпечний rebuild-підхід, що _migrate_platform_allow_site/_migrate_carrier_allow_rozetka_delivery (SQLite не ALTER-ить CHECK): живий DDL із sqlite_master,
    змінюємо ЛИШЕ потрібні списки, дані копіюємо за явним списком колонок, SAVEPOINT (money-БД). Викликається ПІСЛЯ них і ПІСЛЯ усіх _ensure_column (щоб колонки скопіювались).
    Ідемпотентна: обидва значення вже дозволені → нічого не робить."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='orders'").fetchone()
    if not row or not row[0]:
        return
    old_sql = row[0]
    _plat = re.search(r"platform\s+IN\s*\(([^)]*)\)", old_sql)
    _carr = re.search(r"carrier\s+IN\s*\(([^)]*)\)", old_sql)
    need_plat = not (_plat and "'epicentr'" in _plat.group(1))
    need_carr = not (_carr and "'other'" in _carr.group(1))
    if not need_plat and not need_carr:
        return
    new_sql = old_sql
    if need_plat:
        new_sql = re.sub(r"platform\s+IN\s*\(\s*'rozetka'\s*,\s*'prom'\s*,\s*'eva'\s*,\s*'site'\s*\)",
                         "platform IN ('rozetka', 'prom', 'eva', 'site', 'epicentr')", new_sql, count=1)
        _chk = re.search(r"platform\s+IN\s*\(([^)]*)\)", new_sql)
        if not (_chk and "'epicentr'" in _chk.group(1)):
            raise RuntimeError("orders_db міграція EPICENTR: у DDL orders не знайдено CHECK(platform IN ('rozetka','prom','eva','site')) — перевір схему вручну.")
    if need_carr:
        new_sql = re.sub(r"carrier\s+IN\s*\(\s*'nova_poshta'\s*,\s*'ukrposhta'\s*,\s*'rozetka_delivery'\s*\)",
                         "carrier IN ('nova_poshta', 'ukrposhta', 'rozetka_delivery', 'other')", new_sql, count=1)
        _chk = re.search(r"carrier\s+IN\s*\(([^)]*)\)", new_sql)
        if not (_chk and "'other'" in _chk.group(1)):
            raise RuntimeError("orders_db міграція EPICENTR: у DDL orders не знайдено CHECK(carrier IN ('nova_poshta','ukrposhta','rozetka_delivery')) — перевір схему вручну.")
    new_table_sql = re.sub(r"\borders\b", "orders_epicentr_migration_tmp", new_sql, count=1)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(orders)")]
    col_list = ", ".join(f'"{c}"' for c in cols)
    conn.execute("SAVEPOINT epicentr_checks_migrate")
    try:
        conn.execute(new_table_sql)
        conn.execute(f"INSERT INTO orders_epicentr_migration_tmp ({col_list}) SELECT {col_list} FROM orders")
        conn.execute("DROP TABLE orders")
        conn.execute("ALTER TABLE orders_epicentr_migration_tmp RENAME TO orders")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_status ON orders (status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_payment_confirmed ON orders (payment_confirmed)")
    except Exception:
        conn.execute("ROLLBACK TO epicentr_checks_migrate")
        conn.execute("RELEASE epicentr_checks_migrate")
        raise
    conn.execute("RELEASE epicentr_checks_migrate")


def init_db(db_path: str = DB_PATH) -> None:
    with get_connection(db_path) as conn:
        conn.executescript(SCHEMA)
        _ensure_column(
            conn, "orders", "carrier",
            "carrier TEXT NOT NULL DEFAULT 'nova_poshta' CHECK (carrier IN ('nova_poshta', 'ukrposhta', 'rozetka_delivery', 'other'))",
        )
        _ensure_column(conn, "orders", "ukrposhta_ttn", "ukrposhta_ttn TEXT")
        _ensure_column(conn, "orders", "site_group_id", "site_group_id TEXT")      # ЗМІШАНИЙ кошик сайту (23.10.2026): батьківський номер платежу LiqPay, спільний для двох дочірніх замовлень (Toysi + RT); NULL для всіх інших
        _ensure_column(conn, "orders", "ukrposhta_sticker_path", "ukrposhta_sticker_path TEXT")
        _ensure_column(conn, "orders", "checkbox_ettn_registered_at", "checkbox_ettn_registered_at TEXT")
        _ensure_column(conn, "orders", "checkbox_receipt_id", "checkbox_receipt_id TEXT")
        _ensure_column(conn, "orders", "rozetka_ttn_pushed_at", "rozetka_ttn_pushed_at TEXT")
        _ensure_column(conn, "orders", "rozetka_processing_pushed_at", "rozetka_processing_pushed_at TEXT")
        _ensure_column(conn, "orders", "delivered_at", "delivered_at TEXT")
        _ensure_column(conn, "orders", "rozetka_delivery_ttn", "rozetka_delivery_ttn TEXT")
        # Надійність RZ-Delivery-маркування: раніше наклейка слалась best-effort БЕЗ ретраю —
        # відпала сесія юзербота → замовлення «передано», а наклейка тихо втрачена. Тепер
        # rz_marking_sent_at стемпиться на успіху, rz_marking_attempts рахує спроби; ретрай-пас
        # у route_pending_orders допосилає непереслані до ліміту, далі — самодіагностичний алерт.
        _ensure_column(conn, "orders", "rz_marking_sent_at", "rz_marking_sent_at TEXT")
        _ensure_column(conn, "orders", "rz_marking_attempts", "rz_marking_attempts INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "orders", "rozetka_cancel_ticket_sent_at", "rozetka_cancel_ticket_sent_at TEXT")
        _ensure_column(conn, "orders", "np_return_created_at", "np_return_created_at TEXT")
        _ensure_column(conn, "orders", "np_return_ttn", "np_return_ttn TEXT")
        # Контроль зворотних посилок після відмови (np_returns_watch.py, 13.12.2026)
        _ensure_column(conn, "orders", "np_return_first_seen_at", "np_return_first_seen_at TEXT")
        _ensure_column(conn, "orders", "np_return_received_at", "np_return_received_at TEXT")
        _ensure_column(conn, "orders", "np_return_alert_kind", "np_return_alert_kind TEXT")
        _ensure_column(conn, "orders", "customer_comment", "customer_comment TEXT")
        _ensure_column(conn, "orders", "refund_receipt_claim_at", "refund_receipt_claim_at TEXT")
        _ensure_column(conn, "orders", "refund_receipt_at", "refund_receipt_at TEXT")
        _ensure_column(conn, "orders", "refund_receipt_id", "refund_receipt_id TEXT")
        _ensure_column(conn, "orders", "refund_checked_at", "refund_checked_at TEXT")
        _ensure_column(conn, "orders", "promo_code", "promo_code TEXT")
        _ensure_column(conn, "orders", "promo_discount_total", "promo_discount_total REAL")
        _ensure_column(conn, "orders", "np_return_dryrun_notified_at", "np_return_dryrun_notified_at TEXT")
        for _kv_col in ("kv_state", "kv_order_number", "kv_order_id", "kv_ttn_ref", "kv_docs_path", "kv_error", "kv_updated_at"):      # KIDDISVIT (етап Б, 21.11.2026)
            _ensure_column(conn, "orders", _kv_col, f"{_kv_col} TEXT")
        _ensure_column(conn, "orders", "cancelled_at", "cancelled_at TEXT")
        _ensure_column(conn, "orders", "cancel_reason", "cancel_reason TEXT")
        # Структурні реф-поля відділення НП з площадки (EVA передає city_id/warehouse_number
        # напряму) — щоб build_toysi_order віддав точний вибір клієнта Toysi БЕЗ повторного
        # пошуку в НП (find_warehouse давав хибний збіг по цифрі в описі, баг «3→2» 2026-09-13).
        _ensure_column(conn, "orders", "np_city_ref", "np_city_ref TEXT")
        _ensure_column(conn, "orders", "np_warehouse_number", "np_warehouse_number TEXT")
        # Сирий Ref відділення НП (Rozetka delivery.ref_id) — persisted ЗАВЖДИ, щоб build_toysi_order
        # міг ретраїти резолв при форварді, якщо інжест зловив throttling НП (2026-09-17, 906260104).
        _ensure_column(conn, "orders", "np_ref_id", "np_ref_id TEXT")
        # P0-6 (2026-07-17): коли востаннє надіслано алерт "Toysi зараз без
        # залишку" для цього замовлення — щоб order_router.py не спамив той
        # самий алерт щоцикл (кожні 15 хв), доки товар не з'явиться знову
        # чи замовлення не оброблять вручну. НЕ блокує повторні спроби
        # передачі (та сама ідемпотентність, що й checkbox_ettn_registered_at/
        # rozetka_ttn_pushed_at — перевіряємо прапорець, не пропускаємо
        # замовлення назавжди).
        _ensure_column(conn, "orders", "stock_alert_sent_at", "stock_alert_sent_at TEXT")
        _ensure_column(conn, "orders", "prom_delivered_pushed_at", "prom_delivered_pushed_at TEXT")
        _ensure_column(conn, "orders", "prom_ttn_pushed_at", "prom_ttn_pushed_at TEXT")
        _ensure_column(conn, "orders", "eva_ttn_pushed_at", "eva_ttn_pushed_at TEXT")
        # Замовлення з товарами RoyalToys (rt-<id>, 20.10.2026): окремий конвеєр rt_order_runner (ТТН нашим ключем → наліпка → оформлення в кабінеті RoyalToys → трекінг НП).
        # rt_state: NULL (нове) → ttn_created → marking_ready → rt_ordered → shipped|delivered|returned; rt_error — остання причина зупинки (для людини/алерту).
        _ensure_column(conn, "orders", "rt_state", "rt_state TEXT")
        _ensure_column(conn, "orders", "rt_ttn_ref", "rt_ttn_ref TEXT")
        _ensure_column(conn, "orders", "rt_marking_path", "rt_marking_path TEXT")
        _ensure_column(conn, "orders", "rt_order_ref", "rt_order_ref TEXT")
        _ensure_column(conn, "orders", "rt_error", "rt_error TEXT")
        _ensure_column(conn, "orders", "rt_updated_at", "rt_updated_at TEXT")
        _ensure_column(conn, "orders", "rt_return_notified_at", "rt_return_notified_at TEXT")
        # Статус замовлення з КАБІНЕТУ RoyalToys (лише читання, rt_order_runner): для тексту клієнту в боті («зібране, очікує передачі перевізнику»); не впливає на rt_state.
        _ensure_column(conn, "orders", "rt_cabinet_status", "rt_cabinet_status TEXT")
        _ensure_column(conn, "orders", "rt_cabinet_checked_at", "rt_cabinet_checked_at TEXT")
        # Короткий номер замовлення сайту для ПОКУПЦЯ (PT-123456, власник 21.10.2026: «літери та 6 цифр»). Довгий internal id (PT-YYYYMMDD-HHMMSS-hex) лишається внутрішнім ключем у посиланнях/API/боті.
        _ensure_column(conn, "orders", "public_number", "public_number TEXT")
        # Останній СПОВІЩЕНИЙ у Telegram стан замовлення сайту (site_order_status_notify, 08.11.2026): дедуп «лише зміна стану», після received/cancelled/returned — тиша. NULL = ще не сповіщали.
        _ensure_column(conn, "orders", "site_tg_state", "site_tg_state TEXT")
        # Звідки прийшло замовлення сайту (10.11.2026, SEO + власник «усе всліпу»): JSON {gclid, utm_source, utm_medium, utm_campaign, landing(шлях без query), referrer(лише хост), …} — лише службові мітки кліку, БЕЗ персональних даних
        _ensure_column(conn, "orders", "attribution", "attribution TEXT")
        # Серверний GA4 purchase (Measurement Protocol, 20.12.2026; ga4_mp_purchase.py): перший момент, коли конвеєр побачив підтверджену оплату; момент, коли браузер (thanks.html) отримав paid:true (тоді purchase шле він, сервер мовчить - без подвійного обліку); момент успішної відправки; лічильник спроб (стеля).
        _ensure_column(conn, "orders", "ga_seen_confirmed_at", "ga_seen_confirmed_at TEXT")
        _ensure_column(conn, "orders", "ga_browser_paid_at", "ga_browser_paid_at TEXT")
        _ensure_column(conn, "orders", "ga_mp_sent_at", "ga_mp_sent_at TEXT")
        _ensure_column(conn, "orders", "ga_mp_tries", "ga_mp_tries INTEGER")
        _ensure_column(conn, "orders", "rt_confirmed_at", "rt_confirmed_at TEXT")
        _ensure_column(conn, "orders", "rt_total", "rt_total REAL")
        # Сирий підпис способу оплати Prom (payment_option.name, 22.11.2026): потрібен конвеєру RT для Prom (RT_PROM_ORDERS_AUTO) — fail-closed: порожній/невідомий/схожий на накладений платіж → НЕ обробляємо автоматично. Лише Prom; для решти NULL.
        _ensure_column(conn, "orders", "payment_option_name", "payment_option_name TEXT")
        _ensure_column(conn, "orders", "prom_payment_status", "prom_payment_status TEXT")      # payment_data.status від Prom («paid» = Prom САМ підтвердив оплату; без bank_check/ручного confirm) — аудит #2013 Б4
        _ensure_column(conn, "orders", "recipient_fio", "recipient_fio TEXT")      # ПІБ отримувача у порядку «Прізвище Ім'я По батькові» (Prom: client_last/first/second_name) — для ТТН НП/RoyalToys; customer_name інших потоків не чіпаємо (аудит #2013 Б5)
        # КОДВ-журнал (2026-07-20, daily_report.py): коли замовлення вже
        # дописано в kodv_ledger.jsonl — персистентна позначка, не 24-годинне
        # вікно, щоб дрейф/пропуск таймера (як уже стався з update-feeds.yml)
        # не спричиняв дублікатів чи пропусків у ФІНАНСОВОМУ журналі.
        _ensure_column(conn, "orders", "kodv_logged_at", "kodv_logged_at TEXT")
        # Пізні повернення/скасування (2026-07-20, пряме прохання власниці):
        # _append_kodv_ledger_entries() перевіряє delivery_status ЛИШЕ в
        # момент запису — якщо статус стає returned/cancelled ПІСЛЯ того, як
        # дохід уже потрапив у журнал, без цієї позначки compensating-запис
        # (сторно) писався б повторно щодня. kodv_reversed_at — та сама
        # ідемпотентність, що й kodv_logged_at вище, для протилежного боку.
        _ensure_column(conn, "orders", "kodv_reversed_at", "kodv_reversed_at TEXT")
        # Запит на відгук про товар у Prom (2026-08-07, prom_review_requester.py):
        # коли покупцю надіслано товарний запит на відгук через Prom-чат —
        # персистентна позначка (не 24-год вікно), щоб той самий покупець НЕ
        # отримав дубль, навіть якщо таймер дрейфне/повториться. Той самий клас
        # ідемпотентності, що й kodv_logged_at/prom_delivered_pushed_at вище.
        _ensure_column(conn, "orders", "prom_review_request_sent_at", "prom_review_request_sent_at TEXT")
        # Компанійський відгук — окрема мітка (рішення власника 2026-08-21: компанійський шлемо
        # У МОМЕНТ отримання посилки, товарний — наступного дня). Різні тайминги → різні мітки.
        _ensure_column(conn, "orders", "prom_company_review_sent_at", "prom_company_review_sent_at TEXT")
        # Сума, на яку виставлено рахунок web-замовленню (platform='site') у момент оформлення —
        # site_order_api звіряє її з сумою колбека LiqPay, щоб дрейф ціни в каталозі між checkout
        # і оплатою не провалював звірку реально оплаченого замовлення. Простий ADD COLUMN (не CHECK).
        _ensure_column(conn, "orders", "site_charged_total", "site_charged_total INTEGER")
        _ensure_column(conn, "orders", "receipt_claim_at", "receipt_claim_at TEXT")   # атомарний claim виписування чека передоплати сайту (захист від дубля фіскального чека)
        _ensure_column(conn, "orders", "liqpay_payment_id", "liqpay_payment_id TEXT")   # payment_id LiqPay (колбек success) → текст фіскального чека (рішення бухгалтера 12.10)
        # Email покупця (2026-09-12, задача SMM «провести email через order-pipeline»): опційний,
        # лише web-замовлення сайту; checkout його збирає, але раніше він відкидався (у orders не було
        # колонки). ADD COLUMN перед міграціями-перебудовами, щоб ті його зберегли.
        _ensure_column(conn, "orders", "email", "email TEXT")
        # Реально спостережена знижка Toysi зафіксована в персистентний per-SKU кеш
        # (2026-09-27, наскрізний аудит "ми торгуєм зі збитком" — competitor_pricing.
        # TOYSI_OBSERVED_DISCOUNT_FILE, order_status_tracker._maybe_record_observed_discount).
        # Ідемпотентність — той самий підхід, що й prom_ttn_pushed_at/kodv_logged_at: фіксуємо
        # РІВНО раз на замовлення, не на кожен цикл опитування трекера.
        _ensure_column(conn, "orders", "discount_recorded_at", "discount_recorded_at TEXT")
        # Епіцентр (25.12.2026, epicentr_orders.py): людський номер замовлення площадки (order_id = uuid API; number показуємо людині), стан нашого циклу
        # (EPICENTR_STATES), сирий останній статус/платіжний статус Епіцентру, момент підтвердження наявності, ТТН-крок (лічильник спроб, час, остання помилка).
        _ensure_column(conn, "orders", "platform_order_number", "platform_order_number TEXT")
        for _ep_col in ("epicentr_state", "epicentr_status", "epicentr_pay_status", "epicentr_confirmed_at", "epicentr_ttn_pushed_at", "epicentr_error", "epicentr_updated_at"):
            _ensure_column(conn, "orders", _ep_col, f"{_ep_col} TEXT")
        _ensure_column(conn, "orders", "epicentr_ttn_tries", "epicentr_ttn_tries INTEGER NOT NULL DEFAULT 0")
        # EVA як платформа (2026-07-31): додати 'eva' у CHECK(platform) на існуючих БД
        # (SQLite не ALTER-ить CHECK — перебудова таблиці). Викликається ПІСЛЯ
        # _ensure_column, щоб перебудова зберегла всі щойно додані колонки.
        _migrate_platform_allow_eva(conn)
        # 'site' — замовлення з власного сайту plutustoys.com.ua (2026-09-05). ПІСЛЯ eva-міграції,
        # бо очікує на вході CHECK(platform IN ('rozetka','prom','eva')) і додає до нього 'site'.
        _migrate_platform_allow_site(conn)
        _migrate_carrier_allow_rozetka_delivery(conn)
        _migrate_epicentr_checks(conn)      # ПІСЛЯ попередніх (очікує їхній вихід) і ПІСЛЯ усіх _ensure_column
        # ПІСЛЯ rebuild-міграцій: вони роблять DROP TABLE orders і відновлюють лише старі індекси — індекс короткого номера, створений раніше, пропав би до наступного init_db (аудит #955 A1)
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_public_number ON orders (public_number) WHERE public_number IS NOT NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_site_group_id ON orders (site_group_id)")      # теж ПІСЛЯ rebuild-міграцій (вони DROP TABLE і відновлюють лише старі індекси)


def order_exists(conn: sqlite3.Connection, order_id: str, platform: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM orders WHERE order_id = ? AND platform = ?", (order_id, platform)
    ).fetchone()
    return row is not None


def insert_order(conn: sqlite3.Connection, order: dict) -> bool:
    """
    Вставляє нове замовлення. Повертає False, якщо (order_id, platform) вже є в БД —
    виклик має бути ідемпотентним при повторному опитуванні (Крок 3 плану).
    """
    if order_exists(conn, order["order_id"], order["platform"]):
        return False

    internal_order_id = f"{order['platform']}_{order['order_id']}"

    conn.execute(
        """
        INSERT INTO orders (
            internal_order_id, order_id, platform, status, payment_method,
            payment_confirmed, customer_name, phone, email, np_branch,
            np_city_ref, np_warehouse_number, np_ref_id, items,
            created_at, forwarded_to_toysi_at, toysi_order_id, toysi_ttn, delivery_status,
            carrier, customer_comment, promo_code, promo_discount_total
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            internal_order_id,
            order["order_id"],
            order["platform"],
            order.get("status", "new"),
            order["payment_method"],
            int(order.get("payment_confirmed", False)),
            order.get("customer_name"),
            order.get("phone"),
            order.get("email"),
            order.get("np_branch"),
            order.get("np_city_ref"),
            order.get("np_warehouse_number"),
            order.get("np_ref_id"),
            json.dumps(order["items"], ensure_ascii=False),
            order.get("created_at") or datetime.now().isoformat(timespec="seconds"),
            order.get("forwarded_to_toysi_at"),
            order.get("toysi_order_id"),
            order.get("toysi_ttn"),
            order.get("delivery_status"),
            order.get("carrier", "nova_poshta"),
            clean_customer_comment(order.get("customer_comment")),
            order.get("promo_code"),
            order.get("promo_discount_total"),
        ),
    )
    _pon = str(order.get("payment_option_name") or "").strip()
    _pps = str(order.get("prom_payment_status") or "").strip()
    _rfio = str(order.get("recipient_fio") or "").strip()
    if _pon or _pps or _rfio:        # лише Prom (orders_watcher._convert_prom_order); окремим UPDATE — щоб INSERT решти платформ лишився бітово тим самим
        conn.execute("UPDATE orders SET payment_option_name = ?, prom_payment_status = ?, recipient_fio = ? WHERE internal_order_id = ?", (_pon[:200] or None, _pps[:50] or None, _rfio[:200] or None, internal_order_id))
    _pon_num = str(order.get("platform_order_number") or "").strip()
    _ep_state = str(order.get("epicentr_state") or "").strip()
    if _pon_num or _ep_state:        # лише Епіцентр (epicentr_orders.py): окремим UPDATE — INSERT решти платформ лишається бітово тим самим
        conn.execute("UPDATE orders SET platform_order_number = ?, epicentr_state = ? WHERE internal_order_id = ?", (_pon_num[:40] or None, _ep_state[:40] or None, internal_order_id))
    return True


CUSTOMER_COMMENT_MAX = 300


def clean_customer_comment(text) -> str | None:
    """Коментар покупця з чекауту: прибирає керуючі символи, склеює пробіли/переноси в один пробіл, ≤300. Порожнє → None.
    Сайт (site_order_api.build_order) уже чистить так само; це друга лінія захисту на межі БД (текст потрапляє в comment Toysi й у Telegram)."""
    if text is None:
        return None
    s = "".join(ch if (ch.isprintable() or ch in "\n\t") else " " for ch in str(text))
    s = " ".join(s.split())
    return s[:CUSTOMER_COMMENT_MAX] or None


def _row_to_dict(row: sqlite3.Row) -> dict:
    result = dict(row)
    result["items"] = json.loads(result["items"])
    return result


PUBLIC_NUMBER_RE = re.compile(r"PT-[1-9][0-9]{5}")


def assign_public_number(conn: sqlite3.Connection, internal_order_id: str, rand=None, tries: int = 30) -> Optional[str]:
    """Призначає замовленню сайту короткий номер для покупця «PT-NNNNNN» (6 цифр, перша не нуль: 900 000 варіантів). Унікальність гарантує частковий UNIQUE-індекс: при колізії (IntegrityError) пробуємо інше число (до `tries`).
    Уже призначений номер не змінюється (ідемпотентно). Повертає номер або None (усі спроби невдалі — замовлення лишається з довгим номером, фронт/бот просто показують його)."""
    cur = conn.execute("SELECT public_number FROM orders WHERE internal_order_id = ?", (internal_order_id,)).fetchone()
    if cur is None:
        return None
    if cur[0]:
        return cur[0]
    rnd = rand or (lambda: 100000 + secrets.randbelow(900000))
    for _ in range(tries):
        num = f"PT-{rnd()}"
        try:
            cur2 = conn.execute("UPDATE orders SET public_number = ? WHERE internal_order_id = ? AND public_number IS NULL", (num, internal_order_id))
            if cur2.rowcount == 0:             # між SELECT і UPDATE номер уже призначили (гонка/бекфіл) — повертаємо те, що реально в БД, а не свій
                again = conn.execute("SELECT public_number FROM orders WHERE internal_order_id = ?", (internal_order_id,)).fetchone()
                return again[0] if again and again[0] else None
            return num
        except sqlite3.IntegrityError:
            continue
        except sqlite3.Error as e:             # блокування БД тощо: короткий номер — косметика покупця, він НЕ має валити створення замовлення (довгий лишається)
            print(f"[orders_db] public_number не призначено ({type(e).__name__}) — лишається довгий номер", file=__import__("sys").stderr)
            return None
    return None


def get_internal_id_by_public(conn: sqlite3.Connection, public_number: str) -> Optional[str]:
    """internal_order_id замовлення САЙТУ за коротким номером (лише формат PT-NNNNNN); інакше None."""
    if not isinstance(public_number, str) or not PUBLIC_NUMBER_RE.fullmatch(public_number):
        return None
    row = conn.execute("SELECT internal_order_id FROM orders WHERE public_number = ? AND platform = 'site'", (public_number,)).fetchone()
    return row[0] if row else None


def get_order(conn: sqlite3.Connection, internal_order_id: str) -> Optional[dict]:
    row = conn.execute(
        "SELECT * FROM orders WHERE internal_order_id = ?", (internal_order_id,)
    ).fetchone()
    return _row_to_dict(row) if row else None


def get_group_children(conn: sqlite3.Connection, parent_id: str) -> list:
    """Дочірні замовлення ЗМІШАНОГО кошика сайту за батьківським номером платежу (колонка site_group_id), у порядку створення (Toysi, потім RT). [] — нема/не група."""
    if not parent_id:
        return []
    rows = conn.execute("SELECT * FROM orders WHERE platform = 'site' AND site_group_id = ? ORDER BY rowid", (str(parent_id),)).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_orders_by_status(conn: sqlite3.Connection, status: str) -> list:
    rows = conn.execute("SELECT * FROM orders WHERE status = ?", (status,)).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_orders_awaiting_payment(conn: sqlite3.Connection) -> list:
    """Передоплачені замовлення, які ще чекають підтвердження bank_check.py (Крок 4).

    Скасовані (mark_cancelled → status='cancelled') ВИКЛЮЧЕНО: вони вже не чекають оплати.
    Без цього ті самі мертві замовлення (22.10: 16 шт.) повторно проходили Прохід 2 КОЖЕН
    цикл (по запиту в кабінет + UPDATE у одній транзакції, що тримає write-lock на час мережевих викликів) —
    одна з причин «database is locked» у order-pipeline (20–21.10)."""
    rows = conn.execute(
        "SELECT * FROM orders WHERE payment_method = 'prepaid' AND payment_confirmed = 0 "
        "AND status != 'cancelled' AND platform != 'epicentr'"      # Епіцентр: гроші йдуть через еквайринг площадки (EasyPay/Monobank на IBAN), НЕ через наш банк — bank_check їх не знайде; оплату підтверджує epicentr_orders за paymentStatus=hold_set
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_orders_ready_to_forward(conn: sqlite3.Connection) -> list:
    """
    Замовлення, готові до передачі Toysi (Крок 5): накладені — одразу;
    передоплачені — лише після підтвердження оплати. Свідомо НЕ фільтрує
    за полем `status` — воно містить вокабуляр платформи (напр. Prom
    повертає "pending", мок-дані Rozetka — "new"), тож `forwarded_to_toysi_at
    IS NULL` є єдиним надійним сигналом "ще не передано", незалежно від
    того, яке значення `status` виставила конкретна платформа.
    `toysi_error` виключено окремо, щоб не намагатись нескінченно
    передати замовлення з даними, які Toysi вже відхилив (Крок 5, п.4).

    `prom_cancelled_before_forward` (2026-07-17, реальний інцидент
    №415858222) — той самий принцип: order_router.py._check_prom_not_
    cancelled() виставляє цей статус, коли живий запит до Prom Orders
    API підтверджує скасування ПЕРЕД форвардом — без цього виключення
    те саме замовлення потрапляло б у кандидати знову на кожному циклі,
    попри вже надіслану ескалацію власнику.
    """
    rows = conn.execute(
        """
        SELECT * FROM orders
        WHERE forwarded_to_toysi_at IS NULL
          AND (status IS NULL OR status NOT IN ('toysi_error', 'prom_cancelled_before_forward', 'eva_cancelled_before_forward', 'rozetka_cancelled_before_forward', 'epicentr_cancelled_before_forward', 'sandbox_test', 'cancelled', 'held_review'))
          AND (platform != 'epicentr' OR epicentr_state IN ('confirmed_by_merchant', 'confirmed', 'ttn_set'))      -- Епіцентр (25.12.2026): у Toysi лише ПІСЛЯ підтвердження наявності площадці (epicentr_orders.py); dry-run/manual/new — не форвардимо
          AND carrier != 'other'        -- перевізник поза конвеєром (Meest/поштомат/самовивіз/курʼєр): лише вручну
          AND cancelled_at IS NULL      -- 09.12.2026: скасоване з панелі власника (mark_cancelled/orders_admin) не передавати; 'held_review' = підозріле замовлення сайту (site_order_guard.py), чекає рішення власника
          AND (
              payment_method = 'cod'
              OR (payment_method = 'prepaid' AND payment_confirmed = 1)
          )
          AND items NOT LIKE '%"toysi_code": "rt-%'
          AND items NOT LIKE '%"toysi_code": "kv-%'         -- KIDDISVIT (17.11.2026): окремий постачальник, у Toysi не передаємо (обробка вручну в B2B-кабінеті, поки нема раннера)
          AND items NOT LIKE '%"toysi_code": "kvu-%'        -- KIDDISVIT, «Уцінка» (склади NTV)
          AND items NOT LIKE '%"toysi_code": "dropt-%'      -- історичні замовлення (постачальника прибрано 16.11.2026): у Toysi не передаємо
        """
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


KV_RECEIPT_SINCE = "2026-11-18"        # дата вмикання автоматичного чека KIDDISVIT: замовлення, створені РАНІШЕ, автоматично чека не отримують (могли мати ручний чек у Checkbox без прапорця в БД → другий реальний чек); їх — лише вручну


def get_prepaid_orders_needing_receipt(conn: sqlite3.Connection) -> list:
    """Усі оплачені передоплати без чека, не скасовані й не повернені — для проходу receipt_trigger (чек видається,
    коли посилку передано перевізнику)."""
    rows = conn.execute(
        """
        SELECT * FROM orders
        WHERE payment_method = 'prepaid' AND payment_confirmed = 1
          AND checkbox_ettn_registered_at IS NULL
          AND COALESCE(status, '') NOT LIKE '%cancelled%' AND COALESCE(status, '') != 'sandbox_test'
          AND cancelled_at IS NULL AND refund_receipt_at IS NULL AND refund_receipt_claim_at IS NULL
          AND COALESCE(delivery_status, '') NOT IN ('cancelled', 'returned')
          AND COALESCE(rt_error, '') NOT LIKE 'buyer_cancelled%'
        ORDER BY created_at
        """
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_kv_orders_needing_receipt(conn: sqlite3.Connection) -> list:
    """KIDDISVIT-замовлення САЙТУ (kv-/kvu-), оплачені передоплатою (підтверджено), для яких чек ще НЕ видано. Вони виключені з get_orders_ready_to_forward (у Toysi не йдуть), тож route_order()
    для них не викликається і фіскальний чек (закон: не пізніше передачі товару/оплати) не виписувався б взагалі — аудит #1697. Це єдиний шлях їхнього чека; claim/дубль-захист — у order_router._ensure_site_prepaid_receipt."""
    rows = conn.execute(
        """
        SELECT * FROM orders
        WHERE platform = 'site' AND payment_method = 'prepaid' AND payment_confirmed = 1
          AND checkbox_ettn_registered_at IS NULL
          AND (status IS NULL OR status NOT IN ('sandbox_test', 'cancelled', 'eva_cancelled_before_forward'))
          AND cancelled_at IS NULL
          AND refund_receipt_at IS NULL AND refund_receipt_claim_at IS NULL           -- як у get_rt_orders_pending: чек продажу на скасоване/повернене замовлення не виписуємо (аудит #1728)
          AND COALESCE(delivery_status, '') NOT IN ('cancelled', 'returned')
          AND created_at >= ?
          AND (items LIKE '%"toysi_code": "kv-%' OR items LIKE '%"toysi_code": "kvu-%')
        """,
        (KV_RECEIPT_SINCE,),
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


RT_ITEM_MARK = '"toysi_code": "rt-'          # так json.dumps(ensure_ascii=False) пише позицію RoyalToys (insert_order)
RT_STATES = ("ttn_creating", "ttn_created", "marking_ready", "rt_ordering", "rt_ordered", "shipped", "delivered", "returned", "manual")
# Стани замовлень KIDDISVIT (kv_state, етап Б, 21.11.2026): kv_creating — claim ДО orders/create (результат невідомий — лише людина); kv_unknown — KiddisvitUncertain (замовлення могло бути створене, create НЕ повторювати);
# kv_created — замовлення створено й зарезервовано, є номер КЗ-…; ttn_creating/ttn_created — ТТН НП з номером замовлення; docs_ready — наліпка 100×100 + накладна збережені; docs_sent — передані в KIDDISVIT (ttn-data);
# shipped/delivered/returned — трекінг; manual — потрібна людина (не зарезервовано, збій, ручне рішення).
KV_STATES = ("kv_creating", "kv_unknown", "kv_created", "ttn_creating", "ttn_created", "docs_ready", "docs_sent", "shipped", "delivered", "returned", "manual")
KV_STUCK_STATES = ("kv_creating", "kv_unknown", "ttn_creating")      # результат кроку невідомий — автоповтору немає, лише людина
# ttn_creating / rt_ordering — «claim» ПЕРЕД незворотним зовнішнім кроком (створення ТТН НП / натискання кнопки в RoyalToys): якщо процес помер чи результат невідомий, стан лишається і конвеєр сам НЕ повторює крок (потрібна ручна звірка).
# manual — власник виконав замовлення вручну (термінальний, конвеєр не чіпає).


def rt_prom_auto_enabled() -> bool:
    """Брама автоматичного виконання Prom-замовлень з rt-позиціями (рішення власника 22.11.2026). ЗА ЗАМОВЧУВАННЯМ ВИМКНЕНО (змінної нема / порожня / «0»): поведінка така, як до PR (Prom+rt лише сповіщення «виконати ВРУЧНУ»).
    Значення — ДАТА ВМИКАННЯ (ISO-дата/час «зараз» за часом VPS, формат YYYY-MM-DDTHH:MM; НЕ майбутня): обробляються лише Prom-замовлення, створені НЕ раніше (аудит #2013 Б1: старі, виконані вручну, не повторюємо). Голе «1» без дати — брама «відкрита», але нових замовлень не бере (fail-closed + алерт)."""
    return os.environ.get("RT_PROM_ORDERS_AUTO", "").strip() not in ("", "0")


def rt_prom_auto_since() -> Optional[str]:
    """None — брама вимкнена; 'INVALID' — вмикнено без дійсної дати (або з часовою зоною — порівнюємо з наївним created_at); інакше ISO-рядок (наївний) для порівняння з orders.created_at."""
    raw = os.environ.get("RT_PROM_ORDERS_AUTO", "").strip()
    if raw in ("", "0"):
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return "INVALID"
    if dt.tzinfo is not None:
        return "INVALID"
    return dt.isoformat(timespec="seconds")


def rt_prom_auto_active() -> bool:
    """Автоматика Prom+RT реально працюватиме для НОВИХ замовлень: брама з дійсною датою І конвеєр RT у реальному режимі (RT_RUNNER_APPLY=1). Для тексту сповіщення про нове замовлення (дешева перевірка env; повна перевірка воріт — rt_order_runner.apply_enabled)."""
    return rt_prom_auto_since() not in (None, "INVALID") and os.environ.get("RT_RUNNER_APPLY") == "1"


_COD_LIKE_RE = re.compile(r"наклад|післяплат|послеплат|наложен|отриман|получен|готівк|наличн|при\s+отрим|при\s+получ|cash|\bcod\b", re.IGNORECASE)
PROM_PREPAID_NAMES = ("пром-оплата",)       # ДОЗВІЛЬНИЙ список (аудит #2013 Б4): лише оплата, яку Prom підтверджує САМ (payment_data.status=paid); решта підписів (в т.ч. «Оплата на карту», «Оплата частинами») → невідомо → блок


def norm_payment_name(name) -> str:
    """Нормалізація підпису оплати Prom: NBSP/вузькі пробіли → пробіл, zero-width викинути, різні дефіси → «-», згорнути пробіли, регістр."""
    t = str(name or "")
    t = re.sub("[\u200b-\u200f\u2060\ufeff\u00ad]", "", t)
    t = re.sub("[\u2010-\u2015\u2212]", "-", t)
    t = re.sub(r"\s+", " ", t.replace("\xa0", " ").replace("\u202f", " ")).strip()
    t = re.sub(r"\s*-\s*", "-", t)
    return t.casefold()


def classify_rt_prom_order(order: dict) -> tuple:
    """Вердикт для Prom-замовлення з rt-позиціями (лише за вмістом замовлення; дата/живий статус — у rt_order_runner.prom_blocker): (код, причина). Коди: 'not_rt', 'mixed' (rt + інші), 'carrier' (не Нова Пошта),
    'cod' (накладений платіж/схоже на нього), 'unknown_payment' (підпис оплати не з дозвільного списку або порожній — fail-closed), 'unpaid' (Пром-оплата, але Prom ще не підтвердив «paid» — чекаємо), 'ok'.
    ДОЗВІЛЬНИЙ підхід (Б4): ok лише для «Пром-оплата» ЗІ СТАТУСОМ paid ВІД PROM (orders.prom_payment_status) — підтвердження bank_check/вручну для Prom+RT недостатнє."""
    items = order.get("items") or []
    codes = [str((it or {}).get("toysi_code") or "").strip().lower() for it in items]
    n_rt = sum(1 for c in codes if c.startswith("rt-"))
    if not n_rt:
        return "not_rt", "rt-позицій нема"
    if n_rt != len(codes):
        return "mixed", "змішане замовлення (rt- + інші позиції): Toysi-частину ніхто не форвардить, RT-частину конвеєр не оформлює"
    if (order.get("carrier") or "nova_poshta") != "nova_poshta":
        return "carrier", f"перевізник «{order.get('carrier')}» — конвеєр RT оформлює лише Нову Пошту"
    name = str(order.get("payment_option_name") or "").strip()
    if order.get("payment_method") != "prepaid" or (name and _COD_LIKE_RE.search(name)):
        return "cod", f"накладений платіж або схоже на нього («{name or order.get('payment_method')}»): конвеєр RT бере лише передоплату"
    if norm_payment_name(name) not in PROM_PREPAID_NAMES:
        return "unknown_payment", f"невідомий спосіб оплати Prom: «{name or 'порожньо'}» — автоматично обробляємо лише «Пром-оплата» (fail-closed)"
    if str(order.get("prom_payment_status") or "").strip().lower() != "paid" or not order.get("payment_confirmed"):
        return "unpaid", "оплату ще не підтвердив сам Prom (payment_data.status≠paid)"
    return "ok", ""


def get_rt_prom_delivered_unpushed(conn: sqlite3.Connection, since_iso: str) -> list:
    """Prom-замовлення RT, доставлені (rt_state='delivered', за нашим трекінгом НП), для яких статус «delivered» ще не передано в Prom (prom_delivered_pushed_at) — ретрай, бо delivered виходить із черги. Лише останні (rt_updated_at >= since_iso): вічного ретраю нема."""
    rows = conn.execute(
        "SELECT * FROM orders WHERE platform = 'prom' AND rt_state = 'delivered' AND prom_delivered_pushed_at IS NULL "
        "AND toysi_ttn IS NOT NULL AND toysi_ttn != '' AND rt_updated_at >= ? ORDER BY rt_updated_at",
        (since_iso,),
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def _rt_platform_sql(include_prom: bool) -> tuple:
    """(умова платформ, умова статусів) для черги RT. Prom (аудит #2013 Б3/Б8): include_prom=True — Prom-замовлення в усіх станах (СТАРТ нових; лише з брамою); інакше лише Prom-рядки, які ВЖЕ в польоті (rt_state NOT NULL) — завершення кроків/трекінг/ЕН/delivered
    не зависають при вимкненні брами (без брами таких рядків не існує → результат для site/eva той самий). Статуси Prom («canceled», prom_cancelled_before_forward) виключають ЛИШЕ Prom-рядки — черги site/eva не змінюються."""
    plat = "(platform IN ('site', 'eva') OR (platform = 'prom'" + ("" if include_prom else " AND rt_state IS NOT NULL") + "))"
    stat = ("(status IS NULL OR status NOT IN ('sandbox_test', 'cancelled', 'eva_cancelled_before_forward', 'held_review'))"
            " AND (platform != 'prom' OR status IS NULL OR status NOT IN ('canceled', 'prom_cancelled_before_forward'))")
    return plat, stat


def get_rt_orders_pending(conn: sqlite3.Connection, include_prom: bool = False) -> list:
    """Оплачені замовлення САЙТУ з товарами RoyalToys, які ще не дійшли до кінця конвеєра (rt_state не delivered/returned/manual). Лише передоплата з підтвердженою оплатою; sandbox_test, скасовані й ПОВЕРНЕНІ (чек повернення LiqPay виписано/в роботі) — ні; замовлення, де ТТН уже внесено вручну (toysi_ttn) і конвеєр його не починав, — ні (не дублюємо ручну відправку).
    include_prom=True (лише з брамою RT_PROM_ORDERS_AUTO, 22.11.2026) дозволяє СТАРТ Prom-замовлень; Prom-рядки в польоті (rt_state NOT NULL) повертаються ЗАВЖДИ (Б3). Чи Prom-замовлення придатне (змішане/не НП/оплата/дата/живий статус) вирішує rt_order_runner — тут лише відбір."""
    plat, stat = _rt_platform_sql(include_prom)
    rows = conn.execute(
        f"""
        SELECT * FROM orders
        WHERE {plat} AND payment_method = 'prepaid' AND payment_confirmed = 1
          AND items LIKE '%' || ? || '%'
          AND {stat}
          AND cancelled_at IS NULL
          AND refund_receipt_at IS NULL AND refund_receipt_claim_at IS NULL
          AND (rt_state IS NULL OR rt_state NOT IN ('delivered', 'returned', 'manual'))
          AND (rt_state IS NOT NULL OR ((toysi_ttn IS NULL OR toysi_ttn = '') AND forwarded_to_toysi_at IS NULL))
        ORDER BY created_at
        """,
        (RT_ITEM_MARK,),
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_rt_cod_orders(conn: sqlite3.Connection, include_prom: bool = False) -> list:
    """Замовлення з товарами RoyalToys і НАКЛАДЕНИМ платежем (сайт це відхиляє на вході; EVA — власник 21.10: «післяплати там немає», але якщо раптом з'явиться): конвеєр RT їх НЕ бере (лише передоплата — повернення накладеного лягає на нас),
    тож без цього запиту вони б висіли мовчки. Лише ще не оброблені (rt_state порожній) і не скасовані. include_prom=True — те саме для Prom (брама RT_PROM_ORDERS_AUTO)."""
    plat, stat = _rt_platform_sql(include_prom)
    rows = conn.execute(
        f"""
        SELECT * FROM orders
        WHERE {plat} AND payment_method = 'cod' AND items LIKE '%' || ? || '%'
          AND {stat}
          AND cancelled_at IS NULL AND rt_state IS NULL
          AND (toysi_ttn IS NULL OR toysi_ttn = '') AND forwarded_to_toysi_at IS NULL
        ORDER BY created_at
        """,
        (RT_ITEM_MARK,),
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def set_rt_state(conn: sqlite3.Connection, internal_order_id: str, state: str | None = None, **fields) -> None:
    """Оновлює rt_state та/або rt_ttn_ref / rt_marking_path / rt_order_ref / rt_error / toysi_ttn / delivery_status; rt_updated_at ставиться завжди. Невідомі поля й стани — ValueError (не мовчки)."""
    allowed = {"rt_ttn_ref", "rt_marking_path", "rt_order_ref", "rt_error", "toysi_ttn", "delivery_status", "rt_total"}
    bad = set(fields) - allowed
    if bad or (state is not None and state not in RT_STATES):
        raise ValueError(f"set_rt_state: невідомий стан/поле {state!r} {sorted(bad)}")
    sets, params = ["rt_updated_at = ?"], [datetime.now().isoformat(timespec="seconds")]
    if state is not None:
        sets.append("rt_state = ?")
        params.append(state)
    for k, v in fields.items():
        sets.append(f"{k} = ?")
        params.append(v)
    if state == "delivered" or fields.get("delivery_status") == "delivered":
        sets.append("delivered_at = COALESCE(delivered_at, ?)")
        params.append(datetime.now().isoformat(timespec="seconds"))
    params.append(internal_order_id)
    conn.execute(f"UPDATE orders SET {', '.join(sets)} WHERE internal_order_id = ?", params)


def set_rt_cabinet_status(conn: sqlite3.Connection, internal_order_id: str, status: str | None) -> bool:
    """Зберігає прочитаний зі списку кабінету RoyalToys статус (точний підпис зі словника) і час перевірки. rt_updated_at НЕ чіпає (це не перехід стану конвеєра, інакше «застрягло» ніколи б не спрацювало). True — статус змінився."""
    row = conn.execute("SELECT rt_cabinet_status FROM orders WHERE internal_order_id = ?", (internal_order_id,)).fetchone()
    if row is None:
        return False
    changed = (row[0] or None) != (status or None)
    conn.execute("UPDATE orders SET rt_cabinet_status = ?, rt_cabinet_checked_at = ? WHERE internal_order_id = ?",
                 (status, datetime.now().isoformat(timespec="seconds"), internal_order_id))
    return changed


def mark_rt_confirmed(conn: sqlite3.Connection, internal_order_id: str) -> bool:
    """Резерв RoyalToys підтверджено «З балансу» (автоматично або вручну власником) — більше не пробуємо."""
    cur = conn.execute("UPDATE orders SET rt_confirmed_at = ? WHERE internal_order_id = ? AND rt_confirmed_at IS NULL",
                       (datetime.now().isoformat(timespec="seconds"), internal_order_id))
    conn.commit()
    return cur.rowcount == 1


def get_rt_returns_unnotified(conn: sqlite3.Connection) -> list:
    """rt-замовлення сайту в стані returned, про повернення яких RoyalToys ще НЕ повідомлено (менеджер 20.10: ми МУСИМО повідомити їм № ТТН повернення, коли посилка йде/прийшла на їхнє відділення)."""
    rows = conn.execute(
        "SELECT * FROM orders WHERE platform = 'site' AND rt_state = 'returned' AND rt_return_notified_at IS NULL "
        "AND rt_order_ref IS NOT NULL AND rt_order_ref != '' ORDER BY rt_updated_at"
    ).fetchall()
    return [_row_to_dict(r) for r in rows]


def mark_rt_return_notified(conn: sqlite3.Connection, internal_order_id: str) -> bool:
    cur = conn.execute("UPDATE orders SET rt_return_notified_at = ? WHERE internal_order_id = ? AND rt_return_notified_at IS NULL",
                       (datetime.now().isoformat(timespec="seconds"), internal_order_id))
    conn.commit()
    return cur.rowcount == 1


def claim_rt_state(conn: sqlite3.Connection, internal_order_id: str, from_state: str | None, to_state: str) -> bool:
    """Атомарний claim перед незворотним кроком: UPDATE ... WHERE rt_state = from_state. True — claim наш (і закомічений); False — хтось уже взяв/стан інший (не робити крок)."""
    if to_state not in RT_STATES:
        raise ValueError(f"claim_rt_state: невідомий стан {to_state!r}")
    cur = conn.execute(
        "UPDATE orders SET rt_state = ?, rt_updated_at = ? WHERE internal_order_id = ? AND " + ("rt_state IS NULL" if from_state is None else "rt_state = ?"),
        (to_state, datetime.now().isoformat(timespec="seconds"), internal_order_id) + (() if from_state is None else (from_state,)),
    )
    conn.commit()
    return cur.rowcount == 1


def release_rt_claim(conn: sqlite3.Connection, internal_order_id: str, from_state: str) -> bool:
    """Повернути claim у «стан не задано» (rt_state=NULL), коли крок ТОЧНО не виконано (напр. НП явно відмовила в створенні ТТН) — наступний цикл повторить його сам.
    Атомарно: UPDATE ... WHERE rt_state = from_state; True — повернули; False — стан уже інший (нічого не чіпаємо). Лише для ttn_creating (інші кроки мають власні відкоти)."""
    if from_state != "ttn_creating":
        raise ValueError(f"release_rt_claim: дозволено лише ttn_creating, не {from_state!r}")
    cur = conn.execute(
        "UPDATE orders SET rt_state = NULL, rt_updated_at = ? WHERE internal_order_id = ? AND rt_state = ?",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id, from_state),
    )
    conn.commit()
    return cur.rowcount == 1


def get_kv_orders_pending(conn: sqlite3.Connection) -> list:
    """Оплачені (prepaid, підтверджено) замовлення САЙТУ з товарами KIDDISVIT (kv-/kvu-), створені не раніше KV_RECEIPT_SINCE, не скасовані/не повернені, kv_state НЕ термінальний (delivered/returned/manual).
    Ті самі умови скасування/повернення, що в get_kv_orders_needing_receipt (аудит #1728/#1933). Замовлення в стані kv_unknown/kv_creating ТУТ ЛИШАЮТЬСЯ (раннер їх лише сигналить)."""
    rows = conn.execute(
        """
        SELECT * FROM orders
        WHERE platform = 'site' AND payment_method = 'prepaid' AND payment_confirmed = 1
          AND (items LIKE '%"toysi_code": "kv-%' OR items LIKE '%"toysi_code": "kvu-%')
          AND (status IS NULL OR status NOT IN ('sandbox_test', 'cancelled', 'eva_cancelled_before_forward', 'held_review'))
          AND cancelled_at IS NULL
          AND refund_receipt_at IS NULL AND refund_receipt_claim_at IS NULL
          AND COALESCE(delivery_status, '') NOT IN ('cancelled', 'returned')
          AND created_at >= ?
          AND (kv_state IS NULL OR kv_state NOT IN ('delivered', 'returned', 'manual'))
        ORDER BY created_at
        """,
        (KV_RECEIPT_SINCE,),
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def set_kv_state(conn: sqlite3.Connection, internal_order_id: str, state: str | None = None, **fields) -> None:
    """Оновлює kv_state та/або kv_order_number / kv_order_id / kv_ttn_ref / kv_docs_path / kv_error / toysi_ttn / delivery_status; kv_updated_at ставиться завжди. Невідомі поля й стани — ValueError. state=None — стан не міняється."""
    allowed = {"kv_order_number", "kv_order_id", "kv_ttn_ref", "kv_docs_path", "kv_error", "toysi_ttn", "delivery_status"}
    bad = set(fields) - allowed
    if bad or (state is not None and state not in KV_STATES):
        raise ValueError(f"set_kv_state: невідомий стан/поле {state!r} {sorted(bad)}")
    sets, params = ["kv_updated_at = ?"], [datetime.now().isoformat(timespec="seconds")]
    if state is not None:
        sets.append("kv_state = ?")
        params.append(state)
    for k, v in fields.items():
        sets.append(f"{k} = ?")
        params.append(v)
    if state == "delivered" or fields.get("delivery_status") == "delivered":
        sets.append("delivered_at = COALESCE(delivered_at, ?)")
        params.append(datetime.now().isoformat(timespec="seconds"))
    params.append(internal_order_id)
    conn.execute(f"UPDATE orders SET {', '.join(sets)} WHERE internal_order_id = ?", params)


def claim_kv_state(conn: sqlite3.Connection, internal_order_id: str, from_state: str | None, to_state: str) -> bool:
    """Атомарний claim перед незворотним кроком KIDDISVIT (orders/create, створення ТТН): UPDATE ... WHERE kv_state = from_state. True — claim наш (закомічений); False — хтось уже взяв/стан інший."""
    if to_state not in KV_STATES:
        raise ValueError(f"claim_kv_state: невідомий стан {to_state!r}")
    cur = conn.execute(
        "UPDATE orders SET kv_state = ?, kv_updated_at = ? WHERE internal_order_id = ? AND " + ("kv_state IS NULL" if from_state is None else "kv_state = ?"),
        (to_state, datetime.now().isoformat(timespec="seconds"), internal_order_id) + (() if from_state is None else (from_state,)),
    )
    conn.commit()
    return cur.rowcount == 1


def get_active_toysi_orders(conn: sqlite3.Connection) -> list:
    """Замовлення, вже передані Toysi, чий статус доставки ще не термінальний
    (Крок 6) — саме ці order_status_tracker.py опитує далі."""
    rows = conn.execute(
        """
        SELECT * FROM orders
        WHERE forwarded_to_toysi_at IS NOT NULL
          AND toysi_order_id IS NOT NULL
          AND (delivery_status IS NULL OR delivery_status NOT IN ('cancelled', 'returned', 'expired'))
        """
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def mark_ukrposhta_shipment(conn: sqlite3.Connection, internal_order_id: str, ttn: str, sticker_path: str) -> None:
    """Записує ТТН і шлях до PDF-етикетки, отримані від ukrposhta_client.py.
    Toysi НЕ приймає ТТН через order_create (підтверджено емпірично
    2026-07-10: поле "ttn" у запиті ігнорується, order_status після цього
    повертає порожній TTN) — тому номер ТТН і PDF-етикетку далі треба
    внести в кабінет toysi.ua/lk ВРУЧНУ (дивись
    get_orders_awaiting_manual_ttn_entry()).

    Навмисно НЕ чіпає `status` — mark_forwarded_to_toysi() вже виставив
    status='forwarded_to_supplier' одразу перед цим викликом, і це лишається
    правдою (замовлення дійсно передане Toysi). "Очікує ручного внесення
    ТТН" — похідний стан (ukrposhta_ttn задано, toysi_ttn ще ні), а не
    окремий status, який довелось би вручну скидати після завершення
    ручної дії."""
    conn.execute(
        "UPDATE orders SET ukrposhta_ttn = ?, ukrposhta_sticker_path = ? WHERE internal_order_id = ?",
        (ttn, sticker_path, internal_order_id),
    )


def get_orders_awaiting_manual_ttn_entry(conn: sqlite3.Connection) -> list:
    """Замовлення Укрпошта, для яких ТТН/етикетка вже створені нашим
    ukrposhta_client.py (ukrposhta_ttn задано), але людина (чи Фаза 2 —
    браузерна автоматизація через claude-in-chrome) ще не внесла ТТН у
    кабінет toysi.ua/lk — тобто order_status_tracker.py ще не підтягнув
    його назад як toysi_ttn. Список сам собою "звужується" щойно ручна
    дія виконана — окремого статусу для цього не потрібно."""
    rows = conn.execute(
        """
        SELECT * FROM orders
        WHERE carrier = 'ukrposhta'
          AND ukrposhta_ttn IS NOT NULL
          AND (toysi_ttn IS NULL OR toysi_ttn = '')
        """
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def mark_stock_alert_sent(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """Позначає, що алерт "Toysi зараз без залишку" для цього замовлення вже
    надіслано (P0-6, order_router.py) — не блокує повторні спроби передачі
    наступного циклу, лише запобігає повторному Telegram-алерту щоцикл."""
    conn.execute(
        "UPDATE orders SET stock_alert_sent_at = ? WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id),
    )


def clear_stock_alert(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """Скидає прапорець алерту, коли залишок Toysi знову достатній — щоб
    ПОВТОРНИЙ дефіцит того самого замовлення (малоймовірно, але можливо:
    з'явився -> знову зник) знову подав сигнал, а не мовчав назавжди після
    першого разу."""
    conn.execute(
        "UPDATE orders SET stock_alert_sent_at = NULL WHERE internal_order_id = ?",
        (internal_order_id,),
    )


def claim_receipt(conn: sqlite3.Connection, internal_order_id: str) -> bool:
    """Атомарно «займає» виписування чека: True лише для ОДНОГО виклику (проти паралельних order-pipeline/watchdog). Якщо чек уже видано (checkbox_ettn_registered_at)
    або claim уже взято — False. Викликач ОБОВ'ЯЗКОВО робить commit одразу."""
    cur = conn.execute(
        "UPDATE orders SET receipt_claim_at = ? WHERE internal_order_id = ? AND checkbox_ettn_registered_at IS NULL AND receipt_claim_at IS NULL",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id),
    )
    return cur.rowcount == 1


def release_receipt_claim(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """Знімає claim, лише коли ВІДОМО, що чек НЕ створено (відмова до створення). Не чіпає вже виданий чек."""
    conn.execute("UPDATE orders SET receipt_claim_at = NULL WHERE internal_order_id = ? AND checkbox_ettn_registered_at IS NULL", (internal_order_id,))


def get_refund_receipt_candidates(conn: sqlite3.Connection, since_iso: str, checked_before_iso: str) -> list:
    """Передоплачені ОПЛАЧЕНІ замовлення сайту з чеком продажу, для яких чека повернення ще нема. Тестові (sandbox_test) виключені.
    refund_checked_at: перевіряємо статус у LiqPay не частіше разу на годину (checked_before_iso)."""
    rows = conn.execute(
        """SELECT * FROM orders WHERE platform = 'site' AND payment_method = 'prepaid' AND payment_confirmed = 1
             AND (status IS NULL OR status != 'sandbox_test') AND checkbox_receipt_id IS NOT NULL AND checkbox_receipt_id != ''
             AND refund_receipt_at IS NULL AND refund_receipt_claim_at IS NULL
             AND created_at >= ? AND (refund_checked_at IS NULL OR refund_checked_at < ?)
           ORDER BY created_at""",
        (since_iso, checked_before_iso),
    ).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_rozetka_refund_candidates(conn: sqlite3.Connection, since_iso: str, checked_before_iso: str) -> list:
    """Передоплачені (картка RozetkaPay) ОПЛАЧЕНІ замовлення Rozetka з чеком продажу, для яких чека повернення ще нема (запит бухгалтера 27.11.2026, слово власника).
    Той самий набір прапорців claim/done/checked, що й у get_refund_receipt_candidates (сайт); refund_checked_at: статус у Rozetka — не частіше разу на годину."""
    rows = conn.execute(
        """SELECT * FROM orders WHERE platform = 'rozetka' AND payment_method = 'prepaid' AND payment_confirmed = 1
             AND (status IS NULL OR status != 'sandbox_test') AND checkbox_receipt_id IS NOT NULL AND checkbox_receipt_id != ''
             AND refund_receipt_at IS NULL AND refund_receipt_claim_at IS NULL
             AND created_at >= ? AND (refund_checked_at IS NULL OR refund_checked_at < ?)
           ORDER BY created_at""",
        (since_iso, checked_before_iso),
    ).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_stuck_refund_claims(conn: sqlite3.Connection, older_than_iso: str) -> list:
    """Замовлення, де claim чека повернення взято, а чека нема (refund_receipt_at порожній) давніше за older_than_iso: вбитий процес чи невідомий результат — потрібна людина."""
    rows = conn.execute(
        "SELECT internal_order_id, refund_receipt_claim_at FROM orders WHERE refund_receipt_claim_at IS NOT NULL AND refund_receipt_at IS NULL AND refund_receipt_claim_at < ?",
        (older_than_iso,),
    ).fetchall()
    return [dict(r) for r in rows]


def mark_refund_checked(conn: sqlite3.Connection, internal_order_id: str) -> None:
    conn.execute("UPDATE orders SET refund_checked_at = ? WHERE internal_order_id = ?", (datetime.now().isoformat(timespec="seconds"), internal_order_id))


def claim_refund_receipt(conn: sqlite3.Connection, internal_order_id: str) -> bool:
    """Атомарний claim виписування чека повернення: True лише для ОДНОГО виклику. Викликач ОБОВ'ЯЗКОВО робить commit одразу."""
    cur = conn.execute(
        "UPDATE orders SET refund_receipt_claim_at = ? WHERE internal_order_id = ? AND refund_receipt_at IS NULL AND refund_receipt_claim_at IS NULL",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id),
    )
    return cur.rowcount == 1


def release_refund_receipt_claim(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """Знімає claim лише коли ВІДОМО, що чек повернення НЕ створено (відмова до відправки POST)."""
    conn.execute("UPDATE orders SET refund_receipt_claim_at = NULL WHERE internal_order_id = ? AND refund_receipt_at IS NULL", (internal_order_id,))


def mark_refund_receipt_done(conn: sqlite3.Connection, internal_order_id: str, receipt_id: str | None) -> None:
    conn.execute("UPDATE orders SET refund_receipt_at = ?, refund_receipt_id = ? WHERE internal_order_id = ?",
                 (datetime.now().isoformat(timespec="seconds"), receipt_id, internal_order_id))


def get_receipt_state(conn: sqlite3.Connection, internal_order_id: str):
    """(checkbox_ettn_registered_at, receipt_claim_at) ЗІ СВІЖОГО читання БД (а не зі знімка order, зробленого до довгих кроків циклу)."""
    row = conn.execute("SELECT checkbox_ettn_registered_at, receipt_claim_at FROM orders WHERE internal_order_id = ?", (internal_order_id,)).fetchone()
    return (row[0], row[1]) if row else (None, None)


def set_liqpay_payment_id(conn: sqlite3.Connection, internal_order_id: str, payment_id) -> None:
    """Зберігає payment_id LiqPay з колбека (лише перший; повторні колбеки не перезаписують)."""
    if payment_id in (None, ""):
        return
    conn.execute(
        "UPDATE orders SET liqpay_payment_id = ? WHERE internal_order_id = ? AND (liqpay_payment_id IS NULL OR liqpay_payment_id = '')",
        (str(payment_id), internal_order_id),
    )


def mark_checkbox_ettn_registered(conn: sqlite3.Connection, internal_order_id: str, receipt_id: str = None) -> None:
    """Позначає, що ЕТТН для цього замовлення вже зареєстровано в Checkbox
    (order_status_tracker.py, checkbox_client.register_ettn()). КРИТИЧНО
    для ідемпотентності: order_status_tracker.py опитує замовлення
    ПЕРІОДИЧНО, поки їхній статус не термінальний — без цієї позначки
    кожен наступний цикл опитування створював би ДУБЛІКАТ РЕАЛЬНОГО
    фіскального чека на той самий ТТН.

    receipt_id — ідентифікатор чека з відповіді Checkbox (для звірки/ручного
    пошуку конкретного чека пізніше — timestamp сам по собі цього не дає)."""
    conn.execute(
        "UPDATE orders SET checkbox_ettn_registered_at = ?, checkbox_receipt_id = ? WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), receipt_id, internal_order_id),
    )


def mark_rozetka_ttn_pushed(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """Позначає, що ТТН вже передано в Rozetka через OrderUpdateStatus
    (order_status_tracker.py, rozetka_client.update_order_status()) —
    захист від повторного PUT /orders/{id} на кожному циклі опитування,
    той самий підхід, що й mark_checkbox_ettn_registered()."""
    conn.execute(
        "UPDATE orders SET rozetka_ttn_pushed_at = ? WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id),
    )


def mark_rozetka_delivery_ttn(conn: sqlite3.Connection, internal_order_id: str, ttn: str) -> None:
    """Зберігає створену RZ-Delivery-ТТН — захист від ДУБЛЯ реального відправлення
    (order_router._maybe_send_rz_delivery_marking пропускає створення, якщо вже є)."""
    conn.execute(
        "UPDATE orders SET rozetka_delivery_ttn = ? WHERE internal_order_id = ?",
        (ttn, internal_order_id),
    )


def mark_rz_marking_sent(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """Позначає, що RZ-Delivery-наклейку НАДІСЛАНО в Toysi — щоб ретрай-пас її більше не чіпав."""
    conn.execute(
        "UPDATE orders SET rz_marking_sent_at = ? WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id),
    )


def bump_rz_marking_attempt(conn: sqlite3.Connection, internal_order_id: str) -> int:
    """+1 до лічильника спроб надіслати RZ-Delivery-маркування; повертає НОВЕ значення
    (та сама конекція бачить власний UPDATE до коміту, тож читання коректне)."""
    conn.execute(
        "UPDATE orders SET rz_marking_attempts = COALESCE(rz_marking_attempts, 0) + 1 "
        "WHERE internal_order_id = ?",
        (internal_order_id,),
    )
    row = conn.execute(
        "SELECT rz_marking_attempts FROM orders WHERE internal_order_id = ?",
        (internal_order_id,),
    ).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def get_rz_markings_to_retry(conn: sqlite3.Connection, max_attempts: int) -> list:
    """RZ-Delivery-замовлення, ПЕРЕДАНІ в Toysi, але маркування яких ще НЕ надіслано і ліміт
    спроб не вичерпано — щоб допослати наклейку (best-effort раніше губив її без ретраю)."""
    rows = conn.execute(
        "SELECT * FROM orders WHERE carrier = 'rozetka_delivery' "
        "AND forwarded_to_toysi_at IS NOT NULL AND rz_marking_sent_at IS NULL "
        "AND COALESCE(rz_marking_attempts, 0) < ?",
        (max_attempts,),
    ).fetchall()
    return [_row_to_dict(r) for r in rows]


def mark_rozetka_processing_pushed(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """Позначає, що на Rozetka вже виставлено 2 «Комплектується. Дані підтверджені»
    (order_status_tracker._maybe_advance_rozetka_processing) — захист від повторного
    PUT status=2 щоцикл; той самий підхід, що й mark_rozetka_ttn_pushed()."""
    conn.execute(
        "UPDATE orders SET rozetka_processing_pushed_at = ? WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id),
    )


def mark_prom_delivered_pushed(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """Позначає, що статус "delivered" вже передано в Prom (Auto-3,
    order_status_tracker.py, orders_watcher.update_prom_order_status()) —
    захист від повторного POST /orders/set_status на кожному циклі
    опитування, той самий підхід, що й mark_rozetka_ttn_pushed()."""
    conn.execute(
        "UPDATE orders SET prom_delivered_pushed_at = ? WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id),
    )


def mark_prom_ttn_pushed(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """Позначає, що ЕН вже передано в Prom через POST /delivery/save_declaration_id
    (order_status_tracker.py, orders_watcher.attach_prom_declaration_id()) —
    захист від повторного POST на кожному циклі опитування, той самий
    підхід, що й mark_rozetka_ttn_pushed()/mark_prom_delivered_pushed()."""
    conn.execute(
        "UPDATE orders SET prom_ttn_pushed_at = ? WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id),
    )


def mark_discount_recorded(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """Позначає, що реальну знижку Toysi для ЦЬОГО замовлення вже знято з
    order_positions і записано в competitor_pricing.TOYSI_OBSERVED_DISCOUNT_FILE
    (order_status_tracker._maybe_record_observed_discount) — захист від повторного
    запиту на кожному циклі опитування, той самий підхід, що й mark_prom_ttn_pushed()."""
    conn.execute(
        "UPDATE orders SET discount_recorded_at = ? WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id),
    )


def mark_eva_ttn_pushed(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """Позначає, що ТТН вже передано в EVA через PATCH /orders/{id}/status
    (status=12 + tracking_number, order_status_tracker.py,
    eva_orders_client.update_order_status()) — захист від повторного PATCH на
    кожному циклі опитування, той самий підхід, що й mark_rozetka_ttn_pushed()/
    mark_prom_ttn_pushed()."""
    conn.execute(
        "UPDATE orders SET eva_ttn_pushed_at = ? WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id),
    )


def mark_rozetka_cancel_ticket_sent(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """Позначає, що адміну вже надіслано тікет «Rozetka-замовлення скасовано
    покупцем ПІСЛЯ форварду в Toysi — скасувати вручну» (Toysi API не має
    автоскасування). Захист від повторного тікета на кожному циклі опитування —
    той самий ідемпотентний підхід, що й mark_eva_ttn_pushed()/
    mark_stock_alert_sent()."""
    conn.execute(
        "UPDATE orders SET rozetka_cancel_ticket_sent_at = ? WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id),
    )


def mark_np_return_created(conn: sqlite3.Connection, internal_order_id: str, return_ttn: str) -> None:
    """Позначає, що при скасуванні покупцем уже створено зворотну ТТН НП (номер
    return_ttn) — ідемпотентність, щоб order_status_tracker._maybe_create_np_return
    НЕ створював нову реальну зворотну посилку щоцикл опитування (той самий підхід,
    що mark_rozetka_cancel_ticket_sent). Стемпиться ЛИШЕ на успішному створенні."""
    conn.execute(
        "UPDATE orders SET np_return_created_at = ?, np_return_ttn = ? WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), return_ttn, internal_order_id),
    )


def mark_np_return_dryrun_notified(conn: sqlite3.Connection, internal_order_id: str) -> None:
    """DRY-RUN (NP_RETURN_APPLY=0): позначає, що про потрібне повернення власника вже
    повідомлено — щоб FYI не спамив щоцикл, поки не ввімкнено реальне створення. Реального
    повернення НЕ стосується (та ідемпотентність — окремо, np_return_created_at)."""
    conn.execute(
        "UPDATE orders SET np_return_dryrun_notified_at = ? WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), internal_order_id),
    )


def set_site_tg_state(conn: sqlite3.Connection, internal_order_id: str, state: str) -> None:
    """Запам'ятати останній сповіщений у Telegram стан замовлення сайту (site_order_status_notify). Тільки platform='site'."""
    conn.execute("UPDATE orders SET site_tg_state = ? WHERE internal_order_id = ? AND platform = 'site'", (state, internal_order_id))


EPICENTR_STATES = ("new", "manual", "confirmed_by_merchant", "confirmed", "ttn_set", "cancelled", "closed")
# new — прийнято, наявність площадці ще НЕ підтверджено; manual — потрібна людина (непідтримуваний перевізник/оплата/адреса/rt-kv позиції), автоматика не чіпає;
# confirmed_by_merchant — наявність підтверджено на Епіцентрі (можна форвардити в Toysi: cod одразу, prepaid — після payment_confirmed); confirmed — переведено в «Підтверджено» (крок перед ТТН);
# ttn_set — ТТН Toysi/Укрпошти записано на Епіцентр; cancelled/closed — кінцеві.
EPICENTR_FORWARDABLE_STATES = ("confirmed_by_merchant", "confirmed", "ttn_set")


def set_epicentr_state(conn: sqlite3.Connection, internal_order_id: str, state: str | None = None, **fields) -> None:
    """Оновлює стан циклу Епіцентру й службові поля (лише колонки epicentr_*/platform_order_number). Ім'я колонки — whitelist (не з вхідних даних)."""
    allowed = {"epicentr_status", "epicentr_pay_status", "epicentr_confirmed_at", "epicentr_ttn_pushed_at", "epicentr_error", "epicentr_ttn_tries", "platform_order_number"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"set_epicentr_state: невідомі поля {sorted(unknown)}")
    if state is not None and state not in EPICENTR_STATES:
        raise ValueError(f"set_epicentr_state: невідомий стан {state!r}")
    sets, params = ["epicentr_updated_at = ?"], [datetime.now().isoformat(timespec="seconds")]
    if state is not None:
        sets.append("epicentr_state = ?")
        params.append(state)
    for k, v in fields.items():
        sets.append(f"{k} = ?")
        params.append(v)
    params.append(internal_order_id)
    conn.execute(f"UPDATE orders SET {', '.join(sets)} WHERE internal_order_id = ?", params)


def get_epicentr_orders(conn: sqlite3.Connection, states: tuple) -> list:
    """Замовлення Епіцентру у вказаних станах циклу, від старіших до новіших."""
    marks = ",".join("?" for _ in states)
    rows = conn.execute(f"SELECT * FROM orders WHERE platform = 'epicentr' AND epicentr_state IN ({marks}) ORDER BY created_at, rowid", tuple(states)).fetchall()
    return [_row_to_dict(r) for r in rows]


def mark_cancelled(conn: sqlite3.Connection, internal_order_id: str, reason: str, keep_returned: bool = False) -> None:
    """Позначає замовлення скасованим З АУДИТ-СЛІДОМ: delivery_status+status='cancelled'
    (падає зі списків awaiting/active), cancelled_at=now, cancel_reason=ЧОМУ (кабінет+статус).
    Єдина точка позначки скасування — щоб кожне скасування було обліковане, а не тихо
    зникло (вимога власника 2026-09-16: «аудит скасованих замовлень»). Ідемпотентно:
    cancelled_at ставимо лише якщо ще не стояв (COALESCE — зберігаємо ПЕРШУ дату).
    keep_returned=True: delivery_status='returned' лишається (за ним np_returns_watch веде зворотну посилку) — тим самим UPDATE."""
    ds = "CASE WHEN delivery_status = 'returned' THEN 'returned' ELSE 'cancelled' END" if keep_returned else "'cancelled'"
    conn.execute(
        f"UPDATE orders SET delivery_status = {ds}, status = 'cancelled', "
        "cancelled_at = COALESCE(cancelled_at, ?), cancel_reason = COALESCE(cancel_reason, ?) "
        "WHERE internal_order_id = ?",
        (datetime.now().isoformat(timespec="seconds"), reason, internal_order_id),
    )


def mark_payment_confirmed(conn: sqlite3.Connection, internal_order_id: str) -> int:
    """Ідемпотентно. Повертає 1, якщо ЦІЄЮ дією оплату підтверджено вперше (перехід 0→1), інакше 0 (вже було) — атомарно (UPDATE … WHERE payment_confirmed = 0)."""
    cur = conn.execute(
        "UPDATE orders SET payment_confirmed = 1 WHERE internal_order_id = ? AND payment_confirmed = 0",
        (internal_order_id,),
    )
    return cur.rowcount


def mark_forwarded_to_toysi(conn: sqlite3.Connection, internal_order_id: str, toysi_order_id: str) -> None:
    conn.execute(
        """
        UPDATE orders
        SET forwarded_to_toysi_at = ?, toysi_order_id = ?, status = 'forwarded_to_supplier'
        WHERE internal_order_id = ?
        """,
        (datetime.now().isoformat(timespec="seconds"), toysi_order_id, internal_order_id),
    )


def update_delivery_status(
    conn: sqlite3.Connection,
    internal_order_id: str,
    toysi_ttn: str = None,
    delivery_status: str = None,
    status: str = None,
) -> None:
    fields, params = [], []
    if toysi_ttn is not None:
        fields.append("toysi_ttn = ?")
        params.append(toysi_ttn)
    if delivery_status is not None:
        fields.append("delivery_status = ?")
        params.append(delivery_status)
        if delivery_status == "delivered":
            # стемпимо дату першої доставки РАЗ (COALESCE зберігає найпершу, не перетирає
            # на повторних опитуваннях) — для запиту відгуків у потрібний момент (заявка SMM)
            fields.append("delivered_at = COALESCE(delivered_at, ?)")
            params.append(datetime.now().isoformat(timespec="seconds"))
    if status is not None:
        fields.append("status = ?")
        params.append(status)
    if not fields:
        return
    params.append(internal_order_id)
    conn.execute(f"UPDATE orders SET {', '.join(fields)} WHERE internal_order_id = ?", params)


if __name__ == "__main__":
    init_db()
    print(f"[orders_db] Схему ініціалізовано: {DB_PATH}")

    with get_connection() as conn:
        demo = {
            "order_id": "DEMO-0001",
            "platform": "prom",
            "payment_method": "cod",
            "customer_name": "Демо Клієнт",
            "phone": "380501234567",
            "np_branch": "Київ, відділення №15",
            "items": [{"toysi_code": "11623", "name": "Демо товар", "qty": 1, "price": 450.0}],
        }
        if insert_order(conn, demo):
            print("[orders_db] Демо-запис додано")
        else:
            print("[orders_db] Демо-запис вже існує (повторний запуск)")

        print(get_order(conn, "prom_DEMO-0001"))
