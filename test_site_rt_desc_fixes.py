#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_rt_desc_fixes.py — 07.12.2026 (SEO за відповіддю менеджера RT): site/rt_desc_fixes.json {"rt-<id>": [{"from","to"}]} — точкові виправлення ОПИСУ постачальника.
(1) юніт: завантажувач (поганий id/не-список/порожній from/from==to/службовий ключ), apply_rt_desc_fixes (збіг, відсутній фрагмент → WARN і опис без змін, інші id не чіпає, ідемпотентність);
(2) справжній файл: валідний, 7 карток, усі «rt-…»; фрагменти застосовуються до ДОСЛІВНИХ уривків опису з supplier_rt.json (VPS 07.12) і дають очікуваний результат, решта тексту не змінюється."""
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ["SITE_PICK_DATE"] = "2026-10-10"
HERE = Path(__file__).parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(HERE / "site"))
sys.path.insert(0, str(HERE))
import build_site as bs  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


tmp = Path(tempfile.mkdtemp())
REAL = bs._RT_DESC_FIXES_FILE


def load(data):
    f = tmp / "fx.json"
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    bs._RT_DESC_FIXES_FILE = str(f)
    e = io.StringIO()
    with contextlib.redirect_stderr(e):
        r = dict(bs._load_rt_desc_fixes())
    return r, e.getvalue()


# (1) юніт
r, err = load({"rt-1": [{"from": "до 50 кг", "to": "до 30 кг"}], "_note": "x", "toysi-2": [{"from": "a", "to": "b"}], "rt-3": "рядок", "rt-4": [{"from": "", "to": "b"}], "rt-5": [{"from": "a", "to": "a"}], "rt-6": []})
chk("завантажувач: лишається лише валідний rt-1; службовий ключ ігнорується; решта відкинута з WARN", set(r) == {"rt-1"} and "5 записів відкинуто" in err)
chk("apply: збіг → замінено, решта тексту без змін", bs.apply_rt_desc_fixes("rt-1", "Навантаження до 50 кг, вік 3-7") == "Навантаження до 30 кг, вік 3-7")
chk("apply: інший id не чіпаємо", bs.apply_rt_desc_fixes("rt-9", "до 50 кг") == "до 50 кг")
chk("apply: ідемпотентно (повторно — без змін)", bs.apply_rt_desc_fixes("rt-1", "Навантаження до 30 кг") == "Навантаження до 30 кг")
bs._load_rt_desc_fixes()   # скидає набір уже показаних WARN (ідемпотентна перевірка вище вже могла його спожити)
e = io.StringIO()
with contextlib.redirect_stderr(e):
    out = bs.apply_rt_desc_fixes("rt-1", "постачальник змінив текст")
    bs.apply_rt_desc_fixes("rt-1", "постачальник змінив текст ще раз")   # другий виклик — без другого WARN
chk("apply: фрагмента нема → опис без змін + один WARN", out == "постачальник змінив текст" and e.getvalue().count("rt_desc_fixes.json: rt-1") == 1)
chk("apply: порожній опис / None → без падіння", bs.apply_rt_desc_fixes("rt-1", "") == "" and bs.apply_rt_desc_fixes("rt-1", None) is None)

# (2) справжній файл + дослівні уривки supplier_rt.json (VPS, 07.12.2026)
bs._RT_DESC_FIXES_FILE = REAL
e = io.StringIO()
with contextlib.redirect_stderr(e):
    real = dict(bs._load_rt_desc_fixes())
raw = json.loads(Path(REAL).read_text(encoding="utf-8"))
chk("справжній rt_desc_fixes.json: 7 карток, усі «rt-…», жоден запис не відкинуто", len(real) == 7 and e.getvalue() == "" and set(real) == {k for k in raw if not k.startswith("_")})
SRC = {
    "rt-67599": "зорість.\n\nМіцна основа: Задня стінка виготовлена з щільного картону, що гарантує надійну фіксацію вмісту",
    "rt-58696": "педалей 45 см\n\nДопустиме навантаження За вагою до 50 кг\n\n За віком 3-7 років",
    "rt-58697": "педалей 45 см\n\nДопустиме навантаження За вагою до 50 кг\n\n За віком 3-7 років",
    "rt-58693": "педалей 45 см\n\nДопустиме навантаження За вагою до 50 кг\n\n За віком 3-7 років",
    "rt-57714": "педалей 28см\n\nДопустиме навантаження За вагою до 30кг\n\n За віком 3-8 років",
    "rt-63501": "користувачів від 16 років і витримує навантаження до 82 кг, забезпечуючи ... Допустиме навантаження:\n\nЗа вагою: до 82 кг\n\nЗа віком: від 16 років",
    "rt-63135": "Фактичний діаметр: 366 см\n\nВисота басейну: 100 см\n\nОбсяг / місткість води : 8592 літрів",
}
chk("усі 7 карток покриті уривками", set(SRC) == set(real))
for k, src in SRC.items():
    e = io.StringIO()
    with contextlib.redirect_stderr(e):
        res = bs.apply_rt_desc_fixes(k, src)
    chk(f"{k}: застосовано без WARN, текст змінився", res != src and e.getvalue() == "")
chk("67599: ДВП, «картону» нема", "з ДВП, що гарантує" in bs.apply_rt_desc_fixes("rt-67599", SRC["rt-67599"]) and "картон" not in bs.apply_rt_desc_fixes("rt-67599", SRC["rt-67599"]))
chk("58696/97/93: «До 30 кг», 50 нема", all("За вагою до 30 кг" in bs.apply_rt_desc_fixes(k, SRC[k]) and "50 кг" not in bs.apply_rt_desc_fixes(k, SRC[k]) for k in ("rt-58696", "rt-58697", "rt-58693")))
chk("57714: до 35 кг", "За вагою до 35 кг" in bs.apply_rt_desc_fixes("rt-57714", SRC["rt-57714"]))
chk("63501: обидва входження 82 → 65", bs.apply_rt_desc_fixes("rt-63501", SRC["rt-63501"]).count("65 кг") == 2 and "82" not in bs.apply_rt_desc_fixes("rt-63501", SRC["rt-63501"]))
chk("63135: висота басейну 99 см", "Висота басейну: 99 см" in bs.apply_rt_desc_fixes("rt-63135", SRC["rt-63135"]) and "100 см" not in bs.apply_rt_desc_fixes("rt-63135", SRC["rt-63135"]))
bs._RT_DESC_FIXES_FILE = REAL
bs._load_rt_desc_fixes()

print()
print("FAIL:" if F else "усі перевірки пройдені", len(F) if F else "")
sys.exit(1 if F else 0)
