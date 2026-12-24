"""
competitor_pricing.py — конвеєр порівняння цін з конкурентами на Rozetka.

ВАЖЛИВО ПРО АРХІТЕКТУРУ: Rozetka віддає порожню HTML-заглушку на запити через
requests/urllib (перевірено — сайт розрізняє реальний браузер і бот за
фінгерпринтом, __NEXT_DATA__/ціни в сирому HTML відсутні). Тому автоматичний
пошук конкурентів БЕЗ браузера (як намагався robots.py) не працює.

Цей скрипт НЕ вміє сам відкривати браузер — він лише:
  1) обирає чергу товарів для перевірки (--next-batch),
  2) записує знайдений вручну/через claude-in-chrome результат (--record),
  3) веде checkpoint денного ліміту та pricing_results.csv.

Реальний пошук на Rozetka виконує оператор (Claude Code сесія) через
claude-in-chrome, по одному товару за раз, і викликає --record з результатом.

Логіка рішення (2026-07-09, окремо для кожного майданчика — Prom і Rozetka):
    нижня_межа = (собівартість + собівартість*цільова_маржа) / (1 - комісія_майданчика - комісія_оплати)
    кандидат   = ціна_конкурента - PRICE_STEP (фіксований крок у грн, НЕ відсоток — див. константу)
    ціна       = max(нижня_межа, кандидат)
    якщо конкурента немає -> ціна = max(нижня_межа, собівартість*NO_COMPETITOR_MULT)

    Комісія майданчика:
    - Prom: категорійна (12-23%+, з кабінету Prom -> Налаштування -> Комісії
      за категоріями) — PROM_CATEGORY_COMMISSION, з fallback-дефолтом, поки
      не всі категорії уточнено.
    - Rozetka: перенесено як орієнтовний дефолт (22%) з попередньої версії
      цієї логіки — Rozetka ще не активна (магазин не зареєстрований), не
      блокує розробку, просто немає живих даних для звірки.

    Комісія оплати (еквайринг/Prom-оплата через RozetkaPay тощо) — ОКРЕМА
    від комісії майданчика, віднімається так само з виручки.
    ПІДТВЕРДЖЕНО 2026-07-11 (власник підключив "Оплатити частинами", до 3
    платежів): реальна ставка 3.7% — вище за базову Пром-оплату без
    розстрочки (1.7%, те саме, що й звичайна комісія RozetkaPay). Оскільки
    покупець сам обирає спосіб оплати на чекауті (не ми), а floor має
    гарантувати мінімальну прийнятну маржу НАВІТЬ у гіршому реальному
    випадку — використовуємо консервативний, вищий варіант (3.7%), а не
    типовий/базовий (1.7%). PAYMENT_COMMISSION["prom"] тепер 0.037.

    Кожен продукт тепер отримує ДВІ незалежні ціни — price_prom, price_rozetka
    (різні нижні межі через різні комісії) — не одну спільну ціну.

ВИПРАВЛЕНО 2026-07-11 (було відкритим питанням з 2026-07-08): раніше "ціна
конкурента" була ОДНИМ спільним числом на товар (min_competitor), знайденим
ВИКЛЮЧНО на Rozetka.ua і застосованим до ОБОХ decide_price_for_platform()
викликів однаково (prom і rozetka) — тобто ціна конкурента з майданчика, де
ми навіть не продаємо (Rozetka неактивна, магазин не зареєстрований),
підмінювала відсутність даних про реальних конкурентів на Prom (де
продаємо). Тепер `--record` і `decide_price()` беруть ДВА окремих,
незалежних значення — `min_competitor_rozetka` (як і раніше, позиційний
аргумент) і `min_competitor_prom` (новий, --prom-competitor, за
замовчуванням None). Не заданий Prom-конкурент і далі означає те саме, що
й раніше для НЕ перевірених товарів: ціна для Prom рахується як
max(нижня_межа, cost*NO_COMPETITOR_MULT) — формульна, без вигаданого
сигналу з іншого майданчика. Джерело для `--prom-competitor` — новий
Prom-репрайсер (див. окремий проєкт/план моніторингу конкурентів на
Prom.ua), поки не побудований — прапорець готовий прийняти дані, коли
з'явиться.

Запуск:
    python competitor_pricing.py --seed-test           # записує вже знайдені 20 тестових товарів
    python competitor_pricing.py --status               # прогрес
    python competitor_pricing.py --next-batch 200        # наступні кандидати для перевірки
    python competitor_pricing.py --record 11070 200      # ціна конкурента на Rozetka
    python competitor_pricing.py --record 11070 200 --prom-competitor 195   # + ціна конкурента на Prom
    python competitor_pricing.py --record 11760 none     # конкурента не знайдено на жодному майданчику
"""

import argparse
import csv
import json
import os
import re
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import time

from parser import fetch_toysi_catalog

BASE_DIR         = Path(__file__).parent
RESULTS_FILE     = BASE_DIR / "pricing_results.csv"
CHECKPOINT_FILE  = BASE_DIR / "competitor_pricing_checkpoint.json"
CATALOG_CACHE_FILE = BASE_DIR / "toysi_catalog_cache.json"
CATALOG_CACHE_TTL  = 3600  # секунд; --record викликається ~200 разів на день поспіль,
                           # кеш рятує від 200 зайвих запитів до фіду Toysi за один день

# ---------------------------------------------------------------------------
# Місток стійкості між prom_competitor_pricer.py (пише) і generate_prom_feed.py
# (читає) — виявлено 2026-07-12: prom_competitor_pricer.py застосовує ціну з
# урахуванням реального конкурента НАПРЯМУ через API, але generate_prom_feed.py
# рахує ціну з нуля щоразу, коли генерує фід (кожні 4 год через GitHub
# Actions) — без жодного знання про щойно застосоване рішення репрайсера.
# Наступний автоімпорт Prom (кожні 4 год) читає цей фід і тихо повертає ціну
# до дефолтної формули "немає конкурента" (cost * NO_COMPETITOR_MULT),
# перекреслюючи коригування репрайсера за кілька годин. Цей файл — спільне
# джерело правди для обох скриптів, замість двох незалежних розрахунків.
#
# НЕ pricing_results.csv (той файл — знімок РУЧНОГО процесу
# competitor_pricing.py --record, без timestamp, з іншою структурою колонок
# під обидва майданчики одразу) — окремий, спеціально для цього мосту.
PROM_PRICE_STATE_FILE = BASE_DIR / "prom_competitor_price_state.json"

# Скільки годин рішення репрайсера (override-ціна) лишається чинним у фіді. БУЛО 30 год (розрахунок «цикл репрайсера
# 24 год»), але ротація репрайсера оновлює лише ~40-535 SKU на добу при ~2250 у фіді Prom → 2026-10-05 живим виміром:
# свіжий запис (≤30 год) мали 65 з 2252 товарів, решта (97%) відкочувалась на NO_COMPETITOR_MULT ×1.75 і стояла
# на 18-138% дорожче за конкурента, хоча конкурентну ціну пріцер для них уже раніше рахував (медіана віку запису
# 12.7 доби; «Куб універсальний» 2133.11 ₴ замість порахованих 1562.10 ₴). Тепер 45 ДІБ: остання відома ціна тримається
# до перепідтвердження пріцером (аудит PR #615: є кластер ~750 записів віком 25 діб — 30 діб лише відсунули б обрив).
# ЗАХИСТ: (1) generate_prom_feed на кожній генерації піднімає ціну до floor за СВІЖОЮ собівартістю — гарантовано
# net ≥ собівартість (min_safe); цільова маржа ≥3% НЕ гарантується для свіжих canonical-рішень (задум власниці 26.07);
# (2) для ЗАСТАРІЛОГО запису (нема свіжого конкурента) ціна не може бути ВИЩОЮ за дефолтну ×1.75-формулу
# (cap_stale_prom_override) і floor рахується консервативним division-floor 3% — це ж робить ціну Prom
# ідентичною Google/Meta/Bing (_prom_page_price). ПЕРЕХІДНА міра: справжнє лікування — пропускна здатність ротації.
PROM_PRICE_STATE_MAX_AGE_HOURS = 24 * 45

# Скільки годин вважається СВІЖИМ записом конкурента (competitor_price) для canonical-floor. Лишається 30 год
# (поведінка до PR #615): старший запис конкурента — застарілі дані про ринок, floor тоді консервативний.
PROM_COMPETITOR_STATE_MAX_AGE_HOURS = 30


def cap_stale_prom_override(retail: float, default_price: float, has_fresh_competitor: bool) -> float:
    """Стеля для override без СВІЖОГО конкурента: ціна за давніми даними про ринок не може бути вищою за дефолтну
    (NO_COMPETITOR_MULT) — інакше застарілий ДОРОГИЙ конкурент піднімав би нашу ціну (аудит #615, H3: 84 SKU,
    +32% у середньому). Зниження (конкурентніше) лишається. Свіжий конкурент — без змін."""
    if has_fresh_competitor:
        return retail
    return min(retail, default_price)


def _price_state_backup_path() -> Path:
    return PROM_PRICE_STATE_FILE.with_suffix(".json.bak")


def _alert_price_state(key: str, text: str) -> None:
    """Best-effort сигнал; збій сигналу не ламає завантаження стану. У Telegram за режимом «лише замовлення» проходить ЛИШЕ 🔴-варіант («стан порожній», не частіше разу на добу;
    telegram_triage.is_owner_critical); ⚠️-варіант (відновлено з резервної копії) іде в журнал."""
    try:
        from telegram_notify import send_throttled_alert
        send_throttled_alert(key, text, cooldown_sec=24 * 60 * 60 if key == "price_state_corrupt_lost" else 6 * 60 * 60)
    except Exception as e:  # noqa: BLE001
        print(f"[PriceState] сигнал не надіслано: {type(e).__name__}", file=sys.stderr)


def _price_state_file_info() -> str:
    """Розмір і час зміни файлу стану для сповіщення: одразу видно, обрив запису це (малий розмір, свіжий час) чи щось інше."""
    try:
        st = PROM_PRICE_STATE_FILE.stat()
        return f"розмір {st.st_size} байт, змінено {datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M:%S')}"
    except OSError:
        return "розмір/час невідомі"


def load_prom_price_state() -> dict:
    """Стан репрайсера. Файл є, але ПОШКОДЖЕНИЙ (обрізаний записом, перерваним SIGTERM/питанням живлення): раніше мовчки повертався {} — губилися `_delisted_since`, ціни-перевизначення,
    `_readded_at`, і фід знову включав видалені SKU (клас інциденту 18.07). Тепер: пробуємо резервну копію попереднього доброго запису (`.json.bak`), у обох випадках голосно попереджаємо.
    Файлу нема взагалі — {} без шуму (перший прогін)."""
    if not PROM_PRICE_STATE_FILE.exists():
        return {}
    try:
        return json.loads(PROM_PRICE_STATE_FILE.read_text(encoding="utf-8"))
    except (ValueError, OSError) as e:
        bak = _price_state_backup_path()
        try:
            data = json.loads(bak.read_text(encoding="utf-8"))
            msg = (f"⚠️ {PROM_PRICE_STATE_FILE.name} пошкоджений ({type(e).__name__}; {_price_state_file_info()}); відновлено з резервної копії {bak.name} (попередній добрий запис). "
                   "Дані від останнього збереження могли загубитись; перевір прогін репрайсера.")
            print(f"[PriceState] {msg}", file=sys.stderr)
            _alert_price_state("price_state_corrupt_bak", msg)
            return data
        except (ValueError, OSError):
            msg = (f"🔴 {PROM_PRICE_STATE_FILE.name} пошкоджений ({type(e).__name__}; {_price_state_file_info()}) і резервної копії нема/вона теж пошкоджена: стан репрайсера ПОРОЖНІЙ. Губляться _delisted_since, ціни-перевизначення, "
                   "_readded_at: фід може знову включити видалені SKU. Не запускай --apply, доки стан не відновлено (feed-data/prom_competitor_price_state.json редагована копія без cost/margin).")
            print(f"[PriceState] {msg}", file=sys.stderr)
            _alert_price_state("price_state_corrupt_lost", msg)
            return {}


def save_prom_price_state(state: dict) -> None:
    """АТОМАРНИЙ запис: tmp-файл у тому ж каталозі + os.replace (на POSIX атомарно), попередній добрий файл лишається як `.json.bak`. Перерваний запис (SIGTERM/SIGKILL/збій) НЕ залишає
    обрізаного JSON: у гіршому разі лишається повний попередній стан. Раніше `write_text` напряму (аудит питання Консультанта 12.10: чи безпечно вбивати репрайсер посеред --apply)."""
    data = json.dumps(state, ensure_ascii=False, indent=1)
    # унікальне імʼя tmp (pid): стан пишуть два незалежні процеси (репрайсер і prom-catalog-sync без flock); спільне .json.tmp дало б гонку «replace забрав чужий tmp» (аудит PR #705)
    tmp = PROM_PRICE_STATE_FILE.with_name(f"{PROM_PRICE_STATE_FILE.name}.tmp.{os.getpid()}")
    try:
        tmp.write_text(data, encoding="utf-8")
        if PROM_PRICE_STATE_FILE.exists():
            try:
                json.loads(PROM_PRICE_STATE_FILE.read_text(encoding="utf-8"))      # у бекап лише ВАЛІДНИЙ попередній стан
                shutil.copyfile(PROM_PRICE_STATE_FILE, _price_state_backup_path())
            except (ValueError, OSError):
                pass
        os.replace(tmp, PROM_PRICE_STATE_FILE)
    finally:
        try:
            tmp.unlink()        # після успішного replace файлу вже нема; після збою не лишаємо сміття
        except OSError:
            pass


def load_delisted_pids() -> dict:
    """{pid: iso_timestamp} — SKU, які prom_competitor_pricer.py реально
    ПІДТВЕРДИВ видаленими з Prom (не просто спробував — див. PromEditError
    там), на цьому чи попередньому прогоні.

    ВИПРАВЛЕНО (2026-07-18, реальний інцидент — SKU 266990/265230 та ще
    ~357 інших лишались "видаленими" лише кілька годин): live-delist
    happens ЛИШЕ в Prom API — generate_prom_feed_top.py::select_top_items()
    рахує топ-970 виключно з даних Toysi/scan_state і про сам факт
    видалення нічого не знав, тож одразу ж (той самий workflow-прогін)
    знову включав щойно видалений SKU в prom_feed_top.xml. Коли Prom
    періодично імпортує цей прайс-лист — він сам відновлював "видалене"
    оголошення. Читається з того самого prom_competitor_price_state.json
    (уже round-tripped через feed-data) — окремий top-level ключ, щоб не
    плутати з ціновими записами adjust. Запис прибирається автоматично
    (prom_competitor_pricer.py), щойно SKU знову потрапляє в to_adjust
    (конкурент подешевшав/зник) — тому тут НЕМАЄ TTL за віком, на відміну
    від load_fresh_prom_price_overrides()."""
    return effective_delisted(load_prom_price_state())


def effective_delisted(state: dict) -> dict:
    """{pid: iso} — pid, які ЗАРАЗ виключені з вітрини. `_delisted_since[pid]` — ФАКТ ІСТОРІЇ («колись видаляли», дата останнього
    видалення), а НЕ перемикач: SKU знову дозволений, коли для нього є `_readded_at[pid]` НЕ РАНІШЕ за дату позначки. Нове видалення
    ставить свіжішу `_delisted_since` → знову виключений. Так позначка не зникає (історія лишається), а повернення має власну дату
    — на ній тримається грація проти ever_live-блоку (prom_competitor_pricer, «привиди») і облік «повернено / створено / не створено».
    Порівняння ISO-рядків лексикографічне (обидва — datetime.isoformat())."""
    ds = (state or {}).get("_delisted_since", {}) or {}
    ra = (state or {}).get("_readded_at", {}) or {}
    return {pid: ts for pid, ts in ds.items() if not (pid in ra and ra[pid] >= ts)}


