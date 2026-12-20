"""
generate_google_feed.py — товарний фід для Google Merchant Center (Free
listings), за аналогією з generate_prom_feed_top.py, але ОКРЕМА логіка —
вимоги Google відрізняються від Prom (інший набір обов'язкових полів,
інша структура XML, інша ціна показу немає значення взагалі).

Мова/валюта: українська (uk) / UAH — відповідно до реального магазину
(cs4219597.prom.ua / plutustoys.com.ua), НЕ російська, як у Prom-фіді
(там name/description "російська" — вимога самого Prom, тут такої вимоги
немає).

ПОЛЯ GOOGLE MERCHANT — що вже є в даних Toysi, а що доводиться домислювати:
- id, title, description, image_link, availability — є напряму (name,
  description, pictures, stock).
- price — Я НЕ беру сировину Toysi (собівартість), а ту саму
  default_retail_price() з generate_prom_feed.py, що й реально йде на
  сайт — Google звіряє ціну фіда з ціною на сторінці товару, розбіжність
  = "Price mismatch" і немодерація.
- link — Toysi/Prom Products API НЕ віддає URL сторінки товару (перевірено
  напряму: GET /products/{id} і /products/list — жодного поля "url" немає
  в жодному з двох). Числовий id береться через internal GraphQL-пошук
  (той самий SearchListingQuery, що й prom_competitor_pricer.py), фільтруючи
  на company_id власного магазину замість виключення його.
  ВИПРАВЛЕНО 2026-07-11 (аудит, pt34): SearchListingQuery вже повертає
  поле `urlText` — реальний, транслітерований slug сторінки товару (напр.
  "konstruktor-magicheskij-mir"), а не вигаданий плейсхолдер. Перевірено
  напряму живим запитом: `/ua/p{id}-item.html` (старий плейсхолдер-підхід)
  дійсно повертає 200, але через 30x-редирект на канонічний
  `/ua/p{id}-{urlText}.html` — Google Merchant негативно ставиться саме
  до посилань з редиректом у полі link (рекомендує кінцеву, канонічну
  адресу). Тепер посилання будується одразу з `urlText`, без редиректу.
  Товар без `urlText` у відповіді (малоймовірно, але можливо) — той самий
  безпечний fallback, що й при невпевненому збігу: пропускаємо товар, а не
  вигадуємо slug.
- condition — Toysi цього поля не дає; увесь каталог дропшип, новий товар
  з коробки — жорстко "new" для всіх позицій.
- brand — vendor Toysi є ~для більшості, але непослідовно (пробіли з
  MIC/MiC вже виправлені normalize_vendor(), та частина позицій узагалі
  без vendor). Порожній vendor -> тут ставимо "PlutusToys" як
  fallback-бренд (магазин власного асортименту, не завод-виробник) —
  чесний компроміс: Google вимагає непорожній brand для частини категорій,
  а вигадувати виробника гірше, ніж підписати як бренд магазину.
- gtin/mpn — Toysi віддає <barcode>, але це РІЗНИЙ формат у різних SKU
  (іноді реальний EAN, іноді внутрішній номер постачальника) — перевіряємо
  на валідний GTIN-8/12/13/14 (лише цифри, правильна довжина) ПЕРЕД тим,
  як писати як gtin; інакше пропускаємо поле повністю (краще без gtin, ніж
  з хибним — Google блокує/ігнорує товар за завідомо невалідний код).
- google_product_category — Toysi НЕ дає жодного відповідника таксономії
  Google. Карта нижче — власний keyword-мапінг на РЕАЛЬНУ офіційну
  таксономію Google (завантажено напряму з
  google.com/basepages/producttype/taxonomy-with-ids.en-US.txt,
  2026-07-11 — не з пам'яті), фолбек — загальна "Toys & Games" (1239)
  для категорій, які жодне правило не впізнало.
"""
import json
import math
import os
import random
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

import requests

from parser import fetch_toysi_catalog
from generate_prom_feed import normalize_vendor, is_clearance_item
from forbidden_products import is_forbidden
from generate_prom_feed_top import select_top_items, SELECT_COUNT
from prom_catalog_sync import fetch_prom_products, fetch_prom_products_by_external_ids
from prom_competitor_pricer import SEARCH_DELAY
from competitor_pricing import (real_toysi_cost, load_fresh_prom_price_overrides, load_fresh_prom_competitor_prices,
                                decide_price_for_platform, compute_floor, cap_stale_prom_override, site_retail_price,
                                compute_total_commission, MIN_PROFIT_COMPETITOR_FLOOR,
                                PAYMENT_COMMISSION, SITE_FULFILL_PER_ORDER, prom_effective_cost)

from trademark_filter import is_uno_trademark_blocked
from feed_title_norm import normalize_title
from feed_brand_title import brand_for_title, with_brand
import feed_photo_size
import feed_product_size
import site_sale

OUTPUT_FILE = "feeds/google_merchant_feed.xml"
OUTPUT_FILE_RU = "feeds/google_merchant_feed_ru.xml"   # російськомовний фід (те саме з тими самими українськими посиланнями; рішення власника 14.10)

SHOP_NAME  = "PlutusToys"
SHOP_URL   = "https://plutustoys.com.ua"
FEED_LANG  = "uk"
FEED_CURRENCY = "UAH"

# Канонічний URL сторінки товару — {id}-{urlText}. id — гарантований, напряму
# з fetch_prom_products() (реальний Prom id за external_id, не пошук).
# urlText — одним детермінованим HTTP-запитом (див. resolve_own_product_links
# нижче), не з відповіді пошуку.
LINK_TEMPLATE = SHOP_URL + "/ua/p{prom_id}-{url_text}.html"   # ЗАСТАРІЛЕ (адреси Prom) — лишено лише для генерації мапи 301; фід НЕ використовує
SITE_LINK_TEMPLATE = SHOP_URL + "/product-{pid}.html"          # рідна сторінка товару на власному сайті (з 2026-10-06 фід веде сюди)

# Той самий джитер-інтервал, що вже усталений у prom_competitor_pricer.py
# для аналогічних послідовних запитів до prom.ua (SEARCH_DELAY, 0.4с) —
# build_feed_items()/resolve_own_product_links() роблять до ~970
# послідовних запитів на прогін, тож без паузи це непотрібне навантаження
# на prom.ua понад те, що вже генерує prom_competitor_pricer.py в той
# самий день.
SEARCH_JITTER_RANGE = (SEARCH_DELAY, SEARCH_DELAY * 1.5)

GTIN_VALID_LENGTHS = {8, 12, 13, 14}

# Формат Location-заголовка редиректу prom.ua: /ua/p{id}-{urlText}.html —
# захоплюємо лише urlText (частина після дефіса й до .html).
_URL_TEXT_RE = re.compile(r"/ua/p\d+-([^/]+)\.html")

REQUEST_TIMEOUT = 15

# Кеш self-match результатів (Toysi pid -> {prom_id, url_text}), спільний
# з generate_rozetka_feed.py: той файл своїх GraphQL-запитів НЕ робить,
# лише читає цей кеш (якщо він свіжий), щоб не подвоювати навантаження на
# reverse-engineered пошуковий ендпоінт Prom. Тут (Google-фід) кеш завжди
# рахується наново з живого пошуку — це "джерело правди"; Rozetka-фід —
# лише опційний, best-effort споживач.
OWN_PRODUCT_LINKS_CACHE_FILE = Path(__file__).parent / "own_product_links_cache.json"
OWN_PRODUCT_LINKS_CACHE_TTL_DAYS = 7  # slug/id товару на Prom стабільний,
                                       # тижневий кеш — розумний баланс
                                       # свіжості проти зайвих запитів

# 2026-07-17 (Autonomy-11/Vis-11): {external_id: {"category_id": int,
# "category_caption": str}} — РЕАЛЬНА Prom-категорія кожного товару, за
# тим самим патерном, що й OWN_PRODUCT_LINKS_CACHE_FILE вище. На відміну
# від self-match (окремий HTTP-запит на товар), тут ЖОДНОГО додаткового
# запиту не потрібно — prom_products_by_external_id вже містить поле
# `category: {id, caption}` для кожного товару, повернуте тим самим
# fetch_prom_products(), що й так викликається щодня для self-match/фото.
# Читає цей кеш prom_competitor_pricer.py/full_catalog_competitor_scan.py
# (через _load_prom_category_cache() у prom_competitor_pricer.py), щоб
# передати `prom_category_id` у get_platform_commission() з фолбеком на
# Toysi-based PROM_CATEGORY_COMMISSION, коли кеш відсутній/застарів.
PROM_CATEGORY_CACHE_FILE = Path(__file__).parent / "prom_category_cache.json"
PROM_CATEGORY_CACHE_TTL_DAYS = 7

# ДОДАНО (2026-07-20, аудит PR #109 — code_report_2026-07-20_pt11.md):
# fetch_prom_products() (повний список товарів кабінету, /groups/list +
# /products/list по кожній групі, БЕЗ жодного власного кешування —
# перевірено напряму в prom_catalog_sync.py) раніше викликався
# НЕЗАЛЕЖНО в КОЖНОМУ з трьох феєд-скриптів (Google/Meta/Bing) в
# ОДНОМУ прогоні update-feeds.yml — потрійне навантаження на Prom API,
# той самий клас проблеми, якого PR #109 явно уникнув для self-match
# пошуку (own_product_links_cache.json), але не поширив на цей виклик.
# TTL навмисно короткий (1 година, не 7 днів, як у кешах вище) — це
# суто внутрішньопрогонна оптимізація (кеш завжди пишеться заново на
# початку кожного окремого прогону CI), не довгостроковий кеш між
# прогонами: дані про ціну/залишок мають лишатись максимально свіжими.
PROM_PRODUCTS_CACHE_FILE = Path(__file__).parent / "prom_products_raw_cache.json"
PROM_PRODUCTS_CACHE_TTL_HOURS = 1


def save_prom_products_cache(prom_products: dict) -> None:
    try:
        PROM_PRODUCTS_CACHE_FILE.write_text(
            json.dumps(prom_products, ensure_ascii=False), encoding="utf-8"
        )
    except OSError as e:
        print(f"[Google] Не вдалось зберегти кеш товарів Prom ({e}) — не критично, "
              f"наступні скрипти в цьому прогоні просто зроблять власний live-фетч.", file=sys.stderr)


