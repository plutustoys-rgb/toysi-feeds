"""epicentr_estimate.py — оцінка габаритів/ваги упаковки й країни для фіду Епіцентру там, де в картці Toysi цих даних НЕМАЄ.

Рішення власника 26.12.2026: «логічно додати всі недостаючі параметри та збільшити фід» (вага/габарити оцінюються за логікою товару;
спершу ФАКТИ картки, оцінка — лише на їхній відсутності; усе оцінене рахується окремо в звіті генератора: `estimated_*`).

Правила (таблиця `epicentr_estimates.json`, будується з ФАКТІВ каталогу — товари, що мають і габарити, і вагу з упаковкою в описі Toysi;
оцінки в таблицю не повертаються, тож похибка не накопичується):
  1. Група подібних товарів: (категорія Toysi + бренд) якщо ≥ MIN_CV_GROUP фактичних товарів, інакше категорія Toysi якщо ≥ MIN_GROUP,
     інакше листок Епіцентру якщо ≥ MIN_GROUP, інакше — оцінки нема (товар не йде).
  2. Вага = обʼєм коробки × щільність групи, але не більше 95-го процентиля фактичної ваги групи (щоб великий габарит не дав
     нереальні кілограми). Щільність = 75-й процентиль (г/см³) фактичних товарів групи: свідомо «з запасом»
     (доставку рахують за вагою; заниження гірше за завищення). Обраний рівень виміряно leave-one-out на 13 тис. фактичних товарів
     (див. SYSTEM_MAP): процентиль 0,5 занижує майже половину, 0,75 — чверть (і лише 5 % більш ніж удвічі), 0,9 завищує утричі у третини.
  3. Габарити, коли їх нема взагалі = габарити коробки «медіанного» (за обʼємом) фактичного товару групи.
  4. Країна, коли її нема в картці = країна бренду, ЛИШЕ якщо всі ≥ MIN_COUNTRY_FACTS фактичних товарів бренду мають одну й ту саму
     країну (одностайно; бренд зі змішаним походженням, напр. MIC Китай/Україна, країну НЕ отримує).
Таблицю будує `python epicentr_estimate.py build --cat-pickle <каталог.pkl>` (той самий формат, що в epicentr_attr_fill_tool)."""
from __future__ import annotations

import argparse
import json
import math
import pickle
from collections import Counter, defaultdict
from pathlib import Path

import epicentr_desc_parse as dp

HERE = Path(__file__).resolve().parent
TABLE_FILE = HERE / "epicentr_estimates.json"

MIN_CV_GROUP = 5            # (категорія + бренд): мін. фактичних товарів
MIN_GROUP = 9               # категорія Toysi / листок Епіцентру: мін. фактичних товарів
DENSITY_Q = 0.75            # квантиль щільності (г/см³) — «з запасом», обґрунтування у докстрингу
CAP_Q = 0.95                # оцінена вага не перевищує 95-й процентиль фактичної ваги групи (щоб щільність великого габариту не дала нереальні кг)
MIN_COUNTRY_FACTS = 5       # бренд→країна: мін. товарів із країною, і всі з однаковою
W_MIN_G, W_MAX_G = dp._W_MIN_G, dp._W_MAX_G
D_MIN_MM, D_MAX_MM = dp._D_MIN_MM, dp._D_MAX_MM


def vol_cm3(dims_mm) -> float:
    """Габарити в ММ -> обʼєм у см³ (мм·мм·мм / 1000)."""
    return dims_mm[0] * dims_mm[1] * dims_mm[2] / 1000.0


