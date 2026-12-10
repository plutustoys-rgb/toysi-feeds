import os
import sys
import time

import requests
import xml.etree.ElementTree as ET
from typing import Dict
from dotenv import load_dotenv
from name_normalize import normalize_display_name
from name_overrides import apply_name_override
import rt_desc_fixes      # точкові виправлення описів (RT і Toysi, site/rt_desc_fixes.json)

load_dotenv()

# ---------------------------------------------------------------------------
# Конфигурация поставщика Toysi — редактируй только здесь
# ---------------------------------------------------------------------------
TOYSI_API_KEY  = os.environ.get("TOYSI_API_KEY", "")


def _build_xml_url(api_key: str, lang: str = "ukr") -> str:
    return (
        "https://toysi.ua/feed-products-residue.php"
        f"?key={api_key}&vendor_code=prom&out_of_stock=2&picture=10"
        f"&lwh=yes&prom_cat=1&lang={lang}&vendor=yes&country=yes"
    )


TOYSI_XML_URL  = _build_xml_url(TOYSI_API_KEY) if TOYSI_API_KEY else ""

REQUEST_TIMEOUT = 60  # секунд — повний каталог ~70МБ, 30с часом замало навіть для lang=ukr

# ДОДАНО (2026-07-19, живо підтверджено): full-catalog-scan.timer на VPS
# провалювався ТРИ ночі поспіль (17-19.07, journalctl) з ІДЕНТИЧНИМ
# "[Toysi] Timeout" рівно біля 01:00 Kyiv щоразу — схоже на власне нічне
# обслуговування/бекап Toysi саме в цей час, не наша випадкова мережева
# проблема. Раніше жодного ретраю не було: один таймаут = 0 сканованих
# SKU за всю ніч. Короткий ретрай із паузою (типове вікно обслуговування
# — хвилини, не години) не додає ризику викликачам (той самий інтерфейс,
# той самий фолбек на {} якщо всі спроби провалились), лише підвищує
# шанс встигнути до кінця вікна.
TOYSI_FETCH_RETRIES = 2  # додаткові спроби ПІСЛЯ першої (разом — 3)
TOYSI_RETRY_DELAY = 45  # секунд між спробами

_TOYSI_TIMEOUT_MSG = (
    "[Toysi] ПОМИЛКА: не заданий TOYSI_API_KEY.\n"
    "  Локально: створіть файл .env у корені проєкту з рядком TOYSI_API_KEY=ваш_ключ\n"
    "  У GitHub Actions: додайте секрет TOYSI_API_KEY у Settings -> Secrets and variables -> Actions\n"
    "  Ключ можна знайти в особистому кабінеті toysi.ua, розділ API."
)


