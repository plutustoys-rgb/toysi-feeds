"""Експертне заповнення обов'язкових характеристик Епіцентру (25.12.2026, рішення власника: вік/стать/кількість гравців тощо визначаємо за знанням
іграшок, а не відмовляємось через «нема в картці»). Генерує файл `epicentr_attr_fill.json` {pid: {код_атрибута: valuecode | [valuecode…] | число, "src": "expert"}},
який `generate_epicentr_feed.fill_required_attrs` застосовує ЛИШЕ коли явного значення в даних постачальника нема, і лише якщо valuecode є в довіднику категорії.

Два кроки (LLM-ланка — субагенти, пакетами ~170 товарів; тут лише детермінована підготовка й безпечне злиття):
  1) prep  : python epicentr_attr_fill_tool.py prep  <робоча_тека> [--cat-pickle cat.pkl]
             -> <тека>/bt/tNN.txt (завдання: категорія, атрибути з НУМЕРОВАНИМИ варіантами, товари), tNN_map.json, tNN_cat.json, work.json.
             Беруться товари, що відсіялись як missing_attr, де УСІ незаповнені атрибути — select/multiselect (≤200 варіантів) або число «Кількість деталей» (2271);
             колір виробника (78) замінюється питанням про «Базовий колір» (12097) — 78 генератор виводить із нього; габаритні float (висота/ширина/довжина/об'єм: невідомі одиниці) не чіпаємо.
  2) merge : python epicentr_attr_fill_tool.py merge <робоча_тека> [--out epicentr_attr_fill.json]
             читає <тека>/out/oNN.txt (рядки `pid|код=номер[,номер]|код=число`), перевіряє індекси, залишає лише товари з УСІМА потрібними атрибутами.
"""
import argparse
import collections
import glob
import html
import json
import os
import pickle
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
FLOAT_OK = {"2271"}          # числові атрибути, які дозволено брати з тексту (кількість деталей)
MAX_OPTS = 200
BATCH = 170


def _clean(t, n=260):
    t = re.sub(r"<[^>]+>", " ", html.unescape(t or ""))
    return re.sub(r"\s+", " ", t).strip()[:n]


def prep(work_dir, cat_pickle, skip_pids=()):
    sys.path.insert(0, HERE)
    os.environ["EPICENTR_INVENT"] = "0"        # інструмент збирає питання до експерта: лише відсів за ФАКТАМИ, без запасних значень epicentr_invent (інакше «заповнене» вигадкою не потрапить до експерта)
    import epicentr_desc_parse as dp
    import generate_epicentr_feed as g
    from competitor_pricing import real_toysi_cost
    ua, ru = pickle.load(open(cat_pickle, "rb"))
    d = g.Dicts()
    bycat = collections.defaultdict(list)
    for pid, it in ua.items():
        why, _ = g.classify(it, ru.get(pid), d, real_toysi_cost)
        if not why.startswith("missing_attr"):
            continue
        cat, _w = g.category_for(it, d)
        miss = []
        g.fill_required_attrs(cat["code"], it, dp.parse_specs(it.get("description") or ""), d,
                              fills=(d.fills.get(pid) or None), missing_out=miss)
        if any(a["code"] == "78" for a in miss):     # «Колір виробника» (довідник ~1800 опцій — для експерта завеликий) виводиться генератором із «Базового кольору» (≤200 опцій)
            sib = next((a for a in (d.attr_sets.get(cat["code"]) or {}).get("attrs") or [] if a["code"] == "12097"), None)
            if sib and d.attr_opts.get((cat["code"], "12097")):
                if all(a["code"] != "12097" for a in miss) and not (d.fills.get(pid) or {}).get("12097"):
                    miss.append(sib)
                miss = [a for a in miss if a["code"] != "78"]
        if all(((a["type"] in ("select", "multiselect") and 0 < len(d.attr_opts.get((cat["code"], a["code"])) or []) <= MAX_OPTS)
                                      or (a["type"] == "float" and a["code"] in FLOAT_OK)) for a in miss):
            if pid not in skip_pids:                     # --skip-pids: уже запитані попередніми хвилями (експерт їх пропустив) — не питати двічі
                bycat[cat["code"]].append((pid, it, miss))
    os.makedirs(os.path.join(work_dir, "bt"), exist_ok=True)
    work, batches, cur, n = [], [], [], 0
    for code, rows in sorted(bycat.items(), key=lambda kv: -len(kv[1])):
        i = 0
        while i < len(rows):
            if BATCH - n <= 15:
                batches.append(cur)
                cur, n = [], 0
            take = rows[i:i + BATCH - n]
            i += len(take)
            cur.append((code, take))
            n += len(take)
    if cur:
        batches.append(cur)
    for k, b in enumerate(batches, 1):
        lines, mp, cats = [], {}, {}
        for code, rows in b:
            lines.append(f"=== КАТЕГОРІЯ {code} «{d.leaf_title.get(code) or d.attr_sets[code]['title']}» ===")
            seen = {}
            for _p, _i, miss in rows:
                for a in miss:
                    seen.setdefault(a["code"], a)
            for a in seen.values():
                if a["type"] == "float":
                    lines.append(f"ATTR {a['code']} «{a['title']}» [число — лише явно вказане в тексті]")
                else:
                    o = d.attr_opts[(code, a["code"])]
                    mp[f"{code}|{a['code']}"] = [x[0] for x in o]
                    lines.append(f"ATTR {a['code']} «{a['title']}» [{a['type']}]: " + "; ".join(f"{j}={html.unescape(x[1])}" for j, x in enumerate(o, 1)))
            lines.append("ТОВАРИ (pid | назва | опис | треба атрибути):")
            for pid, it, miss in rows:
                lines.append(f"{pid} | {it.get('name')} | {_clean(it.get('description'))} | {','.join(a['code'] for a in miss)}")
                cats[pid] = code
                work.append({"pid": pid, "need": [a["code"] for a in miss]})
            lines.append("")
        base = os.path.join(work_dir, "bt", f"t{k:02d}")
        open(base + ".txt", "w", encoding="utf-8").write("\n".join(lines))
        json.dump(mp, open(base + "_map.json", "w", encoding="utf-8"), ensure_ascii=False)
        json.dump(cats, open(base + "_cat.json", "w"))
    json.dump(work, open(os.path.join(work_dir, "work.json"), "w", encoding="utf-8"))
    print(f"пакетів {len(batches)}, товарів {len(work)}")