def load_prom_products_cache(ignore_ttl: bool = False, max_age_days: float | None = None) -> dict | None:
    """Читає кеш, який щойно (у цьому ж прогоні workflow) записав
    generate_google_feed.py — None (не {}), якщо кеш відсутній/застарів,
    щоб виклик-споживач міг однозначно відрізнити "кеш відсутній,
    потрібен власний live-фетч" від "кеш є, але каталог порожній".
    ignore_ttl=True — аварійне читання застарілого кешу, коли Prom API недоступний."""
    if not PROM_PRODUCTS_CACHE_FILE.exists():
        return None
    age_hours = (time.time() - PROM_PRODUCTS_CACHE_FILE.stat().st_mtime) / 3600
    if age_hours >= PROM_PRODUCTS_CACHE_TTL_HOURS and not ignore_ttl:
        return None
    if max_age_days is not None and age_hours > max_age_days * 24:
        return None
    try:
        return json.loads(PROM_PRODUCTS_CACHE_FILE.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


PROM_STALE_CACHE_MAX_AGE_DAYS = 14
PROM_FETCH_DEGRADED = False   # True, якщо цей прогін працює на застарілих/порожніх даних Prom (не «відмивати» їх у свіжий кеш)


def _notify_prom_degraded(reason: str) -> None:
    """Деградація фото = справжній збій без падіння генератора (run_feed_pipeline_vps.sh глушить код виходу `|| echo`),
    тож сигналимо ЯВНО (аудит PR #624): Telegram з тротлінгом, best-effort."""
    try:
        from telegram_notify import send_throttled_alert
        send_throttled_alert("feed_prom_degraded", f"⚠️ Фіди Google/Meta/Bing зібрані БЕЗ свіжих даних Prom: {reason}. "
                             f"Фото — з кешу/Toysi (можливі водяні знаки). Перевірити Prom API/PROM_API_KEY.")
    except Exception as e:  # noqa: BLE001
        print(f"[Feed] Telegram про деградацію не надіслано: {e}", file=sys.stderr)


def fetch_prom_products_resilient() -> dict:
    """Prom-товари лише для ЧИСТИХ фото (main_image) у фіді. Посилання й ціни фіда від Prom більше не залежать
    (рідна картка сайту), тож збій МЕРЕЖІ Prom API (ReadTimeout my.prom.ua 06.10.2026 о 07:08 валив ВЕСЬ Google-фід,
    і той лишався зі старими посиланнями) не має зупиняти публікацію: живий фетч → застарілий кеш (≤14 діб) → {}
    (фото з Toysi). Ловимо ЛИШЕ мережеві/форматні збої; 401/403 (відкликаний PROM_API_KEY) і баги коду падають гучно."""
    global PROM_FETCH_DEGRADED
    PROM_FETCH_DEGRADED = False
    reason = None
    try:
        result = fetch_prom_products()
        if isinstance(result, dict) and result:
            return result
        reason = "Prom API повернув порожній список"
    except (requests.exceptions.RequestException, ValueError, TimeoutError) as e:
        resp = getattr(e, "response", None)
        if resp is not None and getattr(resp, "status_code", None) in (401, 403):
            raise
        reason = f"{type(e).__name__}: {str(e)[:160]}"
    PROM_FETCH_DEGRADED = True
    stale = load_prom_products_cache(ignore_ttl=True, max_age_days=PROM_STALE_CACHE_MAX_AGE_DAYS)
    print(f"[Feed] Prom недоступний/порожній ({reason}) — "
          f"{'застарілий кеш товарів Prom' if stale else 'без даних Prom, фото з Toysi'}.", file=sys.stderr)
    _notify_prom_degraded(reason)
    return stale if isinstance(stale, dict) else {}


def is_valid_gtin(barcode: str) -> bool:
    """GTIN-8/12/13/14: лише цифри, дозволена довжина І правильна контрольна цифра GS1 (19.11.2026, запит SEO: раніше перевірялись лише довжина й цифри,
    тож штрихкод із хибною контрольною цифрою потрапляв би в g:gtin і Merchant Center відхиляв би позицію як «invalid GTIN»)."""
    b = (barcode or "").strip()
    if not (b.isdigit() and len(b) in GTIN_VALID_LENGTHS):
        return False
    s = sum(int(ch) * (3 if i % 2 == 0 else 1) for i, ch in enumerate(reversed(b[:-1])))
    return (10 - s % 10) % 10 == int(b[-1])


# ---------------------------------------------------------------------------
# google_product_category — keyword-мапінг на РЕАЛЬНУ таксономію Google
# (ID звірено напряму з офіційним файлом, 2026-07-11). Перевіряється по
# category_name (нижній регістр) через "перше правило, що збіглось" —
# порядок важливий: специфічніші правила мають йти РАНІШЕ загальних.
# ---------------------------------------------------------------------------
GOOGLE_CATEGORY_FALLBACK = "1239"  # Toys & Games (загальна, коли жодне правило не підійшло)

_CATEGORY_RULES = [
    # (ключові слова в category_name, ID Google)
    (("дерев'ян", "пазл"), "6725"),                          # Wooden & Pegged Puzzles
    (("пазл",), "3867"),                                    # Toys & Games > Puzzles
    (("конструктор",), "3805"),                              # Construction Set Toys
    (("кубик", "дерев"), "3617"),                            # Wooden Blocks
    (("лялькови", "будино"), "2499"),                        # Dollhouses
    (("лялька", "аксесуар"), "3584"),                        # Doll & Action Figure Accessories
    (("лялька",), "1257"),                                   # Dolls
    (("пупс",), "1257"),
    (("м'яка іграшка",), "1259"),                             # Stuffed Animals
    (("мяка іграшка",), "1259"),
    (("фігурк",), "6058"),                                    # Action & Toy Figures
    (("іграшков", "набір"), "3166"),                          # Toy Playsets
    (("ігровий набір",), "3166"),
    (("машинк",), "3551"),                                    # Toy Cars
    (("трактор",), "3296"),                                   # Toy Trucks & Construction Vehicles
    (("вантажівк",), "3296"),
    (("залізниц", "потяг"), "5152"),                          # Toy Trains & Train Sets
    (("потяг",), "5152"),
    (("самокат",), "2799"),                                   # Riding Toys
    (("велосипед",), "2799"),
    (("каталк",), "2799"),
    (("радіокеруванн",), "2546"),                             # Remote Control Toys
    (("робот",), "3625"),                                     # Robotic Toys
    (("кухн",), "3298"),                                      # Toy Kitchens & Play Food
    (("посуд",), "3298"),
    (("лікар", "набір"), "3129"),                             # Pretend Professions & Role Playing
    (("професі",), "3129"),
    (("ванн",), "3911"),                                      # Bath Toys
    (("пісочниц",), "2743"),                                   # Sandboxes
    (("пісок", "кінетичн"), "505818"),                        # Play Dough & Putty
    (("пластилін",), "505818"),
    (("слайм",), "505818"),
    (("басейн",), "6464"),                                    # Water Play Equipment
    (("надувн", "коло"), "6464"),
    (("водний пістолет",), "3627"),                           # Toy Weapons & Gadgets
    (("водяний пістолет",), "3627"),
    (("зброя",), "3627"),
    (("батут",), "1738"),                                     # Trampolines
    (("м'яч",), "1266"),                                       # Sports Toys
    (("мяч",), "1266"),
    (("бульбашк",), "3874"),                                   # Bubble Blowing Toys
    (("антистрес",), "4352"),                                  # Activity Toys
    (("спіннер",), "3466"),                                    # Spinning Tops
    (("дзиґ",), "3466"),
    (("розмальовк", "фарб"), "3731"),                          # Art & Drawing Toys
    (("картина за номерами",), "3731"),
    (("музичн",), "1264"),                                     # Musical Toys
    (("настільна гра",), "1246"),                              # Board Games
    (("карт", "гра"), "1247"),                                 # Card Games
    (("розвиваюч",), "1262"),                                  # Educational Toys
    (("мозаїк",), "3867"),
]


# ТОЧНА відповідність НАЗВИ категорії Toysi → ID Google (18.10.2026, запит SEO п.4а; рішення власника «робіть категорії гугл»): 72% позицій фіду мали запасну «Toys & Games» (1239) через 200 категорій,
# яких ключові слова не ловлять («Ляльки + лялькові набори», «Картини за номерами» у множині…). Беремо ЛИШЕ однозначні відповідності й лише з гілок Toys & Games / Baby & Toddler / Arts & Entertainment / Office Supplies:
# Apparel (брелоки, сумочки, костюми, прикраси), Luggage (рюкзаки), Books (потрібен ISBN/GTIN) і Sporting Goods вимагають інших атрибутів (gender/age_group/color…) → масові відхилення, тому не чіпаємо.
# Двозначні категорії («Тварини і птахи», «Розважальні», «Персонажі», «Інші герої», «Подушки», «Круги і жилети»…) лишаються на запасній. Перевірка валідності ID — verify_google_category_ids.py.
_CATEGORY_NAME_MAP = {
    "картини за номерами": "4778",            # Arts & Crafts > Art & Craft Kits > Drawing & Painting Kits
    "ляльки + лялькові набори": "1255",       # Toys > Dolls, Playsets & Toy Figures
    "набори для навчання": "1262",            # Toys > Educational Toys
    "наукові ігри": "1262",
    "дерев'яні вкладиші": "6725",             # Puzzles > Wooden & Pegged Puzzles
    "соски і прорізувачі": "566",             # Baby & Toddler > Baby Health > Pacifiers & Teethers
    "сквіші": "4352",                         # Toys > Activity Toys (як «антистрес»)
    "спецтехніка": "3296",                    # Toy Trucks & Construction Vehicles
    "блокноти": "961",                        # Office Supplies > Paper Products > Notebooks & Notepads
    "пенали та папки": "3062",                # Office Supplies > Filing & Organization > Pen & Pencil Cases
    "залізниці і треки": "5152",              # Toy Trains & Train Sets
    "клейонки, килимки і підгузники": "5628", # Baby & Toddler > Diapering > Changing Mats & Trays
    "брязкальця": "1244",                     # Baby Toys & Activity Equipment > Rattles
    "меблі для ляльок": "2497",               # Dollhouse Accessories
    "супермаркет": "3298",                    # Toy Kitchens & Play Food
    "ведмеді": "1259",                        # Stuffed Animals
    "м'які іграшки": "1259",                  # Stuffed Animals (20.11.2026: 156 товарів лишались на 1239 — правило _CATEGORY_RULES шукає «м'яка іграшка» в однині; назва категорії Toysi — множина. Однозначна, як «ведмеді»)
}


def price_band(price: float) -> str:
    """g:custom_label_0 — цінова смуга за ПУБЛІЧНОЮ ціною картки сайту в грн (без маржі/собівартості); межі задала SEO 18.10.2026 (= GOOGLE_SHOPPING_план 12.10 і пропозиція Shopify-code 13.10):
    lt150: <150 | 150_300: 150–299.99 | 300_500: 300–499.99 | ge500: ≥500. СТАБІЛЬНА смуга (рішення SEO 18.10): береться ЗВИЧАЙНА ціна (price у фіді = стара ціна під час акції), щоб товар біля межі не перестрибував між смугами через щоденну знижку."""
    if price < 150:
        return "lt150"
    if price < 300:
        return "150_300"
    if price < 500:
        return "300_500"
    return "ge500"


def google_product_category(category_name: str) -> str:
    text = (category_name or "").strip().lower().replace("’", "'").replace("ʼ", "'")
    for keywords, cat_id in _CATEGORY_RULES:
        if all(kw in text for kw in keywords):
            return cat_id
    return _CATEGORY_NAME_MAP.get(text, GOOGLE_CATEGORY_FALLBACK)


# 20.11.2026 (SEO, «1259 за назвою», дозвіл SEO; замір живого index.json: 918 товарів Toysi): м'які іграшки лежать у категоріях сайту «Тварини і птахи», «Персонажі…» тощо й
# лишаються в загальній 1239, бо правила шукають категорію, а не назву. Правило — ВСІ ТРИ умови: (1) назва — м'яка іграшка; (2) категорія сайту з білого списку; (3) у назві нема стоп-слів
# (брелоки, подушки, ляльки, рюкзаки, інтерактивні… — це не «Stuffed Animals»). Міняє ЛИШЕ загальну 1239 (вже визначену категорію не чіпає). FEED_SOFT_TOY_CAT_BY_TITLE=0 вимикає.
_APOS_TR = str.maketrans({"ʼ": "'", "’": "'", "`": "'", "‘": "'"})
_SOFT_TITLE_RX = re.compile(r"м'як\w*\s+іграшк|мягк\w*\s+игруш|іграшк\w*[\s-]+м'як|игрушк\w*[\s-]+мягк|м'яконабивн|мягконабивн|плюшев|обіймашк|обнимашк|сплюш", re.I)   # SEO 20.11 (18:28): + зворотний порядок «іграшка м'яка», обіймашки, сплюші
_SOFT_STOP_RX = re.compile(r"брелок|брелк|подушк|ляльк|кукл|на руку|рукавичк|рукавиц|рюкзак|сумк|гаманец|нічник|ночник|проектор|плед|ковдр|інтерактивн|музичн|музыкальн|радіокер|пенал|чохол|грілк|кермо|керма|браслет", re.I)
_SOFT_CAT_WHITELIST = {"тварини і птахи", "персонажі ігор та мультфільмів", "ведмеді", "тварини", "інші герої", "глазастики", "м'які іграшки", "тварини ру", "динозаври та дракони", "уцінка"}


def google_product_category_for_item(title: str, category_name: str) -> str:
    """Категорія Google для позиції: за назвою категорії (google_product_category); якщо вийшла загальна 1239 І це м'яка іграшка за правилом SEO (назва + білий список + без стоп-слів) → 1259."""
    cat = google_product_category(category_name)
    if cat != GOOGLE_CATEGORY_FALLBACK or os.environ.get("FEED_SOFT_TOY_CAT_BY_TITLE", "1").strip() == "0":
        return cat
    t = (title or "").translate(_APOS_TR)
    c = (category_name or "").strip().lower().translate(_APOS_TR)
    if c in _SOFT_CAT_WHITELIST and _SOFT_TITLE_RX.search(t) and not _SOFT_STOP_RX.search(t):
        return "1259"
    return cat


# ---------------------------------------------------------------------------
# link — реальний URL сторінки товару на власному сайті.
#
# ПЕРЕРОБЛЕНО 2026-07-17 (Autonomy-6 — попередній GraphQL текстовий пошук
# промахувався на ~71% топ-970, стеля покриття buyBox/Rozetka <url>/Google
# link). Замінено на ДЕТЕРМІНОВАНИЙ шлях без жодного пошуку чи текстової
# схожості:
#   1. fetch_prom_products() (вже викликається щодня, prom_catalog_sync.py)
#      дає ГАРАНТОВАНИЙ реальний Prom id за external_id напряму — це наш
#      ЖЕ товар за визначенням (пряме зіставлення по ключу, не "найсхожіший
#      серед знайдених").
#   2. urlText (потрібен лише для канонічного посилання) — одним
#      детермінованим запитом `GET /ua/p{id}-item.html` БЕЗ слідування
#      редиректу: Prom резолвить сторінку виключно за числовим id,
#      ігноруючи сам текст слага в запиті, і повертає 301 з
#      `Location: /ua/p{id}-{реальний-urlText}.html`. Підтверджено живим
#      запитом 2026-07-17 (SKU 300391 -> 301, Location із коректним
#      "antistres-igrashka-butter").
#
# Жодного порогу впевненості чи розмірного гейту тут більше не потрібно —
# попередній клас ризику ("хибний збіг з іншим власним варіантом
# розміру/кольору", pt34) структурно виключений: це прямий lookup за
# external_id, не текстовий пошук.
# ---------------------------------------------------------------------------
def _resolve_url_text(prom_id: int) -> str | None:
    """Тонка обгортка над _resolve_url_text_with_reason() для викликачів, яким байдужа
    причина відмови (generate_google_feed.py, full_catalog_competitor_scan.py) — лишає
    старий контракт str | None незмінним."""
    return _resolve_url_text_with_reason(prom_id)[0]


def _resolve_url_text_with_reason(prom_id: int) -> tuple[str | None, str]:
    """Як _resolve_url_text(), але ДРУГИМ значенням повертає причину відмови — потрібно
    ЛИШЕ link_cache_validator.py, щоб відрізнити «мережа/prom.ua справді недоступні»
    (transient — рахувати в лічильник аборту) від «отримали ЧІТКУ відповідь, просто не
    канонічний формат» (unexpected — товар підтверджено делістнутий/переміщений, НЕ ознака
    блокування).

    ФІКС (2026-09-25, живий інцидент): раніше обидва випадки поверталися як однаковий
    None, і validate() рахував ОБИДВА в MAX_TRANSIENT_FAILS. Прогін link-cache-validator.timer
    застряг на курсорі 1000 ТРИ доби поспіль (23-25.09, journalctl підтверджує ідентичний
    набір prom_id щоразу) — там кластер із ~10 СПРАВДІ делістнутих товарів (404 або 301 на
    категорійну сторінку "Обучающая и развивающая детская литература", не на товар) поспіль
    у порядку кешу хибно спрацьовував як «prom.ua нас блокує», і абортований прогін НЕ рухав
    курсор — той самий кластер повторювався щоночі, решта ~14000 записів так і не
    перевірялись. Причина: 404/чужий-редирект — це ЧІТКА, впевнена відповідь prom.ua (сервер
    відповів нормально, просто товару вже нема за цим id) — не мережева проблема, не привід
    для абортного лічильника.

    Повертає (slug_or_None, reason): reason "ok" (успіх), "transient" (мережевий виняток АБО
    429/5xx — обидва МАЮТЬ рахуватись у чергу абортів: другий раунд аудиту 2026-09-25 спіймав,
    що без явної перевірки status_code 429/503 мовчки провалювались би в "unexpected", бо
    requests НЕ кидає виняток на не-2xx), "unexpected" (чітка відповідь — 404 чи редирект НЕ на
    канонічний формат товару — товар підтверджено відсутній/переміщений, НЕ транзієнт)."""
    try:
        response = requests.get(
            f"https://prom.ua/ua/p{prom_id}-item.html",
            allow_redirects=False,
            timeout=REQUEST_TIMEOUT,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            },
        )
    except requests.exceptions.RequestException as e:
        print(f"[Google] Не вдалось визначити urlText для prom_id={prom_id}: {e}", file=sys.stderr)
        return None, "transient"

    # ФІКС (аудит 2026-09-25, перший раунд): 429/5xx — це ЩЕ ОДИН мережевий/сервер-сайд
    # транзієнт (rate-limit/перевантаження), НЕ підтверджена відсутність товару — requests НЕ
    # кидає виняток на не-2xx (raise_for_status() тут не викликається), тож без ЦІЄЇ перевірки
    # 429/503 непомітно провалювались би в "unexpected" і НІКОЛИ не рахувались би в лічильник
    # аборту. Той самий принцип, що вже усталений у social_auto_poster.py::_link_status
    # («лише 404 = dead; 429/5xx = unsure/транзієнт») і prom_catalog_sync.py (429-ретрай).
    if response.status_code == 429 or response.status_code >= 500:
        print(
            f"[Google] prom.ua rate-limit/перевантаження для prom_id={prom_id} "
            f"(статус={response.status_code}) — транзієнт, не підтверджена відсутність товару",
            file=sys.stderr,
        )
        return None, "transient"

    location = response.headers.get("Location", "")
    match = _URL_TEXT_RE.match(location)
    if not match:
        print(
            f"[Google] Неочікувана відповідь для prom_id={prom_id} "
            f"(статус={response.status_code}, Location={location!r}) — товар підтверджено "
            f"відсутній/переміщений (не мережева проблема)",
            file=sys.stderr,
        )
        return None, "unexpected"
    return match.group(1), "ok"


