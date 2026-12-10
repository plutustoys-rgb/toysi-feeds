"""rt_desc_fixes.py — точкові виправлення ОПИСУ постачальника RoyalToys (SEO 07.12.2026 за відповіддю менеджера RT) і Toysi (10.12.2026: числовий id, застосовується в parser.fetch_toysi_catalog — тож бачать сайт і ВСІ фіди).

site/rt_desc_fixes.json: {"rt-<id>" або "<числовий id Toysi>": [{"from": дослівний фрагмент опису, "to": правильний}]}. Застосовується в ДВОХ місцях з одним кодом:
  * rt_supplier_export.build_item — виправлений опис потрапляє в supplier_rt.json, тож його бачать УСІ споживачі (сайт, Google/Meta/Bing, EVA, Prom);
  * site/build_site.py — на випадок, коли supplier_rt.json ще не перезаписаний (виправлення на сайті діє одразу після збірки).
Правила: фрагмент from є в описі → замінюємо всі входження; нема, але вже є to → мовчки (уже виправлено вище по ланцюгу); нема ні того, ні того → один WARN на пару (id, фрагмент) і опис без змін
(постачальник змінив текст — запис застарів). Некоректні записи відкидаються з WARN. Інших полів не чіпає."""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
FIX_FILE = os.path.join(HERE, "site", "rt_desc_fixes.json")
_ID_RX = re.compile(r"rt-[0-9A-Za-z_]+|[1-9][0-9]{0,11}")      # rt-… (RoyalToys) або числовий id Toysi (10.12.2026, SEO: «від Toysi» в описі 311550)
_fixes = None          # None = ще не завантажено (лінивe завантаження для rt_supplier_export)
_warned = set()


def load_fixes(path=None) -> dict:
    """Читає файл виправлень; повертає {id: [(from, to), ...]}. Відсутній файл → {} (мовчки: механізм необов'язковий); битий JSON/не-об'єкт → {} + WARN."""
    global _fixes
    _fixes = {}
    _warned.clear()
    path = path or FIX_FILE
    if not os.path.exists(path):
        return _fixes
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        print(f"[rt_desc_fixes] ⚠ {os.path.basename(path)} не прочитано ({type(e).__name__}) — виправлень описів не буде", file=sys.stderr)
        return _fixes
    if not isinstance(data, dict):
        print(f"[rt_desc_fixes] ⚠ {os.path.basename(path)} — очікується об'єкт {{id: [{{from, to}}]}}, отримано {type(data).__name__} — виправлень не буде", file=sys.stderr)
        return _fixes
    bad = []
    for k, v in data.items():
        if isinstance(k, str) and k.startswith("_"):
            continue
        pairs = []
        if isinstance(k, str) and _ID_RX.fullmatch(k) and isinstance(v, list) and v:
            for e in v:
                if isinstance(e, dict) and isinstance(e.get("from"), str) and isinstance(e.get("to"), str) and e["from"].strip() and e["from"] != e["to"]:
                    pairs.append((e["from"], e["to"]))
                else:
                    pairs = []
                    break
        if pairs:
            _fixes[k] = pairs
        else:
            bad.append(str(k)[:20])
    if bad:
        print(f"[rt_desc_fixes] ⚠ {len(bad)} записів відкинуто (id не «rt-…», порожній список, нема рядків from/to або from==to): {', '.join(bad[:5])}", file=sys.stderr)
    return _fixes


def apply_fixes(item_id, desc):
    """Опис із виправленими фрагментами (див. правила в докстрингу модуля). None/порожній/не-рядок → без змін."""
    if _fixes is None:
        load_fixes()
    fixes = _fixes.get(str(item_id))
    if not fixes or not isinstance(desc, str) or not desc:
        return desc
    for frm, to in fixes:
        if frm in desc:
            desc = desc.replace(frm, to)
        elif to in desc:
            continue
        else:
            key = (str(item_id), frm)
            if key not in _warned:
                _warned.add(key)
                print(f"[rt_desc_fixes] ⚠ {item_id}: фрагмента {frm[:50]!r} нема в описі постачальника (змінився?) — виправлення пропущено", file=sys.stderr)
    return desc