def _quantile(values, q: float) -> float:
    vs = sorted(values)
    k = (len(vs) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return vs[lo] + (vs[hi] - vs[lo]) * (k - lo)


def _norm_vendor(v) -> str:
    return " ".join(str(v or "").lower().split())


def _group_record(facts: list) -> dict:
    """facts — [(dims_mm, weight_g), …] -> {"n", "dens": p75 г/см³, "dims_mm": габарити медіанного за обʼємом}."""
    dens = [w / vol_cm3(d) for d, w in facts]
    by_vol = sorted(facts, key=lambda f: vol_cm3(f[0]))
    med = by_vol[len(by_vol) // 2][0]
    return {"n": len(facts), "dens": round(_quantile(dens, DENSITY_Q), 5), "dims_mm": [round(x, 1) for x in med],
            "wcap": round(_quantile([w for _d, w in facts], CAP_Q), 1)}


def build_table(rows: list) -> dict:
    """rows: [{"cat": id_категорії_Toysi, "vendor": str, "leaf": код_листка|None, "dims": (L,W,H)мм|None, "w": г|None, "country": str|None}]."""
    cv, cat, leaf = defaultdict(list), defaultdict(list), defaultdict(list)
    ctry = defaultdict(Counter)
    for r in rows:
        v = _norm_vendor(r.get("vendor"))
        if r.get("country") and v:
            ctry[v][str(r["country"]).strip()] += 1
        if not (r.get("dims") and r.get("w")):
            continue
        f = (tuple(r["dims"]), float(r["w"]))
        cv[f"{r['cat']}|{v}"].append(f)
        cat[str(r["cat"])].append(f)
        if r.get("leaf"):
            leaf[str(r["leaf"])].append(f)
    table = {
        "_about": "Оцінки габаритів/ваги/країни для фіду Епіцентру. Будує epicentr_estimate.py build з ФАКТІВ каталогу Toysi; не редагувати вручну.",
        "params": {"MIN_CV_GROUP": MIN_CV_GROUP, "MIN_GROUP": MIN_GROUP, "DENSITY_Q": DENSITY_Q, "CAP_Q": CAP_Q, "MIN_COUNTRY_FACTS": MIN_COUNTRY_FACTS},
        "cv": {k: _group_record(v) for k, v in cv.items() if len(v) >= MIN_CV_GROUP},
        "cat": {k: _group_record(v) for k, v in cat.items() if len(v) >= MIN_GROUP},
        "leaf": {k: _group_record(v) for k, v in leaf.items() if len(v) >= MIN_GROUP},
        "country_by_vendor": {v: c.most_common(1)[0][0] for v, c in ctry.items()
                              if sum(c.values()) >= MIN_COUNTRY_FACTS and len(c) == 1},
    }
    return table


def load_table(path: Path = TABLE_FILE) -> dict:
    try:
        t = json.loads(Path(path).read_text(encoding="utf-8"))
        return t if isinstance(t, dict) else {}
    except (OSError, ValueError):
        return {}


def _pick_group(table: dict, cat_id, vendor, leaf):
    """Повертає (запис_групи, правило) або (None, None). Правила: cv > cat > leaf."""
    v = _norm_vendor(vendor)
    for kind, key in (("cv", f"{cat_id}|{v}"), ("cat", str(cat_id)), ("leaf", str(leaf or ""))):
        rec = (table.get(kind) or {}).get(key)
        if rec:
            return rec, kind
    return None, None


def estimate_pack(table: dict, cat_id, vendor, leaf, dims, weight):
    """dims — (L,W,H) мм з фактів або None; weight — г із фактів або None.
    Повертає None (оцінити нема за чим) або {"dims": (L,W,H), "weight": г, "est_dims": bool, "est_weight": bool, "rule": cv|cat|leaf}.
    Факти НІКОЛИ не перезаписуються: оцінюється лише те, чого нема."""
    if dims and weight:
        return {"dims": tuple(dims), "weight": weight, "est_dims": False, "est_weight": False, "rule": ""}
    rec, rule = _pick_group(table, cat_id, vendor, leaf)
    if not rec:
        return None
    est_dims = not dims
    out_dims = tuple(dims) if dims else tuple(rec["dims_mm"])
    est_weight = weight is None
    out_w = weight
    if est_weight:
        out_w = round(min(rec["dens"] * vol_cm3(out_dims), rec.get("wcap") or W_MAX_G), 1)
    if not all(D_MIN_MM <= x <= D_MAX_MM for x in out_dims) or not (W_MIN_G <= out_w <= W_MAX_G):
        return None
    return {"dims": out_dims, "weight": out_w, "est_dims": est_dims, "est_weight": est_weight, "rule": rule}


def estimate_country(table: dict, vendor):
    """Країна бренду, якщо всі факти одностайні; інакше None."""
    return (table.get("country_by_vendor") or {}).get(_norm_vendor(vendor))


def _rows_from_catalog(ua: dict, ru: dict) -> list:
    import generate_epicentr_feed as g
    d = g.Dicts()
    rows = []
    for pid, it in ua.items():
        s1 = dp.parse_specs(it.get("description") or "")
        s2 = dp.parse_specs((ru.get(pid) or {}).get("description") or "")
        dims = g._dim_params(it) or s1.get("dims_mm") or s2.get("dims_mm")
        w = next((s["weight_g"] for s in (s1, s2) if s.get("weight_g") and s.get("weight_kind") != "nopack"), None)
        country = (it.get("country") or s1.get("country") or s2.get("country") or "").strip() or None
        try:
            cat, _why = g.category_for(it, d)
        except Exception:
            cat = None
        rows.append({"cat": it.get("category_id"), "vendor": it.get("vendor"), "leaf": (cat or {}).get("code"),
                     "dims": dims, "w": w, "country": country})
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("build",))
    ap.add_argument("--cat-pickle", required=True, help="pickle (ua, ru) — каталог Toysi")
    ap.add_argument("--out", default=str(TABLE_FILE))
    a = ap.parse_args(argv)
    ua, ru = pickle.load(open(a.cat_pickle, "rb"))
    table = build_table(_rows_from_catalog(ua, ru))
    Path(a.out).write_text(json.dumps(table, ensure_ascii=False, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    print({k: len(v) for k, v in table.items() if isinstance(v, dict) and k != "params"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