def _save_own_product_links_cache(links: dict) -> None:
    """ВИПРАВЛЕНО (2026-07-21, findings_log.md — "buybox-unreachable-
    outside-top970"): раніше блайнд-перезаписував ЦІЛИЙ файл лише
    результатом ЦЬОГО прогону (поточний відбір). Тепер full_catalog_competitor_
    scan.py ТЕЖ пише в цей самий файл — для SKU поза топ-970, вмикаючи
    buyBox і там. Блайнд-перезапис звідси стирав би той внесок кожні
    ~4 години (цикл цього прогону). Об'єднання (не заміна) — старі
    записи для SKU, що випали з топ-970 цього разу, теж лишаються
    (власне посилання Prom-товару практично ніколи не змінюється, поки
    оголошення живе — немає причини забувати його лише через ротацію
    топ-970)."""
    existing = {}
    if OWN_PRODUCT_LINKS_CACHE_FILE.exists():
        try:
            existing = json.loads(OWN_PRODUCT_LINKS_CACHE_FILE.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            existing = {}
    existing.update(links)
    try:
        OWN_PRODUCT_LINKS_CACHE_FILE.write_text(
            json.dumps(existing, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    except OSError as e:
        print(f"[Google] Не вдалось зберегти кеш посилань ({e}) — не критично, "
              f"наступний прогін просто порахує наново.", file=sys.stderr)


def _load_own_product_links_cache_raw() -> dict:
    """Читає ВЕСЬ own_product_links_cache.json БЕЗ TTL-гейту. Посилання
    стабільне, поки оголошення живе (див. _save_own_product_links_cache),
    а застарілі записи для делістнутих SKU природно відсіюються далі:
    build_feed_items вимагає СВІЖИЙ Prom-ціновий override (prom_price_overrides),
    якого делістнутий товар уже не має, тож у фід він не потрапляє."""
    if not OWN_PRODUCT_LINKS_CACHE_FILE.exists():
        return {}
    try:
        return json.loads(OWN_PRODUCT_LINKS_CACHE_FILE.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}


def resolve_own_product_links(catalog: dict, prom_products_by_external_id: dict) -> dict:
    """Повертає {pid: {"prom_id": int, "url_text": str}} для товарів catalog,
    чиє посилання на власну сторінку Prom відоме.

    ВИПРАВЛЕНО (2026-08-06, жива діагностика кабінету GMC): раніше ця функція
    БУДУВАЛА посилання ЛИШЕ з prom_products_by_external_id (fetch_prom_products()
    — group-fetch по /groups/list), який має задокументовану сліпу пляму
    «невидимих груп» і бачить лише ~2356 з топ-6000. Тому у google_merchant_feed
    доходило ~2100 товарів (решту build_feed_items викидав як no_link_skipped),
    хоча `full_catalog_competitor_scan.py` УЖЕ резолвить posилання (prom_id+urlText)
    для ПОВНОГО каталогу через fetch_prom_products_by_external_ids() (оминає сліпу
    пляму) і зберігає їх у OWN_PRODUCT_LINKS_CACHE_FILE. Ця робота була НЕВИДИМА
    фіду, бо тут кеш не читався. Тепер:
      1. СІД з персистентного кешу (весь накопичений повнокаталожний резолв
         full_catalog_competitor_scan → одразу доходить у XML);
      2. ДОРЕЗОЛВ через group-fetch лише тих catalog-pid, яких у кеші ще нема
         (свіжоімпортовані топ-товари, до яких ротаційний full-scan ще не дійшов).

    Побічний ефект: результат зберігається (merge) в OWN_PRODUCT_LINKS_CACHE_FILE
    — generate_rozetka_feed.py читає цей файл, щоб додати <url> без повторного
    навантаження на prom.ua."""
    cached = _load_own_product_links_cache_raw()
    links = {}
    # 1. Сід з кешу — лише для товарів поточного catalog і лише повні записи.
    for pid in catalog:
        info = cached.get(pid)
        if info and info.get("prom_id") and info.get("url_text"):
            links[pid] = {"prom_id": info["prom_id"], "url_text": info["url_text"]}

    # 2. Дорезолв group-fetch-видимих товарів, яких кеш ще не покрив.
    for pid, item in catalog.items():
        if pid in links:
            continue
        product = prom_products_by_external_id.get(pid)
        if not product:
            continue
        prom_id = product.get("id")
        if not prom_id:
            continue

        url_text = _resolve_url_text(prom_id)
        # Джитер між послідовними запитами до prom.ua (SEARCH_DELAY) — без
        # цього прогін робить багато послідовних запитів без жодної паузи.
        time.sleep(random.uniform(*SEARCH_JITTER_RANGE))
        if not url_text:
            continue
        links[pid] = {"prom_id": prom_id, "url_text": url_text}

    _save_own_product_links_cache(links)
    return links


def _save_prom_category_cache(cache: dict) -> None:
    try:
        PROM_CATEGORY_CACHE_FILE.write_text(
            json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    except OSError as e:
        print(f"[Google] Не вдалось зберегти кеш категорій Prom ({e}) — не критично, "
              f"наступний прогін просто порахує наново.", file=sys.stderr)


def _load_prom_category_cache() -> dict:
    """Та сама TTL-логіка, що й _load_prom_category_cache() у
    prom_competitor_pricer.py (читач цього ж файлу) — навмисно
    продубльовано тут (не імпортовано звідти), бо ЦЕЙ файл — писар,
    той — лише читач, і дублювання конкретно цієї TTL-перевірки дешевше
    за циклічний імпорт між двома модулями."""
    if not PROM_CATEGORY_CACHE_FILE.exists():
        return {}
    age_days = (time.time() - PROM_CATEGORY_CACHE_FILE.stat().st_mtime) / 86400
    if age_days >= PROM_CATEGORY_CACHE_TTL_DAYS:
        return {}
    try:
        return json.loads(PROM_CATEGORY_CACHE_FILE.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}


# ВИПРАВЛЕНО (2026-07-27, аудит code_report_2026-07-27_pt10.md — той самий
# клас "starvation"-бага, що вже виправлявся в PR #165 для
# ROTATION_BATCH_SIZE): окремий файл лише зі списком external_id, які вже
# БУЛИ СПРОБУВАНІ через fetch_prom_products_by_external_ids() (незалежно
# від результату — знайдено чи підтверджено 404), не змішується з самим
# prom_category_cache.json (той читає prom_competitor_pricer.py напряму
# як {pid: {category_id, category_caption}} — новий ключ тут поламав би
# цей контракт).
PROM_CATEGORY_CACHE_CHECKED_FILE = Path(__file__).parent / "prom_category_cache_checked.json"


def _load_checked_pids() -> set:
    if not PROM_CATEGORY_CACHE_CHECKED_FILE.exists():
        return set()
    try:
        return set(json.loads(PROM_CATEGORY_CACHE_CHECKED_FILE.read_text(encoding="utf-8")))
    except (ValueError, OSError):
        return set()


def _save_checked_pids(checked_pids: set) -> None:
    try:
        PROM_CATEGORY_CACHE_CHECKED_FILE.write_text(
            json.dumps(sorted(checked_pids), ensure_ascii=False, indent=1), encoding="utf-8"
        )
    except OSError as e:
        print(f"[Google] Не вдалось зберегти prom_category_cache_checked.json ({e}) — не критично.",
              file=sys.stderr)


CATEGORY_CACHE_EXTRA_LOOKUP_LIMIT = 300  # той самий принцип, що
# LIVE_LOOKUP_EXTRA_BATCH_LIMIT (prom_competitor_pricer.py) — обмежує
# кількість додаткових по-одному запитів за прогін, щоб не спровокувати
# 429 (fetch_prom_products_by_external_ids() і так паралелить по 10, але
# тисячі викликів одним прогоном — вже інший масштаб).


def build_prom_category_cache(catalog: dict, prom_products_by_external_id: dict) -> dict:
    """{external_id: {"category_id": int, "category_caption": str}} —
    prom_products_by_external_id (уже отриманий fetch_prom_products() для
    self-match/фото вище) містить поле `category: {id, caption}` для
    кожного товару напряму з /products/list.

    Це РЕАЛЬНА Prom-категорія КОНКРЕТНОГО товару — на відміну від
    PROM_CATEGORY_COMMISSION (competitor_pricing.py), яка зіставляє
    комісію за НАЗВОЮ категорії Toysi і тому не розрізняє випадки, коли
    один Toysi category_name розпадається на кілька різних Prom-категорій
    з різними ставками (підтверджено на "рюкзаки": 3 різні Prom-категорії
    в реальному розподілі топ-970, див. PROM_CATEGORY_ID_COMMISSION).

    ВИПРАВЛЕНО (2026-07-27, живий інцидент — реальний імпорт-звіт Prom
    показав "Для 4037 товарів автоматично визначена категорія" з 6000,
    після живого підтвердження, що fetch_prom_products() бачить лише
    ~1440-1787 з реальних ~3000+ товарів кабінету через відомий "невидима
    група" сліпий бік /groups/list, задокументований ще 2026-07-12 для
    категорії "Сквіші"): товари, яких немає в prom_products_by_external_id,
    РАНІШЕ просто лишались без categoryId назавжди, навіть якщо вони вже
    давно живуть у Prom із коректною категорією.

    ВИПРАВЛЕНО ВДРУГЕ (аудит code_report_2026-07-27_pt10.md — перша
    версія цього фіксу мала ТОЧНО ТОЙ САМИЙ клас "starvation"-бага, що
    вже виправлявся в PR #165 для ROTATION_BATCH_SIZE): без персистентності
    `cache = {}` на старті + наївний `missing_pids[:LIMIT]` стабільно
    беруть РІВНО ту саму першу підмножину щоразу — решта ніколи не
    прогресує, скільки прогонів не запускай. Тепер: (1) `cache`
    завантажується з попереднього `prom_category_cache.json` (TTL 7 днів,
    та сама логіка, що й читач-споживач у prom_competitor_pricer.py) —
    уже вирішені pid не переспитуються повторно; (2) `checked_pids`
    (окремий файл, PROM_CATEGORY_CACHE_CHECKED_FILE) пам'ятає, які pid
    ВЖЕ пройшли через fetch_prom_products_by_external_ids() (незалежно
    від результату), і бюджет CATEGORY_CACHE_EXTRA_LOOKUP_LIMIT ділиться
    навпіл — половина на ще НІКОЛИ не перевірені (гарантований прогрес по
    бэклогу), половина на вже перевірені, але досі невирішені (генуїнно
    відсутні в Prom SKU з часом самі створюються — цей бюджет ловить,
    коли вони з'являться) — той самий принцип, що never_checked/
    previously_checked у PR #165."""
    cache = dict(_load_prom_category_cache())
    checked_pids = _load_checked_pids()

    missing_pids = []
    for pid in catalog:
        product = prom_products_by_external_id.get(pid)
        if not product:
            if pid not in cache:
                missing_pids.append(pid)
            continue
        category = product.get("category") or {}
        category_id = category.get("id")
        if not category_id:
            continue
        cache[pid] = {"category_id": category_id, "category_caption": category.get("caption")}

    if missing_pids:
        never_checked = [pid for pid in missing_pids if pid not in checked_pids]
        previously_checked = [pid for pid in missing_pids if pid in checked_pids]
        half = CATEGORY_CACHE_EXTRA_LOOKUP_LIMIT // 2
        lookup_batch = never_checked[:half] + previously_checked[:CATEGORY_CACHE_EXTRA_LOOKUP_LIMIT - min(half, len(never_checked))]

        found, indeterminate = fetch_prom_products_by_external_ids(set(lookup_batch))
        for pid, product in found.items():
            category = product.get("category") or {}
            category_id = category.get("id")
            if not category_id:
                continue
            cache[pid] = {"category_id": category_id, "category_caption": category.get("caption")}

        # indeterminate (мережева/авторизаційна помилка самої перевірки) —
        # НЕ доказ відсутності, навмисно НЕ позначаємо "перевіреним", щоб
        # спробувати знову наступного прогону (контракт
        # fetch_prom_products_by_external_ids(), не наш вибір тут).
        newly_checked = (set(lookup_batch) - indeterminate)
        checked_pids |= newly_checked
        _save_checked_pids(checked_pids)

        print(f"[Google] Кеш категорій: {len(missing_pids)} товарів відсутні в group-based фетчі "
              f"(відомий сліпий бік /groups/list) і ще не в кеші, перевірено {len(lookup_batch)} "
              f"({len(never_checked[:half])} нових, {len(lookup_batch) - len(never_checked[:half])} повторно), "
              f"знайдено реальну категорію для {len(found)}.")

    _save_prom_category_cache(cache)
    return cache


def _clean_description(html_desc: str) -> str:
    """Google приймає HTML в description, але краще подати чистий текст —
    прибираємо теги, залишаємо переноси рядків як пробіли."""
    text = re.sub(r"<br\s*/?>", " ", html_desc or "")
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("&nbsp;", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text


# РОЗГОРТАННЯ описів «Бренд/Країна» (18.10.2026, рішення SEO): для м'яких іграшок (800 у фіді, 197 з них мали опис лише «Бренд: X Країна виробник: Y», Google просить
# «додайте недостатню інформацію») складаємо 2–3 речення ТІЛЬКИ з наших даних: назва, бренд, країна, категорія, розмір із назви («25 см»). Параметрів у Toysi для цих товарів 0
# (перевірено 18.10), тож нічого не вигадуємо: ні «безпечний», ні «розвиває». Решта описів фіду (≈2 500 з тим самим шаблоном «Бренд/Країна» поза цим розділом) НЕ чіпаємо — окреме рішення.
# 19.10.2026 (SEO): умову виконано — звіт GMC за 19.10 без прапорців (approved 26 500 → 26 820, disapproved 2 122 → 1 555, нових причин нема) — розгортання на ВСІ описи «Бренд/Країна» (≈2 500 поза м'якими іграшками), ті самі правила: лише наші дані
# (назва, бренд, країна, розмір із назви, розділ каталогу), нічого не вигадуємо. Вимкнути — DESC_ENRICH_ALL = False (лишається лише розділ м'яких іграшок).
DESC_ENRICH_ALL = True
DESC_ENRICH_TITLE_RE = re.compile(r"(?:м.?як|мягк)\w*\s+(?:іграшк|игрушк|ведмед|медвед|зайч|зайц|звір|зверь|тварин|животн|собач|кіт|кот|кішк|кошк)|плюш|(?:іграшк|игрушк)\w*\s+(?:м.?як|мягк)", re.I)
_BRAND_ONLY_RE = re.compile(r"^Бренд\s*:\s*(?P<brand>[^:;<>]{1,60}?)(?:\s+(?:Країна\s+виробник|[CС]трана\s+производитель)\s*:\s*(?P<country>[^:;<>]{1,40}?))?\s*\.?$", re.I)
_MULTI_DIM_RE = re.compile(r"\d\s*[xхХX×*]\s*\d")
# Для НЕ м'яких іграшок (аудит PR розгортання, 19.10): (а) розмір «N см» у назві буває довжиною/шириною/діаметром — пишемо його лише коли в назві нема інших вимірів; (б) розділ каталогу НЕ пишемо в опис, якщо він «чутливий» (зброя/пістолети/азартне/піротехніка/ножі/лазер) — слова з таких розділів у описі Meta відхиляла.
_AMBIG_SIZE_RE = re.compile(r"\d\s*(?:м|мм|мл|л|кг|г)\b|\*|(?<![A-Za-zА-Яа-яІіЇїЄє])[dDДд]\s*=|діаметр|ширин|довжин|товщин|висот|\d\s*(?:шт|штук)", re.I)
_SENSITIVE_CATEGORY_RE = re.compile(r"зброя|зброє|зброю|зброї|пістолет|автомат|азартн|пістон|бомбочк|хлопавк|ножі|ножиц|лазер", re.I)
_SIZE_IN_NAME_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:см|cm)\b", re.I)
_DESC_BRAND_COUNTRY = {
    "uk": ("Бренд — {b}, країна виробництва — {c}.", "Виробник: {b} ({c}).", "Торгова марка {b}, країна виробник: {c}."),
    "ru": ("Бренд — {b}, страна производства — {c}.", "Производитель: {b} ({c}).", "Торговая марка {b}, страна производитель: {c}."),
}


def enrich_brand_only_description(pid, name: str, desc: str, category: str = "", lang: str = "uk") -> str:
    """Опис «Бренд/Країна» м'якої іграшки → назва + бренд/країна (3 варіанти формулювання за id) + розмір із назви або розділ каталогу. Не підходить → desc без змін."""
    if not DESC_ENRICH_ALL and not DESC_ENRICH_TITLE_RE.search(name or ""):
        return desc
    m = _BRAND_ONLY_RE.match((desc or "").strip())
    if not m:
        return desc
    brand = (m.group("brand") or "").strip(" .")
    country = (m.group("country") or "").strip(" .")
    if not brand:
        return desc
    try:
        k = int(str(pid)) % 3
    except ValueError:
        k = 0
    if country:
        second = _DESC_BRAND_COUNTRY[lang][k].format(b=brand, c=country)
    else:
        second = ("Бренд — %s." if lang == "uk" else "Бренд — %s.") % brand
    parts = [normalize_title(name).rstrip(".") + ".", second]
    # розмір — лише якщо в назві РІВНО ОДНЕ число з «см» і нема запису виду «40 х 30 см» (інакше перший збіг дає хибний розмір: аудит #846)
    sizes = _SIZE_IN_NAME_RE.findall(name or "")
    soft = bool(DESC_ENRICH_TITLE_RE.search(name or ""))
    size = sizes[0] if len(sizes) == 1 and not _MULTI_DIM_RE.search(name or "") and (soft or not _AMBIG_SIZE_RE.search(name or "")) else None
    if size:
        parts.append(("Розмір, зазначений у назві: %s см." if lang == "uk" else "Размер из названия: %s см.") % size)
    elif category and lang == "uk" and (soft or not _SENSITIVE_CATEGORY_RE.search(category)):
        parts.append("Розділ каталогу: %s." % category)
    return " ".join(parts)


# ДОДАНО (2026-07-24, пряме прохання власниці): images.prom.ua віддає
# розмір зображення напряму з URL (main_image/images[].url — завжди
# "..._w200_h200_..."). Живо перевірено на реальних товарах — запит
# більшого розміру (w1024_h1024) НІКОЛИ не гіршає: якщо джерело (Toysi)
# має вище за 200x200 роздільність, Prom віддає реальний більший файл
# (підтверджено: 198x199 -> 500x500 на кількох зразках); якщо оригінал
# менший за запитаний розмір — Prom просто віддає свій максимум
# (перевірено: w800/w1024/w1200/w1500 дають БУКВАЛЬНО той самий файл,
# не апскейлить штучно й не падає). Наближає до рекомендованих Meta
# 1024x1024px наскільки дозволяє джерело, без ризику зіпсувати чи
# уповільнити щось для товарів з дійсно низькою роздільністю.
_PROM_IMAGE_SIZE_RE = re.compile(r"_w\d+_h\d+_")


# 30.10.2026 (SEO, GMC «image_too_small_for_high_resolution»: 1 204 позиції × 2 мови, 86 % — фото toysi.ua/p/enl_N.jpg):
# `enl_N.jpg` — зменшена до 500 px копія; оригінал лежить поруч БЕЗ префікса (`/p/N.jpg`, типово 800–1200 px). Виміряно 30.10: усі 9 644
# `enl_`-посилань фіду мають оригінал (HEAD=200, image/jpeg, жодного <3 КБ); на вибірці з 30 відхилених оригінал більший у всіх 30.
# Для Google/Meta/Bing (спільний build_feed_items) віддаємо оригінал. FEED_TOYSI_ORIGINAL_IMAGE=0 — повернути enl_ без релізу.
_TOYSI_ENL_RE = re.compile(r"^(https://toysi\.ua/p/)enl_(\d+\.jpg)$")


def toysi_original_image_on() -> bool:
    return os.environ.get("FEED_TOYSI_ORIGINAL_IMAGE", "1").strip() != "0"


def _toysi_original_image(url: str) -> str:
    """https://toysi.ua/p/enl_N.jpg → https://toysi.ua/p/N.jpg (лише рівно цей вигляд; /p/3/enl_… і чужі хости не чіпаємо)."""
    if not url or not toysi_original_image_on():
        return url
    m = _TOYSI_ENL_RE.match(url)
    return m.group(1) + m.group(2) if m else url


_TOYSI_PHOTO_RX = re.compile(r"^https://toysi\.ua/p/((?:[0-9]{1,2}/)?(?:enl_)?[0-9]{1,12}\.(?:jpg|png|webp))$")


def toysi_photo_proxy_on() -> bool:
    """Власник 10.11.2026 («роби проксі»): фото Toysi у Google/Meta/Bing-фідах — під НАШОЮ адресою /img/t/… (Apache-проксі, deploy/activate_site_apache.sh), без домену постачальника. FEEDS_TOYSI_PHOTO_PROXY=1 вмикає ПІСЛЯ того, як проксі на VPS перевірено."""
    return os.environ.get("FEEDS_TOYSI_PHOTO_PROXY", "0").strip() == "1"


def _public_toysi_image(url: str) -> str:
    """https://toysi.ua/p/<шлях> → https://plutustoys.com.ua/img/t/<шлях> (лише рівно файли Toysi; інші хости — images.prom.ua тощо — не чіпаємо)."""
    if not url or not toysi_photo_proxy_on():
        return url
    m = _TOYSI_PHOTO_RX.match(url)
    return f"{SHOP_URL}/img/t/{m.group(1)}" if m else url


def usable_feed_image(url) -> bool:
    """Придатне посилання на фото для рекламних фідів: абсолютний http(s) URL і не заглушка «немає фото» Prom
    (`/cloud-cgi/static/uaprom-static/image/company_site/no-image-200-….png` — відносний шлях; GMC 16.11.2026: invalid_url [image_link], 40 товарів)."""
    if not isinstance(url, str):
        return False
    u = url.strip().lower()
    return u.startswith(("https://", "http://")) and "no-image" not in u and "uaprom-static" not in u


def _upscale_prom_image(url: str) -> str:
    if not url or "images.prom.ua" not in url:
        return url
    return _PROM_IMAGE_SIZE_RE.sub("_w1024_h1024_", url, count=1)


def feed_image_candidates(item: dict, prom_product: dict):
    """(фото для фіду до заміни, оригінал Toysi як можлива заміна | None). Перше ПРИДАТНЕ фото (Prom main_image → фото каталогу Toysi), для Prom — збільшений URL.
    Заміна — лише для фото images.prom.ua (Prom віддає ≤ 500 px) і лише оригінал Toysi (`/p/enl_N.jpg` → `/p/N.jpg`); рішення «міняти чи ні» — feed_photo_size.choose_image за кешем розмірів."""
    image = next((c for c in [prom_product.get("main_image"), *(item.get("pictures") or [])] if usable_feed_image(c)), None)
    if not image:
        return None, None
    image = _upscale_prom_image(image)
    alt = None
    if "images.prom.ua" in image:
        alt = next((_toysi_original_image(c) for c in (item.get("pictures") or []) if usable_feed_image(c) and str(c).startswith("https://toysi.ua/p/")), None)
    return image, alt


def prefetch_feed_photo_sizes(catalog: dict, prom_products: dict, budget_s: float = feed_photo_size.DEFAULT_BUDGET_S) -> dict:
    """Перед збіркою: дізнатися розміри Prom-фото й оригіналів Toysi (кеш feed_photo_dims_cache.json). Ніколи не кидає; збій → фото лишаються як були."""
    try:
        pairs = []
        for pid, item in (catalog or {}).items():
            if not isinstance(item, dict):
                continue
            pp = (prom_products or {}).get(str(item.get("vendor_code") or pid)) or {}
            image, alt = feed_image_candidates(item, pp)
            if image and alt:
                pairs.append((image, alt))
        st = feed_photo_size.prefetch(pairs, budget_s)
        print(f"[Feed] Розміри фото: опитано Prom {st['prom']}, Toysi {st['toysi']}; Prom < {feed_photo_size.MIN_SIDE} px: {st['need']}; заміна на оригінал Toysi: {st['swap']}.")
        return st
    except Exception as e:  # noqa: BLE001
        print(f"[Feed] prefetch_feed_photo_sizes збій ({type(e).__name__}: {str(e)[:120]}) — фото як були.", file=sys.stderr)
        return {}


def _prom_page_price(cost: float, category_name, override, has_fresh_competitor: bool = True) -> float:
    """Ціна, ЩО РЕАЛЬНО ЙДЕ НА СТОРІНКУ PROM — точна копія логіки generate_prom_feed.py (ряд. ~611-637).
    Оголошення Google/Meta/Bing ведуть на цю сторінку, тож беруть ТУ САМУ ціну → жодного
    'price mismatch' і ТІ САМІ товари, що на сайті Prom.
      • є свіжий override репрайсера → беремо його, але піднімаємо до 3%-floor зі СВІЖОЮ cost
        (той самий floor-гард, що у Prom-фіді — override міг застаріти проти зрослої собівартості);
      • нема override → порахована ціна decide_price_for_platform (та сама формула, що на сторінці).
    ⚠️ МУСИТЬ збігатися з generate_prom_feed.py — якщо там зміниться логіка ціни, синхронізувати тут."""
    if override is not None:
        retail = float(override)
        if not has_fresh_competitor:
            # застарілий override (нема свіжого конкурента) — та сама стеля, що в generate_prom_feed (PR #615):
            # не вище дефолтної ×1.75-формули; інакше ціна оголошення розійшлась би з ціною сторінки Prom.
            retail = cap_stale_prom_override(
                retail, decide_price_for_platform(cost, None, "prom", category_name)["price"], False)
        floor = compute_floor(prom_effective_cost(cost),  # 2026-11-16: + PROM_ORDER_FEE_UAH (рішення власника «додай 10 грн») — та сама cost_eff, що в decide_price_for_platform
                              compute_total_commission("prom", category_name, retail),
                              MIN_PROFIT_COMPETITOR_FLOOR)
        if retail < floor:
            retail = math.ceil(floor * 100 - 1e-6) / 100
        return retail
    return decide_price_for_platform(cost, None, "prom", category_name)["price"]


# ── Виключення реплік вогнепальної зброї з ТОВАРНИХ фідів ─────────────────────────────
# Meta «Правила торгівлі» І Google Merchant однаково забороняють зброю та її репліки →
# відхиляють товари (Meta відхилила 6, діагноз SMM 2026-08-20). Застосовуємо в build_feed_items,
# тож ВСІ фіди (google/meta/bing), що його викликають, чисті автоматично. Rozetka/EVA мають
# власні генератори — сюди не входять. Звірено ЖИВО на meta_feed.xml (5187 товарів): ловить 34
# репліки (усі 20 відомих SMM + 14 схожих), 0 із 136 водяних пістолетів, 0 легальних.
_WEAPON_REPLICA_IDS = {
    "276019", "302703", "298753", "283436", "283432", "282774",   # 6 відхилених Meta
    "298752", "298754", "283435", "283441", "283443", "283444",
    "297430", "297434", "290074", "52911", "252322", "273936", "277752", "150232",
}
_WATER_WORDS = ("водн", "водян", "water", "піна", "мильн", "бульбашк")   # легальне — НІКОЛИ не чіпати
_WEAPON_WORDS = ("пістолет", "револьвер", "автомат", "рушниц", "гвинтівк",
                 "снайпер", "калаш", "дробовик", "кулемет")             # без "карабін" (=брелок-кліп)
_PROJECTILE_WORDS = ("кульк", "пульк", "страйкбол", "металев", " мет.", "пістон")


def is_weapon_replica(item_id: str, title: str) -> bool:
    """Репліка вогнепальної зброї (заборонена Meta/Google), АЛЕ не водяний/піна-пістолет.
    Явний ID-набір + назва: (зброя-слово ∧ твердий-проєктиль) | страйкбол | (6мм ∧ кульки)."""
    if item_id in _WEAPON_REPLICA_IDS:
        return True
    t = (title or "").lower()
    if any(w in t for w in _WATER_WORDS):
        return False
    if any(w in t for w in _WEAPON_WORDS) and any(p in t for p in _PROJECTILE_WORDS):
        return True
    if "страйкбол" in t:
        return True
    if ("6 мм" in t or "6мм" in t) and ("кульк" in t or "кульок" in t or "пульк" in t):
        return True
    return False


# Доросла тематика (Правила Google/Meta: «Restricted adult content», звіт Merchant Center 15.10: 235167, 289261 і под.): настільні/карткові ігри «18+», еротичне.
# Мітка «18+» не плутається з віком «від 12-18+ міс.» чи артикулом «XZ-H18 +».
_ADULT_RE = re.compile(r"(?<![\w-])18\s*\+(?!\s*(?:міс|мес|м\b))|еротич|\bsex\b", re.IGNORECASE)


def is_adult_product(title: str) -> bool:
    return bool(_ADULT_RE.search(title or ""))


# Ліцензійні марки/персонажі — ТИМЧАСОВО поза рекламними фідами Google/Meta/Bing (рішення власника 26.10.2026 через Консультанта: «поки прибрати бренди з фіда»;
# «поки» = до відповіді Toysi про ліцензії). Область дії — ЛИШЕ `build_feed_items` (спільний для Google/Meta/Bing): сайт, Prom, Rozetka, EVA, акція `site_sale`
# лишаються як були. НЕ плутати з `trademark_filter.py` (UNO; його імпортують build_site.py і site_sale.py — додавання марок туди прибрало б товари З САЙТУ).
# Перелік — ФАЙЛ `feed_licensed_marks.json` (копія списку SEO `SEO_метрики/robota_kartky/licensed_marks.json`: групи → регулярки, ключі з «_» — службові; поповнюється
# SEO → Код копіює оновлену версію в репо окремим дрібним PR; з в.4 береться СТРОГО за `_контракт_для_коду.застосовувати`). Вмикач — змінна середовища FEED_EXCLUDE_LICENSED (типово УВІМКНЕНО; «0» вимикає без релізу: `.env` на VPS).
# Файл нечитабельний/порожній при ввімкненому гейті → RuntimeError (fail-closed: фід НЕ перезаписується, лишається попередній; тихий «пропуск гейта» повернув би марки).
FEED_LICENSED_MARKS_FILE = os.environ.get("FEED_LICENSED_MARKS_FILE") or str(Path(__file__).resolve().parent / "feed_licensed_marks.json")


# 30.10.2026 — ГЕЙТ ТИПОВО ВИМКНЕНО (рішення власника через Консультанта, дослівно: «тема і так по нам закрита, якщо тойсі надали ці документи, логічно що вони в них і беруть.
# і яке це відношення має до нас? повертай усі бренди у фід.»; підстава — договори, які надала Toysi: Kiddisvit↔Funko UK №20181107 і MGA↔Kiddisvit (L.O.L. Surprise!, Rainbow High, Bratz, Little Tikes), Україна).
# Перелік, білий список вендорів і код гейта ЛИШЕНО (оборотність): `FEED_EXCLUDE_LICENSED=1` у .env вмикає гейт назад без релізу. ТМ «UNO» (претензія Mattel, trademark_blocked) і доросла тематика — окремі гейти, цим не зачеплені.
def licensed_gate_on() -> bool:
    return os.environ.get("FEED_EXCLUDE_LICENSED", "0").strip() == "1"


# БІЛИЙ СПИСОК ВЕНДОРІВ З ЛІЦЕНЗІЄЮ (рішення власника 29.10.2026 «коригуй фіди» через Консультанта; підстава — письмова відповідь Toysi 28.10, див. джерело/дату в КОЖНОМУ записі файлу):
# позиція з перелічної марки, чий ВЕНДОР у білому списку, лишається у фідах Google/Meta/Bing. Було «марка → виключити», стало «марка І вендор не в білому списку → виключити».
# Ліцензію має виробник-ліцензіат (вендор), а не правовласник — тому ключ списку = вендор каталогу Toysi (поле vendor), порівняння ТОЧНЕ за нормалізованою формою (vendor_key), не підрядок.
# Список — ФАЙЛ `feed_licensed_vendor_whitelist.json`; запис без «джерело» і «дата» ігнорується (поповнення лише з цитатою й датою). Вмикач FEED_LICENSED_VENDOR_WHITELIST
# (типово УВІМКНЕНО; «0» у `.env` на VPS = як до 29.10, усі марки з переліку поза фідом, без релізу). Файл нечитабельний → СУВОРИЙ режим (порожній список: виключається більше, а не менше) + рядок у stderr.
FEED_LICENSED_WHITELIST_FILE = os.environ.get("FEED_LICENSED_VENDOR_WHITELIST_FILE") or str(Path(__file__).resolve().parent / "feed_licensed_vendor_whitelist.json")


def licensed_whitelist_on() -> bool:
    return os.environ.get("FEED_LICENSED_VENDOR_WHITELIST", "1").strip() != "0"


def vendor_key(vendor) -> str:
    """Ключ порівняння вендора: нижній регістр без пробілів/дефісів/розділових («G-Toys» = «Gtoys»); кирилиця лишається кирилицею («Додо» ≠ «Dodo»)."""
    return re.sub(r"[^a-zа-яіїєґ0-9]", "", str(vendor or "").lower())


def load_licensed_vendor_whitelist(path=None) -> frozenset:
    """Множина vendor_key з файла; недійсний запис (нема вендора/джерела/дати) пропускається; будь-яка помилка читання → порожня множина (суворо) + stderr."""
    p = path or FEED_LICENSED_WHITELIST_FILE
    try:
        data = json.loads(Path(p).read_text(encoding="utf-8-sig"))
        keys = set()
        for rec in data.get("вендори", []):
            k = vendor_key(rec.get("вендор")) if isinstance(rec, dict) else ""
            if k and str(rec.get("джерело") or "").strip() and str(rec.get("дата") or "").strip():
                keys.add(k)
            else:
                print(f"[Feed] білий список вендорів: запис пропущено (нема вендора/джерела/дати): {str(rec)[:80]}", file=sys.stderr)
        return frozenset(keys)
    except (OSError, ValueError, AttributeError, TypeError) as e:
        print(f"[Feed] білий список вендорів {p} непридатний ({type(e).__name__}: {e}) — СУВОРИЙ режим: усі марки з переліку поза фідом", file=sys.stderr)
        return frozenset()


# ЧОРНИЙ СПИСОК ВЕНДОРІВ (рішення власника 31.10.2026, дослівно: «без мік та бамбі»; PR #1058): гейт марок ВИМКНЕНО для решти, але позиція з маркою переліку,
# чий вендор у `feed_licensed_vendor_blocklist.json` (MIC/MiC, Bambi; кириличне «МІС» — окремий бренд, НЕ внесено), у рекламні фіди НЕ йде. Сильніший за білий список. Вмикач FEED_LICENSED_VENDOR_BLOCKLIST
# (типово УВІМКНЕНО; «0» у `.env` на VPS знімає без релізу). Файл нечитабельний → RuntimeError (як перелік марок: фід не перезаписується, лишається попередній).
FEED_LICENSED_BLOCKLIST_FILE = os.environ.get("FEED_LICENSED_VENDOR_BLOCKLIST_FILE") or str(Path(__file__).resolve().parent / "feed_licensed_vendor_blocklist.json")


def licensed_blocklist_on() -> bool:
    return os.environ.get("FEED_LICENSED_VENDOR_BLOCKLIST", "1").strip() != "0"


def load_licensed_vendor_blocklist(path=None) -> frozenset:
    """Множина vendor_key з чорного списку; запис без вендора/джерела/дати пропускається (stderr); будь-яка помилка читання → RuntimeError (fail-closed)."""
    p = path or FEED_LICENSED_BLOCKLIST_FILE
    try:
        data = json.loads(Path(p).read_text(encoding="utf-8-sig"))
        if not isinstance(data.get("вендори"), list):
            raise ValueError("нема списку «вендори»")   # неправильна схема = fail-closed, а не тихо порожній список
        keys = set()
        for rec in data["вендори"]:
            k = vendor_key(rec.get("вендор")) if isinstance(rec, dict) else ""
            if k and str(rec.get("джерело") or "").strip() and str(rec.get("дата") or "").strip():
                keys.add(k)
            else:
                print(f"[Feed] чорний список вендорів: запис пропущено (нема вендора/джерела/дати): {str(rec)[:80]}", file=sys.stderr)
        return frozenset(keys)
    except (OSError, ValueError, AttributeError, TypeError) as e:
        raise RuntimeError(f"чорний список вендорів {p} непридатний ({type(e).__name__}: {e}) — фід не перезаписуємо") from e


def load_licensed_marks_regex(path=None):
    """Одна скомпільована регулярка зі ВСІХ груп переліку (re.search по назві, IGNORECASE; межі слів \\b — у самих формах)."""
    p = path or FEED_LICENSED_MARKS_FILE
    try:
        data = json.loads(Path(p).read_text(encoding="utf-8-sig"))
        forms = []
        contract = data.get("_контракт_для_коду")
        if isinstance(contract, dict) and contract.get("застосовувати"):
            # машинний контракт SEO (в.4): беремо СТРОГО перелічені групи; вкладений `_автомарки_окремо.форми` (248 карток діекасту) і службові ключі — НІКОЛИ
            for g in contract["застосовувати"]:
                if str(g).startswith("_") or not isinstance(data.get(g), list):
                    raise ValueError(f"група {g!r} з контракту відсутня або не список")
                forms += [x for x in data[g] if isinstance(x, str) and x.strip()]
        else:
            for key, val in data.items():
                if str(key).startswith("_") or not isinstance(val, list):
                    continue
                forms += [x for x in val if isinstance(x, str) and x.strip()]
        if not forms:
            raise ValueError("жодної форми")
        return re.compile("|".join(f"(?:{f})" for f in forms), re.IGNORECASE)
    except (OSError, ValueError, AttributeError, TypeError, re.error) as e:
        raise RuntimeError(f"[Feed] перелік ліцензійних марок {p} непридатний ({type(e).__name__}: {e}) — фід не збираю (fail-closed), попередній лишається") from e


SITE_FILTER_MAX_DROP_SHARE = 0.25   # макс. частка каталогу, яку фільтр «є на сайті» має право відсікти

# Мінімальний ВНЕСОК позиції на замовлення за економікою САЙТУ (ціна картки − собівартість − еквайринг − логістика/замовлення,
# та сама формула, що site/build_site.py::contribution). Позиція з внеском ≤ цього порогу НЕ йде у безкоштовні лістинги Google/Meta/Bing:
# кожне замовлення з неї — збиток. Це НЕ межа Prom (комісія майданчика, конкурент): на сайті комісії майданчика нема. 0 = лише відсів
# збиткових; від'ємне значення (напр. -1000) практично вимикає відсів. Рішення про поріг — Консультанта/власника (11.10.2026: дефолт 0 підтверджено,
# без окремого рішення НЕ підвищувати). Логістика 17,81 ₴ — на замовлення, а віднімається з кожної позиції — див. застереження в build_feed_items.
def _parse_feed_min_contribution(raw) -> float:
    """float із середовища; порожнє → 0; сміття/nan/inf → 0 із попередженням (модуль імпортують усі три фіди й full_catalog_competitor_scan —
    ValueError на імпорті поклав би їх усіх, а пайплайн мовчки публікував би старі файли)."""
    text = ("" if raw is None else str(raw)).strip().replace(",", ".")
    if not text:
        return 0.0
    try:
        value = float(text)
    except ValueError:
        print(f"[Feed] УВАГА: FEED_MIN_SITE_CONTRIBUTION={raw!r} не число — беру 0.", file=sys.stderr)
        return 0.0
    if math.isnan(value) or math.isinf(value):
        print(f"[Feed] УВАГА: FEED_MIN_SITE_CONTRIBUTION={raw!r} (nan/inf) — беру 0.", file=sys.stderr)
        return 0.0
    return value


FEED_MIN_SITE_CONTRIBUTION = _parse_feed_min_contribution(os.environ.get("FEED_MIN_SITE_CONTRIBUTION", "0"))
FEED_MIN_SITE_CATALOG = 1000   # менше збігів каталогу з індексом сайту — підозра на збій індексу → відбір Prom-топом, не мізерний фід
FEED_MIN_SITE_VS_TOP = 0.5     # множина сайту менша за цю частку Prom-топу → індекс обрізаний (норма: сайт ≫ топ) → запасний відбір

# Категорії, які ЛИШАЮТЬСЯ поза фідами (було виключено й раніше; на Google/Meta вони не іграшки або без надійних даних): раніше це тримала
# Prom-межа EXCLUDED_CATEGORIES (+ «Маски захисні» просто не доходили). Фід віддає їм загальну категорію 1239 «Toys & Games» → ризик відхилень.
# Повернути можна лише з правильним мапінгом google_product_category / рішенням власника (аудит #672, ВАЖЛИВО-3).
# + ЗБРОЯ/РЕПЛІКИ (рішення Консультанта 11.10.2026): Google і Meta забороняють зброю та її репліки й застосовують це автоматично; у нашому GMC уже є
# 3 відхилення «Огнестрельное оружие и его детали», тобто їхній класифікатор спрацьовує на наш асортимент незалежно від нашого фільтра реплік. Позиції
# ЛИШАЮТЬСЯ на сайті й на маркетплейсах — лише не йдуть у фіди Google/Meta/Bing (асиметрія: +≈83 позицій проти ризику страйків по політиках на каналі).
# «Водна зброя» (водяні пістолети) свідомо НЕ виключено — рішення про неї не ухвалено.
FEED_EXCLUDED_CATEGORIES = frozenset({"велосипеди", "термометри та аспіратори", "маски захисні",
                                      "автомати і пістолети", "набори зі зброєю", "арбалети і луки", "зброя"})

# ТОЧКОВІ pid, яких не просимо в фіди Google/Meta/Bing (на сайті й маркетплейсах лишаються): Merchant Center відхилив їх як порушення політики, хоча товар легальний
# (хибне спрацювання класифікатора). Повторні порушення шкодять здоров'ю акаунта, тому не ризикуємо. НЕ плутати з forbidden_products (те — «не продаємо» взагалі).
FEED_EXCLUDED_PRODUCT_IDS = {
    "283091": "Машинка металева «Автопром Монстр Трак» (синій): GMC 17.10 — tobacco_policy_violation (хибне спрацювання)",
    # «Арбалети і луки» (рішення власника 22.10, SEO: «приберай, якщо зайве»): уже виключені категорією (FEED_EXCLUDED_CATEGORIES), тут — страховка на pid, якщо Toysi перейменує категорію. На сайті й маркетплейсах лишаються.
    "239852": "Лук зі стрілами на присосках (Арбалети і луки): прибрано з рекламних фідів 22.10",
    "277619": "Іграшковий арбалет, 3 стріли з присосками (Арбалети і луки): прибрано з рекламних фідів 22.10",
    "264057": "Арбалети і луки: прибрано з рекламних фідів 22.10",
    "297048": "Лук «Dow Arrow» 3 стріли на присосках (Арбалети і луки): прибрано з рекламних фідів 22.10",
    # Доросла тема, яку фільтр за НАЗВОЮ (is_adult_product) не бачить: SEO 25.10 відкрила фото toysi.ua/p/enl_289264.jpg — на коробці «настільна АЛКОГОЛЬНА гра», «18+ вік», питання «…у ліжко».
    # Той самий клас, що 235167/289261 (звіт Merchant Center 15.10, «Restricted adult content»): назва чиста, тож у Google/Meta/Bing іде. Лишається на сайті й маркетплейсах.
    "289264": "Настільна гра «До Дна!» (укр): на коробці «алкогольна гра», «18+ вік» (SEO 25.10); прибрано з рекламних фідів",
    # Картини за номерами з оголеним тілом на зображенні (назва чиста): Pinterest 11.12 — «обмежене поширення, матеріали для дорослих» (кабінет, SMM 20.12, піни за посиланням на ці картки).
    "184875": "Оптифрост Картина за номерами «Африканський лофт» 40х50: Pinterest 11.12 обмежив як матеріали для дорослих; прибрано з рекламних фідів",
    "240421": "Оптифрост Картина по номерах «Вино кохання» 40х50: Pinterest 11.12 обмежив як матеріали для дорослих; прибрано з рекламних фідів",
    # Решта «Картин за номерами» з оголенням/еротикою на зображенні: SEO переглянула всі 1335 за зображенням 20.12 (оверлей 18+ — рішення власника 06.12). RT-ids (rt-…) тримає google_rt_feed.build_items (pid-перевірка).
    "240419": "Картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "240429": "Картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "290850": "Картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "183259": "Картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "311127": "Картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "268224": "Картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "240370": "Картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "240448": "Картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "244477": "Картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "182834": "Картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "240407": "Картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "290838": "Картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-31799": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-54422": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-51153": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-36870": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-25158": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-24187": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-55475": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-30659": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-58928": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-63380": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-38892": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-64517": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-31831": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-34372": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-31811": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-36447": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-46650": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    "rt-41429": "RT-картина за номерами: оголення/еротика на зображенні (SEO 20.12); прибрано з рекламних фідів",
    # Поправка SEO 20.12 (після аудиту Shopify-code і звірки оригіналів): 196639 (мати з немовлям) — хибне спрацювання, повернуто у фіди; +білизна як сюжет:
    "rt-62659": "RT-картина за номерами: білизна як сюжет (SEO 20.12); прибрано з рекламних фідів",
    "290839": "Картина за номерами: білизна як сюжет (SEO 20.12); прибрано з рекламних фідів",
    "rt-69349": "RT-мозаїка: оголена спина, еротична пара (SEO 20.12, перегляд мозаїк за зображенням); прибрано з рекламних фідів",
}


def select_feed_catalog(catalog: dict, top_catalog: dict | None = None) -> tuple[dict, str]:
    """Каталог для фідів Google/Meta/Bing = МНОЖИНА ВЛАСНОГО САЙТУ (товари, що мають картку в site/index.json), а не Prom-топ.

    Раніше фіди брали `select_top_items` — відбір під ліміт підписки Prom (6000 SKU), з маржею/конкурентом/delisted Prom і двома
    категоріями, виключеними лише через відсутні характеристики в Prom («велосипеди», «термометри та аспіратори»). Ця межа не має
    стосунку до Google: на сайті є картки на ~21 тис. товарів, а фід віддавав п'яту частину. Тепер межу задає сам сайт
    (в наявності, є фото/назва, не заборонене, не UNO — build_site.build) + фільтри фіда в build_feed_items (див. там).

    Повертає (каталог, режим): 'site' — множина сайту; 'prom_top' — запасний шлях, коли індекс сайту недоступний, підозріло малий
    (< FEED_MIN_SITE_CATALOG) або менший за FEED_MIN_SITE_VS_TOP від Prom-топу (fail-open build_feed_items НЕ має означати «увесь каталог Toysi»,
    а обрізаний індекс не має мовчки стискати фід). Порядок у режимі 'site': спершу позиції Prom-топу в його ранзі (так фід віддавав
    social_auto_poster.py — він бере перші N з meta_feed.xml), далі решта за id."""
    top = top_catalog if top_catalog is not None else select_top_items(catalog)
    site_ids = load_site_product_ids()
    if site_ids is not None:
        chosen = {pid: it for pid, it in catalog.items() if str(pid) in site_ids}
        if len(chosen) >= FEED_MIN_SITE_CATALOG and len(chosen) >= FEED_MIN_SITE_VS_TOP * len(top):
            ordered = {pid: chosen[pid] for pid in top if pid in chosen}
            ordered.update({pid: chosen[pid] for pid in sorted(chosen, key=str) if pid not in ordered})
            return ordered, "site"
        print(f"[Feed] збігів каталогу з індексом сайту {len(chosen)} (межа {FEED_MIN_SITE_CATALOG} і {FEED_MIN_SITE_VS_TOP:.0%} від Prom-топу {len(top)}) — "
              "індекс обрізаний? Запасний відбір Prom-топом.", file=sys.stderr)
    return top, "prom_top"


def load_site_product_ids() -> dict | None:
    """{toysi-id → ціна картки (pr)} товарів, які МАЮТЬ картку на власному сайті (site/index.json, збирає build_site.py на VPS).
    Ціна з index.json — це ГАРАНТІЯ збігу ціни фіда з ціною на сторінці (аудит PR #620: каталог Toysi зсувається між
    перебудовою сайту й генерацією фіда, тож перерахунок за формулою давав розбіжності 0.5-1%).
    Посилання Google/Meta/Bing ведуть на старі Prom-URL, які після переносу домену 301-редірект перекидає на
    /product-<id>.html; товар без картки падав би на /catalog.html — Merchant Center трактує це як невідповідність
    цільової сторінки (запит Консультанта 2026-10-05). None = індекс недоступний/порожній → НЕ фільтруємо (fail-open:
    локальна розробка, ще не зібраний сайт, збій збірки не мають обнулити фіди)."""
    import os
    site_dir = Path(os.environ.get("SITE_DIR", str(Path(__file__).parent / "site")))
    try:
        data = json.loads((site_dir / "index.json").read_text(encoding="utf-8"))
        ids = {str(p["id"]): p.get("pr") for p in data if isinstance(p, dict) and "id" in p}
    except (OSError, ValueError, TypeError):
        print("[Feed] site/index.json недоступний — фільтр «є картка на сайті» ВИМКНЕНО (fail-open).", file=sys.stderr)
        return None
    if len(ids) < 1000:   # підозріло малий індекс (збій збірки) — не відсікати майже весь фід
        print(f"[Feed] site/index.json має лише {len(ids)} товарів — фільтр «є картка на сайті» ВИМКНЕНО (fail-open).",
              file=sys.stderr)
        return None
    return ids


def build_feed_items(catalog: dict, prom_products: dict, links: dict, prom_price_overrides: dict,
                     competitor_prices: dict | None = None, site_ids: set | None = None) -> tuple[list, dict]:
    # Страховка (аудит PR #618): індекс сайту, який відсікає понад чверть каталогу, — ознака обрізаної/частково зібраної
    # збірки, а не реальної відсутності карток. Фільтр тоді вимикаємо, а не нищимо фід.
    if site_ids is not None and catalog:
        _missing = sum(1 for _pid in catalog if str(_pid) not in site_ids)
        if _missing / len(catalog) > SITE_FILTER_MAX_DROP_SHARE:
            print(f"[Feed] Фільтр «є картка на сайті» відсікав би {_missing} з {len(catalog)} "
                  f"({_missing / len(catalog):.0%} > {SITE_FILTER_MAX_DROP_SHARE:.0%}) — індекс сайту підозрілий, "
                  "фільтр ВИМКНЕНО (fail-open).", file=sys.stderr)
            site_ids = None
    stats = {
        "total_considered": len(catalog),
        "no_price": 0,
        "no_prom_price": 0,   # застаріле: більше не викидаємо, лишаємо для сумісності друку (=0)
        "computed_price": 0,  # взято порахована ціна (нема свіжого override) — фолбек як у Prom-фіді
        "no_link_skipped": 0,
        "not_on_site": 0,     # товару нема на власному сайті (site_ids) — не віддаємо Google/Meta/Bing
        "price_from_card": 0,     # ціна взята з index.json (= ціна картки)
        "price_from_formula": 0,  # індексу нема/ціни нема — рахуємо site_retail_price
        "trademark_blocked": 0,  # ТМ «UNO» (претензія Mattel) — не віддаємо на сайт/у фіди
        "licensed_excluded": 0,  # ліцензійний перелік feed_licensed_marks.json (тимчасово, FEED_EXCLUDE_LICENSED) — лише Google/Meta/Bing
        "licensed_vendor_blocked": 0,  # марка з переліку І вендор у чорному списку (MIC/Bambi, рішення власника 31.10) — виключено незалежно від гейта
        "licensed_whitelisted": 0,  # марка з переліку, але вендор у білому списку → пройшла гейт (ще може відпасти на пізніших фільтрах)
        "licensed_returned": 0,  # з них реально у фіді після всіх фільтрів
        "forbidden": 0,          # політика «що не продаємо» (forbidden_products: ножі/зброя) — власний гейт фіда, не залежить від свіжості індексу сайту
        "excluded_product": 0,   # FEED_EXCLUDED_PRODUCT_IDS (точкові відхилення Merchant Center)
        "excluded_category": 0,  # FEED_EXCLUDED_CATEGORIES (не іграшки/без надійних даних — раніше теж не йшли у фіди)
        "out_of_stock": 0,       # stock ≤ 0 — у фіди не йдуть (сторінка сайту жива з OutOfStock, але трафік на неї не просимо)
        "clearance": 0,          # «Уцінка»: condition у фіді жорстко «new», для уцінки з дефектом це хибне твердження про товар
        "site_unprofitable": 0,  # внесок за економікою сайту ≤ FEED_MIN_SITE_CONTRIBUTION — кожне замовлення збиткове
        "no_image": 0,
        "no_gtin": 0,
        "no_brand_fallback": 0,
        "category_fallback": 0,
        "included": 0,
    }
    items = []
    stats["on_sale"] = 0       # позицій із sale_price (акція «Знижка тижня», файл site/sale_week.json)
    sale_map = site_sale.load_feed_sale()
    licensed_gate = licensed_gate_on()
    licensed_bl = load_licensed_vendor_blocklist() if licensed_blocklist_on() else frozenset()   # 31.10: MIC/Bambi поза рекламними фідами і при вимкненому гейті
    licensed_rx = load_licensed_marks_regex() if (licensed_gate or licensed_bl) else None
    licensed_wl = load_licensed_vendor_whitelist() if (licensed_gate and licensed_whitelist_on()) else frozenset()

    for pid, item in catalog.items():
        if site_ids is not None and str(pid) not in site_ids:
            stats["not_on_site"] += 1
            continue
        if is_forbidden(item):
            stats["forbidden"] += 1
            continue
        if (item.get("category_name") or "").strip().lower() in FEED_EXCLUDED_CATEGORIES:
            stats["excluded_category"] += 1
            continue
        if str(pid) in FEED_EXCLUDED_PRODUCT_IDS:
            stats["excluded_product"] += 1
            continue
        try:
            _stock_num = float(item.get("stock", 0) or 0)
        except (TypeError, ValueError):
            _stock_num = 0.0
        if not _stock_num > 0:   # (not >) а не (<=): nan теж відсікається
            stats["out_of_stock"] += 1
            continue
        if is_clearance_item(item.get("name") or "", item.get("category_name") or "", str(item.get("category_id") or "")):
            stats["clearance"] += 1
            continue
        try:
            cost = real_toysi_cost(item)
        except (TypeError, ValueError):
            cost = 0
        if cost <= 0:
            stats["no_price"] += 1
            continue

        # З 2026-10-06 (сайт відокремлено від Prom, SEO-замовлення + знахідка Коду): ЦІНА ФІДА = ЦІНА НА КАРТЦІ САЙТУ
        # (site_retail_price) і посилання веде на рідну картку /product-<id>.html — раніше ціна була Prom-ова, а 301 вів на
        # сайт з іншою ціною → з 2042 порівняних позицій збігалось лише 17 (розбіжність ціни в Merchant Center).
        # Старий блок нижче (ціна Prom) лишено як неактивний коментар-історію.
        # ЦІНА GOOGLE = ЦІНА PROM (2026-07-23, той самий принцип, що й EVA,
        # PR #141): раніше рахувалась незалежно через default_retail_price()
        # (просту "без конкурента"-формулу, БЕЗ урахування живої
        # конкурентної/floor-логіки, яку реально застосовує репрайсер до
        # ціни на самому Prom) — Google звіряє ціну фіда з ціною на сторінці
        # товару (докстрінг файлу), розбіжність = "Price mismatch". SKU без
        # свіжого запису ціни Prom (репрайсер ще не торкнувся) просто не
        # потрапляє у фід — жодна незалежно порахована ціна тут більше не
        # ризикує розійтися з реальною.
        # ЦІНА == ЦІНА СТОРІНКИ PROM (та сама, що на сайті) → оголошення містять ТІ САМІ товари,
        # що й Prom (без 'price mismatch'). ВИПРАВЛЕНО 2026-08-17: раніше товар без свіжого
        # override просто викидався (no_prom_price) → оголошення мали ~600 замість ~6000 сайту.
        # Тепер фолбек на порахувану ціну (ідентична сторінці) через _prom_page_price().
        # для товарів з карткою — РІВНО ціна картки з index.json (збіг за побудовою); інакше (fail-open/нема індексу) — формула сайту
        _card_price = site_ids.get(str(pid)) if isinstance(site_ids, dict) else None
        if isinstance(_card_price, (int, float)) and _card_price > 0:
            retail_price = float(_card_price)
            stats["price_from_card"] += 1
        else:
            retail_price = float(site_retail_price(item))
            stats["price_from_formula"] += 1
        # Збиткова за економікою сайту (та сама формула, що site/build_site.py::contribution) — не просимо Google/Meta/Bing вести
        # покупців саме на неї. Межа Prom (комісія майданчика, конкурент) тут свідомо НЕ застосовується.
        # ⚠️ ЧИТАТИ ЯК КОНСЕРВАТИВНУ ОЦІНКУ, А НЕ ТОЧНУ ВЕЛИЧИНУ (Консультант 11.10.2026): SITE_FULFILL_PER_ORDER (17,81 ₴) — логістика на ЗАМОВЛЕННЯ,
        # а тут її віднято від КОЖНОЇ позиції окремо. Для кошика з одного товару це точно; для кошика з трьох — утричі завищена витрата, тобто
        # відсів «збиткових» ширший, ніж треба. Це свідомо в безпечний бік. Якщо середній кошик виявиться більшим за одну позицію — перерахувати поріг.
        # ПЕРЕВІРЕНО 12.10.2026 (Код, orders.db, 100 діб, n=161): середній кошик 1,112 SKU, медіана 1, 92% однопозиційних (EVA 1,123 / Prom 1,057 / Rozetka 1,132). При F = 17,81/1,112 = 16,02 ₴
        # прибутковими стають лише 369 із 5 857 (6,3%; реконструкція без інших фільтрів, не збігається з лічильником 4 611 з журналу). ПОРІГ ЛИШАЄТЬСЯ 0, ФОРМУЛА ЧИННА.
        # Чутливість до середнього кошика (SKU): 1,0 → 0 позицій змінюються; 1,2 → 638; 1,5 → 1 573; 2,0 → 2 208. ПЕРЕРАХУВАТИ, коли сайтових замовлень стане ≥ 30: нинішні дані маркетплейсні,
        # сайтовий кошик може бути більшим через «Схожі товари» й «Додайте до замовлення» (на маркетплейсах їх нема); по сайту наразі n=1, висновку не робимо.
        _contribution = retail_price - cost - retail_price * PAYMENT_COMMISSION.get("site", 0.0) - SITE_FULFILL_PER_ORDER
        if _contribution <= FEED_MIN_SITE_CONTRIBUTION:
            stats["site_unprofitable"] += 1
            continue

        name = (item.get("name") or "").strip()
        if not name:
            continue

        # посилання — на рідну картку сайту (Prom-посилання/links більше не потрібні фіду; links лишається в сигнатурі
        # для сумісності з викликачами та для генерації мапи 301 зі старих Prom-URL)
        if is_uno_trademark_blocked(name, item.get("vendor") or ""):
            stats["trademark_blocked"] += 1
            continue
        # ліцензійний перелік — ПІСЛЯ UNO: UNO (Mattel) має власний лічильник/логіку (дозволений vendor Mattel), перелік SEO лише доповнює
        _lic_wl = False
        if licensed_rx is not None and licensed_rx.search(name):
            if vendor_key(item.get("vendor")) in licensed_bl:   # чорний список вендорів (рішення власника 31.10): сильніший за білий і не залежить від гейта
                stats["licensed_vendor_blocked"] += 1
                continue
            if licensed_gate:
                if vendor_key(item.get("vendor")) in licensed_wl:   # білий список вендорів: марка є, але виробник має ліцензію (Toysi 28.10)
                    stats["licensed_whitelisted"] += 1
                    _lic_wl = True
                else:
                    stats["licensed_excluded"] += 1
                    continue

        prom_product = prom_products.get(str(item.get("vendor_code") or pid)) or {}
        # перше ПРИДАТНЕ фото: Prom main_image (може бути відносною заглушкою «no-image») → фото каталогу Toysi; жодного придатного → пропуск
        image, _alt = feed_image_candidates(item, prom_product)
        if not image:
            stats["no_image"] += 1
            continue
        if _alt:   # Prom-фото < 500 px і оригінал Toysi більший (за кешем розмірів; нема в кеші → без змін) — SEO 20.11, feed_photo_size.py
            _chosen = feed_photo_size.choose_image(image, _alt)
            if _chosen != image:
                stats["photo_toysi_original"] = stats.get("photo_toysi_original", 0) + 1
            image = _chosen
        image = _toysi_original_image(image)
        image = _public_toysi_image(image)

        stock = _stock_num   # число, перевірене гейтом вище (рядок '5' раніше проходив гейт, а нижче падав на stock > 0)

        brand = normalize_vendor(item.get("vendor") or "")
        if not brand:
            brand = SHOP_NAME
            stats["no_brand_fallback"] += 1

        gtin = item.get("barcode") if is_valid_gtin(item.get("barcode")) else None
        if not gtin:
            stats["no_gtin"] += 1

        cat_id = google_product_category_for_item(name, item.get("category_name"))
        if cat_id == GOOGLE_CATEGORY_FALLBACK:
            stats["category_fallback"] += 1

        # «Знижка тижня»: у фіді price = звичайна (стара) ціна, sale_price = акційна + дати дії; лише якщо ціна картки зараз = стара АБО нова (інакше ціна змінилась, акцію не показуємо, щоб не розійтись зі сторінкою)
        price_str, sale_price, sale_dates, sale_dates_colon = f"{retail_price:.2f} {FEED_CURRENCY}", None, None, None
        _sale = sale_map.get(str(pid))
        if _sale and int(round(retail_price)) in (_sale["old"], _sale["new"]) and site_sale.sale_still_eligible(_sale["old"], _sale["new"], cost):
            price_str = f"{_sale['old']:.2f} {FEED_CURRENCY}"
            sale_price = f"{_sale['new']:.2f} {FEED_CURRENCY}"
            sale_dates = _sale["dates"]
            sale_dates_colon = _sale["dates_colon"]
            stats["on_sale"] += 1
        # марка виробника в назві (SEO 19.11, feed_brand_title): лише перелік SEO, не обходить ліцензійні фільтри; службове title_brand у XML не пишеться (його бере й ru-фід)
        title_brand = brand_for_title(item.get("vendor"), vendor_key=vendor_key, licensed_rx=licensed_rx, licensed_gate=licensed_gate, licensed_wl=licensed_wl, licensed_bl=licensed_bl)
        items.append({
            "pid": str(pid),   # id каталогу Toysi (ключ російського тексту); у XML не пишеться
            "id": str(item.get("vendor_code") or pid),
            "title_brand": title_brand,
            "title": normalize_title(with_brand(name, title_brand)),   # правило SEO 14.10: регістр без «крику» (feed_title_norm), ≤150 без обрізання слова
            "description": enrich_brand_only_description(pid, name, _clean_description(item.get("description", ""))[:5000] or name, item.get("category_name") or "", "uk"),
            "category_name": item.get("category_name") or "",   # для опису м'яких іграшок і product_type у Google XML
            "link": SITE_LINK_TEMPLATE.format(pid=pid),
            "image_link": image,
            "price": price_str,
            "price_band": price_band(float(price_str.split()[0])),   # custom_label_0 (лише Google-фід): за ЗВИЧАЙНОЮ ціною (під час акції price_str = стара), смуга стабільна
            "sale_price": sale_price,
            "sale_dates": sale_dates,
            "sale_dates_colon": sale_dates_colon,
            "availability": "in_stock" if stock > 0 else "out_of_stock",
            "condition": "new",
            "brand": brand,
            "gtin": gtin,
            "google_product_category": cat_id,
            "licensed_whitelisted": _lic_wl,   # службове: у XML не пишеться
        })
        stats["included"] += 1

    # Виключити репліки зброї (Правила торгівлі Meta/Google) — з усіх фідів на build_feed_items.
    before = len(items)
    items = [it for it in items if not is_weapon_replica(it["id"], it["title"])]
    excluded = before - len(items)
    if excluded:
        stats["weapon_replicas_excluded"] = excluded
        stats["included"] -= excluded
        print(f"[feed] Виключено реплік зброї (Правила торгівлі): {excluded}")

    # Доросла тематика («18+»): Google/Meta відхиляють (Restricted adult content), а повторні порушення шкодять здоров'ю акаунта Merchant Center.
    before = len(items)
    items = [it for it in items if not is_adult_product(it["title"])]
    adult = before - len(items)
    if adult:
        stats["adult_excluded"] = adult
        stats["included"] -= adult
        print(f"[feed] Виключено дорослу тематику (18+): {adult}")

    stats["licensed_returned"] = sum(1 for it in items if it.get("licensed_whitelisted"))
    return items, stats


def _price_labels() -> dict:
    """{offerId: 'vyhidni'|'ni'} зі знімка порівняння цін Google (gmc_price_competitiveness; рішення власника 13.11 «реклама лише вигідних»). Нема знімка/ключа/збій → {} (мітки не ставимо; фід як був). Ніколи не кидає."""
    try:
        import gmc_price_competitiveness as _gpc
        return _gpc.labels_for_feed()
    except BaseException as e:  # noqa: BLE001
        print(f"[Google] мітки вигідності пропущено ({type(e).__name__})", file=sys.stderr)
        return {}


def _build_xml(items: list) -> ET.Element:
    NS = "http://base.google.com/ns/1.0"
    _labels = _price_labels()
    ET.register_namespace("g", NS)
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = f"{SHOP_NAME} — товарний фід Google Merchant"
    ET.SubElement(channel, "link").text = SHOP_URL
    ET.SubElement(channel, "description").text = "Іграшки для дітей — PlutusToys"

    for it in items:
        entry = ET.SubElement(channel, "item")
        ET.SubElement(entry, f"{{{NS}}}id").text = it["id"]
        ET.SubElement(entry, "title").text = it["title"]
        ET.SubElement(entry, "description").text = it["description"]
        ET.SubElement(entry, "link").text = it["link"]
        ET.SubElement(entry, f"{{{NS}}}image_link").text = it["image_link"]
        ET.SubElement(entry, f"{{{NS}}}price").text = it["price"]
        site_sale.add_sale_tags(entry, NS, it)
        ET.SubElement(entry, f"{{{NS}}}availability").text = it["availability"]
        ET.SubElement(entry, f"{{{NS}}}condition").text = it["condition"]
        ET.SubElement(entry, f"{{{NS}}}brand").text = it["brand"]
        if it.get("gtin"):
            ET.SubElement(entry, f"{{{NS}}}gtin").text = it["gtin"]
        else:
            # без валідного GTIN/MPN: явно «no» — інакше GMC/Bing шлють попередження «відсутній ідентифікатор» (Аудитор 2026-10-03, п.8)
            ET.SubElement(entry, f"{{{NS}}}identifier_exists").text = "no"
        ET.SubElement(entry, f"{{{NS}}}google_product_category").text = it["google_product_category"]
        if it.get("category_name"):
            ET.SubElement(entry, f"{{{NS}}}product_type").text = f"Головна > {it['category_name']}"      # запит SEO п.4б: наш шлях категорії
        _size = feed_product_size.extract(it.get("title"), it.get("description"), it.get("category_name"))    # SEO 20.11: розмір м'якої іграшки дослівно з назви/опису (GMC «Добавить в описание: Размер»)
        if _size:
            ET.SubElement(entry, f"{{{NS}}}size").text = _size
        if it.get("price_band"):
            ET.SubElement(entry, f"{{{NS}}}custom_label_0").text = it["price_band"]                      # запит SEO 18.10: цінова смуга
        _lab = _labels.get(str(it.get("id"))) or ("ni" if _labels else None)       # є свіжий знімок, а товару в ньому нема → контрольної ціни нема → ni (специфікація Аудитора: «без контрольної ціни НЕ вигідний»); знімка нема → без мітки
        if _lab:
            ET.SubElement(entry, f"{{{NS}}}custom_label_1").text = _lab                                   # рішення власника 13.11: «реклама лише вигідних» (vyhidni = наша ціна ≤ контрольної Google, UA); custom_label_0 не чіпаємо

    return rss


def build_ru_items(items: list, russian_text: dict) -> tuple[list, dict]:
    """Російськомовна копія ТІЄЇ САМОЇ множини позицій: title/description — російські з Toysi lang=rus, решта полів (id, link на УКРАЇНСЬКУ сторінку, ціна, наявність, бренд,
    фото, condition, категорія, gtin) без змін. Позиція БЕЗ російської назви в ru-фід НЕ потрапляє (українську не підставляємо). Порожній російський опис → назва."""
    out, no_ru, same = [], 0, 0
    for it in items:
        ru = (russian_text or {}).get(it.get("pid")) or {}
        ru_name = (ru.get("name") or "").strip()
        if not ru_name:
            no_ru += 1
            continue
        if ru_name == (it.get("title") or "").strip():
            same += 1    # назва збіглась з українською (нейтральні слова/бренди) — це нормально, лише лічильник
        c = dict(it)
        c["title"] = normalize_title(with_brand(ru_name, it.get("title_brand") or ""))   # те саме рішення про марку, що й в укр-назві (feed_brand_title)
        c["description"] = enrich_brand_only_description(it.get("pid"), ru_name, _clean_description(ru.get("description", ""))[:5000] or ru_name, "", "ru")
        out.append(c)
    return out, {"ru_included": len(out), "ru_missing_skipped": no_ru, "ru_same_as_ukr": same}


def write_ru_feed(items: list, output_file: str = OUTPUT_FILE_RU, russian_text: dict | None = None) -> bool:
    """Best-effort: збій російського тексту/порожній результат НЕ чіпає основний фід і НЕ перезаписує вже опублікований ru-файл (restore-фолбек публікації).
    True — файл записано. Застарілий ru-файл з попереднього прогону видаляємо ПЕРЕД спробою: збій не має лишити старий файл, який публікація проштампує як свіжий (тоді він просто відсутній
    і лишається попередня опублікована версія з feed-data)."""
    try:
        try:
            os.remove(output_file)
        except FileNotFoundError:
            pass
        if russian_text is None:
            from generate_prom_feed import fetch_russian_text
            russian_text = fetch_russian_text()
        if not russian_text:
            print("[Google-RU] російський каталог порожній/недоступний — ru-фід НЕ оновлено.", file=sys.stderr)
            return False
        try:
            import google_rt_feed
            if google_rt_feed.gate_ru_on():
                russian_text, _rst = google_rt_feed.merge_ru_texts(russian_text, items)
                print(f"[Google-RU] RT: переклади використано {_rst['used']}, застарілих {_rst['stale']}, непридатних {_rst['bad']}, без перекладу {_rst['missing']}")
        except Exception as e:  # noqa: BLE001
            print(f"[Google-RU] RT переклади пропущено ({type(e).__name__}) — ru-фід лише з Toysi.", file=sys.stderr)
        ru_items, ru_stats = build_ru_items(items, russian_text)
        if not ru_items:
            print("[Google-RU] жодної позиції з російським текстом — ru-фід НЕ оновлено.", file=sys.stderr)
            return False
        root = _build_xml(ru_items)
        root.find("channel/description").text = "Игрушки для детей — PlutusToys"   # опис каналу російською (мова джерела даних у Merchant Center — російська)
        root.find("channel/title").text = f"{SHOP_NAME} — товарный фид Google Merchant (RU)"
        ET.indent(root, space="  ")
        xml_str = '<?xml version="1.0" encoding="UTF-8"?>' + chr(10) + ET.tostring(root, encoding="unicode")
        os.makedirs(os.path.dirname(output_file) or ".", exist_ok=True)
        tmp = output_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(xml_str)
        os.replace(tmp, output_file)             # атомарно
        print(f"[Google-RU] Готово: {output_file} — {ru_stats['ru_included']} позицій з {len(items)} "
              f"(без російського тексту пропущено {ru_stats['ru_missing_skipped']}; назва збіглась з українською {ru_stats['ru_same_as_ukr']}).")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[Google-RU] збій ({type(e).__name__}: {str(e)[:160]}) — ru-фід НЕ оновлено, основний не зачеплено.", file=sys.stderr)
        return False


def generate_google_feed(output_file: str = OUTPUT_FILE, limit: int = None) -> None:
    print("[Google] Завантажуємо каталог Toysi...")
    catalog = fetch_toysi_catalog()
    if not catalog:
        print("[Google] Каталог порожній — файл не створено.")
        return

    # top_catalog (Prom-відбір під ліміт підписки) далі потрібен ЛИШЕ побічним ефектам для Prom/репрайсера: мапі 301 зі старих
    # Prom-URL (resolve_own_product_links) і кешу категорій. САМ ФІД Google будується з feed_catalog = множини сайту.
    top_catalog = select_top_items(catalog)
    feed_catalog, feed_mode = select_feed_catalog(catalog, top_catalog)
    if limit:
        top_catalog = dict(list(top_catalog.items())[:limit])
        feed_catalog = dict(list(feed_catalog.items())[:limit])
    print(f"[Google] Відбір для фіда: {len(feed_catalog)} товарів (режим '{feed_mode}'); для порівняння, Prom-топ (ціль {SELECT_COUNT}): {len(top_catalog)}.")

    # ЗМІНЕНО 2026-07-17 (Autonomy-6): fetch_prom_products() тепер
    # ВИКЛИКАЄТЬСЯ ПЕРШИМ і НАВМИСНО — на відміну від попередньої версії,
    # де self-match свідомо рахувався ДО нього (тоді self-match був
    # незалежним GraphQL-пошуком без потреби в PROM_API_KEY). Новий
    # resolve_own_product_links() сам залежить від fetch_prom_products()
    # (бере звідти гарантований id за external_id, замість пошуку) — тож
    # PROM_API_KEY тепер потрібен і для self-match теж. Це прийнятно:
    # PROM_API_KEY — уже обов'язковий секрет для цього ж workflow
    # (prom_competitor_pricer.py та інші кроки), не нова залежність на
    # практиці.
    print("[Google] Завантажуємо реальний список товарів Prom (для фото та self-match)...")
    prom_products = fetch_prom_products_resilient()
    # Кеш для Meta/Bing феєдів того самого прогону (аудит PR #109) —
    # див. докстрінг save_prom_products_cache() вище.
    if prom_products and not PROM_FETCH_DEGRADED:   # застарілі дані не «відмиваємо» у свіжий mtime
        save_prom_products_cache(prom_products)
    # Індекс за external_id (vendorCode) — ключ, який реально використовує Prom API
    prom_by_external_id = {
        str(p.get("external_id")): p for p in prom_products.values()
        if p.get("external_id")
    } if isinstance(prom_products, dict) else {}

    print(f"[Google] Визначаємо реальні посилання на сторінки товарів ({len(top_catalog)} товарів)...")
    try:
        links = resolve_own_product_links(top_catalog, prom_by_external_id)
    except Exception as e:   # посилання фіда — рідні картки сайту; links потрібні лише мапі 301 → не валимо фід
        import traceback; traceback.print_exc()
        print(f"[Google] resolve_own_product_links збій ({type(e).__name__}: {str(e)[:120]}) — фід продовжує без них.", file=sys.stderr)
        links = {}

    # Autonomy-11/Vis-11: побічний ефект, без додаткових запитів (дані вже
    # в prom_by_external_id) — закриває категорії, що лишались на дефолтній
    # комісії через неоднозначність Toysi category_name (див. коментар над
    # build_prom_category_cache).
    category_cache = {}
    if prom_by_external_id:   # без даних Prom (API впав) кеш категорій не будуємо: це лише побічний ефект для репрайсера
        try:
            category_cache = build_prom_category_cache(top_catalog, prom_by_external_id)
        except Exception as e:
            import traceback; traceback.print_exc()
            print(f"[Google] build_prom_category_cache збій ({type(e).__name__}: {str(e)[:120]}) — пропущено.", file=sys.stderr)
    print(f"[Google] Кеш реальних Prom-категорій: {len(category_cache)} товарів.")

    prefetch_feed_photo_sizes(feed_catalog, prom_by_external_id)   # SEO 20.11: розміри Prom-фото/оригіналів Toysi у кеш (мережа лише тут; build_feed_items читає кеш)
    prom_price_overrides = load_fresh_prom_price_overrides()
    items, stats = build_feed_items(feed_catalog, prom_by_external_id, links, prom_price_overrides,
                                    load_fresh_prom_competitor_prices(), load_site_product_ids())

    ru_items = items      # російський фід: Toysi; RT додаються нижче лише за брамою GOOGLE_RU_RT_IN_FEED=1 і з готовим перекладом
    try:
        import google_rt_feed      # власник 10.11.2026: «РТ додай у гугл» — за брамою GOOGLE_RT_IN_FEED=1; збій (і імпорту) НЕ валить основний фід
        items = google_rt_feed.extend_items(items, sys.modules[__name__], "google")
        if google_rt_feed.gate_ru_on() and len(items) > len(ru_items):
            ru_items = ru_items + items[len(ru_items):]      # власник 10.11: «переклад робіть» — RT і в російський Google-фід (лише з наявним актуальним перекладом, брама GOOGLE_RU_RT_IN_FEED=1)
    except Exception as e:  # noqa: BLE001
        print(f"[Google] RT пропущено ({type(e).__name__}: {str(e)[:120]}) — фід лише з Toysi.", file=sys.stderr)

    root = _build_xml(items)
    ET.indent(root, space="  ")
    xml_str = ET.tostring(root, encoding="unicode")
    xml_str = f'<?xml version="1.0" encoding="UTF-8"?>\n{xml_str}'

    import os
    os.makedirs(os.path.dirname(output_file) or ".", exist_ok=True)
    with open(output_file, "w", encoding="utf-8") as f:
        f.write(xml_str)

    print(f"[Google] Готово! Збережено: {output_file}")
    write_ru_feed(ru_items, OUTPUT_FILE_RU if output_file == OUTPUT_FILE else output_file.replace(".xml", "_ru.xml"))
    print(f"[Google] У фіді: {stats['included']} з {stats['total_considered']} розглянутих")
    print(f"[Google] Пропущено — нема картки на власному сайті: {stats['not_on_site']}")
    print(f"[Google] Пропущено — ТМ «UNO» (претензія правовласника): {stats['trademark_blocked']}")
    print(f"[Google] Пропущено за ліцензійним переліком: {stats['licensed_excluded']} (гейт {'УВІМКНЕНО FEED_EXCLUDE_LICENSED=1' if licensed_gate_on() else 'ВИМКНЕНО (типово з 30.10, рішення власника)'})")
    print(f"[Google] Чорний список вендорів (MIC/Bambi, рішення власника 31.10; {'УВІМКНЕНО' if licensed_blocklist_on() else 'вимкнено FEED_LICENSED_VENDOR_BLOCKLIST=0'}): виключено з маркою {stats['licensed_vendor_blocked']} позицій")
    print(f"[Google] Білий список вендорів з ліцензією ({'УВІМКНЕНО' if licensed_whitelist_on() else 'вимкнено FEED_LICENSED_VENDOR_WHITELIST=0'}): повернено у фід {stats['licensed_returned']} позицій (пройшли гейт {stats['licensed_whitelisted']}); лишилось виключеними {stats['licensed_excluded']}")
    print(f"[Google] Пропущено — заборонені (ножі/зброя): {stats['forbidden']}; «Уцінка»: {stats['clearance']}; "
          f"виключені категорії: {stats['excluded_category']}; без залишку: {stats['out_of_stock']}; "
          f"збиткові за економікою сайту (внесок ≤ {FEED_MIN_SITE_CONTRIBUTION:g} ₴): {stats['site_unprofitable']}")
    print(f"[Google] Пропущено — без ціни: {stats['no_price']}")
    print(f"[Google] Ціна з index.json (= картка сайту): {stats['price_from_card']}; за формулою сайту (нема в індексі): {stats['price_from_formula']}")
    print(f"[Google] Пропущено — не знайдено впевненого посилання на сторінку: {stats['no_link_skipped']}")
    print(f"[Google] Пропущено — без фото: {stats['no_image']}")
    print(f"[Google] Без GTIN (пропущено поле, не весь товар): {stats['no_gtin']}")
    print(f"[Google] Бренд-фолбек на \"{SHOP_NAME}\" (vendor порожній у Toysi): {stats['no_brand_fallback']}")
    print(f"[Google] Категорія-фолбек на загальну \"Toys & Games\" (жодне keyword-правило не збіглось): {stats['category_fallback']}")


if __name__ == "__main__":
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else None
    generate_google_feed(limit=limit)