# ---------------------------------------------------------------------------
# Vis-9 (2026-07-17): 93/970 SKU (9.6%) отримують від Toysi ЛИШЕ мінімальний
# boilerplate-опис ("<b>Бренд:</b> MIC<br/><b>Країна виробник:</b> Україна",
# без жодного реального тексту про сам товар) — підтверджено напряму через
# Toysi API (не помилка парсингу з нашого боку). Рішення власниці: писати
# описи самостійно (не просити Toysi, не лишати як є).
#
# Формат: {external_id: {"description": str, "country"?: str}} — рядок
# "description" повністю ЗАМІНЮЄ сирий опис Toysi (і для _ua, і для
# рос.-варіанту в Prom-фіді: один написаний вручну текст для товару, а не
# окремі переклади), "country" (опційно) так само замінює <country>/
# <country_of_origin>, коли текст боїться, що реальна країна відрізняється
# від того, що (можливо помилково) вказано в Toysi.
#
# Тексти пише Cowork/власниця окремо, ця функція — лише плумбінг читання.
# Правило для country в НОВИХ описах (узгоджено з власницею): "Китай", якщо
# не позначено інше явно.
#
# Файл НЕ автогенерується (на відміну від prom_price_state.json/кешів вище)
# — це вручну курований контент, тому без TTL/staleness: раз написаний
# опис лишається чинним, доки хтось явно не змінить запис чи не видалить
# SKU з файлу.
DESCRIPTION_OVERRIDES_FILE = BASE_DIR / "description_overrides.json"


def load_description_overrides() -> dict:
    """{external_id: {"description": str, "country"?: str}}. Об'єднує ДВА джерела
    (SEO-запит 2026-08-31: 230 затверджених SEO-описів раніше бачив ЛИШЕ Prom):

    1. **seo_content_db.load_approved_prom_overrides()** — затверджені SEO-описи (пілот
       + Фаза 2), формат `{sku: {"description": html}}`. Тепер живлять і EVA/ALLO/Rozetka:
       EVA вимагає `description_ua` ≥30 симв. (сирий Toysi-текст часто куций), а ALLO читає
       предметні атрибути (тип/к-сть/колір) З ТЕКСТУ опису, бо структурованих даних Toysi
       не дає — тобто якісний SEO-опис одразу працює на модерацію обох.
    2. **description_overrides.json** — курований ручний набір (акційні SKU, з `country`).
       Накладається ПОВЕРХ SEO (`update`) → має перевагу, щоб не затерти акційні описи/країну.

    Обидва best-effort: збій одного → лишається інше; порожньо усюди → {} (кожен SKU падає
    на сирий опис/країну Toysi, як і було). Prom бере SEO-описи напряму (generate_prom_feed_
    top), тож для нього злиття тут нічого не змінює — лише додає EVA/ALLO/Rozetka."""
    merged = {}
    try:
        from seo_content_db import load_approved_prom_overrides
        merged.update(load_approved_prom_overrides())
    except Exception:  # noqa: BLE001 — SEO-описи best-effort, збій БД не валить фід
        pass
    if DESCRIPTION_OVERRIDES_FILE.exists():
        try:
            merged.update(json.loads(DESCRIPTION_OVERRIDES_FILE.read_text(encoding="utf-8")))
        except (ValueError, OSError):
            pass
    return merged


def load_fresh_prom_price_overrides(max_age_hours: float = PROM_PRICE_STATE_MAX_AGE_HOURS) -> dict:
    """{external_id: price} лише для записів не старіших за max_age_hours —
    generate_prom_feed.py використовує це як price_overrides, щоб не
    перезаписувати щойно застосовану репрайсером ціну дефолтною формулою
    "немає конкурента" на наступному автоімпорті Prom."""
    state = load_prom_price_state()
    now = datetime.now()
    overrides = {}
    for pid, entry in state.items():
        try:
            ts = datetime.fromisoformat(entry["timestamp"])
            price = float(entry["price"])
        except (KeyError, ValueError, TypeError):
            continue
        age_hours = (now - ts).total_seconds() / 3600
        if age_hours <= max_age_hours:
            overrides[pid] = price
    return overrides


def load_fresh_prom_competitor_prices(max_age_hours: float = PROM_COMPETITOR_STATE_MAX_AGE_HOURS) -> dict:
    """{external_id: competitor_price} лише для СВІЖИХ записів із ЖИВИМ конкурентом
    (competitor_alive != False, competitor_price > 0). Використовує floor-гард у
    generate_prom_feed, щоб перерахувати нижню межу ТІЄЮ Ж канонічною формулою власниці
    (canonical_competitor_floor, candidate = competitor - PRICE_STEP), а не завищеним
    division-floor (compute_floor). Свіжість — PROM_COMPETITOR_STATE_MAX_AGE_HOURS (30 год), КОРОТША за вікно
    override-цін (45 діб): запис конкурента старший 30 год не є свіжим — тоді floor консервативний (division)."""
    state = load_prom_price_state()
    now = datetime.now()
    out = {}
    for pid, entry in state.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("competitor_alive") is False:
            continue
        try:
            ts = datetime.fromisoformat(entry["timestamp"])
            comp = float(entry["competitor_price"])
        except (KeyError, ValueError, TypeError):
            continue
        if comp <= 0:
            continue
        if (now - ts).total_seconds() / 3600 <= max_age_hours:
            out[pid] = comp
    return out


MIN_PROFIT       = 0.25   # цільовий мінімум прибутку від собівартості (як частка cost) — лише Шлях 1 (немає конкурента)
PRICE_STEP       = 3.0    # фіксований крок нижче конкурента, У ГРН — не відсоток (підвищено з 1₴
                          # 2026-07-22, пряме рішення власниці — помітніша різниця для покупця,
                          # не лічені копійки)
NO_COMPETITOR_MULT = 1.75

# Рішення власника, 2026-07-13: для товарів, де знайдено реального
# конкурента (Шлях 2, category="floor"/"undercut"), фіксована ціль
# MIN_PROFIT=25% замінена на плаваючу нижню межу — намагатись підрізати
# конкурента якомога ближче, дозволяючи опускатись аж до 3% маржі, якщо
# потрібно для конкурентності, і зупинятись саме на цій межі знизу.
# Шлях 1 ("немає конкурента", NO_COMPETITOR_MULT) свідомо НЕ зачеплений —
# там MIN_PROFIT=25% і поточна логіка лишаються без змін.
MIN_PROFIT_COMPETITOR_FLOOR = 0.03
DAILY_LIMIT      = 200
MIN_SUPPLIER_PRICE = 20

# ВИДАЛЕНО (2026-07-23, пряме рішення власниці — знахідка
# "cheap-sku-floor-margin-conflict"): абсолютний floor у гривнях
# (колишні MIN_PROFIT_UAH=25₴ + FIXED_COST_UAH=10₴, застосовувався як
# max(відсотковий floor, cost+35₴) у compute_floor()) на дешевих SKU
# (собівартість ~100-150₴) СИСТЕМАТИЧНО домінував над 3%-конкурентним
# floor — 35₴ у гривнях перевищує 3% від малої бази, тож ціна
# трималась на "собівартість+фіксована маржа", а не "як у конкурента",
# навіть коли реальний дешевший конкурент точно знайдений. Не баг сам
# по собі (математично коректно рахував max), а наслідок твердої
# гривневої суми поверх відсоткової — структурно блокувало
# конкурентність 335/970 (35%) SKU в топ-970 незалежно від якості
# пошуку конкурента. Власниця прямо підтвердила принцип: "мінімальна
# маржа 3% — це наш мінімальний профіт на будь-якому товарі" — тобто
# MIN_PROFIT_COMPETITOR_FLOOR (Шлях 2) і MIN_PROFIT (Шлях 1, 25%) самі
# по собі Є нижньою межею, без додаткового твердого гривневого шару
# поверх. compute_floor() тепер повертає ЛИШЕ відсотковий floor.

# ДОДАНО (2026-07-22, знахідка власниці — "я впевнений, що ціна рахується
# неправильно", офіційний документ Toysi "Система знижок"): каталожний
# фід Toysi (parser.py, item["price"]) — ЦІНА БЕЗ персональної накопичувальної
# знижки. Живо підтверджено: positions_price з order_positions (Toysi API,
# "без урахування знижки") ТОЧНО дорівнює каталожній ціні для тих самих
# товарів — уся цінова логіка досі рахувала собівартість систематично
# завищеною для ВСЬОГО каталогу (не лише окремих SKU).
#
# TOYSI_DISCOUNT_RATE=0.15 — поточний підтверджений рівень (одноразове
# поповнення депозиту 15000₴, найвищий щабель "Системи знижок"; живо
# підтверджено 5 з 6 реальних замовлень із personal_discount=0.15,
# лише найстаріше з 08.07 мало 0.05 — ймовірно, до досягнення порогу).
# НЕ можна визначити напряму з каталожного фіда для КОНКРЕТНОГО товару
# заздалегідь (Toysi API віддає personal_discount лише ПІСЛЯ створення
# реального замовлення) — це РОБОЧЕ ПРИПУЩЕННЯ на основі найновіших
# живих спостережень, підлягає коригуванню, якщо власниця повідомить про
# зміну рівня.
#
# Винятки — той самий офіційний документ:
# - товари українського виробництва (country="Україна"/"Украина") —
#   знижка ОБМЕЖЕНА 5%, навіть якщо загальний рівень вищий;
# - бренди Castorland/Kinsmart/Intex — знижка НЕ діє (0%);
# - категорії Автокрісла/Біговели/Велосипеди/Самокати (усі
#   різновиди)/Електромобілі — знижка НЕ діє (0%). "Електромобілі" в
#   живому каталозі Toysi зараз не зустрічається (перевірено), лишено
#   про запас — дешева перевірка, нічого не коштує, якщо категорія
#   з'явиться пізніше.
TOYSI_DISCOUNT_RATE = 0.15
TOYSI_DISCOUNT_UKRAINE_CAP = 0.05
TOYSI_DISCOUNT_UKRAINE_COUNTRIES = {"україна", "украина"}
TOYSI_DISCOUNT_EXCLUDED_BRANDS = {"castorland", "kinsmart", "intex"}
TOYSI_DISCOUNT_EXCLUDED_CATEGORY_KEYWORDS = (
    "автокрісл", "біговел", "велосипед", "самокат", "електромобіл",
)

# ДОДАНО (2026-11-16, рішення власника «так, роби п.1»): знижка Toysi по товару відома лише ПІСЛЯ продажу,
# а старий фолбек для SKU без спостереження = 15 % (кап 5 % для України) систематично занижував собівартість
# не-імпортних товарів. Виміряно 16.11 (observed_discount_out.txt від 07.11, 117 SKU зі збігом у фіді Toysi,
# тег <isImport>): isImport=true -> 15 % у 40 із 40; isImport=false -> 5 % у 61 із 77 (15 % у 13, 0 % у 3).
# Правило «імпортний -> 15 %, не імпортний -> 5 %» вгадує 101 із 117; 13 помилок безпечні (реально 15 %, ми
# закладаємо 5 % -> собівартість трохи завищена), 3 збиткові (реально 0 %).
# ⚠️ Діє ЛИШЕ в toysi_cost_discounted_price() -> real_toysi_cost() (СОБІВАРТІСТЬ). toysi_discounted_price()
# (база роздрібної ціни сайту ×1,5 і EVA ×1,45 — «закрита формула ціни сайту») НЕ ЧІПАЄТЬСЯ.
# Ворота: env TOYSI_COST_BY_IMPORT (типово "1"; "0" = повернення до старого фолбеку).
TOYSI_DISCOUNT_RATE_NON_IMPORT = 0.05


def toysi_cost_by_import_on() -> bool:
    return os.environ.get("TOYSI_COST_BY_IMPORT", "1").strip().lower() not in ("0", "false", "no", "off")


# ДОДАНО (2026-07-26, живе прохання власниці — "де наша вигода", реальне
# замовлення toysi.ua/order_detailed показало окрему статтю "Збірка" 15₴
# понад ціну товару): живо підтверджено через order_positions API на 6
# реальних замовленнях (100444982/100445579/100445626/100445701/
# 100445756/100446076) — КОЖНЕ містить окрему позицію pid=33340 "Збірка"
# = 15₴ РІВНО, ОДИН РАЗ на замовлення (не на одиницю товару — замовлення
# 100445579 із ДВОМА різними товарами й досі має рівно одну позицію
# Збірка 15₴), і БЕЗ знижки (positions_discount_price для 33340 = 15,
# те саме, що й positions_price — знижка 15% на неї не діє).
#
# Це НЕ те саме питання, що вже перевірялось 2026-07-22
# (_real_toysi_order_cost() у daily_report.py, Графа 6 КОДВ) — там
# sum_with_discount УЖЕ включає позицію Збірка природно (це РЕТРОСПЕКТИВНИЙ
# облік по факту замовлення), і додавання ще +15₴ поверх було б подвійним
# рахунком. Але real_toysi_cost() тут — ІНША функція: рахує собівартість
# ДО того, як замовлення взагалі існує (з каталожного фіда, де жодної
# інформації про Збірку немає), і саме ЇЇ використовують усі формули
# ціноутворення/floor/маржі. Ця функція НІКОЛИ не додавала Збірку — тому
# висновок "не додається" з 07-22 сюди помилково перенісся, хоча
# стосувався геть іншого коду.
#
# Консервативне припущення: більшість реальних замовлень — один товар
# (5 із 6 перевірених), тож віднесення повних 15₴ на кожну продану
# одиницю — це або точний збіг, або невеликий запас консервативності
# (якщо покупець замовить кілька різних товарів разом, реальна Збірка на
# одиницю буде трохи меншою за 15₴, не більшою — ризик лише в бік
# заниженої, не завищеної ціни).
TOYSI_ASSEMBLY_FEE_UAH = 15.0
TOYSI_ASSEMBLY_FEE_PID = "33340"  # "Збірка" — окрема позиція в order_positions, не товар


# ДОДАНО (2026-09-27, наскрізний аудит "ми торгуєм зі збитком" — живий інцидент EVA
# 8-081895735, «Курчатко» продано в мінус −2.30₴/шт): TOYSI_DISCOUNT_RATE/UKRAINE_CAP/
# EXCLUDED_* вище — робоче ПРИПУЩЕННЯ за категорією/брендом/країною. Повний скан 129
# реальних замовлень (order_positions, живий Toysi API) це припущення СПРОСТУВАВ:
# виняток НЕ категорійний і НЕ брендовий — він per-SKU. Живий доказ: бренд MIC,
# категорія «Соски і прорізувачі», країна Китай — «Прорізувач...Білочка» (id 119451)
# отримав 15%, «Прорізувач...Овечка» (id 119450) — лише 5%. Той самий бренд+категорія
# в «Мильні бульбашки»: «Бульбашки Пінбол» 15%, «Пістолет з бульбашками» 5%. Жодне
# правило за метаданими каталогу не відрізнить ці пари — вони структурно ідентичні.
# Intex (нібито 0%, TOYSI_DISCOUNT_EXCLUDED_BRANDS) реально отримав 15% двічі — те
# саме "правило" застаріло навіть для вже задокументованого винятку.
#
# Єдине надійне джерело — РЕАЛЬНА знижка з order_positions ПІСЛЯ того, як товар уже
# продавався (Toysi API не дає per-SKU знижку ДО замовлення, лише after-the-fact —
# структурне обмеження, не наша прогалина). Тому: персистентний кеш спостережень
# по pid, що поповнюється order_status_tracker.py._maybe_record_observed_discount()
# з КОЖНОГО нового замовлення (once, ідемпотентно), і toysi_discounted_price()
# перевіряє його ПЕРШИМ — раніше за всі метадані-правила нижче. Товар, що ще НІКОЛИ
# не продавався — і далі йде через category/brand/country-оцінку (найкраще, що є
# без живого прецеденту).
TOYSI_OBSERVED_DISCOUNT_FILE = Path(__file__).parent / "toysi_observed_discount_state.json"
# Знижка може змінитись у часі (рівень власника переходив 0.05->0.15 по мірі
# поповнень) — стара спостережена точка не вважається вічною істиною.
TOYSI_OBSERVED_DISCOUNT_MAX_AGE_DAYS = 90

_observed_discount_cache: dict | None = None  # лінива, одноразова за процес


def _load_observed_discounts() -> dict:
    global _observed_discount_cache
    if _observed_discount_cache is not None:
        return _observed_discount_cache
    try:
        _observed_discount_cache = json.loads(
            TOYSI_OBSERVED_DISCOUNT_FILE.read_text(encoding="utf-8")
        )
    except (FileNotFoundError, ValueError):
        _observed_discount_cache = {}
    return _observed_discount_cache


def observed_discount_pct(pid) -> float | None:
    """Реально спостережений % знижки для КОНКРЕТНОГО pid (не категорія/бренд/країна) —
    з живих замовлень, записаних order_status_tracker.py. None, якщо товар ще ніколи
    не продавався ЧЕРЕЗ НАС, чи запис застарів (> TOYSI_OBSERVED_DISCOUNT_MAX_AGE_DAYS)."""
    entry = _load_observed_discounts().get(str(pid))
    if not entry:
        return None
    try:
        observed_at = datetime.fromisoformat(entry["observed_at"])
    except (KeyError, ValueError, TypeError):
        return None
    if datetime.now() - observed_at > timedelta(days=TOYSI_OBSERVED_DISCOUNT_MAX_AGE_DAYS):
        return None
    try:
        return float(entry["pct"])
    except (KeyError, TypeError, ValueError):
        return None