def fetch_toysi_catalog(lang: str = "ukr") -> Dict[str, dict]:
    """
    Скачивает XML-каталог от поставщика Toysi и возвращает словарь,
    где ключ — id товара Toysi (offer/@id, совпадает с vendorCode — см.
    _parse_xml), значение — dict с данными товара.

    lang="ukr" (за замовчуванням, як і завжди) — усі існуючі виклики без
    параметра поводяться ідентично до цього. lang="rus" — окремий, реально
    відмінний фід (перевірено 2026-07-11: 92% назв і 95% описів відрізняються
    від lang=ukr — Toysi справді надає окремий російський контент, не той
    самий текст під іншим прапорцем). Використовується ЛИШЕ в
    generate_prom_feed.py для заповнення <name>/<description> (Prom вимагає
    їх "російською" окремо від _ua-варіантів) — інші скрипти (prom_catalog_sync,
    auditor, competitor_pricing тощо) і далі викликають без lang і не
    платять зайвим ~70МБ запитом.
    """
    if not TOYSI_API_KEY:
        print(_TOYSI_TIMEOUT_MSG, file=sys.stderr)
        return {}

    url = _build_xml_url(TOYSI_API_KEY, lang) if lang != "ukr" else TOYSI_XML_URL
    attempts = TOYSI_FETCH_RETRIES + 1
    for attempt in range(1, attempts + 1):
        try:
            response = requests.get(url, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
        except requests.exceptions.Timeout:
            print(f"[Toysi] Timeout: сервер не ответил за {REQUEST_TIMEOUT}с "
                  f"(спроба {attempt}/{attempts})")
        except requests.exceptions.HTTPError as e:
            # Визначена відповідь сервера (напр. 401/500) — повторна спроба
            # відразу навряд чи допоможе, не ретраїмо.
            print(f"[Toysi] HTTP ошибка: {e.response.status_code} — {e.response.reason}")
            return {}
        except requests.exceptions.RequestException as e:
            print(f"[Toysi] Ошибка соединения: {e} (спроба {attempt}/{attempts})")
        else:
            return _parse_xml(response.content, lang)

        if attempt < attempts:
            time.sleep(TOYSI_RETRY_DELAY)

    return {}


class CatalogSizeError(Exception):
    """Каталог Toysi виглядає підозріло малим (можливо, усічений фід) —
    небезпечно як підстава для ДЕСТРУКТИВНОЇ дії (видалення/зміна ціни в
    Prom за критерієм членства в цьому каталозі)."""


# Повний каталог Toysi — ~29 325 SKU станом на 2026-07-11 (job de facto,
# коливається день у день, але не драматично). Поріг свідомо із запасом
# нижче цього, а не впритул — щоб звичайне денне коливання каталогу не
# спрацьовувало як хибна тривога, і водночас ловило усічений фід
# (напр. Toysi віддає лише частину товарів структурно валідним XML —
# без HTTP-помилки й без ET.ParseError, тому fetch_toysi_catalog() сам
# по собі це не виявляє й мовчки поверне неповний, але "успішний" словник).
TOYSI_EXPECTED_MIN_SIZE = 25_000


def assert_catalog_size_sane(catalog: Dict[str, dict], min_expected: int = TOYSI_EXPECTED_MIN_SIZE) -> None:
    """Викликати ПЕРЕД тим, як довіряти каталогу Toysi як підставою для
    видалення товару в Prom чи зміни ціни — НЕ всередині fetch_toysi_catalog()
    самого (більшість викликачів лише генерують файл, де найгірший наслідок
    усіченого фетчу самокоригується наступним успішним запуском без побічних
    ефектів на живому кабінеті — цей запобіжник потрібен ЛИШЕ там, де
    результат веде до односторонньої дії в Prom)."""
    if len(catalog) < min_expected:
        raise CatalogSizeError(
            f"Каталог Toysi має лише {len(catalog)} товарів (очікується "
            f"щонайменше {min_expected}) — схоже на усічений фід. "
            "Дії, що спираються на членство в цьому каталозі, скасовано."
        )


def _parse_bool_tag(text) -> "bool | None":
    """"true"/"false" (без урахування регістру й пробілів) -> True/False; тега нема / інше значення -> None.
    None = «невідомо» (НЕ False): споживач (competitor_pricing.toysi_cost_discounted_price) тоді лишається на старому фолбеку."""
    if text is None:
        return None
    t = text.strip().lower()
    if t == "true":
        return True
    if t == "false":
        return False
    return None


def _parse_ostatok(raw: str) -> int:
    """
    Перетворює рядок залишку Toysi на ціле число.
    "1 шт." -> 1,  "10...50 шт." -> 10 (беремо мінімум діапазону),  "" -> 0
    """
    import re
    nums = re.findall(r"\d+", raw)
    return int(nums[0]) if nums else 0


def _parse_ostatok_max(raw: str) -> int:
    """Верхня межа залишку Toysi: "10...50 шт." -> 50, "1 шт." -> 1, "" -> 0. Для перевірки залишку при оформленні (відмовляємо лише коли замовлено БІЛЬШЕ за верхню межу діапазону)."""
    import re
    nums = [int(n) for n in re.findall(r"\d+", raw)]
    return max(nums) if nums else 0


_VENDOR_PARAM_NAMES = {"бренд", "торгова марка", "виробник", "марка", "brand"}

def _extract_vendor_from_params(params: list) -> str:
    for name, value in params:
        if name.strip().lower() in _VENDOR_PARAM_NAMES:
            return value.strip()
    return ""


def _parse_xml(xml_content: bytes, lang: str = "ukr") -> Dict[str, dict]:
    """
    Парсит YML-совместимый XML от Toysi.
    Ключ возвращаемого словаря — id товара Toysi (offer/@id).
    """
    try:
        root = ET.fromstring(xml_content)
    except ET.ParseError as e:
        print(f"[Toysi] Ошибка парсинга XML: {e}")
        return {}

    # YML: <yml_catalog><shop><offers><offer id="..."> — ищем на любой глубине
    offers = root.findall(".//offer")
    if not offers:
        print("[Toysi] Тег <offer> не найден — проверь структуру XML")
        return {}

    # Parse <categories> block for name lookup
    cat_names: Dict[str, str] = {}
    for cats_el in root.findall(".//categories"):
        for cat in cats_el.findall("category"):
            cid   = (cat.get("id") or "").strip()
            cname = (cat.text or "").strip()
            if cid:
                cat_names[cid] = cname

    catalog: Dict[str, dict] = {}

    for offer in offers:
        product_id  = offer.get("id") or offer.findtext("vendorCode", "").strip()
        vendor_code = offer.findtext("vendorCode", "").strip()
        # Гомогліфна чистка назви (SEO 2026-08-23, name_normalize): латиниця-маска під кирилицю
        # робить товар невидимим у пошуку. У джерелі — щоб чистими були ВСІ фіди + дедуп Rozetka +
        # соц (meta_feed) консистентно. lang-aware: ukr → ще «антистресс»→«антистрес»; rus (окремий
        # запит для Prom <name>) → ні, бо в російській «антистресс» правильний. Гомогліфи+пробіли — в обох.
        name        = normalize_display_name(offer.findtext("name", "").strip(), ukr_spelling=(lang != "rus"))
        # Курована таблиця виправлень поіменно (SEO 2026-08-23, name_overrides): повні переклади рос.→укр,
        # «элем.»→«елем.», випадки поза правилом гомогліфів. ЛИШЕ укр. назва (не чіпає рос. поле Prom <name>).
        name        = apply_name_override(product_id, name, ukr_spelling=(lang != "rus"))
        price       = offer.findtext("price", "").strip()

        ostatok_node = offer.findtext("ostatok")
        ostatok_raw = (ostatok_node if ostatok_node is not None else "0").strip()
        stock_known = ostatok_node is not None and any(ch.isdigit() for ch in ostatok_node)   # поля нема або без жодної цифри = залишок НЕВІДОМИЙ (для сайту: «0» не писати)
        stock       = _parse_ostatok(ostatok_raw)
        stock_max   = _parse_ostatok_max(ostatok_raw)

        pictures    = [p.text.strip() for p in offer.findall("picture") if p.text and p.text.strip()]
        description = offer.findtext("description", "").strip()
        description = rt_desc_fixes.apply_fixes(product_id, description)      # точкові виправлення опису Toysi (site/rt_desc_fixes.json, ключ — числовий id; SEO 10.12.2026)
        barcode     = offer.findtext("barcode", "").strip()
        category_id = offer.findtext("categoryId", "").strip()
        params      = [(p.get("name", ""), p.text or "") for p in offer.findall("param") if p.get("name")]

        vendor = offer.findtext("vendor", "").strip()
        if not vendor:
            vendor = _extract_vendor_from_params(params)

        country = offer.findtext("country", "").strip()
        # ДОДАНО (2026-07-30): тег <date> Toysi — дата надходження новинки (ISO, порожня
        # для не-новинок). Раніше відкидався; тепер потрібен для кроку "найновіші" у
        # порядку відбору EVA (пряме рішення власника).
        date = offer.findtext("date", "").strip()
        # ДОДАНО (2026-11-16, рішення власника щодо собівартості): тег <isImport> Toysi (true/false; тега нема -> None).
        # Знижка Toysi по товару відома лише ПІСЛЯ продажу; виміряно 16.11 на 117 SKU зі спостереженою знижкою:
        # isImport=true -> 15 % у 40 із 40, isImport=false -> 5 % у 61 із 77 (15 % у 13, 0 % у 3).
        # Споживач — ЛИШЕ competitor_pricing.toysi_cost_discounted_price (собівартість), не база ціни сайту/EVA.
        is_import = _parse_bool_tag(offer.findtext("isImport"))

        catalog[product_id] = {
            "id":            product_id,
            "supplier":      "Toysi",
            "vendor_code":   vendor_code,
            "name":          name,
            "price":         price,
            "stock":         stock,
            "stock_known":   stock_known,
            "stock_max":     stock_max,   # верхня межа діапазону залишку («5...10 шт.» → 10); для перевірки при оформленні (stock_snapshot)
            "pictures":      pictures,
            "description":   description,
            "vendor":        vendor,
            "country":       country,
            "barcode":       barcode,
            "category_id":   category_id,
            "category_name": cat_names.get(category_id, ""),
            "params":        params,
            "date":          date,
            "is_import":     is_import,   # True/False/None (тега нема) — див. коментар вище
        }

    print(f"[Toysi] Загружено товаров: {len(catalog)}")
    return catalog


if __name__ == "__main__":
    catalog = fetch_toysi_catalog()
    if catalog:
        example = next(
            (item for item in catalog.values() if item["stock"] > 0),
            next(iter(catalog.values()))
        )
        print(f"ID:      {example['id']}")
        print(f"Назва:   {example['name']}")
        print(f"Ціна:    {example['price']} грн")
        print(f"Залишок: {example['stock']} шт")