def merge(work_dir, out_path):
    need = {w["pid"]: set(w["need"]) for w in json.load(open(os.path.join(work_dir, "work.json"), encoding="utf-8"))}
    fills, stats = {}, collections.Counter()
    for of in sorted(glob.glob(os.path.join(work_dir, "out", "o??.txt"))):
        k = re.search(r"o(\d\d)\.txt", of).group(1)
        mp = json.load(open(os.path.join(work_dir, "bt", f"t{k}_map.json"), encoding="utf-8"))
        cat = json.load(open(os.path.join(work_dir, "bt", f"t{k}_cat.json")))
        for line in open(of, encoding="utf-8").read().splitlines():
            parts = line.strip().split("|")
            if len(parts) < 2 or parts[0].strip() not in cat:
                continue
            pid, rec, ok = parts[0].strip(), {}, True
            for kv in parts[1:]:
                ac, _, val = kv.partition("=")
                ac, val = ac.strip(), val.strip()
                opts = mp.get(f"{cat[pid]}|{ac}")
                try:
                    if opts is not None:
                        idx = [int(x) for x in val.split(",") if x.strip()]
                        if not idx or any(i < 1 or i > len(opts) for i in idx):
                            raise ValueError
                        codes = [opts[i - 1] for i in dict.fromkeys(idx)]
                        rec[ac] = codes[0] if len(codes) == 1 else codes
                    else:
                        rec[ac] = float(val.replace(",", "."))
                except ValueError:
                    ok = False
                    break
            if ok and pid in need and set(rec) == need[pid]:
                rec["src"] = "expert"
                fills[pid] = rec
                stats["ok"] += 1
            else:
                stats["dropped"] += 1
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(fills, f, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    print(dict(stats))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("prep", "merge"))
    ap.add_argument("work_dir")
    ap.add_argument("--cat-pickle", default="")
    ap.add_argument("--skip-pids", default="", help="json-файл зі списком/словником pid, які не включати в prep")
    ap.add_argument("--out", default=os.path.join(HERE, "epicentr_attr_fill.json"))
    a = ap.parse_args()
    prep(a.work_dir, a.cat_pickle or os.path.join(a.work_dir, "cat.pkl"), set(json.load(open(a.skip_pids, encoding="utf-8"))) if a.skip_pids else ()) if a.cmd == "prep" else merge(a.work_dir, a.out)