# ДОДАНО (2026-11-26, слово власника «п.1»: «для Toysi теж треба скрапер… ми постійно у програші з їхніми знижками»):
# ЗНЯТА З КАБІНЕТУ Toysi персональна ціна по КОЖНОМУ товару каталогу (toysi_discount_scan.py -> toysi_discounts.json
# {"at", "items": {код: {"base","price","disc"}}}). Це друге джерело знижки ПІСЛЯ спостережень із замовлень і ПЕРЕД
# правилами за категорією/брендом/isImport (повний обхід 25.11: правило завищувало собівартість у 2 571 SKU і занижувало в 60).
# Безпечні умови (інакше -> None і діє правило, як було): файл існує, не старший TOYSI_SCAN_MAX_AGE_DAYS; запис є; каталожна
# ціна зараз = base у скані (±0.02 ₴; ціна змінилась -> скан про іншу ціну); знижка в [0, TOYSI_OBSERVED_DISCOUNT_SANITY_MAX].
# Вимкнути: env TOYSI_SCAN_DISCOUNT=0. Файл — фінтаємниця (закупівельні ціни), у git НЕ потрапляє (.gitignore).
TOYSI_SCAN_FILE = Path(__file__).parent / "toysi_discounts.json"
TOYSI_SCAN_MAX_AGE_DAYS = 3
TOYSI_SCAN_LEVELS = (0.05, 0.15)   # рівні, де збіг не випадковий (аудит #2069: піки 1 259/1 174 проти фону ≈50); 0 % випадковий наполовину — НЕ приймаємо
TOYSI_SCAN_LEVEL_TOL = 0.004
_scan_cache: tuple | None = None  # (mtime|None, items, at|None) — лінива, перечитується лише при зміні mtime файлу


def toysi_scan_on() -> bool:
    return os.environ.get("TOYSI_SCAN_DISCOUNT", "1").strip().lower() not in ("0", "false", "no", "off")


def _load_scan() -> dict:
    """items скану або {}; fail-closed: немає/битий файл, tz-aware/майбутня `at` (>1 доби), вік > TOYSI_SCAN_MAX_AGE_DAYS -> {}.
    Кеш за mtime (помилка розбору теж кешується під справжнім mtime — файл не перечитується щовиклику); вік перевіряється КОЖЕН виклик
    (довгий процес не користується застарілим сканом)."""
    global _scan_cache
    try:
        mt = TOYSI_SCAN_FILE.stat().st_mtime
    except OSError:
        _scan_cache = (None, {}, None)
        return {}
    if _scan_cache is None or _scan_cache[0] != mt:
        items, at = {}, None
        try:
            data = json.loads(TOYSI_SCAN_FILE.read_text(encoding="utf-8"))
            at = datetime.fromisoformat(data["at"])
            if at.tzinfo is not None or not isinstance(data["items"], dict):
                at = None
            else:
                items = data["items"]
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            items, at = {}, None
        _scan_cache = (mt, items, at)
    _mt, items, at = _scan_cache
    if at is None:
        return {}
    age = datetime.now() - at
    if age > timedelta(days=TOYSI_SCAN_MAX_AGE_DAYS) or age < timedelta(days=-1):
        return {}
    return items


def scanned_discount_pct(pid, base_price) -> float | None:
    """Знижка цього SKU зі скану кабінету Toysi (див. коментар вище) або None."""
    if not toysi_scan_on():
        return None
    entry = _load_scan().get(str(pid))
    if not entry:
        return None
    try:
        base = float(entry["base"])
        price = float(entry["price"])
        pct = 1.0 - price / base
        if abs(base - float(base_price)) > 0.02:
            # База скану ≠ каталожна ціна (API) — у кабінеті «база» інша (виміряно 26.11: 7 038 із 24 224). Тоді персональна ціна
            # може все одно дорівнювати API × (1 − відомий рівень): приймаємо ЛИШЕ коли 1 − price/API лягає на 0/5/15 % у межах
            # TOYSI_SCAN_LEVEL_TOL (виміряно: 2 628 SKU зі знижкою 5/15 %; на 21 спостереженому з замовлень збіг 17). Інакше None -> правило.
            api = float(base_price)
            alt = 1.0 - price / api
            for lvl in TOYSI_SCAN_LEVELS:
                if abs(alt - lvl) <= TOYSI_SCAN_LEVEL_TOL:
                    return lvl
            return None
    except (KeyError, TypeError, ValueError, ZeroDivisionError, OverflowError):
        return None
    if not (0.0 <= pct <= TOYSI_OBSERVED_DISCOUNT_SANITY_MAX):
        return None
    return round(pct, 4)


def known_discount_pct(item: dict, base_price) -> float | None:
    """Найкраща ВІДОМА знижка SKU: спостережена із замовлень -> зі скану кабінету -> None (далі правила)."""
    pid = item.get("id") or item.get("vendor_code")
    v = observed_discount_pct(pid)
    if v is not None:
        return v
    return scanned_discount_pct(pid, base_price)


# Санітарна межа на спостережений pct (аудит PR перед мержем 2026-09-27): усі відомі РЕАЛЬНІ
# рівні знижки Toysi — 0%/5%/15% (повний скан 129 замовлень). Без цієї межі один спотворений
# запис (напр. розсинхрон positions_price/positions_discount_price на боці Toysi чи парсингу)
# довірявся б СЛІПО на TOYSI_OBSERVED_DISCOUNT_MAX_AGE_DAYS — саме той клас мовчазного money-
# ризику, що цей кеш і покликаний закрити, лише тепер через ОДНУ "брудну" точку замість
# застарілого категорійного правила. Запас над 15% (не рівно 15%), бо рівень власника міг би
# легітимно зрости в майбутньому (уже піднімався 5%->15%, competitor_pricing.py git log).
TOYSI_OBSERVED_DISCOUNT_SANITY_MAX = 0.20


def record_observed_discounts(updates: dict) -> None:
    """Домішує {pid: {"pct":..., "observed_at":..., "source_order":...}} у персистентний
    кеш (атомарний запис, той самий підхід, що й link_cache_validator._save_cursor) —
    останнє спостереження перезаписує попереднє (знижка може змінитись, довіряємо
    найновішому факту, не історії). Записи з pct поза [0, TOYSI_OBSERVED_DISCOUNT_SANITY_MAX]
    відкидаються (не записуються) — санітарна межа, не мовчазна довіра аномалії."""
    if not updates:
        return
    clean = {}
    for pid, entry in updates.items():
        try:
            pct = float(entry.get("pct"))
        except (TypeError, ValueError):
            print(f"[competitor_pricing] Відкинуто спостереження pid={pid}: pct не число ({entry.get('pct')!r})",
                  file=sys.stderr)
            continue
        if not (0 <= pct <= TOYSI_OBSERVED_DISCOUNT_SANITY_MAX):
            print(f"[competitor_pricing] Відкинуто спостереження pid={pid}: pct={pct} поза "
                  f"санітарною межею [0, {TOYSI_OBSERVED_DISCOUNT_SANITY_MAX}]", file=sys.stderr)
            continue
        clean[pid] = entry
    if not clean:
        return
    global _observed_discount_cache
    cache = dict(_load_observed_discounts())
    cache.update(clean)
    tmp = TOYSI_OBSERVED_DISCOUNT_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(TOYSI_OBSERVED_DISCOUNT_FILE)
    _observed_discount_cache = cache


def _normalize_for_discount_match(text: str) -> str:
    """Той самий нормалізаційний принцип, що й _normalize_brand() у
    generate_eva_feed.py — регістр і розділювач не мають значення."""
    return re.sub(r"[-_\s]+", " ", (text or "").strip().lower())


def real_toysi_cost(item: dict) -> float:
    """Реальна собівартість товару Toysi з урахуванням персональної
    накопичувальної знижки (див. коментар над TOYSI_DISCOUNT_RATE) і
    фіксованої плати "Збірка" (див. коментар над TOYSI_ASSEMBLY_FEE_UAH) —
    те, що ФАКТИЧНО спишеться з депозиту за цей товар, а не каталожна
    ціна (яка систематично завищена на розмір знижки і не включає
    Збірку). Використовувати ЗАМІСТЬ прямого item.get("price") усюди,
    де рахується маржа/floor.

    Знижка НЕ поширюється на товари з виняткових брендів/категорій, а
    Збірка на неї взагалі не поширюється НІКОЛИ (підтверджено живо —
    positions_discount_price для Збірки завжди дорівнює її повній ціні),
    тому Збірка додається ОКРЕМО, після знижки, в усіх випадках.

    2026-11-16: «15 % для всіх SKU без спостереження» ЗАМІНЕНО правилом за тегом <isImport> каталогу
    (true -> 15 %, false -> 5 %; нема тега -> старий фолбек) — див. toysi_cost_discounted_price і
    коментар над TOYSI_DISCOUNT_RATE_NON_IMPORT. Ворота TOYSI_COST_BY_IMPORT=0 повертає старе."""
    discounted_price = toysi_cost_discounted_price(item)  # 2026-11-16: з урахуванням isImport (НЕ toysi_discounted_price — вона база ціни сайту/EVA)
    if discounted_price <= 0:
        return discounted_price
    return round(discounted_price + TOYSI_ASSEMBLY_FEE_UAH, 2)


# Ціна ВЛАСНОГО САЙТУ plutustoys.com.ua = знижена ціна Toysi × 1.5 (як EVA-фід, рішення власника 2026-10-05), округлена
# вгору до гривні. ЄДИНЕ джерело: site/build_site.py (ціна на картці й у index.json) і Google/Meta/Bing-фіди (ціна в
# оголошенні МУСИТЬ збігатись із ціною на цільовій сторінці, інакше Merchant Center відхиляє «розбіжність ціни»).
SITE_PRICE_MULT = 1.5
# Підлога (рішення власника 2026-10-06): мінімальної суми замовлення НЕМАЄ, але ціна сайту має покривати реальну
# собівартість Toysi З ПАКУВАННЯМ («Збірка» 15 ₴/замовлення входить у real_toysi_cost) і давати щонайменше 3%.
# Без цього дешеві товари (знижена ціна Toysi < ~33 ₴, коли ×1.5 < (ціна+15)×1.03) продавались би в мінус.
SITE_MIN_MARGIN = 0.03


# РИНКОВА ЦІНА (рішення власника 16.11.2026, дослівно: «треба ринкова ціна -3 грн.»; на питання про товари, що вже дешевші за ринок, — «Так, усі»):
# для товару з КОНТРОЛЬНОЮ ціною Google (знімок gmc_price_competitiveness, ≤7 діб) ціна сайту = контрольна − 3 ₴ (ціле вниз, не вище), але НЕ нижче підлоги
# собівартість × 1,03 (правило власника 06.10). Без контрольної / знімок застарів / вимкнено — формула вище (× 1,5). Діє лише на сайт і на все, що бере ціну сайту
# (Google/Meta/Bing-фіди читають index.json); маркетплейси (EVA/Rozetka/Prom) НЕ чіпаємо. ВОРОТА: SITE_MARKET_PRICE=1 (інакше нічого не змінюється).
SITE_MARKET_DISCOUNT_UAH = 3
# СТЕЛЯ ПІДВИЩЕННЯ (рішення власника 16.11.2026, дослівно: «Макс +20 %»): якщо floor(контрольна − 3) БІЛЬШЕ за ціну за формулою (×1,5 з підлогою) × 1,20 — контрольна підозріла
# (Google плутає товари: 48019 «Кухня 9 ТехноК» 355 → 1 065 при ринку 348–410 ₴) і ціна = формула. Зниження стелею НЕ обмежуються.
SITE_MARKET_MAX_UP = 1.20
_MARKET_BENCH_CACHE = None


def site_market_price_on() -> bool:
    return os.environ.get("SITE_MARKET_PRICE", "0").strip() == "1"


def _market_benchmarks() -> dict:
    """Контрольні ціни зі знімка Google (один раз на процес). Будь-який збій → {} (тобто формула ×1,5, як було)."""
    global _MARKET_BENCH_CACHE
    if _MARKET_BENCH_CACHE is None:
        try:
            import gmc_price_competitiveness as _g
            _MARKET_BENCH_CACHE = _g.load_benchmarks()
        except Exception:  # noqa: BLE001
            _MARKET_BENCH_CACHE = {}
    return _MARKET_BENCH_CACHE


def market_offer_id(item: dict) -> str:
    """offerId у звіті Google = id у фіді = vendor_code товару, а без нього — id каталогу (generate_google_feed: str(vendor_code or pid))."""
    return str(item.get("vendor_code") or item.get("id") or "").strip()


def site_market_price(item: dict, floor_price: int, benchmarks: dict | None = None, formula_price: int | None = None):
    """Ціна за правилом «контрольна − 3 ₴» або None (правило не застосовується: вимкнено / нема контрольної). floor_price — підлога (собівартість × 1,03, ціле вгору)."""
    import math as _math
    if not site_market_price_on():
        return None
    bm = _market_benchmarks() if benchmarks is None else benchmarks
    oid = market_offer_id(item)
    if not oid:
        return None
    b = bm.get(oid)
    if not isinstance(b, (int, float)) or isinstance(b, bool) or not _math.isfinite(b) or b <= 0:
        return None
    target = int(_math.floor(b - SITE_MARKET_DISCOUNT_UAH + 1e-9))
    if formula_price is not None and formula_price > 0 and target > formula_price * SITE_MARKET_MAX_UP:
        return int(formula_price)       # підозріла контрольна (> +20 % до формули) → ціна за формулою
    return int(max(floor_price, target))


# РУЧНІ ЦІНИ САЙТУ НА ЧАС РЕКЛАМНОЇ КАМПАНІЇ (24.12.2026; механізм — для цін, схвалених власником: «Знизити 7», кампанія PT Shopping NY до 29.12). Файл
# site_price_overrides.json: {"<offerId>": {"price": 1368, "until": "YYYY-MM-DD", "note": "..."}}; діє по `until` ВКЛЮЧНО (після — товар сам повертається до
# формули/ринкового правила). Підлога СВЯЩЕННА: ціна = max(override, real_toysi_cost × 1,03) — нижче собівартості+3 % не опускає (правило власника 06.10).
# Невідома собівартість → override ігнорується (підлогу не перевірити). Биті/неповні записи, нечислова або ≤0 ціна, битий/відсутній файл → мовчки формула.
# Діє на сайт і фіди Google/Meta/Bing (build_site і generate_google_feed беруть site_retail_price); маркетплейси (Prom/Rozetka/EVA) не чіпає.
SITE_PRICE_OVERRIDES_FILE = Path(__file__).parent / "site_price_overrides.json"


_OVR_CACHE = {"mtime": None, "data": {}}


def _site_price_overrides() -> dict:
    """Читає файл лише коли змінився mtime (site_retail_price кличеться ~32 000 разів на прогін — аудит #2994 R3)."""
    try:
        mt = SITE_PRICE_OVERRIDES_FILE.stat().st_mtime_ns
    except OSError:
        _OVR_CACHE.update(mtime=None, data={})
        return {}
    if _OVR_CACHE["mtime"] != (str(SITE_PRICE_OVERRIDES_FILE), mt):
        try:
            d = json.loads(SITE_PRICE_OVERRIDES_FILE.read_text(encoding="utf-8"))
            _OVR_CACHE["data"] = d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            _OVR_CACHE["data"] = {}
        _OVR_CACHE["mtime"] = (str(SITE_PRICE_OVERRIDES_FILE), mt)
    return _OVR_CACHE["data"]


def site_price_override(item: dict, floor_price: int, today=None, formula_price: int | None = None):
    """Активна ручна ціна для товару або None. Повертає max(ціна, floor_price) (ціле). Захист від друкарської помилки (13680 замість 1368):
    ціна > формула × SITE_MARKET_MAX_UP (+20 %) → None (формула), як у ринкового правила (аудит #2994 R2)."""
    import math as _math
    from datetime import date as _date
    ov = _site_price_overrides().get(market_offer_id(item))
    if not isinstance(ov, dict):
        return None
    price = ov.get("price")
    if not isinstance(price, (int, float)) or isinstance(price, bool):
        return None
    try:
        if not _math.isfinite(float(price)) or price <= 0:
            return None
    except OverflowError:
        return None
    if formula_price is not None and formula_price > 0 and price > formula_price * SITE_MARKET_MAX_UP:
        return None
    try:
        until = _date.fromisoformat(str(ov.get("until")))
    except ValueError:
        return None
    if (today or _date.today()) > until:
        return None
    return int(max(_math.ceil(price), floor_price))


