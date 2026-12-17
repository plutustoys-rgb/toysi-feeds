#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_rt_desc_fixes.py — 07.12.2026 (SEO за відповіддю менеджера RT): site/rt_desc_fixes.json {"rt-<id>": [{"from","to"}]} — точкові виправлення ОПИСУ постачальника.
(1) юніт: завантажувач (поганий id/не-список/порожній from/from==to/службовий ключ), apply_rt_desc_fixes (збіг, відсутній фрагмент → WARN і опис без змін, інші id не чіпає, ідемпотентність);
(2) справжній файл: валідний, 7 карток «rt-…» + 1 Toysi (з 10.12.2026); фрагменти застосовуються до ДОСЛІВНИХ уривків опису з supplier_rt.json (VPS 07.12) і дають очікуваний результат, решта тексту не змінюється."""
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
import rt_desc_fixes as rdf  # noqa: E402
import build_site as bs  # noqa: E402
import rt_supplier_export as ex  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


tmp = Path(tempfile.mkdtemp())
REAL = rdf.FIX_FILE


def load(data):
    f = tmp / "fx.json"
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    rdf.FIX_FILE = str(f)
    e = io.StringIO()
    with contextlib.redirect_stderr(e):
        r = dict(rdf.load_fixes())
    return r, e.getvalue()


# (1) юніт
r, err = load({"rt-1": [{"from": "до 50 кг", "to": "до 30 кг"}], "_note": "x", "toysi-2": [{"from": "a", "to": "b"}], "rt-3": "рядок", "rt-4": [{"from": "", "to": "b"}], "rt-5": [{"from": "a", "to": "a"}], "rt-6": []})
chk("завантажувач: лишається лише валідний rt-1; службовий ключ ігнорується; решта відкинута з WARN", set(r) == {"rt-1"} and "5 записів відкинуто" in err)
chk("apply: збіг → замінено, решта тексту без змін", rdf.apply_fixes("rt-1", "Навантаження до 50 кг, вік 3-7") == "Навантаження до 30 кг, вік 3-7")
chk("apply: інший id не чіпаємо", rdf.apply_fixes("rt-9", "до 50 кг") == "до 50 кг")
e0 = io.StringIO()
with contextlib.redirect_stderr(e0):
    idem = rdf.apply_fixes("rt-1", "Навантаження до 30 кг")
chk("apply: ідемпотентно (to уже є → без змін і БЕЗ WARN)", idem == "Навантаження до 30 кг" and e0.getvalue() == "")
rdf.load_fixes()   # скидає набір уже показаних WARN (ідемпотентна перевірка вище вже могла його спожити)
e = io.StringIO()
with contextlib.redirect_stderr(e):
    out = rdf.apply_fixes("rt-1", "постачальник змінив текст")
    rdf.apply_fixes("rt-1", "постачальник змінив текст ще раз")   # другий виклик — без другого WARN
chk("apply: фрагмента нема → опис без змін + один WARN", out == "постачальник змінив текст" and e.getvalue().count("rt-1: фрагмента") == 1)
chk("apply: порожній опис / None → без падіння", rdf.apply_fixes("rt-1", "") == "" and rdf.apply_fixes("rt-1", None) is None)

# (2) справжній файл + дослівні уривки supplier_rt.json (VPS, 07.12.2026)
rdf.FIX_FILE = REAL
e = io.StringIO()
with contextlib.redirect_stderr(e):
    real = dict(rdf.load_fixes())
raw = json.loads(Path(REAL).read_text(encoding="utf-8"))
chk("справжній rt_desc_fixes.json: 7 карток rt-… + 9 карток Toysi (311550, 289270, 252511, 223812, 31323, 287229, 252510, 177885, 268077, 310464, 155565), жоден запис не відкинуто", len(real) == 18 and e.getvalue() == "" and set(real) == {k for k in raw if not k.startswith("_")} and {k for k in real if k.startswith("rt-")} and len([k for k in real if not k.startswith("rt-")]) == 11)
SRC = {
    "rt-67599": "зорість.\n\nМіцна основа: Задня стінка виготовлена з щільного картону, що гарантує надійну фіксацію вмісту",
    "rt-58696": "педалей 45 см\n\nДопустиме навантаження За вагою до 50 кг\n\n За віком 3-7 років",
    "rt-58697": "педалей 45 см\n\nДопустиме навантаження За вагою до 50 кг\n\n За віком 3-7 років",
    "rt-58693": "педалей 45 см\n\nДопустиме навантаження За вагою до 50 кг\n\n За віком 3-7 років",
    "rt-57714": "педалей 28см\n\nДопустиме навантаження За вагою до 30кг\n\n За віком 3-8 років",
    "rt-63501": "користувачів від 16 років і витримує навантаження до 82 кг, забезпечуючи ... Допустиме навантаження:\n\nЗа вагою: до 82 кг\n\nЗа віком: від 16 років",
    "rt-63135": "Фактичний діаметр: 366 см\n\nВисота басейну: 100 см\n\nОбсяг / місткість води : 8592 літрів",
}
chk("усі 7 карток rt- покриті уривками (Toysi 311550 перевіряється нижче)", set(SRC) == {k for k in real if k.startswith("rt-")})
for k, src in SRC.items():
    e = io.StringIO()
    with contextlib.redirect_stderr(e):
        res = rdf.apply_fixes(k, src)
    chk(f"{k}: застосовано без WARN, текст змінився", res != src and e.getvalue() == "")
chk("67599: ДВП, «картону» нема", "з ДВП, що гарантує" in rdf.apply_fixes("rt-67599", SRC["rt-67599"]) and "картон" not in rdf.apply_fixes("rt-67599", SRC["rt-67599"]))
chk("58696/97/93: «До 30 кг», 50 нема", all("За вагою до 30 кг" in rdf.apply_fixes(k, SRC[k]) and "50 кг" not in rdf.apply_fixes(k, SRC[k]) for k in ("rt-58696", "rt-58697", "rt-58693")))
chk("57714: до 35 кг", "За вагою до 35 кг" in rdf.apply_fixes("rt-57714", SRC["rt-57714"]))
chk("63501: обидва входження 82 → 65", rdf.apply_fixes("rt-63501", SRC["rt-63501"]).count("65 кг") == 2 and "82" not in rdf.apply_fixes("rt-63501", SRC["rt-63501"]))
chk("63135: висота басейну 99 см", "Висота басейну: 99 см" in rdf.apply_fixes("rt-63135", SRC["rt-63135"]) and "100 см" not in rdf.apply_fixes("rt-63135", SRC["rt-63135"]))
rdf.FIX_FILE = REAL
rdf.load_fixes()

# (3) єдина точка для всіх споживачів: rt_supplier_export.build_item віддає ВИПРАВЛЕНИЙ опис (сайт, Google/Meta/Bing, EVA, Prom читають supplier_rt.json)
rdf.FIX_FILE = REAL
rdf.load_fixes()
V = {"name_ua": "Дитячий електромобіль Електрокарт M 6072EBR-4 до 30 кг", "price": "5000", "stock": 3, "available": True, "dims_cm": [80, 40, 30], "weight_kg": 9,
     "description_ua": "Допустиме навантаження За вагою до 50 кг<br>За віком 3-7 років"}
it = ex.build_item("rt-58696", V, ["https://x/rt-58696-1.jpg"])
chk("export.build_item: rt-58696 → опис із «до 30 кг», «50 кг» нема (споживачі feed-ів бачать виправлення)", it is not None and "За вагою до 30 кг" in it["description"] and "50 кг" not in it["description"])
it2 = ex.build_item("rt-99999", dict(V), ["https://x/rt-99999-1.jpg"])
chk("export.build_item: id без запису виправлень → опис без змін («до 50 кг»)", it2 is not None and "До 50 кг".lower() in it2["description"].lower())

# (4) Toysi (10.12.2026, SEO): «Mini Kitchen від Toysi подарує» → «Mini Kitchen подарує» (Toysi — постачальник, не бренд); застосовується в parser.fetch_toysi_catalog і в build_site
rdf.FIX_FILE = REAL
rdf.load_fixes()
_A_SRC = "Соска м'яка і абсолютно безпечна для дитини. Для дітей від 6 до 12 років."
_A_OUT = rdf.apply_fixes("155565", _A_SRC)
chk("Toysi 155565: «від 6 до 12 років» → «від 6 до 12 місяців» (шаблон Lindo, SEO 17.12)", "від 6 до 12 місяців." in _A_OUT and "років" not in _A_OUT)
chk("suggestedMinAge не береться з картки 155565 (діапазон «від 6 до 12 …» → None, шість років у розмітку не потрапляє)", bs._schema_min_age({"id": "155565", "desc": _A_OUT, "name": "Пустушка"}) is None)
T_SRC = "Виготовлено в Китаї.Mini Kitchen від Toysi подарує дитині години творчої гри: спочатку складання."
T_OUT = rdf.apply_fixes("311550", T_SRC)
chk("Toysi 311550: «від Toysi» прибрано, речення цілісне", "Mini Kitchen подарує дитині" in T_OUT and "Toysi" not in T_OUT)
chk("Toysi: інший числовий id без запису → опис без змін", rdf.apply_fixes("311551", T_SRC) == T_SRC)
chk("Toysi: повторне застосування ідемпотентне (без WARN)", rdf.apply_fixes("311550", T_OUT) == T_OUT)
import tempfile, json as _json
with tempfile.TemporaryDirectory() as _d:
    _p = os.path.join(_d, "f.json")
    open(_p, "w", encoding="utf-8").write(_json.dumps({"0123": [{"from": "a", "to": "b"}], "abc": [{"from": "a", "to": "b"}], "311550": [{"from": "a", "to": "b"}]}))
    _e = io.StringIO()
    with contextlib.redirect_stderr(_e):
        _fx = rdf.load_fixes(_p)
    chk("валідація id: «0123» і «abc» відкинуто, числовий 311550 прийнято", list(_fx) == ["311550"])
rdf.FIX_FILE = REAL
rdf.load_fixes()
# 11.12.2026 (SEO аудит D1/D2): СИРИЙ формат Toysi (<b>Мітка:</b> значення<br/>) — як у toysi_catalog_cache.json (252511 — реальний фрагмент)
_d289 = "Слайм.<br/><br/><b>Бренд:</b> Strateg<br/><b>Вік:</b> 3 роки<br/><b>Упаковка:</b> Баночка<br/>"
_d252 = "<b>Вага з упаковкою:</b> 68 г<br/><b>Габарити в упаковці:</b> 35 x 175 x 3 см<br/><b>Країна виробник:</b> Китай<br/>"
_o289 = rdf.apply_fixes("289270", _d289)
chk("289270: «<b>Вік:</b> 3 роки» → «8 років», решта без змін; ідемпотентно", _o289 == _d289.replace("3 роки", "8 років") and rdf.apply_fixes("289270", _o289) == _o289)
_o252 = rdf.apply_fixes("252511", _d252)
chk("252511: рядок габаритів прибрано разом із <br/>, вага й країна лишились", "175" not in _o252 and "Габарити" not in _o252 and "<b>Вага з упаковкою:</b> 68 г<br/><b>Країна" in _o252)
_d223 = ("Оригінальна заводна іграшка-каталка у вигляді краба, з яким можна грати різними способами. За допомогою коліщатків краб пересувається боком, забавно пересуваючи лапки. "
         "Іграшку можна рухати як руками, так і прикріпивши її до спеціального поводочка, який є в комплекті. Також краба можна завести за допомогою важеля у нього на спині – тоді іграшка пересуватиметься самостійно.<br/>"
         "<b>Комплектація:</b> Заводний краб<br/>")
_o223 = rdf.apply_fixes("223812", _d223)
chk("223812: у описі й комплектації немає «краб», є восьминіг; речення про шнурок збережено", "краб" not in _o223.lower() and "восьминога" in _o223 and "Восьминіг може рухатися по суші й плавати у воді." in _o223 and "поводочка" in _o223 and "<b>Комплектація:</b> Восьминіг<br/>" in _o223)
import name_overrides as _no
chk("name_overrides 223812: «Cute crab» → восьминіг (без «заводний»); рос. поле не чіпається", _no.apply_name_override("223812", 'Заводна іграшка "Cute crab" (бірюзовий)') == 'Іграшка-восьминіг "Octopus" (бірюзовий)' and _no.apply_name_override("223812", "Заводная игрушка", ukr_spelling=False) == "Заводная игрушка")
# 11.12.2026 (SEO аудит T5): 31323 — на фото зелені Й сірі фігурки; 287229 — опис від іншого варіанта (напис «Слава нації…»), на фото «SUPER STAR»
_d313 = "<b>Бренд:</b> Colorplast<br/><b>Колір:</b> Зелений<br/><b>Вага з упаковкою:</b> 360 г<br/>"
_o313 = rdf.apply_fixes("31323", _d313)
chk("31323: колір «Зелений» → «Зелений, сірий»; бренд не чіпаємо; повторне застосування не множить", _o313 == _d313.replace("Зелений<br/>", "Зелений, сірий<br/>") and "Colorplast" in _o313 and rdf.apply_fixes("31323", _o313) == _o313)
_d287 = 'Має присоски на лапках. Котик із написом "Слава нації! Смерть ворогам!". Розмір іграшки 30х15х7 см.<br/><b>Бренд:</b> Копиця<br/>'
_o287 = rdf.apply_fixes("287229", _d287)
chk("287229: напис «Слава нації…» замінено на «Super Star», решта опису без змін", "Слава нації" not in _o287 and 'Котик із написом "Super Star".' in _o287 and "присоски" in _o287 and "<b>Бренд:</b> Копиця" in _o287)
# 11.12.2026 (SEO аудит): 252510 — той самий хибний рядок габаритів, що 252511; 177885 — «Блакатний» → «Блакитний» (сирі рядки з toysi_catalog_cache.json)
_d252b = "<b>Вага з упаковкою:</b> 68 г<br/><b>Габарити в упаковці:</b> 35 x 175 x 3 см<br/><b>Країна виробник:</b> Китай<br/>"
_o252b = rdf.apply_fixes("252510", _d252b)
chk("252510: рядок габаритів прибрано, решта на місці", _o252b == "<b>Вага з упаковкою:</b> 68 г<br/><b>Країна виробник:</b> Китай<br/>")
_d177 = "<b>Упаковка:</b> Коробка<br/><b>Колір:</b> Блакатний<br/><b>Тип ел-тів живлення:</b> Батарейки (АА)<br/>"
_o177 = rdf.apply_fixes("177885", _d177)
chk("177885: «Блакатний» → «Блакитний»; ідемпотентно", _o177 == _d177.replace("Блакатний", "Блакитний") and rdf.apply_fixes("177885", _o177) == _o177)
# 11.12.2026 (SEO): 268077 — «Синіій» → «Синій» (сирий рядок з toysi_catalog_cache.json)
_d268 = "<b>Упаковка:</b> Коробка<br/><b>Колір:</b> Синіій<br/><b>Тип ел-тів живлення:</b> батарейки<br/>"
_o268 = rdf.apply_fixes("268077", _d268)
chk("268077: «Синіій» → «Синій»; ідемпотентно", _o268 == _d268.replace("Синіій", "Синій") and rdf.apply_fixes("268077", _o268) == _o268)
# 11.12.2026 (SEO): 310464 — «Вік: 10 років» хибно; на коробці «4+», в описі «від 4 років» (фото звірено Кодом)
_d310 = "Підходить від 4 років.<br/><b>Вік:</b> 10 років<br/><b>Упаковка:</b> Коробка<br/>"
_o310 = rdf.apply_fixes("310464", _d310)
chk("310464: «Вік: 10 років» → «4 роки», опис «від 4 років» не чіпаємо; ідемпотентно", _o310 == _d310.replace("10 років", "4 роки") and rdf.apply_fixes("310464", _o310) == _o310)
_ps = open(os.path.join(HERE, "parser.py"), encoding="utf-8").read()
chk("parser.fetch_toysi_catalog викликає rt_desc_fixes.apply_fixes для опису (єдина точка для сайту й усіх фідів)", "rt_desc_fixes.apply_fixes(product_id, description)" in _ps and "import rt_desc_fixes" in _ps)

print()
print("FAIL:" if F else "усі перевірки пройдені", len(F) if F else "")
sys.exit(1 if F else 0)
