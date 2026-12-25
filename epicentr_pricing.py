"""Ціноутворення для Епіцентру — ОКРЕМА логіка (рішення власника 14.12.2026, дослівно: «для епіцентра повністю усе своє,
ніякого порівняння з іншими майданчиками. Бере вартість конкурента − 3 грн. Кількість товарів не обмежена.
Тарифи шукай самостійно»; підтверджено: «роби повний фід»).

Правила (усі — з рішення власника або дзеркало вже чинних правил Prom, названо нижче):
  • конкурент = мінімальна ціна НА ЕПІЦЕНТРІ серед усіх продавців (epicentr_market_price.json, збір 1 раз/тиж.);
    кандидат = конкурент − PRICE_STEP (3 ₴; рішення власника).
  • нижня межа при конкуренті = cost·(1+0,03) + кандидат·комісія — та сама канонічна формула, що й Prom
    (competitor_pricing.canonical_competitor_floor; «3 %» = MIN_PROFIT_COMPETITOR_FLOOR; власник: «собівартість з комісією і 3 %»).
  • без конкурента (або дані застарілі): ціна = max(cost·1,75; cost·1,25/(1−комісія)) — дзеркало Prom-шляху «без конкурента»
    (NO_COMPETITOR_MULT, MIN_PROFIT 25 %; власник: «підлога + 25 % маржі, не менше cost×1,75»).
  • комісія Епіцентру — за КАТЕГОРІЄЮ та ДІАПАЗОНОМ ЦІНИ (epicentr_commissions.json, знято з публічного тарифу
    core-api.epicentrm.com.ua …/commissions/tree 14.12.2026, «Відсоток роялті з 01.08.2026»; береться на всю ціну, коли ціна
    ≥ порогу діапазону). Окремого еквайрингу в Епіцентрі нема (комісія стягується лише з виконаних замовлень).
  • абсолютний запобіжник «продаж не нижче собівартості»: чиста виручка після комісії ≥ cost (як у Prom).
Жодних посилань на ціни Prom/Rozetka/сайту тут нема й бути не повинно.

Собівартість (cost) передає викликач (для Toysi — competitor_pricing.real_toysi_cost); тут лише формула.
"""
from __future__ import annotations

import json
import math
import os
from datetime import date, datetime

PRICE_STEP = 3.0                 # рішення власника 14.12.2026
MIN_PROFIT_COMPETITOR_FLOOR = 0.03   # «+3 %» (рішення власника; те саме значення, що в Prom)
MIN_PROFIT = 0.25                # маржа в шляху «без конкурента»
NO_COMPETITOR_MULT = 1.75
DEFAULT_COMMISSION = 0.15        # «Дитячі товари» та корінь тарифу = 15 %; фолбек, коли категорії нема в таблиці
# Дані цін ринку збираються 1 раз/тиждень (задачі PlutusToys_EpicentrMarketCrawl/Match, нд). Три пропущені цикли = 21 день:
# старіші дані не використовуємо (ціна йде шляхом «без конкурента»), а генератор це показує в звіті.
MARKET_MAX_AGE_DAYS = 21

# ПОЛІТИКА для двох випадків, які власник ще має підтвердити (питання від 25.12.2026; виміряно на 10 757 товарах у наявності:
# конкурент є у 1 325 (1 144 — «−3» дає маржу ≥3 %; 181 — нижче підлоги, з них 157 у збиток), без конкурента — 9 432). Значення нижче —
# РЕКОМЕНДАЦІЯ; зміна політики = зміна цих двох рядків окремим PR після слова власника.
#   FLOOR_BELOW_COMPETITOR: "skip" — не викладати товар, де «конкурент −3» нижче підлоги; "list" — викласти за підлогою (вище ринку).
#   NO_COMPETITOR:          "formula" — викладати за формулою «без конкурента» (див. decide_price); "skip" — не викладати.
FLOOR_BELOW_COMPETITOR = "skip"
NO_COMPETITOR = "formula"

_HERE = os.path.dirname(os.path.abspath(__file__))
_COMM_PATH = os.path.join(_HERE, "epicentr_commissions.json")
_COMM_CACHE: dict | None = None


def load_commissions(path: str | None = None) -> dict:
    """{код_категорії_PIM: {"v": база_%, "r": [[поріг_грн, %], ...]}}. Нема файлу -> {} (усі категорії = DEFAULT)."""
    global _COMM_CACHE
    if path is None and _COMM_CACHE is not None:
        return _COMM_CACHE
    p = path or _COMM_PATH
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    table = data.get("categories", data) if isinstance(data, dict) else {}
    if path is None:
        _COMM_CACHE = table
    return table