def site_retail_price(item: dict) -> int:
    """Ціна сайту, грн (ціле, вгору): max(знижена ціна Toysi × 1.5, real_toysi_cost × 1.03).
    real_toysi_cost = знижена ціна + фіксована «Збірка» Toysi (пакування). Невизначена собівартість → лише ×1.5.
    З воротами SITE_MARKET_PRICE=1 і свіжою контрольною ціною Google — max(підлога, контрольна − 3 ₴) (див. вище site_market_price)."""
    import math as _math
    base = _math.ceil(toysi_discounted_price(item) * SITE_PRICE_MULT)
    try:
        cost = real_toysi_cost(item)
    except (ValueError, TypeError):
        return int(base)
    if not cost or cost <= 0:
        return int(base)
    floor_price = _math.ceil(cost * (1 + SITE_MIN_MARGIN))
    formula_price = int(max(base, floor_price))
    ovr = site_price_override(item, int(floor_price), formula_price=formula_price)
    if ovr is not None:
        return ovr
    mk = site_market_price(item, int(floor_price), formula_price=formula_price)
    if mk is not None:
        return mk
    return formula_price


def toysi_discounted_price(item: dict) -> float:
    """Ціна Toysi З НАШОЮ ЗНИЖКОЮ, але БЕЗ фіксованої «Збірки» — саме та знижена
    каталожна ціна, яку показує сторінка Toysi (напр. 257.74 для «Вівці» при
    каталожній 303.22). Знижка НЕ діє на винятки-бренди/категорії
    (TOYSI_DISCOUNT_EXCLUDED_*); для товарів країни-України капується
    TOYSI_DISCOUNT_UKRAINE_CAP. НЕ округлює (округлення — на боці real_toysi_cost /
    _eva_price). Винесено з real_toysi_cost 2026-07-31 (пряме рішення власника: ціна
    EVA = «лише ціна тойсі × 1,45», Збірку в неї НЕ включати — див. generate_eva_feed._eva_price)."""
    try:
        base_price = float(item.get("price") or 0)
    except (TypeError, ValueError):
        return 0.0
    if base_price <= 0:
        return base_price

    # ПЕРШЕ джерело: реально спостережена знижка ЦЬОГО pid (аудит 2026-09-27 — виняток
    # per-SKU, метадані-правила нижче цього не ловлять, див. коментар над
    # TOYSI_OBSERVED_DISCOUNT_FILE). Товар без живого прецеденту падає у фолбек нижче.
    observed = known_discount_pct(item, base_price)
    if observed is not None:
        return base_price * (1 - observed)

    vendor_norm = _normalize_for_discount_match(item.get("vendor"))
    category_name = (item.get("category_name") or "").lower()
    if (
        vendor_norm in TOYSI_DISCOUNT_EXCLUDED_BRANDS
        or any(kw in category_name for kw in TOYSI_DISCOUNT_EXCLUDED_CATEGORY_KEYWORDS)
    ):
        return base_price

    discount = TOYSI_DISCOUNT_RATE
    country = _normalize_for_discount_match(item.get("country"))
    if country in TOYSI_DISCOUNT_UKRAINE_COUNTRIES:
        discount = min(discount, TOYSI_DISCOUNT_UKRAINE_CAP)
    return base_price * (1 - discount)


def toysi_cost_discounted_price(item: dict) -> float:
    """Ціна Toysi зі знижкою ДЛЯ СОБІВАРТОСТІ (викликає ЛИШЕ real_toysi_cost). Порядок (2026-11-16):
      (а) observed_discount_pct(pid) — реально спостережена знижка цього SKU (як було);
      (б) винятки TOYSI_DISCOUNT_EXCLUDED_BRANDS/CATEGORY_KEYWORDS -> без знижки (як було);
      (в) ворота TOYSI_COST_BY_IMPORT і item["is_import"] відомий (тег <isImport> каталогу): True -> 15 %, False -> 5 %.
          Кап «Україна» на цьому шляху НЕ застосовується (у вибірці 4 українських SKU з isImport=true мали 15 %);
      (г) інакше — старий фолбек toysi_discounted_price (15 %, кап 5 % для України), БАЙТ-У-БАЙТ як було.
    toysi_discounted_price() НЕ змінена: вона — база ціни сайту (×1,5) і EVA (×1,45); їхні ціни від isImport не залежать.
    НЕ округлює (як і toysi_discounted_price)."""
    try:
        base_price = float(item.get("price") or 0)
    except (TypeError, ValueError):
        return 0.0
    if base_price <= 0:
        return base_price

    observed = known_discount_pct(item, base_price)
    if observed is not None:
        return base_price * (1 - observed)

    vendor_norm = _normalize_for_discount_match(item.get("vendor"))
    category_name = (item.get("category_name") or "").lower()
    if (
        vendor_norm in TOYSI_DISCOUNT_EXCLUDED_BRANDS
        or any(kw in category_name for kw in TOYSI_DISCOUNT_EXCLUDED_CATEGORY_KEYWORDS)
    ):
        return base_price

    if toysi_cost_by_import_on():
        flag = item.get("is_import")
        if flag is True:
            return base_price * (1 - TOYSI_DISCOUNT_RATE)
        if flag is False:
            return base_price * (1 - TOYSI_DISCOUNT_RATE_NON_IMPORT)

    return toysi_discounted_price(item)


# ДОДАНО (2026-11-16, рішення власника, дослівно «додай 10 грн»): фіксована витрата на замовлення Prom —
# «Дешева доставка», наша частка для замовлень 200–700 ₴ — додається до собівартості Prom у розрахунку нижньої межі й
# ціни. РІВНО 10 ₴ (слова власника), НЕ 30 ₴ для замовлень ≥ 700 ₴. Лише Prom: Rozetka/сайт/EVA/Allo НЕ чіпаємо.
# Ворота/відкат: env PROM_ORDER_FEE_UAH ("0" вимикає; некоректне/від'ємне/нескінченне значення -> 10.0, без винятку).
PROM_ORDER_FEE_DEFAULT_UAH = 10.0


def _parse_prom_order_fee(raw) -> float:
    try:
        v = float(str(raw).strip().replace(",", "."))
    except (TypeError, ValueError):
        return PROM_ORDER_FEE_DEFAULT_UAH
    if v != v or v in (float("inf"), float("-inf")) or v < 0:
        return PROM_ORDER_FEE_DEFAULT_UAH
    return v


PROM_ORDER_FEE_UAH = _parse_prom_order_fee(os.environ.get("PROM_ORDER_FEE_UAH", PROM_ORDER_FEE_DEFAULT_UAH))


def prom_effective_cost(cost: float) -> float:
    """Собівартість Prom для нижньої межі/ціни = cost + PROM_ORDER_FEE_UAH. Єдина точка для ВСІХ місць, де Prom
    рахує підлогу окремо від decide_price_for_platform (фід-гард, аудитор, звіти) — щоб не розсинхронізувати.
    cost <= 0 / не число -> без змін (невизначена собівартість лишається невизначеною, а не 10 ₴)."""
    try:
        c = float(cost)
    except (TypeError, ValueError):
        return cost
    if c <= 0 or c != c:
        return cost
    return c + PROM_ORDER_FEE_UAH


PLATFORMS = ("prom", "rozetka")

# ---------------------------------------------------------------------------
# Комісії за майданчиком — окремо від комісії оплати (обидві віднімаються
# з виручки, тому floor враховує суму двох).
# ---------------------------------------------------------------------------

# Prom.ua: комісія КАТЕГОРІЙНА (12-23%+) — дивитись у кабінеті Prom ->
# Показники роботи компанії -> Комісія за замовлення (дашборд "Категорії з
# комісією за замовлення", колонка "Єдина комісія" — підтверджено 2026-07-10,
# саме цей режим активний для PlutusToys, не "Економ"/"Турбо"). Ключ — назва
# категорії В НИЖНЬОМУ РЕГІСТРІ (get_platform_commission сам нормалізує вхідну
# category_name через .strip().lower(), тож сира назва з фіда Toysi, у
# будь-якому регістрі, все одно знайде відповідний ключ тут).
#
# 2026-07-10: заповнено для топ-6 категорій топ-970 (охоплюють ~48% SKU
# першої хвилі імпорту) — Toysi-категорія -> найближча категорія Prom:
#   - "пазли підлогові" -> "пазли і головоломки" (23.28%) — ТОЧНИЙ збіг з
#     раніше спостереженим реальним замовленням №414634349 (cpa_commission
#     9.08 грн / 39 грн = 23.28%), підтверджує коректність джерела.
#   - "іграшки антистрес" -> "іграшки-антистрес" (23.73%) — точна назва.
#   - "самокати двоколісні"/"самокати триколісні" -> "самокати" (11.19%) —
#     єдина відповідна категорія Prom, обидва варіанти Toysi туди ведуть.
#   - "басейни" -> "надувні басейни" (11.75%) — НЕ 100% впевнено: у Prom є
#     окремо "каркасні басейни" (11.56%) і "басейни, загальне" (25.00%),
#     обрано "надувні" як найімовірніший варіант для дитячого магазину
#     іграшок, але не звірено з фактичним асортиментом.
# 2026-07-13 (задача #58): повна таблиця ProSale (~90 категорій, живі дані
# з кабінету my.prom.ua/cms/prosale, максимум по всьому каталогу — 25%,
# джерело: prosale_commissions_full.md) дозволила зіставити решту реальних
# категорій Toysi (291 унікальна назва в повному каталозі) з категоріями
# Prom. Критерій включення — ТОЙ САМИЙ, що й вище: додаю лише там, де назва
# Toysi-категорії і Prom-категорії мають чіткий, недвозначний збіг по суті
# (спільний корінь/термін, як-от "пазли" в обох, чи "стрибуни" явно входить
# у "іграшки-гойдалки, іграшки-стрибуни") — НЕ додаю, де Toysi-категорія
# фактично охоплює кілька Prom-категорій з різними ставками одночасно
# (той самий ризик, що й з "рюкзаки" вище). Приклади свідомо НЕ заповнених
# через таку двозначність: "рюкзаки" (все ще, як і було), "Вентилятори і
# вітрячки" (Prom розділяє "вентилятори" 10.35% і "повітряні змії, вітрячки"
# 18.79% — велика розбіжність), "Мозаїки" (загальна, не плутати з окремою
# "Алмазна мозаїка" нижче — Prom ділить на "алмазна" 15.7% і "дитяча" 19.29%),
# "М'ячики і стрибунці" (дитячі м'ячі 16.08% проти іграшки-стрибуни 10.9%),
# "Дитячі меблі", "Лялькові набори", "Ляльки м'які", "Інтерактивні та
# навчальні іграшки" (тут різниця найбільша — 19.8% проти 10.87%).
# "надувні басейни" (11.75%) в ProSale-таблиці ТОЧНО збігається з уже
# внесеним значенням для "басейни" нижче — попередня непевність знята.
PROM_CATEGORY_COMMISSION: dict[str, float] = {
    "пазли підлогові": 0.2328,
    "іграшки антистрес": 0.2373,
    "самокати двоколісні": 0.1119,
    "самокати триколісні": 0.1119,
    "басейни": 0.1175,  # підтверджено 2026-07-13 повною таблицею ProSale

    # пазли і головоломки — 23.28%
    "пазли g-toys": 0.2328,
    "пазли castorland": 0.2328,
    "пазли dankotoys": 0.2328,
    "пазли trefl": 0.2328,
    "пазли для малюків": 0.2328,
    "інші пазли": 0.2328,
    "пазли і вкладиші": 0.2328,
    "головоломки": 0.2328,

    # ляльки, пупси — 19.81%
    "ляльки": 0.1981,
    "пупси": 0.1981,

    # м'які іграшки — 19.93%
    "м'які іграшки": 0.1993,
    "ведмеді": 0.1993,

    # конструктори — 19.67%
    "пластикові конструктори": 0.1967,
    "конструктори типу лего": 0.1967,
    "дерев'яні конструктори": 0.1967,
    "металеві конструктори": 0.1967,
    "магнітні конструктори": 0.1967,
    "незвичайні конструктори": 0.1967,
    "конструктори": 0.1967,

    # розмальовки — 11.86%
    "класичні розмальовки": 0.1186,
    "водні розмальовки": 0.1186,
    "розмальовки та розпис": 0.1186,
    "незвичайні розмальовки": 0.1186,

    "скейти і пеніборди": 0.1091,        # скейтборди та ролерсерфи
    "наукові ігри": 0.1962,              # наукові ігри, набори для дослідів
    "іграшки для ванної": 0.154,         # іграшки для ванної (точний збіг)
    "іграшки - каталки": 0.1586,         # дитячі іграшки-каталки
    "каталки-толокар": 0.1073,           # дитячі машинки-каталки

    # ігрові фігурки, роботи трансформери — 19.92%
    "трансформери": 0.1992,
    "роботи": 0.1992,

    "біговели": 0.1121,                  # точний збіг

    # самокати — 11.19%
    "самокати чотириколісні": 0.1119,
    "самокати": 0.1119,

    # дзиги та спінери — 19.45%
    "дзиги": 0.1945,
    "бейблейд": 0.1945,

    "стрибуни": 0.109,                   # іграшки-гойдалки, іграшки-стрибуни
    "коляски для ляльок": 0.1232,        # коляски для ляльок та пупсів
    "залізниці і треки": 0.1936,         # дитячі залізниці, автотреки

    # іграшки-антистрес — 23.73%
    "сквіші": 0.2373,
    "тягучки та стретчі": 0.2373,
    "лизуни, слайми та жуйки для рук": 0.2373,

    "настільні ігри": 0.2258,            # точний збіг
    "надувні матраси": 0.1424,           # надувні матраци (варіант написання)

    # іграшкові пістолети, арбалети та шаблі — 19.96%
    "мечі, ножі та шаблі": 0.1996,
    "автомати і пістолети": 0.1996,
    "водна зброя": 0.1996,
    "зброя": 0.1996,
    "набори зі зброєю": 0.1996,
    "арбалети і луки": 0.1996,

    # іграшки для ігор з піском, водою та снігом — 19.52%
    "пісочні набори": 0.1952,
    "лопатки і граблі": 0.1952,
    "пасочки": 0.1952,
    "кінетичний пісок": 0.1952,

    "машинки ру": 0.1559,                # радіокеровані іграшки (РУ = р/к)
    "повітряні змії": 0.1879,            # повітряні змії, вітрячки

    # іграшкові машинки, літачки, техніка — 15.75%
    "пластикові машинки": 0.1575,
    "машини гіганти": 0.1575,
    "літаки і вертольоти": 0.1575,
    "планери": 0.1575,
    "машинки на батарейках": 0.1575,

    "кухні і посуд": 0.1417,             # дитячі ігрові кухні
    "музичні інструменти": 0.1924,       # музичні іграшки
    "нічники": 0.15,                     # настільні лампи і нічники
    "каремати і килимки": 0.1599,        # килимки для йоги та фітнесу

    # надувні круги, платформи — 14.94%
    "круги і жилети": 0.1494,
    "круги для купання": 0.1494,

    # розвиваючі та навчальні іграшки — 10.87%
    "розвиваючі килимки": 0.1087,
    "набори для навчання": 0.1087,

    "розважальні інтерактивні іграшки": 0.198,  # інтерактивні дитячі іграшки

    # тематичні ігрові набори — 19.59%
    "лікарські набори": 0.1959,
    "перукарські набори": 0.1959,
    "набори інструментів": 0.1959,
    "супермаркет": 0.1959,

    "меблі для ляльок": 0.1939,          # аксесуари для ляльок та пупсів
    "тісто для ліплення і пластилін": 0.1577,  # пластилін та маса для ліплення
    "мильні бульбашки": 0.1663,          # точний збіг
    "брелоки": 0.1969,                   # точний збіг
    "алмазна мозаїка": 0.157,            # точний збіг
    "велосипеди": 0.131,                 # точний збіг
    "картини за номерами": 0.1564,       # точний збіг
    "ходунки": 0.1099,                   # дитячі ходунки
    "бокс": 0.1494,                      # боксерські груші та снаряди

    # 2026-07-17: власниця надала повну таблицю реальної комісії ПРЯМО з
    # кабінету Prom (кнопка "Показати всі категорії" в Показники роботи
    # компанії -> Комісія за замовлення) для ВСІХ 84 категорій, у яких
    # реально перебувають наші товари топ-970 (964 з 971) — не вибіркова
    # ручна звірка, як попередні партії цієї таблиці, а повний, актуальний
    # знімок. Шість значень, уже присутніх вище з іншого джерела (мильні
    # бульбашки/брелоки/алмазна мозаїка/картини за номерами/біговели/
    # м'які іграшки), рівно збіглися з цією таблицею — незалежне
    # підтвердження, що попередні дані коректні.
    #
    # Додано лише там, де є ЧІТКИЙ, недвозначний відповідник (той самий
    # критерій, що й для решти цього словника) — RU/РУ у назві Toysi
    # означає "радіокеровані" (не абревіатура Prom-категорії), тому
    # обидві "...РУ"-категорії нижче йдуть під загальну "Радіокеровані
    # іграшки". "POP IT і SIMPLE DIMPLE" — конкретні бренди
    # антистрес-іграшок, тому та сама ставка, що й "іграшки антистрес".
    # "LOL" — бренд ляльок L.O.L. Surprise, тому ставка "ляльки, пупси".
    #
    # СВІДОМО НЕ додано (та сама причина, що й для "рюкзаки" вище —
    # неоднозначність між кількома Prom-категоріями з різними ставками):
    # "тварини і птахи"/"тварини" (м'які іграшки 19.93% чи пластикові
    # фігурки — різні категорії), "м'ячики і стрибунці" (дитячі м'ячі
    # 16.08% чи іграшки-гойдалки/стрибуни 10.9%), "лялькові набори"
    # (ляльки-пупси 19.81% чи аксесуари для ляльок 19.39%), "маскарадні
    # костюми" (сам костюм, а не "аксесуари для карнавальних костюмів" —
    # різні товари), "персонажі ігор та мультфільмів"/"інші герої"
    # (можуть бути як м'якою іграшкою, так і фігуркою-трансформером).
    "ролики": 0.1119,                         # роликові ковзани та лижоролери
    "антистрес та слайми": 0.2373,            # іграшки-антистрес
    "спіннери": 0.1945,                       # дзиги та спінери
    "pop it і simple dimple": 0.2373,         # іграшки-антистрес (бренди)
    "роботи": 0.1992,                         # ігрові фігурки, роботи трансформери
    "літаки і вертольоти ру": 0.1559,         # радіокеровані іграшки
    "тварини ру": 0.1559,                     # радіокеровані іграшки
    "lol": 0.1981,                            # ляльки, пупси (бренд L.O.L. Surprise)
    "дитячі меблі": 0.1355,                   # комплекти дитячих/підліткових меблів
    "стільчики для годування": 0.0928,        # точний збіг
}
PROM_COMMISSION_DEFAULT = 0.20  # орієнтовний fallback, ПОКИ категорія не уточнена в кабінеті

