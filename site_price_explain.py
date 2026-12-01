#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""site_price_explain.py — розклад ціни сайту по кроках для ОДНОГО товару (запит власника 01.12.2026: «покажи на останньому товарі»).

ТІЛЬКИ ЧИТАННЯ: нічого не пише, у мережу ходить лише за каталогом Toysi (parser.fetch_toysi_catalog), якщо не дано --catalog-json.
Показує: каталожна ціна Toysi → знижка → собівартість з «Збіркою» → формула ×1,5 → підлога (собівартість ×1,03) → ринкова (контрольна Google − 3 ₴)
→ стеля +20 % → підсумок, і ІСТОРІЮ контрольної ціни Google по днях із reports/gmc/gmc_price_detail_<дата>.csv (наша ціна в Google, контрольна, клас).
Підсумок звіряється з competitor_pricing.site_retail_price(item): розбіжність друкується червоним рядком (захист від дрейфу копії формули).

CLI: python site_price_explain.py 230051                    # каталог тягнеться з Toysi
     python site_price_explain.py 230051 --catalog-json f   # каталог-словник {id: item} з файлу (для тестів/офлайн)
     python site_price_explain.py 230051 --days 14          # довжина історії
Ворота SITE_MARKET_PRICE беруться з середовища процесу, як у будівника сайту (на VPS: SITE_MARKET_PRICE=1 python ...).
"""
import csv
import json
import math
import os
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
GMC_DIR = Path(os.environ.get("GMC_REPORT_DIR", str(HERE / "reports" / "gmc")))


def load_history(pid: str, days: int = 14, gmc_dir: Path = GMC_DIR) -> list:
    """[(дата 'YYYY-MM-DD', наша ціна в Google | None, контрольна | None, клас)] з gmc_price_detail_*.csv, старіші → новіші; дні без рядка товару пропускаються."""
    out = []
    try:
        files = sorted(Path(gmc_dir).glob("gmc_price_detail_*.csv"))[-max(1, int(days)):]
    except OSError:
        return out
    for f in files:
        date = f.stem.replace("gmc_price_detail_", "")
        try:
            with open(f, encoding="utf-8-sig", newline="") as fh:
                for row in csv.DictReader(fh):
                    if str(row.get("offer_id", "")).strip() == str(pid):
                        def _f(x):
                            try:
                                return float(x) if x not in (None, "") else None
                            except ValueError:
                                return None
                        out.append((date, _f(row.get("our_price_uah")), _f(row.get("benchmark_price_uah")), row.get("class", "")))
                        break
        except OSError:
            continue
    return out


def explain(item: dict, bench: float | None) -> dict:
    """Кроки формули ціни сайту для item при контрольній ціні bench (None = нема). Повертає словник чисел; підсумок звіряй із site_retail_price."""
    import competitor_pricing as cp
    disc = cp.toysi_discounted_price(item)                       # база ціни сайту (знижена ціна Toysi)
    base = math.ceil(disc * cp.SITE_PRICE_MULT)                  # крок 1: ×1,5
    cost = cp.real_toysi_cost(item)                              # собівартість з «Збіркою»
    floor = math.ceil(cost * (1 + cp.SITE_MIN_MARGIN)) if cost and cost > 0 else None   # крок 2: підлога
    formula = int(max(base, floor)) if floor else int(base)
    target = cap = market = None
    if bench is not None and bench > 0:
        target = int(math.floor(bench - cp.SITE_MARKET_DISCOUNT_UAH + 1e-9))     # крок 3: контрольна − 3 ₴
        cap = formula * cp.SITE_MARKET_MAX_UP                                    # крок 4: стеля +20 % до формули
        market = int(formula) if target > cap else int(max(floor or 0, target))
    final = market if market is not None else formula
    which = ("формула ×1,5" if market is None else "стеля +20 % → формула" if target > cap else "підлога (ринкова нижча за підлогу)" if target < (floor or 0) else "ринкова: контрольна − 3 ₴")
    return {"catalog_price": item.get("price"), "discounted": round(disc, 2), "cost": round(cost, 2) if cost else cost, "base_x15": base, "floor": floor,
            "formula": formula, "bench": bench, "target": target, "cap": round(cap, 2) if cap else cap, "final": final, "which": which}


def render(pid: str, item: dict, ex: dict, history: list, actual: int | None, gate_on: bool) -> str:
    L = [f"Ціна сайту для товару {pid}: {item.get('name', '')[:80]}",
         f"  каталожна ціна Toysi (без знижки)  {ex['catalog_price']}",
         f"  знижена ціна Toysi (база сайту)     {ex['discounted']}",
         f"  собівартість з «Збіркою» 15 ₴       {ex['cost']}",
         f"  1) формула ×1,5                     {ex['base_x15']}",
         f"  2) підлога (собівартість ×1,03)     {ex['floor']}",
         f"     формульна ціна = max(1; 2)       {ex['formula']}",
         f"  3) контрольна Google (свіжий знімок) {ex['bench']}  → контрольна − 3 = {ex['target']}",
         f"  4) стеля +20 % до формули            {ex['cap']}",
         f"  ПІДСУМОК ціни сайту: {ex['final']}  [{ex['which']}]  (ворота SITE_MARKET_PRICE {'УВІМК' if gate_on else 'ВИМК у цьому процесі'})"]
    if actual is not None and actual != ex["final"]:
        L.append(f"  ‼ site_retail_price() дає {actual}, а розклад {ex['final']} — формула в цьому файлі розійшлась із competitor_pricing, перевір")
    if history:
        L.append("  Історія (reports/gmc/gmc_price_detail_*.csv): дата | наша ціна в Google | контрольна Google | контрольна − 3 | клас")
        for d, ours, b, cls in history:
            tgt = int(math.floor(b - 3 + 1e-9)) if b else None
            L.append(f"    {d} | {ours} | {b} | {tgt} | {cls}")
    else:
        L.append("  Історії контрольної ціни по цьому товару в gmc_price_detail_*.csv немає.")
    return "\n".join(L)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-"):
        print(__doc__)
        return 2
    pid = argv[0]
    days = 14
    cat_json = None
    if "--days" in argv:
        days = int(argv[argv.index("--days") + 1])
    if "--catalog-json" in argv:
        cat_json = argv[argv.index("--catalog-json") + 1]
    if cat_json:
        catalog = json.load(open(cat_json, encoding="utf-8"))
    else:
        import parser as tp
        catalog = tp.fetch_toysi_catalog()
    item = catalog.get(pid) or catalog.get(str(pid))
    if not isinstance(item, dict):
        print(f"Товару {pid} немає в каталозі Toysi.")
        return 1
    import competitor_pricing as cp
    import gmc_price_competitiveness as g
    bench = g.load_benchmarks().get(str(item.get("vendor_code") or item.get("id") or pid)) if cp.site_market_price_on() else None
    ex = explain(item, bench)
    try:
        actual = int(cp.site_retail_price(item))
    except Exception:  # noqa: BLE001
        actual = None
    print(render(pid, item, ex, load_history(pid, days), actual, cp.site_market_price_on()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
