"""Одноразовий збирач epicentr_commissions.json (комісії Епіцентру за категоріями PIM і діапазонами цін).

Джерело: публічний тариф «Відсоток роялті по категоріям з 01.08.2026» — GET core-api.epicentrm.com.ua/v1/billing/tariffs/
default/commissions/tree (кабінет admin.epicentrm.com.ua/public/commissions; дерево тарифу має ВЛАСНІ id, що НЕ збігаються з
кодами PIM — тож зіставлення за повним шляхом назв). Вхід: дамп листків «шлях|база_%|поріг_грн:%,...» (рядок на листок,
з get_page_text сторінки тарифу) і epicentr_market/leaf_paths.json (шлях PIM -> код). Вихід: epicentr_commissions.json.
Запуск: python epicentr_commissions_build.py <dump.json|txt> [leaf_paths.json] [out.json]
"""
import json
import sys
from datetime import date


def parse_dump(path: str) -> dict:
    raw = open(path, encoding="utf-8").read()
    try:
        data = json.loads(raw)
        text = "\n".join(x.get("text", "") for x in data) if isinstance(data, list) else raw
    except ValueError:
        text = raw
    out = {}
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) != 3 or not parts[0].strip():
            continue
        try:
            base = float(parts[1])
        except ValueError:
            continue
        ranges = []
        for r in filter(None, parts[2].split(",")):
            a, b = r.split(":")
            ranges.append([float(a), float(b)])
        out[parts[0].strip()] = {"v": base, "r": ranges}
    return out


def main(argv):
    dump = argv[1]
    leaf = argv[2] if len(argv) > 2 else "epicentr_market/leaf_paths.json"
    out = argv[3] if len(argv) > 3 else "epicentr_commissions.json"
    tree = parse_dump(dump)
    rows = json.load(open(leaf, encoding="utf-8"))
    cats, missing = {}, 0
    for path, code, deleted in rows:
        if deleted:
            continue
        ent = tree.get(path)
        if ent:
            cats[str(code)] = ent
        else:
            missing += 1
    json.dump({"_meta": {"source": "core-api.epicentrm.com.ua/v1/billing/tariffs/default/commissions/tree",
                         "tariff": "Відсоток роялті з 01.08.2026", "fetched": date.today().isoformat(),
                         "tree_leaves": len(tree), "matched_pim_leaves": len(cats), "unmatched_pim_leaves": missing},
               "categories": cats}, open(out, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"tree leaves {len(tree)}, matched PIM leaves {len(cats)}, unmatched {missing}")


if __name__ == "__main__":
    main(sys.argv)