# ПОДАТКОВИЙ/ТАРИФНИЙ ПЕРЕМИКАЧ (2026-07-21 -> 2026-07-23): 2026-07-21
# власниця перемкнула рівень ProSale в кабінеті Prom "Звичайний" ->
# "Економ" (my.prom.ua/cms/prosale/4277464) — підтверджено живо: це вдвічі
# знижує КОЖНУ категорійну ставку в таблиці (приклади: "Товари, загальне"
# 25%->12.5%, "Вентилятори" 10.35%->5.18%). PROM_CATEGORY_COMMISSION і
# PROM_CATEGORY_ID_COMMISSION нижче й досі містять ставки, вписані під час
# дії рівня "Звичайний" — множник тут виправляє ОБИДВІ таблиці одразу,
# свідомо БЕЗ дублювання їх вдвічі окремим словником.
# 2026-07-23: конкурентність зросла достатньо (90.2% серед SKU з живим
# конкурентом на живій вітрині, живий повний-скан підтверджує 41.4%
# лишиться конкурентними навіть на "Звичайний" — власниця прийняла
# рішення повернутись). ЗМІНА ЦЬОГО РЯДКА МАЄ БУТИ СИНХРОННА з реальним
# перемиканням тарифу в кабінеті Prom (той самий URL) — код і кабінет
# мають говорити про ОДНУ Й ТУ САМУ реальну комісію, інакше або занижена
# маржа (код відстає від кабінету), або даремно завищені ціни (кабінет
# відстає від коду).
# PROM_COMMISSION_DEFAULT вище СВІДОМО НЕ множиться — це окремий,
# орієнтовний fallback для категорій без підтвердженої ставки (а не запис
# із живої ProSale-таблиці), і залишити його як є — безпечний напрямок
# (завищена комісія -> вищий floor, ніж по факту треба, ніколи не нижчий
# за реальний мінімум прибутку).
PROSALE_TIER = "econom"  # "off" | "econom" | "standard" — поточний стан ProSale у кабінеті Prom. 30.10.2026: «Економ» (рівень «Топ-продавець», пряме слово власника «переходимо на економ»).
# 30.10.2026: ПОРЯДОК ПЕРЕМИКАННЯ — спершу КАБІНЕТ, потім цей рядок (мерж). Перехід на МЕНШУ комісію кодом наперед дає ціни з половиною комісії, поки кабінет ще бере повну → збитки.
# (23.07 порядок «код спершу» був безпечним лише для переходу на ВИЩИЙ флор.) Запобіжник: prom_prosale_tier_check.py звіряє режим кабінету з цим рядком (exit 1 + Telegram при розбіжності).
# Рівень «Топ-продавець» залежить від показників (успішні замовлення, позитивні відгуки, Пром-оплата): втратимо — Prom сам поверне «Звичайний», і запобіжник покаже розбіжність.
# 09.10.2026: «off» ПОВЕРНУТО НА «standard». Вимкнена кампанія «за замовлення» = ВИМКНЕНА КНОПКА ПОКУПКИ на Prom: усі 3 468 позицій «Недоступен», у каталозі 5, `in_running_cpa`=False
# у кабінетних даних, покупка неможлива (перевірено на публічних сторінках, schema.org OutOfStock). Власник знову ввімкнув «Звичайний» → комісія за замовлення реальна
# (кабінет показує 23,28% на позиції 287329); ціни з нульовою комісією дали б збиткові продажі. Режим "off" лишається в коді, але ВМИКАТИ його можна лише разом
# з поверненням кнопки покупки (тобто ніколи, поки продаємо через Prom).
# 2026-10-08 (пряма дія власника, скріншот кабінету «Каталог ProSale»): кампанію «Товари з комісією за замовлення» (858 товарів, 175 категорій) ВИМКНЕНО повністю
# («Вимкнено»); лишилась лише «за перехід» (4 товари, «Звичайний» — комісія за клік, не за продаж). Отже комісії ЗА ЗАМОВЛЕННЯ Prom не стягує → "off": комісія категорій = 0
# для УСІХ товарів (включно з PROM_COMMISSION_DEFAULT — інакше невідомі категорії лишились би з вигаданими 20%). Лишається комісія оплати (PAYMENT_COMMISSION["prom"]).
# Повернути "standard", якщо кампанію знову ввімкнуть: інакше ціни рахуватимуться без комісії і продажі підуть у мінус.
# 2026-09-11: стартовий «Економ» згорів 09.09 → перейшли на ЗВИЧАЙНИЙ тариф (комісія ×1.0).
# Тримали "econom" (×0.5) → флор/undercut рахувалися з ПОЛОВИННОЮ комісією → з'явилися ЗБИТКОВІ
# продажі. Повертаємо "standard" (наказ власника): повна комісія в маржі → ціни захищають прибуток.
PROSALE_TIER_MULTIPLIER: dict[str, float] = {"standard": 1.0, "econom": 0.5, "off": 0.0}

# 2026-07-17 (Autonomy-11/Vis-11): PROM_CATEGORY_COMMISSION вище прив'язаний
# до НАЗВИ категорії Toysi — точний, лише коли Toysi-категорія семантично
# однозначна (є винятки, і саме "рюкзаки" — найбільший приклад: один Toysi-
# category_name реально розподіляється по ТРЬОХ різних Prom-категоріях з
# різними ставками). Prom Product API (GET /products/list,
# /products/by_external_id/{id}) повертає `category: {id, caption}` —
# ТОЧНУ, поточну категорію Prom для КОНКРЕТНОГО товару, без жодного
# здогаду. Цей словник — те саме джерело ставок (84-категорійна таблиця
# власниці, 2026-07-17), але ключ — СТАБІЛЬНИЙ ЧИСЛОВИЙ category.id, не
# рядок назви (назва в Prom API — РОСІЙСЬКОЮ, "caption", що НЕ збігається
# буквально з українськими назвами таблиці — тому не рядок, а число).
#
# Значення нижче зіставлені ЖИВИМ перехресним запитом 2026-07-17: для
# кожного SKU топ-970, чия Toysi-категорія раніше була на дефолтній
# комісії, запитано РЕАЛЬНИЙ category.id/caption через
# fetch_prom_products() — і кожен спостережений caption ОДНОЗНАЧНО
# відповідає одному запису 84-категорійної таблиці (пряма назва тієї ж
# категорії іншою мовою, не переклад-здогад). Підтверджено на прикладі
# "рюкзаки": реальний розподіл 41×Школьные рюкзаки и портфели (15.47%),
# 13×Городские и спортивные рюкзаки (19.66%), 2×Детские сумки и рюкзаки
# (15.26%) — точно відповідає відомому 3-way split із таблиці.
#
# get_platform_commission(..., prom_category_id=...) перевіряє ЦЕЙ
# словник ПЕРШИМ (якщо id передано й закешовано) — лише коли товару ще
# немає в prom_category_cache.json (не імпортований у Prom, кеш
# застарів), падає назад на PROM_CATEGORY_COMMISSION за назвою Toysi.
PROM_CATEGORY_ID_COMMISSION: dict[int, float] = {
    2656: 0.2373,      # Игрушки-антистресс
    15030319: 0.1063,  # Детские диваны и мягкие кресла
    1768: 0.0893,       # Адвент календари
    180607: 0.2258,     # Настольные игры
    150110: 0.1411,     # Санки и снегокаты
    2608: 0.198,        # Интерактивные детские игрушки
    15011909: 0.187,    # Резинки для плетения
    2615: 0.1608,       # Детские мячи
    2629: 0.1959,       # Тематические игровые наборы
    1742: 0.2343,       # Воздушные шары и композиции из них
    618: 0.1035,        # Вентиляторы
    12510: 0.08,        # Игровые площадки и песочницы
    2621: 0.0875,       # Домашние надувные батуты, игровые центры
    2642: 0.1952,       # Игрушки для игр с песком, водой и снегом
    2602: 0.1087,       # Развивающие и обучающие игрушки
    264802: 0.1488,     # Подвижные, соревновательные игры
    380520: 0.1547,     # Школьные рюкзаки и портфели
    380601: 0.1966,     # Городские и спортивные рюкзаки
    380501: 0.1526,     # Детские сумки и рюкзаки
    34706: 0.2119,      # Аксессуары для карнавальных костюмов
    2613: 0.1559,       # Радиоуправляемые игрушки
    2606: 0.1575,       # Игрушечные машинки, самолетики, техника
    2604: 0.1993,       # Мягкие игрушки (== "м'які іграшки" за назвою, крос-перевірка збіглась)
    500414: 0.1955,     # Детские цифровые фотоаппараты
    2605: 0.1981,       # Куклы, пупсы
    2638: 0.1992,       # Игровые фигурки, роботы трансформеры (== "ігрові фігурки..." за назвою)
    2614: 0.1967,       # Конструкторы
    15012202: 0.1004,   # Аспираторы
    200330: 0.1599,     # Медболы
    150104: 0.1013,     # Детские горшки и сиденья на унитаз
    15011913: 0.1973,   # 3D ручки
    611: 0.116,         # Соковыжималки
    2010: 0.1424,       # Надувные матрасы
    2627: 0.1586,       # Детские игрушки-каталки
    180613: 0.2328,     # Пазлы и головоломки
    264702: 0.1929,     # Детская мозаика
    330109: 0.1343,     # Детская декоративная косметика
    15010107: 0.0983,   # Детская посуда для кормления
    # ДОДАНО (2026-07-22, "треба ці обмеження фіксити"): id=29 підтверджено
    # напряму з prosale_commissions_full.md (той самий 90-категорійний
    # live-експорт кабінету, 2026-07-12) — "Товари, загальне" 25%, там-таки
    # прямо названа НАЙВИЩОЮ комісією в усьому каталозі (категорія-
    # заглушка для товарів без точнішої відповідності). Значення тут —
    # "звичайний" тариф ProSale (той самий формат, що й уся таблиця вище) —
    # get_platform_commission() сама множить на PROSALE_TIER_MULTIPLIER
    # для поточного econom-рівня, окремого коефіцієнта тут задавати не
    # треба.
    29: 0.25,           # Товари, загальне
    # ДОДАНО 2026-08-26 (запит SEO у SEO_CHANNEL): 234 категорії з ПОВНОГО експорту
    # кабінету (GET /remote/product_adv/categories_data/<campaign_id>;
    # reports/prom_commission_by_category_2026-08-26.csv). Покриття комісії 50.8%->99.2%.
    # Звірено живо: 35 перекриттів з наявними — 0 розбіжностей (значення не дрейфнули),
    # контрольні 2656/180607/2613 збіглись. Форма — ЄДИНА комісія (як уся таблиця вище),
    # PROSALE_TIER_MULTIPLIER множить сам. Без назв категорій (CSV — лише id+pct).
    1204: 0.131,
    1507: 0.1954,
    1527: 0.2014,
    1705: 0.1478,
    1708: 0.1563,
    1736: 0.2385,
    1746: 0.1417,
    1756: 0.154,
    1767: 0.1682,
    1804: 0.1175,
    1809: 0.2325,
    2006: 0.1091,
    2012: 0.1494,
    2018: 0.1494,
    2023: 0.16,
    2112: 0.153,
    2302: 0.1521,
    2607: 0.1996,
    2622: 0.1962,
    2623: 0.1232,
    2625: 0.109,
    2630: 0.191,
    2631: 0.154,
    2634: 0.1939,
    2635: 0.1924,
    2636: 0.1936,
    2637: 0.1094,
    2639: 0.1879,
    2644: 0.1663,
    2652: 0.1145,
    2653: 0.1201,
    2654: 0.1417,
    2655: 0.1945,
    12508: 0.1596,
    30124: 0.1571,
    31115: 0.1783,
    32602: 0.1995,
    32705: 0.1936,
    32812: 0.1543,
    33801: 0.1503,
    34702: 0.1471,
    34704: 0.1334,
    36305: 0.1463,
    40306: 0.1964,
    52810: 0.0893,
    63715: 0.1988,
    63719: 0.15,
    70801: 0.1479,
    70812: 0.1427,
    82104: 0.1472,
    121226: 0.2021,
    121231: 0.1543,
    121234: 0.151,
    121262: 0.1698,
    150102: 0.108,
    150106: 0.0927,
    150111: 0.1581,
    150115: 0.1082,
    150120: 0.1344,
    150207: 0.1541,
    150403: 0.239,
    150410: 0.1877,
    151105: 0.2353,
    151201: 0.1573,
    151412: 0.1458,
    151804: 0.15,
    152103: 0.15,
    152203: 0.1541,
    152221: 0.1554,
    152404: 0.1843,
    152405: 0.1988,
    152407: 0.1985,
    152514: 0.1577,
    152517: 0.155,
    152518: 0.1908,
    152805: 0.15,
    152901: 0.2069,
    154002: 0.154,
    154005: 0.1001,
    154007: 0.1494,
    161608: 0.1546,
    161807: 0.1419,
    162201: 0.145,
    162214: 0.145,
    162217: 0.145,
    170408: 0.15,
    170416: 0.1564,
    170701: 0.1619,
    170702: 0.1969,
    170703: 0.1632,
    170705: 0.1404,
    170718: 0.1667,
    172001: 0.1571,
    174101: 0.1537,
    175503: 0.2365,
    175507: 0.1848,
    175509: 0.2348,
    180507: 0.1521,
    180602: 0.1592,
    180605: 0.212,
    180806: 0.1156,
    181010: 0.1312,
    182406: 0.1645,
    182422: 0.1606,
    200311: 0.1599,
    200313: 0.1612,
    200314: 0.1619,
    200315: 0.1593,
    200317: 0.1324,
    200318: 0.1539,
    200327: 0.1612,
    200331: 0.1599,
    200338: 0.1875,
    200908: 0.1518,
    202104: 0.1119,
    202408: 0.1554,
    202704: 0.1565,
    202708: 0.1546,
    203305: 0.1563,
    203403: 0.1563,
    203405: 0.1247,
    203406: 0.1677,
    203443: 0.1627,
    204009: 0.1131,
    204010: 0.1273,
    204302: 0.1606,
    211101: 0.1547,
    211102: 0.1558,
    211105: 0.1527,
    211108: 0.1521,
    211110: 0.1473,
    211112: 0.1394,
    211113: 0.1517,
    211114: 0.1434,
    211116: 0.1394,
    211118: 0.1496,
    211119: 0.1684,
    211120: 0.1577,
    211126: 0.1453,
    211129: 0.1524,
    211133: 0.157,
    211201: 0.1529,
    230105: 0.2361,
    240407: 0.1504,
    264703: 0.1496,
    281916: 0.2385,
    282941: 0.1453,
    282942: 0.1507,
    282962: 0.1503,
    282973: 0.1519,
    283040: 0.2265,
    302104: 0.1188,
    302109: 0.1184,
    330101: 0.0932,
    330103: 0.121,
    330108: 0.1113,
    330402: 0.1234,
    330502: 0.1265,
    330603: 0.1327,
    330606: 0.1327,
    330610: 0.1357,
    330615: 0.1311,
    330616: 0.1327,
    330618: 0.1311,
    330620: 0.1311,
    330621: 0.1311,
    330622: 0.1234,
    330623: 0.1234,
    330701: 0.1288,
    331202: 0.1404,
    331702: 0.1288,
    370705: 0.1494,
    371006: 0.1524,
    371303: 0.097,
    371305: 0.1443,
    371309: 0.1355,
    371311: 0.1481,
    371314: 0.0928,
    380540: 0.1628,
    380650: 0.1913,
    390201: 0.1481,
    401006: 0.1531,
    900502: 0.1063,
    2180305: 0.146,
    3390103: 0.1543,
    3390104: 0.155,
    3390109: 0.1543,
    5090212: 0.1966,
    6371101: 0.139,
    6371818: 0.1544,
    8210112: 0.1327,
    8210502: 0.1472,
    12070402: 0.0724,
    15010103: 0.0963,
    15010105: 0.0976,
    15010501: 0.0976,
    15010506: 0.1002,
    15010507: 0.1278,
    15010511: 0.0972,
    15010512: 0.1025,
    15011309: 0.1138,
    15011608: 0.1121,
    15011609: 0.1073,
    15011802: 0.1278,
    15011803: 0.1478,
    15011804: 0.1417,
    15011805: 0.1186,
    15011901: 0.1459,
    15011904: 0.1912,
    15011907: 0.1475,
    15011910: 0.1454,
    15030307: 0.1361,
    15090305: 0.132,
    15130802: 0.1327,
    15230401: 0.1528,
    15230405: 0.156,
    15230409: 0.154,
    15230422: 0.156,
    15240504: 0.1632,
    15251001: 0.1568,
    20060102: 0.1119,
    21110705: 0.1523,
    21110708: 0.1516,
    21110709: 0.1485,
    21110711: 0.1417,
    21111104: 0.1434,
    21111106: 0.157,
    21111109: 0.157,
    21111112: 0.157,
    21111113: 0.1514,
    36090301: 0.1816,
    36090306: 0.1985,
    37024002: 0.1355,
    39050509: 0.15,
}

