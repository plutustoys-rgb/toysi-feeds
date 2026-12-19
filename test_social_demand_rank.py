# -*- coding: utf-8 -*-
"""test_social_demand_rank.py — відбір товарів соц-постера за попитом (запит SMM 19.12.2026) і відсів за категорією/18+. Офлайн, синтетичні дані."""
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, ".")
import social_auto_poster as sp

fails = 0


def chk(name, ok):
    global fails
    print(("[OK ] " if ok else "[FAIL] ") + name)
    if not ok:
        fails += 1


def P(sku, name, price="200.00 UAH"):
    return {"sku": str(sku), "name": name, "url": "https://x/%s" % sku, "image": "https://i/%s.jpg" % sku, "price": price}


TODAY = date(2026, 12, 19)
items = [P(1, "Лялька Барбі А"), P(2, "Лялька Барбі Б"), P(3, "Конструктор А"), P(4, "Конструктор Б"), P(5, "Пазл А"), P(6, "Пазл Б"),
         P(7, "Настільна гра А"), P(8, "Настільна гра Б"), P(9, "Набір для творчості А"), P(10, "М'яка іграшка А"), P(11, "М'яка іграшка Б"),
         P(12, "Нічник із проектором"), P(13, "Пожежна машина"), P(14, "Бластер Nerf"), P(15, "Лялька Дорога", "2500.00 UAH"), P(16, "Настільна гра Казино"),
         P(17, "Касовий апарат"), P(18, "Гра для дорослих")]

base = [p["sku"] for p in sp._safe_and_rotated(items, today=TODAY, card_meta={})]
chk("без попиту і без метаданих — як раніше (нічого не відсіяно зайвого)", set(base) == {str(i) for i in range(1, 14)} | {"16", "17", "18"} and "14" not in base and "15" not in base)
chk("demand_ids=None і [] дають той самий порядок", base == [p["sku"] for p in sp._safe_and_rotated(items, today=TODAY, demand_ids=[], card_meta={})])

meta = {"16": ("азартні", False), "17": ("уцінка", False), "18": ("ігри 16+ та 18+", True), "1": ("ляльки", False)}
m = [p["sku"] for p in sp._safe_and_rotated(items, today=TODAY, card_meta=meta)]
chk("категорії «Азартні», «Уцінка» і картка 18+ не беруться", not ({"16", "17", "18"} & set(m)) and "1" in m)
chk("відсів за метаданими не чіпає решту порядку", [x for x in base if x not in ("16", "17", "18")] == m)

dem = ["13", "10", "5", "14", "15", "16", "7", "2", "10"]      # 14 зброя, 15 ціна, 16 азартні (за meta) — мають лишитись відсіяними
r = [p["sku"] for p in sp._safe_and_rotated(items, today=TODAY, demand_ids=dem, card_meta=meta)]
head = r[:5]
chk("попит: перші — лише дозволені товари з файла (13,10,5,7,2)", set(head) == {"13", "10", "5", "7", "2"})
chk("відсіяне (зброя, ціна поза межами, азартні) не повертається попитом", not ({"14", "15", "16"} & set(r)))
chk("усі дозволені товари на місці, без дублів", len(r) == len(set(r)) and set(r) == set(m))
chk("після блока попиту решта — як без попиту", r[5:] == [p["sku"] for p in sp._safe_and_rotated(
    [p for p in items if p["sku"] not in ("13", "10", "5", "7", "2")], today=TODAY, card_meta=meta)])

dem2 = ["6", "5", "4", "3"]       # дві пари з однієї теми — ранг усередині теми за порядком у файлі
r2 = [p["sku"] for p in sp._safe_and_rotated(items, today=TODAY, demand_ids=dem2, card_meta={})]
chk("усередині теми: вищий ранг попиту раніше (6 перед 5, 4 перед 3)", r2.index("6") < r2.index("5") and r2.index("4") < r2.index("3"))
chk("між темами по черзі: перші два з різних тем", {r2[0], r2[1]} <= {"6", "5", "4", "3"} and ({r2[0], r2[1]} not in ({"6", "5"}, {"4", "3"})))

# --- файли попиту
with tempfile.TemporaryDirectory() as td:
    os.environ["SITE_DIR"] = td
    chk("нема файлів → []", sp.load_demand_ids(today=TODAY) == [])
    Path(td, "demand_featured_auto.json").write_text(json.dumps({"date": "2026-12-19", "ids": [3, "4", 5]}), encoding="utf-8")
    chk("свіжий авто-файл → ids рядками у порядку файла", sp.load_demand_ids(today=TODAY) == ["3", "4", "5"])
    Path(td, "demand_featured.json").write_text(json.dumps({"date": "2026-12-18", "ids": ["9"]}), encoding="utf-8")
    chk("з двох береться файл зі свіжішою date", sp.load_demand_ids(today=TODAY) == ["3", "4", "5"])
    Path(td, "demand_featured.json").write_text(json.dumps({"date": "2026-12-19", "ids": ["9"]}), encoding="utf-8")
    chk("однакова date — береться перший зі списку (авто)", sp.load_demand_ids(today=TODAY) == ["3", "4", "5"])
    Path(td, "demand_featured_auto.json").write_text(json.dumps({"date": "2026-12-10", "ids": [3]}), encoding="utf-8")
    chk("авто-файл застарів (>3 діб), ручний свіжий → ручний", sp.load_demand_ids(today=TODAY) == ["9"])
    Path(td, "demand_featured.json").write_text("{биті", encoding="utf-8")
    chk("застарілий + битий → []", sp.load_demand_ids(today=TODAY) == [])
    Path(td, "demand_featured_auto.json").write_text(json.dumps({"date": "2026-12-19", "ids": []}), encoding="utf-8")
    chk("порожній список id → []", sp.load_demand_ids(today=TODAY) == [])
    Path(td, "demand_featured_auto.json").write_text(json.dumps({"date": "2026-12-19", "ids": [1], "x": 1}), encoding="utf-8")
    Path(td, "demand_featured.json").write_text(json.dumps([1, 2]), encoding="utf-8")
    chk("не-об'єкт у файлі не валить", sp.load_demand_ids(today=TODAY) == ["1"])

    big = [{"id": str(i), "c": "Ляльки"} for i in range(1200)] + [{"id": "99999", "c": "Азартні"}, {"id": "88888", "c": "Ігри 16+ та 18+", "ad": 1, "u": "slug-x"}]
    Path(td, "index.json").write_text(json.dumps(big, ensure_ascii=False), encoding="utf-8")
    cm = sp.load_card_meta()
    chk("load_card_meta: категорія, 18+ і slug", cm["99999"] == ("азартні", False) and cm["88888"][1] is True and cm["slug-x"][1] is True)
    Path(td, "index.json").write_text(json.dumps(big[:50]), encoding="utf-8")
    chk("малий індекс (<1000) → {} (fail-open)", sp.load_card_meta() == {})
    Path(td, "index.json").write_text("не json", encoding="utf-8")
    chk("битий індекс → {}", sp.load_card_meta() == {})

print("\nALL OK" if not fails else "\nFAILED: %d" % fails)
sys.exit(1 if fails else 0)