def commission_rate(category_code: str | None, price: float, table: dict | None = None) -> float:
    """Частка комісії (0,15 = 15 %) для категорії при ціні `price`. Невідома категорія -> DEFAULT_COMMISSION."""
    tbl = load_commissions() if table is None else table
    ent = tbl.get(str(category_code)) if category_code is not None else None
    if not ent:
        return DEFAULT_COMMISSION
    pct = float(ent.get("v", DEFAULT_COMMISSION * 100))
    for threshold, rate in sorted(ent.get("r") or [], key=lambda x: float(x[0])):
        if price >= float(threshold):
            pct = float(rate)
    return pct / 100.0


def max_commission(category_code: str | None, table: dict | None = None) -> float:
    """Найвища ставка категорії (для консервативної нижньої межі, коли ціна ще невідома)."""
    tbl = load_commissions() if table is None else table
    ent = tbl.get(str(category_code)) if category_code is not None else None
    if not ent:
        return DEFAULT_COMMISSION
    vals = [float(ent.get("v", DEFAULT_COMMISSION * 100))] + [float(r[1]) for r in (ent.get("r") or [])]
    return max(vals) / 100.0


def _ceil2(x: float) -> float:
    return math.ceil(round(x * 100, 6)) / 100.0


def competitor_usable(entry: dict | None, today: date | None = None) -> float | None:
    """Мінімальна ціна конкурента з запису epicentr_market_price.json, якщо вона придатна: число > 0, рівень confirmed/likely,
    не старіша за MARKET_MAX_AGE_DAYS. Інакше None (-> шлях «без конкурента»)."""
    if not entry:
        return None
    if entry.get("confidence") not in ("confirmed", "likely"):
        return None
    try:
        mp = float(entry.get("min_price"))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(mp) or mp <= 0:
        return None
    upd = entry.get("updated")
    if upd:
        try:
            d = datetime.strptime(str(upd)[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
        age = ((today or date.today()) - d).days
        if age > MARKET_MAX_AGE_DAYS or age < 0:                     # застаріла або «з майбутнього» дата -> ненадійно
            return None
    return mp


def decide_price(cost: float, category_code: str | None, competitor_min: float | None = None,
                 table: dict | None = None) -> dict:
    """Ціна для Епіцентру. Повертає {price, floor, category, commission, margin_pct, competitor_price}.
    category: 'undercut' (ціна = конкурент−3), 'floor' (нижня межа вища за кандидата -> ціна = нижня межа, вище ринку),
    'no_competitor'. Некоректна собівартість (≤0) -> ValueError (генератор такий товар пропускає й рахує)."""
    if not cost or cost <= 0:
        raise ValueError("cost must be > 0")
    if competitor_min is None:
        # Шлях «без конкурента»: комісія залежить від ціни -> беремо НАЙВИЩУ ставку категорії (безпечний надлишок маржі).
        comm = max_commission(category_code, table)
        floor = _ceil2(cost * (1 + MIN_PROFIT) / (1 - comm))
        price = _ceil2(max(cost * NO_COMPETITOR_MULT, floor))
        cat = "no_competitor"
        comm = commission_rate(category_code, price, table)       # фактична ставка при фінальній ціні (для звітної маржі)
    else:
        candidate = round(competitor_min - PRICE_STEP, 2)
        comm = commission_rate(category_code, max(candidate, 0.0), table)
        floor = round(cost * (1 + MIN_PROFIT_COMPETITOR_FLOOR) + candidate * comm, 2)
        if floor >= candidate:
            price, cat = _ceil2(floor), "floor"
        else:
            price, cat = round(candidate, 2), "undercut"
        comm = commission_rate(category_code, price, table)
    # Запобіжник «чиста виручка після комісії ≥ собівартість» (комісія — за фінальною ціною).
    if comm < 1:
        safe = _ceil2(cost / (1 - comm))
        if price < safe:
            price, cat = safe, "floor"
            comm = commission_rate(category_code, price, table)
    net = price * (1 - comm)
    return {
        "price": price,
        "floor": round(floor, 2),
        "category": cat,
        "commission": round(comm, 4),
        "margin_pct": round((net - cost) / cost * 100, 1),
        "competitor_price": competitor_min,
    }