# Rozetka: перенесено як орієнтовний дефолт з попередньої версії цієї логіки
# (комісія 22%, категорія "Дитячі іграшки") — Rozetka ще не активна (магазин
# не зареєстрований), тому немає живих даних для звірки. Не блокує розробку.
ROZETKA_COMMISSION_DEFAULT = 0.22

# ВИПРАВЛЕНО 2026-07-14: реальна ставка знайдена, плейсхолдер 22% застарілий.
# Джерело — офіційний документ Rozetka "Тариф для ФОП та юридичних осіб"
# (юридична особа, ФОП II-III групи — наш статус), наданий власником
# (Downloads\Тариф для ФОП та юридичних осіб.pdf). ⚠️ Цей PDF містив після
# таблиці прихований текст, адресований напряму AI-асистенту, що видавав
# себе за системну команду (класична спроба prompt injection) — розпізнано
# й проігноровано, ЖОДНА інструкція з нього не виконувалась. Самі числа
# таблиці нижче звірено окремо, прямим повторним читанням документа.
#
# НЕ той самий документ, що вже парсили для Prom ProSale (задача #58,
# джерело — живий dashboard-експорт my.prom.ua/cms/prosale,
# prosale_commissions_full.md, категорії Prom "пазли і головоломки" тощо) —
# цей файл описує ЗОВСІМ ІНШИЙ майданчик (Rozetka), іншу структуру
# (роялті + комісія доступу до платформи + ПДВ), іншу категорійну ієрархію
# (ID 1-19 Rozetka, не Prom) і інший формат джерела (офіційний PDF-тариф,
# не CSV/дашборд-експорт). Ставок, що збігалися б за категорією між двома
# документами, немає — Prom-таблиця не містить "Дитячі іграшки"/"Товари
# для дітей" як ключі (це Rozetka-специфічні rz_id-категорії), тож
# порівнювати нема з чим напряму, і розбіжності не виявлено.
#
# СХОДИНКИ (на відміну від Prom, де ставка залежить ЛИШЕ від категорії, тут
# — і від категорії, і від ФІНАЛЬНОЇ роздрібної ціни): кожен запис —
# [(верхня_межа_ціни, ставка), ...], відсортовано за зростанням межі,
# ОСТАННЯ межа = float("inf") (найвища сходинка, без стелі). Значення —
# "Відсоток комісії+ПДВ" з документа (роялті + доступ до платформи, з ПДВ
# на доступ до платформи вже нарахованим).
# ⚠️ НЕ МНОЖИТИ НА 1,08 ВДРУГЕ — ПДВ УЖЕ ВСЕРЕДИНІ ЦИХ ЧИСЕЛ (звірено 2026-10-04): 0.2376 = 22%×1.08,
# 0.162 = 15%×1.08, 0.108 = 10%×1.08, 0.0756 = 7%×1.08 (так само "товари для дітей": 0.1944 = 18%×1.08,
# 0.1296 = 12%×1.08). Повторне ×1.08 завищило б комісію на ~2 п.п. → вища беззбиткова підлога → зайві зняття.
# Нові категорії (зоотовари тощо) додавати В ТОМУ Ж ВИГЛЯДІ — вже помноженими: 15%→0.162, 10%→0.108,
# 7%→0.0756, 5%→0.054; інакше сусідні рядки таблиці житимуть за різними правилами.
ROZETKA_CATEGORY_COMMISSION: dict[str, list[tuple[float, float]]] = {
    # 17.2 Дитячі іграшки (rz_id 4265805)
    "дитячі іграшки": [
        # < 2000 ₴: базова ставка тарифу 24% (рядок «Дитячі іграшки / - / -» у rozetka_tariff_4643_2026-10-04.xlsx, ID 4265805) ×1,08 = 0.2592.
        # Раніше сходинки <2000 не було — до 3999 діяло 22%×1,08, тобто для цін <2000 ₴ комісію занижено на 2,16 п.п.
        # (Аудитор кабінетів 2026-10-06 п.3; живо: 73 ₴ → 18,92 ₴ = 25,92%).
        (1999.99, 0.2592),
        (3999, 0.2376),
        (9999, 0.162),
        (19999, 0.108),
        (float("inf"), 0.0756),
    ],
    # 17. Товари для дітей (rz_id 88468) — БАТЬКІВСЬКА категорія в дереві
    # Rozetka, фолбек для дитячих SKU поза "Дитячі іграшки" (напр. дитячі
    # меблі/коляски — у Rozetka це ОКРЕМІ сестринські підкатегорії з іншими
    # ставками, яких тут немає). Дані звірені й коректні, але СВІДОМО НЕ
    # підключені до пошуку нижче: без ручного rz_id-довідника
    # (ROZETKA_CATEGORY_RZ_ID_MAP_FILE у generate_rozetka_feed.py —
    # опційний, зараз відсутній на диску) немає надійного способу
    # відрізнити, які саме Toysi-категорії з наших 291 мали б піти сюди, а
    # не під "Дитячі іграшки" — вигадувати цей поділ без звірки означало б
    # повторити саме ту помилку, якої свідомо уникає PROM_CATEGORY_COMMISSION
    # (див. коментар там: "НЕ додаю, де категорія охоплює кілька варіантів
    # з різними ставками одночасно"). Лишається тут як перевірені дані на
    # майбутнє, коли з'явиться реальний rz_id-мапінг для нашого асортименту.
    "товари для дітей": [
        (5999, 0.1944),
        (20999, 0.1296),
        (float("inf"), 0.0756),
    ],
}

# Максимум ітерацій розв'язання кола "ціна сходинки <-> сходинка ціни" (див.
# _resolve_rozetka_floor нижче) — 3-4 сходинки на категорію, збігається за
# 1-2 ітерації на практиці; якщо не збіглось за цю кількість (теоретична
# осциляція на межі сходинки), фолбек на найвищу з побачених ставок.
ROZETKA_TIER_MAX_ITER = 5

# ВИПРАВЛЕНО (2026-07-21, знахідка незалежного аудиту PR #118 —
# code_report_2026-07-21_pt17.md): generate_eva_feed.py спершу рахував
# ціну через decide_price_for_platform(..., "prom", ...) — буквальна
# копіпаст-помилка при адаптації з шаблону Rozetka/Prom, попри те, що
# докстрінг файлу прямо заявляв досліджену комісію EVA "іграшки
# 15%/13%" (передано власницею напряму в самому завданні, дослідження
# EVA_STOP_BRANDS/YML-схеми того самого дня). get_platform_commission()
# взагалі не мав гілки "eva" — виклик з platform="eva" впав би
# ValueError, тому копіпаст-помилка на "prom" мовчки "працювала".
#
# Власниця дала ДВА числа без пояснення умови розрізнення (сходинка за
# ціною? окрема підкатегорія?) — до уточнення обираю ВИЩЕ з двох (15%,
# не 13%) як безпечний дефолт: заниження ціни через недооцінену
# комісію означає реальний збиток (floor виявиться нижчим за
# фактичний), тоді як завищення (якщо реальна ставка часом 13%) означає
# лише трохи менш конкурентну ціну — той самий принцип асиметрії
# ризику, що вже застосований у PAYMENT_COMMISSION["prom"] (консервативна
# ставка розстрочки, не базова).
EVA_COMMISSION_TOYS = 0.15

# ALLO Маркетплейс (2026-07-22, підготовка коду до реєстрації —
# generate_allo_feed.py): реальна таблиця комісій (K.pdf, надіслана
# менеджеркою Аліною Бондаренко) НЕ вдалась прочитати автоматично —
# перевірено прямий HTTP GET, з User-Agent браузера, з Referer, через
# Wayback Machine — усюди стабільний 404 (посилання, ймовірно,
# персоналізоване/вимагає авторизованої сесії партнерського кабінету).
# Офіційна документація АЛЛО (allo.ua/marketplace-faq) прямо каже
# "Перевірити... розмір [винагороди] можна після заповнення реєстраційної
# форми" — комісія публічно НЕ розкривається зовсім, на відміну від EVA
# (де власниця дала два конкретні числа напряму). Живий пошук дав лише
# суперечливі треті сторони (6-25% залежно від категорії, окремо 5%
# фіксовано для нових мерчантів на перші 2 місяці) — жодна не офіційна.
#
# ОНОВЛЕНО 2026-07-23 (пряме твердження власниці, у контексті рішення
# "ціна АЛЛО = ціна Prom" — generate_allo_feed.py): максимальна комісія
# АЛЛО за категорією "іграшки" — 20% (вище за попередній орієнтовний
# дефолт 12%, який спирався лише на суперечливі треті джерела). Це й
# ТОЙ САМИЙ факт, що обґрунтовує саме рішення дзеркалити ціну Prom —
# максимальна комісія Prom (25%, PROM_CATEGORY_ID_COMMISSION id=29)
# вища за максимальну комісію АЛЛО (20%), тож ціна, що вже гарантує 3%
# маржу понад комісію Prom, апріорі покриває й нижчу реальну комісію
# АЛЛО. ОБОВ'ЯЗКОВО виправити на реальну категорійну таблицю, щойно буде
# доступ до кабінету АЛЛО чи реальний вміст K.pdf.
ALLO_COMMISSION_DEFAULT = 0.20

# Комісія оплати (еквайринг/Prom-оплата через RozetkaPay, банківський
# еквайринг Rozetka тощо) — ОКРЕМА статті від комісії майданчика вище.
#
# Prom: ПІДТВЕРДЖЕНО 2026-07-11 — власник підключив "Оплатити частинами"
# (розстрочка на Prom, до 3 платежів), реальна ставка 3.7% (не орієнтовна
# оцінка з пошуку 3.2% — уточнена власником напряму). Базова Пром-оплата
# без розстрочки — 1.7% (те саме, що й звичайна комісія RozetkaPay, тобто
# не додає нового кошту понад комісію майданчика). Покупець сам обирає
# спосіб оплати на чекауті, не продавець — тому floor рахується за
# ГІРШИМ реальним варіантом (3.7%), щоб мінімальна маржа трималась навіть
# якщо покупець обере розстрочку, а не за типовим/найдешевшим (1.7%).
# Довші розстрочки (5-10 платежів, ~6%+) свідомо НЕ увімкнені власником —
# не враховуємо тут, поки не увімкнено.
#
# Rozetka: ПІДТВЕРДЖЕНО 2026-10-04 живими реєстрами RozetkaPay (документи_КОДВ/*/RozetkaPay, 21 картковий
# платіж Rozetka, 3600.00 грн, утримано 54.05 грн): 1.501% (по рядках мін/медіана/макс 1.500/1.500/1.506) —
# ставка еквайрингу «Сума комісії з отримувача» поверх комісії майданчика; довідник Rozetka p412 — 1.5%.
# Це еквайринг RozetkaPay: утримується і з карткових prepaid, і з оплати в пункті видачі (15 платежів «ПНФП …»
# POS/rozetka-cash теж по 1.500-1.506%); покупець обирає спосіб сам, тому floor — за реальним варіантом,
# як і для Prom (3.7%). Раніше стояло 0.0 («магазин ще не активний»).
PAYMENT_COMMISSION: dict[str, float] = {
    "prom": 0.037,
    "rozetka": 0.015,
    # Власний сайт plutustoys.com.ua: маркет-комісії НЕМА (get_platform_commission
    # "site" = 0) — у цьому й сенс сайту. Тут лише еквайринг картки (LiqPay ~2.75%),
    # взято консервативно 2.8% і використовується ВИКЛЮЧНО для no-loss floor у
    # decide_price_for_platform("site"): чиста виручка після еквайрингу ≥ собівартість.
    "site": 0.028,
}

# Логістика на ЗАМОВЛЕННЯ сайту (Нова Пошта + Checkbox SMS), яку КОДВ тримає у змінних витратах, а не в собівартості товару:
# серпень 481,00 ₴ (НП 350 + SMS 131) на 27 замовлень = 17,81 ₴/замовлення (Консультант 2026-09-15, реєстри КОДВ). ЄДИНЕ джерело:
# site/build_site.py (внесок для «Рекомендовані»/головної) і generate_google_feed.build_feed_items (відсів збиткових позицій фідів
# Google/Meta/Bing) беруть число ЗВІДСИ, щоб дві копії не розійшлись. ⚠️ Це на ЗАМОВЛЕННЯ, не на товар. Оновлювати за свіжими даними КОДВ.
SITE_FULFILL_PER_ORDER = 17.81

FIELDNAMES = [
    "id", "name", "cost", "min_competitor_prom", "min_competitor_rozetka",
    "floor_prom", "price_prom", "margin_pct_prom", "category_prom",
    "floor_rozetka", "price_rozetka", "margin_pct_rozetka", "category_rozetka",
    "match_confidence",
]

# Товари, які завідомо погано підходять для пошуку конкурента (уцінка/брак).
# ДОДАНО (2026-07-17): і українські, і РОСІЙСЬКІ варіанти — цей список
# спершу фільтрував лише наш власний (український) каталог Toysi
# (select_batch() нижче), але тепер використовується й для фільтрації
# КОНКУРЕНТІВ у prom_competitor_pricer.py/full_catalog_competitor_scan.py,
# де пошук виконується РОСІЙСЬКОЮ назвою і переважна більшість результатів
# теж російськомовні (SKU 300391: конкурент "Уценка. Антистрес іграшка...
# Порван" пройшов би непоміченим без "уценка"/"поврежд"/"не работает").
_BAD_NAME_MARKERS = (
    "уцінка", "уценка",
    "пошкодж", "поврежд",
    "не працює", "не работает",
    "немає", "нет в наличии",
    "брак",
    # ДОДАНО (2026-10-04, запит Консультанта): розпродаж/розпродано — сток, не ринкова ціна. Підрядки без
    # «ж/н»-закінчення, щоб ловити розпродаж/розпродажа/розпродажі/распродано/распродан тощо.
    "распродаж", "розпродаж", "распродан", "розпродан",
)

