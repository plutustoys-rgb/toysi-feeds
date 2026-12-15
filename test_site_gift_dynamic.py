#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_gift_dynamic.py — 15.12.2026 (SEO, AI4): відповіді «Що подарувати хлопчику/дівчинці на N …?» на вікових сторінках подарунків
складаються при збірці з білого списку назв категорій (site/gift_sex_cats.json) і ЖИВОГО складу сторінки: поріг ≥2 картки на назву, ≤5 назв,
запасне речення без категорій, те саме у FAQPage. `python test_site_gift_dynamic.py` → exit 0/1."""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ["SITE_PICK_DATE"] = "2026-12-14"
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


IMG = "data:image/gif;base64,R0lGODlhAQABAAAAACw="
_n = [0]
W = ["Калина", "Мальви", "Барвінок", "Соняшник", "Лелека", "Журавель", "Ромашка", "Волошка", "Тополя", "Берегиня", "Веселка", "Зірниця", "Горлиця", "Ластівка", "Явір", "Бузок", "Ясен", "Верба", "Липа", "Дуб"]


def P(cat, desc="Рекомендовано для дітей від 3 років"):
    _n[0] += 1
    return {"id": str(9000 + _n[0]), "name": f"Іграшка {W[_n[0] % 20]}{_n[0]} «{W[(_n[0] * 7) % 20]}»", "category": cat, "price": 150 + _n[0], "contribution": 60, "stock": 5, "photo": IMG, "old_price": None, "desc": desc}


CFG = {
    "display": {"Пластикові машинки": "машинки", "Машинки на батарейках": "машинки", "Роботи": "роботи", "Пупси": "пупси", "М'які іграшки": "мʼякі іграшки",
                "Динозаври та дракони": "динозаври й дракони", "Трансформери": "трансформери", "Наукові ігри": "наукові ігри", "Залізниці і треки": "залізниці й треки"},
    "templates": {"boy": ["BA {boy_cats} {age} {age_gen}", "BB {boy_cats} {age} {age_gen}", "BC {boy_cats} {age} {age_gen}"],
                  "girl": ["GA {girl_cats} {age} {age_gen}", "GB {girl_cats} {age} {age_gen}", "GC {girl_cats} {age} {age_gen}"]},
    "fallback": {"boy": "FB {age} {age_gen}", "girl": "FG {age} {age_gen}"},
    "holiday": {"boy": "HB.", "girl": "HG."},
}
tmp = Path(tempfile.mkdtemp())
cfg_path = tmp / "gift_sex_cats.json"
cfg_path.write_text(json.dumps(CFG, ensure_ascii=False), encoding="utf-8")
cfg = bs._load_gift_sex_cfg(str(cfg_path))

# ── {age}/{age_gen} ──
chk("відмінювання віку: 1 рік/року, 2 роки/років, 5 років, 11 років, 12 років, 21 рік/року, 22 роки/років",
    [bs._ua_age(n) for n in (1, 2, 5, 11, 12, 21, 22)] == [("1 рік", "1 року"), ("2 роки", "2 років"), ("5 років", "5 років"), ("11 років", "11 років"), ("12 років", "12 років"), ("21 рік", "21 року"), ("22 роки", "22 років")])
chk("з'єднання (кінцеве «та», бо в назвах уже є «й»/«і»): a / a та b / a, b та c", [bs._ua_join(x) for x in (["a"], ["a", "b"], ["a", "b", "c"])] == ["a", "a та b", "a, b та c"])
chk("з'єднання двох назв, де є «й»: «, а також» (не 3 елементи); три назви з «й» — кінцеве «та»", bs._ua_join(["машинки", "динозаври й дракони"]) == "машинки, а також динозаври й дракони" and bs._ua_join(["a й b", "c", "d"]) == "a й b, c та d")

# ── завантаження білого списку ──
chk("завантаження: назви лише для категорій GIFT_SEX_CATS; display зберігає людські назви", cfg and cfg["display"][bs._cat_key("Пластикові машинки")] == "машинки" and len(cfg["display"]) == 9)
extra = json.loads(json.dumps(CFG)); extra["display"]["Герої Marvel і DC"] = "герої"; extra["display"]["Чужа категорія"] = "чужі"
(tmp / "x1.json").write_text(json.dumps(extra, ensure_ascii=False), encoding="utf-8")
c1 = bs._load_gift_sex_cfg(str(tmp / "x1.json"))
chk("завантаження: чужа категорія відкидається; «Герої Marvel і DC» (є в GIFT_SEX_CATS, але не в білому списку Копірайтера → її додали вручну) — лише якщо її явно додано", c1 and bs._cat_key("Чужа категорія") not in c1["display"] and bs._cat_key("Герої Marvel і DC") in c1["display"])
for label, mut in (("шаблон без {boy_cats}", lambda d: d["templates"]["boy"].__setitem__(0, "без плейсхолдера")), ("2 шаблони замість 3", lambda d: d["templates"]["girl"].pop()),
                   ("невідомий плейсхолдер", lambda d: d["fallback"].__setitem__("boy", "FB {oops}")), ("цифра в назві", lambda d: d["display"].__setitem__("Роботи", "роботи 3000")),
                   ("грошове слово в назві", lambda d: d["display"].__setitem__("Роботи", "роботи до 300 грн")), ("порожній fallback", lambda d: d["fallback"].__setitem__("girl", "")),
                   ("чужий плейсхолдер {girl_cats} у boy-шаблоні", lambda d: d["templates"]["boy"].__setitem__(1, "Хлопчику {boy_cats} і {girl_cats}")), ("зайва «}» у шаблоні", lambda d: d["templates"]["boy"].__setitem__(1, "Хлопчику {boy_cats} ще }")),
                   ("грошове слово у шаблоні", lambda d: d["templates"]["girl"].__setitem__(2, "Дівчинці {girl_cats} коштує мало")), ("цифра у fallback", lambda d: d["fallback"].__setitem__("boy", "Є 5 іграшок")),
                   ("«<» у holiday", lambda d: d["holiday"].__setitem__("boy", "Є <b>добірки</b>"))):
    d = json.loads(json.dumps(CFG)); mut(d)
    (tmp / "bad.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    chk(f"кривий файл ({label}) → None, збірка не падає", bs._load_gift_sex_cfg(str(tmp / "bad.json")) is None)
chk("нема файлу → None; не JSON → None", bs._load_gift_sex_cfg(str(tmp / "no.json")) is None and (tmp / "junk.json").write_text("{", encoding="utf-8") is not None and bs._load_gift_sex_cfg(str(tmp / "junk.json")) is None)

# ── назви зі складу ──
items = [P("Пластикові машинки"), P("Пластикові машинки"), P("Машинки на батарейках"), P("Роботи"), P("Роботи"), P("Трансформери"), P("Герої Marvel і DC"), P("Герої Marvel і DC"),
         P("Пупси"), P("Пупси"), P("М'які іграшки"), P("Наукові ігри"), P("Наукові ігри"), P("Динозаври та дракони"), P("Динозаври та дракони"), P("Залізниці і треки"), P("Залізниці і треки")]
chk("хлопчику: машинки (3 з двох категорій сумуються) першими, далі за абеткою при рівній кількості (2 = динозаври й дракони, залізниці й треки, наукові ігри, роботи); Marvel не в списку; трансформери (1 картка) — нижче порогу; ≤5",
    bs.gift_sex_names(items, "boy", cfg) == ["машинки", "динозаври й дракони", "залізниці й треки", "наукові ігри", "роботи"])
chk("дівчинці: пупси (2) є, мʼякі іграшки (1 картка) — ні", bs.gift_sex_names(items, "girl", cfg) == ["пупси"])
chk("порожній склад → []", bs.gift_sex_names([], "boy", cfg) == [])

# ── підстановка у відповіді ──
rule3 = {"age": (1, 3)}
faq = [("Як дібрано іграшки на 3 роки?", "статичне"), ("Що подарувати хлопчику на 3 роки?", "статична відповідь хлопчику"), ("Що подарувати дівчинці на 3 роки?", "статична відповідь дівчинці"),
       ("Що подарувати хлопчику на 5 років?", "інший вік — не чіпати"), ("Що подарувати хлопчику чи дівчинці на 3 роки?", "спільне — не чіпати")]
out = bs.gift_dynamic_faq(rule3, items, faq, cfg)
chk("відповіді: 3 роки → шаблон [3 % 3 = 0] з {age}=«3 роки», {age_gen}=«3 років»; решта питань — без змін",
    out[0] == faq[0] and out[1][1] == "BA машинки, динозаври й дракони, залізниці й треки, наукові ігри та роботи 3 роки 3 років" and out[2][1] == "GA пупси 3 роки 3 років" and out[3] == faq[3] and out[4] == faq[4])
out4 = bs.gift_dynamic_faq({"age": (2, 4)}, items, [("Що подарувати хлопчику на 4 роки?", "x")], cfg)
chk("варіант шаблону = N % 3 (4 → BB)", out4[0][1].startswith("BB "))
out_fb = bs.gift_dynamic_faq(rule3, [P("Пластикові машинки"), P("Пупси")], faq[:3], cfg)
chk("менше 2 карток на будь-яку назву → запасне речення без категорій", out_fb[1][1] == "FB 3 роки 3 років" and out_fb[2][1] == "FG 3 роки 3 років")
chk("сторінка без rule[age] і cfg=None → faq без змін", bs.gift_dynamic_faq({"pmin": 0, "pmax": 100}, items, faq, cfg) == faq and bs.gift_dynamic_faq(rule3, items, faq, None) == faq)
chk("свято: речення додається лише коли святкові сторінки збудовано", bs.gift_dynamic_faq(rule3, items, faq[1:2], cfg, True)[0][1].endswith(" HB.") and not bs.gift_dynamic_faq(rule3, items, faq[1:2], cfg, False)[0][1].endswith("HB."))
chk("плейсхолдерів у результаті не лишається", all("{" not in a for _q, a in out + out4 + out_fb))

# ── наскрізно: write_gift_pages ──
prods = []
for cat, k in (("Пластикові машинки", 2), ("Машинки на батарейках", 2), ("Роботи", 2), ("Герої Marvel і DC", 2), ("Пупси", 2), ("М'які іграшки", 1)):
    prods += [P(cat) for _ in range(k)]
prods += [P(f"Інша категорія {i}") for i in range(20)]
texts = {"podarunok-na-3-roky": {"intro": "Вступ.\n\nДругий абзац.", "faq": [("Як дібрано?", "Відповідь."), ("Що подарувати хлопчику на 3 роки?", "СТАТИКА-Х"), ("Що подарувати дівчинці на 3 роки?", "СТАТИКА-Д")]}}
bs.OUT = str(tmp / "o1"); os.makedirs(bs.OUT, exist_ok=True)
bs.GIFT_SEX_CATS_FILE = str(cfg_path)
bs.write_gift_pages(prods, texts)
pg = (tmp / "o1" / "podarunok-na-3-roky.html").read_text(encoding="utf-8")
ld = [json.loads(x.replace("\\u003c", "<")) for x in re.findall(r'<script type="application/ld\+json">(.*?)</script>', pg, re.S)]
faq_ld = next(d for d in ld if d["@type"] == "FAQPage")
ans = {q["name"]: q["acceptedAnswer"]["text"] for q in faq_ld["mainEntity"]}
boy = ans["Що подарувати хлопчику на 3 роки?"]; girl = ans["Що подарувати дівчинці на 3 роки?"]
chk(f"сторінка: відповіді з живого складу (хлопчику «{boy}», дівчинці «{girl}»), без Marvel і мʼяких іграшок (1 картка)",
    boy == "BA машинки та роботи 3 роки 3 років" and girl == "GA пупси 3 роки 3 років" and "Marvel" not in pg and "СТАТИКА" not in pg)
chk("видимий FAQ = JSON-LD", f"<h3>Що подарувати хлопчику на 3 роки?</h3><p>{boy}</p>" in pg and f"<h3>Що подарувати дівчинці на 3 роки?</h3><p>{girl}</p>" in pg)
bs.GIFT_SEX_CATS_FILE = str(tmp / "нема.json")
bs.OUT = str(tmp / "o2"); os.makedirs(bs.OUT, exist_ok=True)
bs.write_gift_pages(prods, texts)
pg2 = (tmp / "o2" / "podarunok-na-3-roky.html").read_text(encoding="utf-8")
chk("без файлу білого списку лишаються статичні відповіді з gift_pages.json", "СТАТИКА-Х" in pg2 and "СТАТИКА-Д" in pg2)

if F:
    print(f"\n❌ FAIL: {len(F)}")
    sys.exit(1)
print("\n✅ Динамічні відповіді «хлопчику/дівчинці» — усі перевірки коректні.")