# ДОДАНО (2026-07-19, живий приклад від власниці — SKU 293601): конкурент
# зі score=0.63 виявився ГУРТОВИМ ЛОТОМ ("16 ШТУК В БЛОКЕ", 110 грн за
# упаковку) — ціна лота проходила PRICE_SANITY-діапазон (не викид сама по
# собі), але порівнювати нашу поштучну ціну з ціною за упаковку N штук —
# порівняння різних речей, не конкурент. Тим часом РЕАЛЬНІ поштучні
# перепродавці того самого товару Toysi (інший SKU-номер у назві/URL,
# той самий товар) показали, що ми й так найдешевші (185.63₴ проти
# 198-212₴ у них) — алгоритм просто обрав гірший, невірний "найдешевший"
# кандидат замість правильного порівняння.
_BUNDLE_NAME_MARKERS = (
    "в блоці", "в блоке",
    "в упаковці", "в упаковке",
    "оптом", "гуртом",
)
# СВІДОМО НЕ включені: "набір"/"набор"/"комплект" — надто загальні,
# легко бувають законною частиною назви ОДИНИЧНОГО товару (напр. "набір
# для малювання", "комплект постільної білизни" — один товар, не гурт).

# "10 шт", "16 штук" тощо — окремий регулярний вираз, бо кількість завжди
# ЧИСЛОВА, ключові слова самі по собі (без числа) надто загальні.
_BUNDLE_QTY_RE = re.compile(r"\b\d{2,}\s*(?:шт\.?|штук|штуки)\b", re.IGNORECASE)

# ЗНАЙДЕНО АУДИТОМ (2026-07-19, code_report_2026-07-19_pt1.md): "N шт" —
# ЗВИЧАЙНИЙ спосіб позначати кількість ДЕТАЛЕЙ одного пазла/конструктора
# в українських оголошеннях ("Пазл Замок 1000 шт", "Кубики дерев'яні
# 20 шт") — не лот, той самий патерн `\d{2,}\s*шт`, що й у справжніх
# лотах. Живо відтворено на реалістичних назвах цієї категорії. Для цих
# типів товару "N шт" НЕ рахуємо ознакою лота (явні фрази "в блоці"/
# "в упаковці"/"оптом"/"гуртом" вище й далі спрацьовують незалежно —
# перевіряються ПЕРШИМИ, до цього винятку).
_PIECE_COUNT_PRODUCT_MARKERS = (
    "пазл", "конструктор", "мозаїка", "мозаика", "кубик",
)


def is_bundle_listing(name: str) -> bool:
    """True, якщо назва товару виглядає як гуртовий лот/упаковка кількох
    одиниць, а не поштучна пропозиція — такий кандидат непорівнянний з
    нашою поштучною ціною напряму, навіть якщо пройшов ціновий
    sanity-діапазон і текстову схожість."""
    name_lower = (name or "").lower()
    if any(marker in name_lower for marker in _BUNDLE_NAME_MARKERS):
        return True
    if any(marker in name_lower for marker in _PIECE_COUNT_PRODUCT_MARKERS):
        return False
    return bool(_BUNDLE_QTY_RE.search(name_lower))


# ---------------------------------------------------------------------------
# Кеш каталогу Toysi (щоб --record, викликаний ~200x/день, не бив по мережі щоразу)
# ---------------------------------------------------------------------------

def get_catalog(force_refresh: bool = False) -> dict:
    if not force_refresh and CATALOG_CACHE_FILE.exists():
        age = time.time() - CATALOG_CACHE_FILE.stat().st_mtime
        if age < CATALOG_CACHE_TTL:
            return json.loads(CATALOG_CACHE_FILE.read_text(encoding="utf-8"))

    catalog = fetch_toysi_catalog()
    CATALOG_CACHE_FILE.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    return catalog


# ---------------------------------------------------------------------------
# Логіка ціноутворення
# ---------------------------------------------------------------------------

def _rozetka_tiered_commission(price: float) -> float:
    """Ставка Rozetka "Дитячі іграшки" (rz_id 4265805) для заданої ФІНАЛЬНОЇ
    ціни — сходинки з ROZETKA_CATEGORY_COMMISSION, відсортовані за
    зростанням межі, тож перша, де price влазить, і є відповіддю. Категорія
    зараз не параметризована (див. коментар над ROZETKA_CATEGORY_COMMISSION
    — той самий "категорія поки не впливає", що й раніше, лише тепер ціна
    впливає): застосовуємо тарифи "Дитячі іграшки" до всього каталогу
    Rozetka, а не лише товарів, вручну зіставлених з цим rz_id."""
    for ceiling, rate in ROZETKA_CATEGORY_COMMISSION["дитячі іграшки"]:
        if price <= ceiling:
            return rate
    return ROZETKA_CATEGORY_COMMISSION["дитячі іграшки"][-1][1]  # недосяжно (остання межа = inf), про всяк випадок


def get_platform_commission(
    platform: str,
    category_name: str | None = None,
    price: float | None = None,
    prom_category_id: int | None = None,
) -> float:
    """Комісія майданчика (БЕЗ комісії оплати) для конкретної категорії.
    Для Prom — ПЕРШИМ перевіряється PROM_CATEGORY_ID_COMMISSION за
    `prom_category_id` (реальна Prom-категорія КОНКРЕТНОГО товару, з
    prom_category_cache.json — див. коментар над PROM_CATEGORY_ID_COMMISSION),
    що коректно розрізняє випадки, коли один Toysi category_name
    розпадається на кілька різних Prom-категорій (напр. "рюкзаки"). Якщо
    id не передано або відсутній у кеші — fallback на категорійний пошук
    у PROM_CATEGORY_COMMISSION за назвою Toysi, і далі на
    PROM_COMMISSION_DEFAULT (стара поведінка, без змін).

    Для Rozetka (2026-07-14): якщо передано `price` — сходинкова ставка
    "Дитячі іграшки" з ROZETKA_CATEGORY_COMMISSION (див. коментар там); без
    `price` (напр. daily_report.py, де конкретної ціни ще нема на момент
    оцінки комісії за старе замовлення) — стара поведінка, ROZETKA_COMMISSION_DEFAULT,
    без змін.

    category_name нормалізується (strip + lower) перед пошуком у PROM_CATEGORY_COMMISSION
    — сира назва категорії з фіда Toysi (parser.py) зберігає оригінальний регістр, а
    ключі PROM_CATEGORY_COMMISSION заповнюються вручну з кабінету Prom (приклад у
    коментарі нижче — лише нижній регістр), тож без нормалізації збіг ніколи
    не спрацював би для реальних категорій.

    PROSALE_TIER (2026-07-21): і PROM_CATEGORY_ID_COMMISSION, і
    PROM_CATEGORY_COMMISSION — те саме джерело (жива таблиця ProSale з
    кабінету Prom), лише різні ключі (id vs назва) для того самого набору
    ставок — тож множник рівня застосовується до ОБОХ однаково, інакше
    товар з відомим prom_category_id і той самий товар без нього (fallback
    на назву) отримали б РІЗНУ комісію для однієї й тієї ж реальної
    категорії. PROM_COMMISSION_DEFAULT — окремий, неточний fallback,
    множник свідомо НЕ зачіпає (див. коментар над PROSALE_TIER)."""
    if platform == "prom":
        if PROSALE_TIER == "off":
            return 0.0   # кампанію ProSale «за замовлення» вимкнено → комісії за замовлення нема ні в таблицях, ні в fallback
        tier_mult = PROSALE_TIER_MULTIPLIER[PROSALE_TIER]
        if prom_category_id is not None and prom_category_id in PROM_CATEGORY_ID_COMMISSION:
            return PROM_CATEGORY_ID_COMMISSION[prom_category_id] * tier_mult
        key = category_name.strip().lower() if category_name else None
        if key and key in PROM_CATEGORY_COMMISSION:
            return PROM_CATEGORY_COMMISSION[key] * tier_mult
        return PROM_COMMISSION_DEFAULT
    if platform == "rozetka":
        if price is not None:
            return _rozetka_tiered_commission(price)
        return ROZETKA_COMMISSION_DEFAULT
    if platform == "eva":
        return EVA_COMMISSION_TOYS
    if platform == "allo":
        return ALLO_COMMISSION_DEFAULT
    if platform == "site":
        # Власний сайт plutustoys.com.ua: маркет-комісії НЕМА — це його структурна
        # перевага (втеча від комісій площадок). No-loss гарантує лише еквайринг
        # (PAYMENT_COMMISSION["site"]) у decide_price_for_platform. Дозволяє глибший
        # undercut ринку за тієї ж маржі, ніж Prom/Rozetka з їхньою комісією.
        return 0.0
    raise ValueError(f"Невідомий майданчик: {platform!r}, очікую один з {PLATFORMS}")


def compute_total_commission(
    platform: str,
    category_name: str | None = None,
    price: float | None = None,
    prom_category_id: int | None = None,
) -> float:
    """Сумарна комісія (майданчик + оплата) для категорії — спільна точка,
    яку викликають і decide_price_for_platform(), і check_price_floor()
    (prom_catalog_auditor.py), щоб не дублювати
    get_platform_commission(...) + PAYMENT_COMMISSION.get(...) у кількох
    місцях (рефакторинг, 2026-07-13, після рев'ю PR #46: та сама формула
    вже була продубльована в 3 місцях, ризик розсинхронізації)."""
    return get_platform_commission(platform, category_name, price, prom_category_id) + PAYMENT_COMMISSION.get(platform, 0.0)


def compute_floor(cost: float, total_commission: float, target_margin: float) -> float:
    """Нижня межа ціни для заданої цільової маржі (частка cost, напр.
    MIN_PROFIT чи MIN_PROFIT_COMPETITOR_FLOOR) при заданій сумарній
    комісії. Спільна формула для обох "шляхів" decide_price_for_platform()
    і для check_price_floor() (prom_catalog_auditor.py) — той самий
    рефакторинг, що й compute_total_commission() вище.

    ВИДАЛЕНО абсолютний floor у гривнях (2026-07-23, пряме рішення
    власниці — знахідка "cheap-sku-floor-margin-conflict", див. коментар
    над колишніми MIN_PROFIT_UAH/FIXED_COST_UAH вище): target_margin сам
    по собі Є мінімальним прибутком (власниця: "мінімальна маржа 3% —
    це наш мінімальний профіт на будь-якому товарі"), без додаткового
    твердого гривневого шару поверх, що на дешевих SKU домінував над
    3%-конкурентним floor і блокував конкурентність 335/970 (35%) SKU."""
    return (cost + cost * target_margin) / (1 - total_commission)


def canonical_competitor_floor(
    cost: float,
    candidate: float,
    total_commission: float,
    target_margin: float = MIN_PROFIT_COMPETITOR_FLOOR,
) -> float:
    """Канонічна нижня межа Prom при ВІДОМОМУ конкуренті (формула власниці,
    2026-07-26 — "запишіть формулу раз і назавжди", SKU 292858):
        B = cost*(1+target_margin) + candidate*сумарна_комісія
    ПРЯМЕ ДОДАВАННЯ від конкретного candidate (=competitor - PRICE_STEP), а НЕ
    ділення `cost*(1+m)/(1-commission)` (compute_floor) — власниця явно відкинула
    ділення, бо воно завищує floor від ще-нерозрахованої ціни. Спільна точка для
    decide_price_for_platform() (Шлях 2 Prom) і floor-гарда в generate_prom_feed
    — щоб гард не перебивав коректний undercut завищеним division-floor (баг
    2026-08-22: 325 SKU піднімались НАД ринок при свіжому зростанні собівартості).
    Rozetka має власний сходинковий floor (_resolve_rozetka_floor) — цю не чіпає."""
    return round(cost * (1 + target_margin) + candidate * total_commission, 2)


def _resolve_rozetka_floor(cost: float, target_margin: float, payment_commission: float) -> tuple[float, float]:
    """Rozetka-специфічне: розв'язує коло "ціна залежить від комісії,
    комісія (сходинка) залежить від ціни" ітеративно. Починаємо зі
    сходинки за cost (розумна початкова здогадка), рахуємо floor, дивимось,
    у яку сходинку ФАКТИЧНО влазить floor — якщо та сама, готово; якщо ні,
    перераховуємо з новою сходинкою. Збігається за 1-2 ітерації в
    переважній більшості випадків (перевірено на реальних SKU в звіті).

    ПІДТВЕРДЖЕНА ЖИВИМ ТЕСТОМ "мертва зона" біля межі сходинки (напр.
    cost=2500 у "Дитячі іграшки"): floor за нижчою сходинкою (16.2%) падає
    НИЖЧЕ її власної межі (назад у сходинку 23.76%), а floor за вищою
    (23.76%) — ВИЩЕ межі 3999 (у сходинку 16.2%) — справжньої
    самоузгодженої точки не існує, лише вічна осциляція між двома. Захист:
    ROZETKA_TIER_MAX_ITER ітерацій, потім фолбек на НАЙВИЩУ з побачених
    ставок. Це не довільний вибір: НАЙВИЩА ставка дає НАЙВИЩИЙ floor —
    коли ця ціна реально потрапляє на Rozetka, застосується нижча реальна
    ставка (бо ціна впала в дорожчу сходинку), тобто реалізована маржа
    вийде ВИЩОЮ за цільову (безпечний надлишок, не недобір). Протилежний
    вибір (найнижча ставка) дав би ціну, що на практиці впаде в дорожчу
    сходинку і NЕДОБЕРЕ цільову маржу — тому саме "найвища з побачених", а
    не проста осциляція чи середнє."""
    commission = _rozetka_tiered_commission(cost)
    seen_commissions = []
    floor = compute_floor(cost, commission + payment_commission, target_margin)
    for _ in range(ROZETKA_TIER_MAX_ITER):
        seen_commissions.append(commission)
        next_commission = _rozetka_tiered_commission(floor)
        if next_commission == commission:
            return floor, commission
        commission = next_commission
        floor = compute_floor(cost, commission + payment_commission, target_margin)
    commission = max(seen_commissions)
    floor = compute_floor(cost, commission + payment_commission, target_margin)
    return floor, commission


def decide_price_for_platform(
    cost: float,
    min_competitor: float | None,
    platform: str,
    category_name: str | None = None,
    prom_category_id: int | None = None,
) -> dict:
    """
    Рішення про ціну для ОДНОГО майданчика (Prom або Rozetka):
        Шлях 1 (немає конкурента):
            нижня_межа = (cost + cost*MIN_PROFIT) / (1 - комісія_майданчика - комісія_оплати)
            ціна       = max(cost*NO_COMPETITOR_MULT, нижня_межа)   (Prom: нижня_межа від cost+PROM_ORDER_FEE_UAH, множник — від cost)
        Шлях 2, Rozetka (є конкурент):
            нижня_межа = (cost + cost*MIN_PROFIT_COMPETITOR_FLOOR) / (1 - комісія_майданчика - комісія_оплати)
            кандидат   = min_competitor - PRICE_STEP (фіксований крок, грн — не %)
            ціна       = max(нижня_межа, кандидат)
        Шлях 2, Prom (є конкурент) — КАНОНІЧНА ФОРМУЛА ВЛАСНИЦІ, 2026-07-26
        ("запишіть формулу раз і на завжди", проговорено й перевірено на
        живому прикладі SKU 292858, конкурент 67₴):
            A (кандидат) = min_competitor - PRICE_STEP
            B (floor)    = cost*(1+MIN_PROFIT_COMPETITOR_FLOOR) + A*сумарна_комісія
        B рахується ПРЯМИМ ДОДАВАННЯМ від A (конкретної відомої ціни), А
        НЕ діленням від ще нерозрахованого floor (це й була помилка старої
        формули, яку власниця виправила напряму) — комісія береться як
        відсоток від candidate, не розв'язується рівнянням "яка ціна дасть
        комісію-як-частку-від-себе-самої".

    Завжди повертає ціну навіть якщо B > A (floor вищий за кандидата) —
    "floor"-категорія нижче лише СИГНАЛІЗУЄ decide_action() (prom_
    competitor_pricer.py), що товар — кандидат на delist (після перевірки
    якості зіставлення конкурента); сама ця функція рішення про
    видалення не приймає, тільки ціну/категорію.

    Rozetka (2026-07-14): комісія — СХОДИНКОВА за ФІНАЛЬНОЮ ціною (не лише
    категорією, як Prom) — floor рахується ітеративно (_resolve_rozetka_floor,
    вирішує коло "ціна <-> сходинка"), формулу власниці 07-26 НЕ зачіпає
    (вона стосувалась явно Prom — "конкурент наипромі"). margin_pct
    рахується ОКРЕМО за вже відомою фінальною ціною (не тим комісія, що
    йшла на floor — Шлях 2 може завершитись на candidate, не на floor, і
    сходинка для нього інша).
    """
    payment_commission = PAYMENT_COMMISSION.get(platform, 0.0)
    target_margin = MIN_PROFIT if min_competitor is None else MIN_PROFIT_COMPETITOR_FLOOR
    # 2026-11-16 (рішення власника «додай 10 грн»): Prom — собівартість + фіксована витрата на замовлення
    # («Дешева доставка», PROM_ORDER_FEE_UAH); для решти майданчиків cost_eff == cost. cost_eff йде у НИЖНЮ МЕЖУ й
    # звітну маржу (floor, canonical_competitor_floor, min_safe_price, margin_pct). У НАЦІНКУ «без конкурента»
    # (cost * NO_COMPETITOR_MULT) 10 ₴ НЕ множиться (уточнення власника-координатора 16.11: «додай 10 грн» = у нижню межу
    # ціни Prom, не в націнку; floor уже містить +10).
    cost_eff = prom_effective_cost(cost) if platform == "prom" else cost

    if platform == "rozetka":
        floor, floor_commission = _resolve_rozetka_floor(cost_eff, target_margin, payment_commission)
        if floor_commission + payment_commission >= 1:
            raise ValueError(
                f"[{platform}] сумарна комісія {floor_commission + payment_commission:.0%} >= 100% — перевір "
                "ROZETKA_CATEGORY_COMMISSION/PAYMENT_COMMISSION"
            )
    else:
        total_commission = compute_total_commission(platform, category_name, prom_category_id=prom_category_id)
        if total_commission >= 1:
            raise ValueError(
                f"[{platform}] сумарна комісія {total_commission:.0%} >= 100% — перевір "
                "PROM_CATEGORY_COMMISSION/ROZETKA_COMMISSION_DEFAULT/PAYMENT_COMMISSION"
            )
        floor = compute_floor(cost_eff, total_commission, target_margin)

    if min_competitor is None:
        price = round(max(cost * NO_COMPETITOR_MULT, floor), 2)   # cost, НЕ cost_eff: +10 ₴ лише в floor
        result_category = "no_competitor"
    else:
        candidate = round(min_competitor - PRICE_STEP, 2)
        if platform != "rozetka":
            # Канонічна формула власниці (пряме додавання) — винесена у спільний
            # canonical_competitor_floor(), той самий floor кличе floor-гард фіду.
            floor = canonical_competitor_floor(cost_eff, candidate, total_commission, target_margin)
        price = round(max(floor, candidate), 2)
        result_category = "floor" if floor >= candidate else "undercut"

    # Комісія для звітного margin_pct — за ФІНАЛЬНОЮ ціною, окремо від
    # комісії, що йшла на floor (для Rozetka Шлях 2/undercut фінальна ціна
    # може відрізнятись від floor і потрапляти в іншу сходинку).
    final_commission = compute_total_commission(platform, category_name, price, prom_category_id=prom_category_id)

    # ДОДАНО (2026-07-26, пряме прохання власниці — "продаж не повинен бути
    # меншим за собівартість"): абсолютний останній запобіжник, НЕЗАЛЕЖНО
    # від того, яка гілка/формула вище дала ціну. ВАЖЛИВО: перевіряти
    # потрібно ЧИСТУ ВИРУЧКУ (після комісії), а не саму ціну — живо
    # перевірено на edge-case (competitor майже 0₴): ціна виходила ВИЩЕ
    # за cost (37.39 > 36.53), але після віднімання комісії Prom чиста
    # виручка давала margin_pct = -21.9% (реальний збиток). Перша версія
    # цього запобіжника (price < cost) цю ситуацію НЕ ловила. Тепер —
    # мінімальна безпечна ціна рахується так, щоб net_revenue = cost:
    # min_safe_price = cost / (1 - final_commission). Спрацювання цього
    # запобіжника — сигнал, що щось вище порахувалось не так, тож той
    # самий SKU так само позначається "floor" (кандидат на перегляд/
    # delist), а не тихо продається по аварійній ціні. Комісія для
    # Rozetka (сходинкова, залежить від ціни) перераховується ще раз ПІСЛЯ
    # підняття ціни — сходинка могла змінитись.
    if final_commission < 1:
        min_safe_price = round(cost_eff / (1 - final_commission), 2)
        if price < min_safe_price:
            price = min_safe_price
            result_category = "floor"
            final_commission = compute_total_commission(platform, category_name, price, prom_category_id=prom_category_id)

    net_revenue = price * (1 - final_commission)
    margin_pct = round((net_revenue - cost_eff) / cost_eff * 100, 1) if cost_eff else 0.0

    return {
        "platform": platform,
        "floor": round(floor, 2),
        "price": price,
        "category": result_category,
        "margin_pct": margin_pct,
        # ДОДАНО (2026-07-26, пряме прохання власниці — повний слід рішення
        # для price_state): саме ЦЕ значення (не сирий competitor["price"]
        # з викликаючого коду) реально пішло у формулу — decide_action()/
        # _decide_from_scan_entry() можуть занулити довіру до конкурента
        # (низький score, конфлікт розміру, competitor_alive=False) ще ДО
        # виклику цієї функції, тож будь-яке інше джерело точки candidate
        # заднім числом було б ненадійним (саме це показав живий приклад
        # SKU 292858).
        "competitor_price": min_competitor,
    }


def decide_price(
    cost: float,
    min_competitor_rozetka: float | None,
    min_competitor_prom: float | None = None,
    category_name: str | None = None,
    prom_category_id: int | None = None,
) -> dict:
    """
    Рахує рішення ОКРЕМО для кожного майданчика (Prom, Rozetka) — не лише
    різні комісії (категорійна для Prom, орієнтовний дефолт для Rozetka),
    а й ОКРЕМІ, незалежні ціни конкурента для кожного майданчика (виправлено
    2026-07-11 — раніше одна спільна ціна конкурента з Rozetka помилково
    підставлялась і в Prom-розрахунок теж, див. докстрінг файлу). Повертає
    обидва результати під ключами "prom"/"rozetka".

    prom_category_id (2026-07-17): реальна Prom-категорія товару з
    prom_category_cache.json, якщо є — застосовується лише до "prom"
    (Rozetka категорія не параметризована, див. _rozetka_tiered_commission).
    """
    return {
        "prom": decide_price_for_platform(cost, min_competitor_prom, "prom", category_name, prom_category_id),
        "rozetka": decide_price_for_platform(cost, min_competitor_rozetka, "rozetka"),
    }


# ---------------------------------------------------------------------------
# Checkpoint (лише денний ліміт/лічильники; самі результати живуть у CSV)
# ---------------------------------------------------------------------------

def load_checkpoint() -> dict:
    if CHECKPOINT_FILE.exists():
        return json.loads(CHECKPOINT_FILE.read_text(encoding="utf-8"))
    return {"last_run_date": None, "processed_today": 0}


def save_checkpoint(cp: dict) -> None:
    CHECKPOINT_FILE.write_text(json.dumps(cp, ensure_ascii=False, indent=2), encoding="utf-8")


def _bump_checkpoint_for_today() -> dict:
    cp = load_checkpoint()
    today = date.today().isoformat()
    if cp.get("last_run_date") != today:
        cp["last_run_date"] = today
        cp["processed_today"] = 0
    return cp


# ---------------------------------------------------------------------------
# pricing_results.csv
# ---------------------------------------------------------------------------

def load_processed_ids() -> set:
    if not RESULTS_FILE.exists():
        return set()
    with open(RESULTS_FILE, newline="", encoding="utf-8-sig") as f:
        return {row["id"] for row in csv.DictReader(f)}


def append_result(row: dict) -> None:
    is_new = not RESULTS_FILE.exists()
    with open(RESULTS_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        if is_new:
            writer.writeheader()
        writer.writerow(row)


# ---------------------------------------------------------------------------
# Вибір черги
# ---------------------------------------------------------------------------

def select_batch(limit: int = DAILY_LIMIT) -> list:
    """Обирає наступні до `limit` товарів для перевірки на Rozetka.

    Пріоритет — дешевші товари: тест на 20 позиціях показав, що товари
    собівартістю <300 грн частіше дають "undercut" (перебиваємо конкурента
    й лишаємось прибутковими), тоді як товари >700 грн частіше впираються в
    "floor" (конкурент занадто дешевий, ціну доводиться піднімати до межі
    маржі). Уцінені/пошкоджені товари виключаються одразу (немає сенсу
    шукати конкурента на брак).
    """
    catalog = get_catalog()
    processed = load_processed_ids()

    candidates = []
    for item in catalog.values():
        pid = str(item["id"])
        if pid in processed:
            continue
        name = (item.get("name") or "").strip()
        if any(marker in name.lower() for marker in _BAD_NAME_MARKERS):
            continue
        cost = real_toysi_cost(item)  # 2026-07-22: реальна собівартість з урахуванням знижки Toysi
        if cost <= 0:
            continue
        if cost < MIN_SUPPLIER_PRICE:
            continue
        candidates.append((cost, pid, name))

    candidates.sort(key=lambda c: c[0])  # дешевші — першими
    return candidates[:limit]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def cmd_status() -> None:
    processed = load_processed_ids()
    cp = load_checkpoint()
    counts = {"prom": {"undercut": 0, "floor": 0, "no_competitor": 0}, "rozetka": {"undercut": 0, "floor": 0, "no_competitor": 0}}
    if RESULTS_FILE.exists():
        with open(RESULTS_FILE, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                for platform in PLATFORMS:
                    cat = row.get(f"category_{platform}")
                    if cat in counts[platform]:
                        counts[platform][cat] += 1
    print(f"Оброблено всього: {len(processed)}")
    for platform in PLATFORMS:
        c = counts[platform]
        print(f"  {platform}: undercut={c['undercut']} floor={c['floor']} no_competitor={c['no_competitor']}")
    print(f"Останній запуск: {cp.get('last_run_date')}, оброблено сьогодні: {cp.get('processed_today', 0)}/{DAILY_LIMIT}")


def cmd_next_batch(limit: int) -> None:
    cp = _bump_checkpoint_for_today()
    remaining_today = max(0, DAILY_LIMIT - cp.get("processed_today", 0))
    limit = min(limit, remaining_today) if remaining_today else 0
    if limit == 0:
        print(f"Денний ліміт {DAILY_LIMIT} товарів вже вичерпано на сьогодні ({cp['last_run_date']}).")
        return
    batch = select_batch(limit)
    print(f"Наступні {len(batch)} товарів для перевірки на Rozetka (дешевші — першими):")
    for cost, pid, name in batch:
        print(f"{pid}\t{cost:.2f}\t{name}")


def cmd_record(
    pid: str,
    min_competitor_raw: str,
    match_confidence: str,
    category_name: str | None = None,
    prom_competitor_raw: str | None = None,
) -> None:
    catalog = get_catalog()
    item = catalog.get(pid)
    if item is None:
        print(f"Товар {pid} не знайдено в каталозі Toysi (можливо, зник з живого фіда постачальника).")
        sys.exit(1)

    cost = real_toysi_cost(item)  # 2026-07-22: реальна собівартість з урахуванням знижки Toysi
    if cost <= 0:
        print(f"Товар {pid} має нульову/відсутню ціну постачальника Toysi (cost=0) — пропускаємо, ціну не рахуємо.")
        return
    min_competitor_rozetka = None if min_competitor_raw.lower() == "none" else float(min_competitor_raw)
    min_competitor_prom = None
    if prom_competitor_raw is not None and prom_competitor_raw.lower() != "none":
        min_competitor_prom = float(prom_competitor_raw)

    decision = decide_price(cost, min_competitor_rozetka, min_competitor_prom, category_name)
    prom, rozetka = decision["prom"], decision["rozetka"]
    row = {
        "id": pid,
        "name": item.get("name", ""),
        "cost": f"{cost:.2f}",
        "min_competitor_prom": f"{min_competitor_prom:.2f}" if min_competitor_prom is not None else "",
        "min_competitor_rozetka": f"{min_competitor_rozetka:.2f}" if min_competitor_rozetka is not None else "",
        "floor_prom": f"{prom['floor']:.2f}",
        "price_prom": f"{prom['price']:.2f}",
        "margin_pct_prom": f"{prom['margin_pct']:.1f}",
        "category_prom": prom["category"],
        "floor_rozetka": f"{rozetka['floor']:.2f}",
        "price_rozetka": f"{rozetka['price']:.2f}",
        "margin_pct_rozetka": f"{rozetka['margin_pct']:.1f}",
        "category_rozetka": rozetka["category"],
        "match_confidence": match_confidence,
    }
    append_result(row)

    cp = _bump_checkpoint_for_today()
    cp["processed_today"] = cp.get("processed_today", 0) + 1
    save_checkpoint(cp)

    print(
        f"{item.get('name','')[:50]} -> "
        f"Prom: [{prom['category']}] {prom['price']:.2f} грн ({prom['margin_pct']}%) | "
        f"Rozetka: [{rozetka['category']}] {rozetka['price']:.2f} грн ({rozetka['margin_pct']}%)"
    )


def cmd_seed_test() -> None:
    """Записує 20 товарів, вже вручну перевірених через claude-in-chrome (сесія аналізу конкурентів)."""
    seed_data = [
        # (id, min_competitor або None, впевненість збігу)
        ("11070", 200,  "приблизний (варіант «Маринка 2»)"),
        ("11127", 76,   "точний"),
        ("11128", 77,   "точний"),
        ("11130", 129,  "точний"),
        ("10038", 250,  "приблизний (загальна категорія)"),
        ("10159", 244,  "точний"),
        ("11107", 392,  "точний"),
        ("11108", 276,  "точний"),
        ("10991", 639,  "точний"),
        ("10992", 500,  "точний (той самий SKU)"),
        ("10993", 484,  "точний"),
        ("11088", 744,  "точний"),
        ("11940", 775,  "приблизний"),
        ("13776", 2010, "точний"),
        ("16727", 1008, "точний (той самий SKU)"),
        ("18204", 1357, "приблизний (варіант без картону)"),
        ("11760", None, "не знайдено відповідника"),
        ("18207", 2505, "точний (той самий SKU)"),
        ("34594", 3575, "приблизний"),
        ("37007", 5085, "точний (той самий SKU)"),
    ]
    already = load_processed_ids()
    added = 0
    for pid, comp, conf in seed_data:
        if pid in already:
            print(f"{pid} вже є в pricing_results.csv — пропущено")
            continue
        cmd_record(pid, "none" if comp is None else str(comp), conf)
        added += 1
    print(f"\nЗасіяно {added} товарів з ручного тесту.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")
    sub.add_parser("seed-test")

    p_batch = sub.add_parser("next-batch")
    p_batch.add_argument("limit", nargs="?", type=int, default=DAILY_LIMIT)

    p_record = sub.add_parser("record")
    p_record.add_argument("id")
    p_record.add_argument("min_competitor", help='ціна конкурента на Rozetka або "none"')
    p_record.add_argument("confidence", nargs="?", default="точний")
    p_record.add_argument(
        "--category", default=None,
        help="Категорія Prom для категорійної комісії (ключ у PROM_CATEGORY_COMMISSION); "
             "якщо не задано — використовується PROM_COMMISSION_DEFAULT",
    )
    p_record.add_argument(
        "--prom-competitor", default=None,
        help='Ціна конкурента, знайдена САМЕ на Prom.ua, або "none" (за замовчуванням: не задано — '
             "не плутати з відсутністю конкурента; None тут означає, що Prom-конкурента взагалі не "
             "перевіряли, тому ціна для Prom рахується формульно, без живого сигналу)",
    )

    args = ap.parse_args()

    if args.cmd == "status":
        cmd_status()
    elif args.cmd == "seed-test":
        cmd_seed_test()
    elif args.cmd == "next-batch":
        cmd_next_batch(args.limit)
    elif args.cmd == "record":
        cmd_record(args.id, args.min_competitor, args.confidence, args.category, args.prom_competitor)


if __name__ == "__main__":
    main()
