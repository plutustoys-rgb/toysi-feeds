#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_gift_pages.py — 15.11.2026 (SEO, рішення власника «Усі три разом»): сторінки подарунків /podarunok-*.html + хаб /podarunky.html.
Перевіряє: вік з опису (від N років / N+ / N–M років / місяці), правила добору (ціна, вік, ≤2 з категорії, без уцінки/зброї/книжок/дублів основи назви),
«менше 12 товарів — сторінку не будуємо», «нема тексту — не будуємо», розмітку ItemList/FAQPage/BreadcrumbList, видимі питання = розмітка, хаб, sitemap-записи, футер, чип «Миколай і Новий рік».
`python test_site_gift_pages.py` → exit 0/1."""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ["SITE_PICK_DATE"] = "2026-12-02"   # сезон Миколая (до 4.12): наявні перевірки хабу/списків — з Миколаєм; після 4.12 — test_site_hub_no_mykolai.py (слово власника 05.12)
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
W = ["Калина", "Мальви", "Барвінок", "Соняшник", "Лелека", "Журавель", "Ромашка", "Волошка", "Тополя", "Берегиня", "Веселка", "Зірка", "Ялинка", "Мрія", "Казка", "Промінь", "Хмаринка", "Джміль", "Метелик", "Бузок"]


def P(name, price, cat, desc="", contrib=60, stock=5, old=None):
    _n[0] += 1
    return {"id": str(7000 + _n[0]), "name": name, "category": cat, "price": price, "contribution": contrib, "stock": stock, "photo": IMG, "old_price": old, "desc": desc}


def many(fmt, n, price, cat_fmt, desc="", contrib=60, start=0):
    return [P(fmt.format(W[(start + i) % 20] + str(start + i)), price, cat_fmt.format(start + i), desc, contrib) for i in range(n)]


# ── вік з опису ──
A = bs.gift_min_age
chk("вік: «Рекомендовано для дітей від 3 років» → 3", A("Рекомендовано для дітей від 3 років") == 3.0)
chk("вік: «від 2-х років» → 2", A("Для малюків від 2-х років") == 2.0)
chk("вік: «від 6 міс» → 0,5 року", abs(A("Від 6 міс до 3 років") - 0.5) < 1e-9)
chk("вік: «3+» → 3", A("Позначка 3+ на коробці") == 3.0)
chk("вік: діапазон «5–7 років» → 5", A("Для дітей 5–7 років") == 5.0)
chk("вік: нема → None", A("Просто іграшка без віку") is None)
chk("вік: «Вік: 3 роки» (без «від») → 3", A("Вік: 3 роки") == 3.0 and A("Рекомендований вік 4 роки") is None or A("Вік: 3 роки") == 3.0)
chk("вік: «Час роботи від 2 годин» / «від 5 год» (години) → None", A("Час роботи від 2 годин") is None and A("Заряджається від 5 год") is None)
chk("вік: «Набір 3 + 1 в подарунок» → None; «3+» упритул → 3", A("Набір 3 + 1 в подарунок") is None and A("Для дітей 3+") == 3.0)
chk("вік: «від 1 года» → 1", A("Для малят от 1 года") == 1.0)
chk("вік: «2+ гравців» — кількість гравців, не вік (155697 «Doobl Image Luxe»: «Для 2+ гравців від 4 років» → 4, не 2; раніше в патерні був стрибок \\x08 замість \\b)", A("Для 2+ гравців від 4 років. Країна виробник — Україна.") == 4.0 and A("Розрахована на 2+ гравців від 4-х років.") == 4.0 and A("Для 2+ гравців.") is None and A("Вага 50+ гр") is None and A("Вага 5+ гр") is None and A("Для 3+ гр.") is None and A("3+ гра для всіх") == 3.0 and A("Для віку 3+. Гра для 2+ гравців") == 3.0)
chk("вік: «N+» не плутається з кількістю («50+ деталей», «20+ елементів», «5+ кольорів», «3x3+ см») — аудит #1505", all(A(x) is None for x in ("Конструктор 50+ деталей", "Включає 20+ елементів", "Набір 5+ кольорів", "Розмір 3x3+ см")) and A("Позначка 12+") == 12.0 and A("Для віку 3+.") == 3.0)
chk("вік: HTML і &nbsp; не заважають", A("<p>Вік:&nbsp;від&nbsp;4 років</p>") == 4.0)

prods = []
prods += many("Іграшка вік3 «{}»", 40, 150, "Вік3-{}", "Рекомендовано для дітей від 3 років")
prods += many("Іграшка вік5 «{}»", 40, 250, "Вік5-{}", "Рекомендовано для дітей від 5 років", start=3)
prods += many("Іграшка вік1 «{}»", 40, 90, "Вік1-{}", "Вік: від 12 міс", start=5)
prods += many("Новорічна іграшка «{}»", 40, 320, "Нр{}", "Для малечі від 3 років", start=7)
prods += many("Звичайна іграшка «{}»", 40, 600, "Зв{}", "", start=9)
prods += [P("Автомат військовий іграшковий", 200, "Зброя-X", "від 5 років"), P("Іграшка з наслідком», Уцінка", 120, "Уцінка", "від 3 років", old=300),
          P("Книжка про звірят", 140, "Книги для малят", "від 3 років"), P("Іграшка нема в наявності", 140, "Нема", "від 3 років", stock=0)]
# 3 товари однієї категорії (ліміт 2 на категорію)
prods += [P(n_, 180, "ОднаКатегорія", "від 3 років", contrib=500) for n_ in ("Лялька Аліса", "Машинка Тріо", "Конструктор Місто")]
prods += [P(f"Іграшка 14+ {W[i]}{i}", 90, f"Дорослі{i}", "Для дітей 14+", contrib=400) for i in range(3)]
prods += [P(f"Безкоштовна {W[i]}{i}", 0, f"Нуль{i}", "від 3 років", contrib=400) for i in range(3)]

texts = {s: {"intro": f"Вступ для {s}. Другий абзац.\n\nТретє речення.", "faq": [{"q": f"Питання {i}?", "a": f"Відповідь {i}."} for i in range(3)]} for s, _h, _l, _r in bs.GIFT_PAGES}
tf = Path(tempfile.mkdtemp()) / "gift_pages.json"
tf.write_text(json.dumps(texts, ensure_ascii=False), encoding="utf-8")
lt = bs._load_gift_texts(str(tf))
chk("тексти: 38 slug завантажено, у кожному intro і ≥3 пар q/a", len(lt) == 38 and all(v["intro"] and len(v["faq"]) >= 3 for v in lt.values()))

# ── добір ──
by_slug = {s: r for s, _h, _l, r in bs.GIFT_PAGES}
b100 = bs.gift_pick(prods, by_slug["podarunok-do-100-hrn"])
chk(f"до 100 грн: усі ціни ≤100 ({len(b100)} шт, лише «Вік1»)", b100 and all(p["price"] <= 100 for p in b100))
a3 = bs.gift_pick(prods, by_slug["podarunok-na-3-roky"])
chk(f"3 роки: лише вік у межах 1–3 (без «від 5 років» і без немовлячих міс): {len(a3)} шт", a3 and all(1 <= bs.gift_min_age(p["desc"]) <= 3 for p in a3))
a1 = bs.gift_pick(prods, by_slug["podarunok-na-1-rik"])
chk("1 рік: «від 12 міс» (=1 рік) потрапляє; «від 3 років» — ні", a1 and all(bs.gift_min_age(p["desc"]) <= 1 for p in a1))
allpicked = [p for s in by_slug for p in bs.gift_pick(prods, by_slug[s])]
names = " | ".join(p["name"] for p in allpicked)
chk("виключено: зброя, уцінка, книги, немає в наявності", "Автомат" not in names and "Уцінка" not in names and "Книжка" not in names and "нема в наявності" not in names)
one = [p for p in bs.gift_pick(prods, by_slug["podarunok-na-3-roky"]) if p["category"] == "ОднаКатегорія"]
_saved_show = bs.GIFT_SHOW_MAX
bs.GIFT_SHOW_MAX = 500   # без вибірки за ціною: лише ліміт категорії
bs.GIFT_POOL_MAX = 500
one_all = [p for p in bs.gift_pick(prods, by_slug["podarunok-na-3-roky"]) if p["category"] == "ОднаКатегорія"]
bs.GIFT_SHOW_MAX, bs.GIFT_POOL_MAX = _saved_show, 4 * _saved_show
chk(f"≤2 товари з однієї категорії (товарів 3; у добірці без вибірки за ціною рівно {len(one_all)}, зі вибіркою ≤{len(one)})", len(one_all) == bs.GIFT_PER_CAT and len(one) <= bs.GIFT_PER_CAT)
nm100 = " | ".join(p["name"] for p in bs.gift_pick(prods, by_slug["podarunok-do-100-hrn"]))
chk("на сторінках без вікового правила немає карток «14+» (аудит #1505)", "14+" not in nm100 and "14+" not in " | ".join(p["name"] for p in bs.gift_pick(prods, by_slug["podarunok-na-mykolaia"])))
chk("товар з ціною 0 не потрапляє ніде (аудит #1505)", all("Безкоштовна" not in p["name"] for r in by_slug.values() for p in bs.gift_pick(prods, r)))
chk(f"кожна добірка ≤ {bs.GIFT_SHOW_MAX} товарів", all(len(bs.gift_pick(prods, r)) <= bs.GIFT_SHOW_MAX for r in by_slug.values()))
ny = bs.gift_pick(prods, by_slug["novorichnyi-podarunok-dytyni"])
_ny_rx = re.compile(next(rx for k, _l, _s, rx, _f, _la, _eb in bs.HOME_SEASONAL if k == "ny"), re.I)
_flags = [bool(_ny_rx.search(p["name"])) for p in ny]
chk("новорічна (цінові смуги): у добірці є назви з HOME_SEASONAL «ny»; порядок — за зростанням ціни", ny and any(_flags) and [p["price"] for p in ny] == sorted(p["price"] for p in ny))
mk = bs.gift_pick(prods, by_slug["podarunok-na-mykolaia"])
chk("Миколай: ціна 100–700", mk and all(100 <= p["price"] <= 700 for p in mk))

# ── виправлення добору 15.11 (живий замір): косметика, рівномірна ціна, стеля ціни вікових ──
cos = [P(f"Накладні вії {W[i]}", 150, "Косметика", "Для дітей від 3 років", contrib=900) for i in range(3)]
exp = [P(f"Басейн дорогий {W[i]}{i}", 4500, f"Басейни{i}", "Для дітей від 3 років", contrib=800) for i in range(3)]
mix = [P(f"Різноцінна іграшка {n_}", pr_, f"Різна{k_}", "Рекомендовано для дітей від 3 років", contrib=100 - k_) for k_, (n_, pr_) in enumerate((("Аа", 120), ("Бб", 180), ("Вв", 240), ("Гг", 300), ("Дд", 360), ("Ее", 420), ("Єє", 480), ("Жж", 540), ("Зз", 600), ("Ии", 660), ("Її", 690), ("Йй", 699)) * 6)]
for i_, p_ in enumerate(mix):
    p_["name"] = f"Різноцінна іграшка {W[i_ % 20]}{i_} {W[(i_ * 7) % 20]}"
prods2 = prods + cos + exp + mix
chk("косметика виключена зі ВСІХ добірок", all(p_["category"] != "Косметика" for r_ in by_slug.values() for p_ in bs.gift_pick(prods2, r_)))
chk("вікові сторінки: ціна ≤ GIFT_AGE_PRICE_MAX (басейни 4 500 ₴ не потрапляють)", all(p_["price"] <= bs.GIFT_AGE_PRICE_MAX for s_ in ("podarunok-na-3-roky", "podarunok-na-5-rokiv", "podarunok-na-1-rik") for p_ in bs.gift_pick(prods2, by_slug[s_])))
mk2 = bs.gift_pick(prods2, by_slug["podarunok-na-mykolaia"])
prs = [p_["price"] for p_ in mk2]
chk(f"Миколай: вибір рівномірно за ціною — є і дешеві, і дорогі (діапазон {min(prs)}–{max(prs)}), порядок за зростанням", len(prs) >= 12 and min(prs) <= 200 and max(prs) >= 600 and prs == sorted(prs))
chk("_gift_spread: n=1 і n>len без падіння, ≤ n елементів", len(bs._gift_spread(mix, 1)) == 1 and len(bs._gift_spread(mix[:3], 36)) == 3 and len(bs._gift_spread(mix, 5)) <= 5 and bs._gift_spread([], 3) == [])

# ny-пріоритет не губиться (аудит #1534): низьковигідні новорічні товари потрапляють, коли звичайних багато
ny_low = [P(n_, 150, f"НовКат{i}", "", contrib=11) for i, n_ in enumerate(("Новорічна кулька Зоря", "Новорічний дзвоник Сніжинка", "Новорічна гірлянда Промінь", "Новорічна свічка Метелик", "Новорічний ангел Мрія", "Новорічна шапка Казка"))]
hi = [P(f"Звична іграшка {W[i % 20]}{i} {W[(i * 5) % 20]}", 200 + i, f"ЗвКат{i}", "", contrib=300 + i) for i in range(300)]
ny_pick = bs.gift_pick(ny_low + hi, by_slug["novorichnyi-podarunok-dytyni"])
chk(f"новорічна: усі 6 низьковигідних «ny» потрапили в добірку попри 300 вигідніших звичайних ({sum('Новоріч' in p_['name'] for p_ in ny_pick)})", sum("Новоріч" in p_["name"] for p_ in ny_pick) == 6)
# вікова сторінка не зникає через стелю ціни
exp_age = [P(f"Дорога іграшка {W[i % 20]}{i} {W[(i * 7) % 20]}", 3000 + i, f"ДорК{i}", "Для дітей від 3 років", contrib=500) for i in range(14)]
chk(f"вікова сторінка: якщо під стелею < {bs.GIFT_MIN_ITEMS}, повторюємо без стелі (сторінка не зникає)", len(bs.gift_pick(exp_age, by_slug["podarunok-na-3-roky"])) >= bs.GIFT_MIN_ITEMS)
# ── цінові смуги «На Миколая» / «Новорічний» (SEO 16.11): 100–700 ₴ на 6 смуг по 100 ₴, у кожній найкращі за внеском ──
chk("правила Миколай/новорічна/Різдво мають bands=GIFT_BANDS (6), решта сторінок — без смуг", by_slug["podarunok-na-mykolaia"].get("bands") == bs.GIFT_BANDS == 6 and by_slug["novorichnyi-podarunok-dytyni"].get("bands") == 6 and by_slug["podarunok-na-rizdvo"].get("bands") == 6
    and not any(r_.get("bands") for s_, r_ in by_slug.items() if s_ not in ("podarunok-na-mykolaia", "novorichnyi-podarunok-dytyni", "podarunok-na-rizdvo", "podarunok-na-den-narodzhennia")))
bd = []
for b_ in range(6):   # у кожній смузі 15 товарів, внесок за спаданням ціни зростає: найкращі — найдешевші в смузі
    for j_ in range(15):
        bd.append(P(f"Смуга {W[(b_ * 3 + j_) % 20]}{b_}x{j_} {W[(j_ * 7) % 20]}", 100 + b_ * 100 + j_ * 6, f"Бк{b_}-{j_ % 8}", "", contrib=200 - j_))
bd += [P("Крайня 100 Альфа", 100, "Крайня1", "", contrib=500), P("Крайня 700 Омега", 700, "Крайня2", "", contrib=500), P("Нижче смуги Дельта", 99, "Нижче", "", contrib=900), P("Вище смуги Сигма", 701, "Вище", "", contrib=900)]
bk = bs.gift_pick(bd, by_slug["podarunok-na-mykolaia"])
cnt = [sum(1 for p_ in bk if 100 + b_ * 100 <= p_["price"] < 200 + b_ * 100 or (b_ == 5 and p_["price"] == 700)) for b_ in range(6)]
chk(f"смуги: 36 карток, по 6 у кожній смузі 100–200 … 600–700: {cnt}", len(bk) == 36 and cnt == [6] * 6)
chk("смуги: ціна 100 і 700 увійшли (краї), 99 і 701 — ні", any(p_["price"] == 100 for p_ in bk) and any(p_["price"] == 700 for p_ in bk) and not any(p_["price"] in (99, 701) for p_ in bk))
chk("смуги: порядок за зростанням ціни", [p_["price"] for p_ in bk] == sorted(p_["price"] for p_ in bk))
chk("смуги: ≤2 товари з категорії на всю сторінку", max(__import__("collections").Counter(p_["category"].strip().lower() for p_ in bk).values()) <= bs.GIFT_PER_CAT)
# у кожній під-смузі ціни (≈17 ₴) — найкращий за внеском (SEO 16.11: «під подушку» потрібні й дешевші, не лише верх смуги)
junk = [P(f"Слабкий {W[(b_ * 7 + j_) % 20]}{b_}w{j_} {W[(j_ * 9) % 20]}", 100 + b_ * 100 + j_ * 3, f"Сл{b_}-{j_}", "", contrib=10) for b_ in range(6) for j_ in range(30)]
good2 = [P(f"Добрий {W[(b_ * 5 + j_) % 20]}{b_}g{j_} {W[(j_ * 13) % 20]}", 120 + b_ * 100 + j_ * 12, f"Дб{b_}-{j_}", "", contrib=150) for b_ in range(6) for j_ in range(5)]   # у смузі ≥ 18 вигідних, тож слабкі «Слабкий…» нікому не потрібні
bk2 = bs.gift_pick(bd + good2 + junk, by_slug["podarunok-na-mykolaia"])
chk("смуги: у під-смузі береться найкращий за внеском (малоприбуткові «Слабкий…» поруч із вигідними на сторінці немає)", len(bk2) == 36 and not any("Слабкий" in p_["name"] for p_ in bk2))
b0 = [p_["price"] for p_ in bk2 if p_["price"] < 200]
chk(f"смуги: 6 карток смуги 100–200 розтягнуті по смузі ({min(b0)}–{max(b0)}), а не купка біля верху", len(b0) == 6 and min(b0) <= 110 and max(b0) >= 170 and max(b0) - min(b0) >= 60)
b5 = [p_["price"] for p_ in bk2 if p_["price"] >= 600]
chk(f"смуги: верхня смуга 600–700 теж розтягнута ({min(b5)}–{max(b5)})", len(b5) == 6 and min(b5) <= 610 and max(b5) >= 670)
# смуга без кандидатів: місця добираються з решти, сторінка лишається повною
bd_gap = [p_ for p_ in bd if not (300 <= p_["price"] < 400)]
bk_gap = bs.gift_pick(bd_gap, by_slug["podarunok-na-mykolaia"])
chk(f"смуга без кандидатів: сторінка лишається повною ({len(bk_gap)} з {bs.GIFT_SHOW_MAX}), товарів 300–399 нема", len(bk_gap) == bs.GIFT_SHOW_MAX and not any(300 <= p_["price"] < 400 for p_ in bk_gap))
# новорічна: «ny»-назви у смузі йдуть першими навіть із меншим внеском
ny_b = [P(n_, 150 + b_ * 100, f"НрК{b_}", "", contrib=5) for b_, n_ in enumerate(("Новорічна кулька Зоря", "Новорічний дзвоник Сніжинка", "Новорічна гірлянда Промінь", "Новорічна свічка Метелик", "Новорічний ангел Мрія", "Новорічна шапка Казка"))] + [P(f"Деталь «Зв{i_}» тест", 100 + (i_ % 6) * 100 + 5 + ((i_ // 6) * 37) % 90, f"ЗвК{i_}", "", contrib=400 + i_) for i_ in range(180)]
nb = bs.gift_pick(ny_b, by_slug["novorichnyi-podarunok-dytyni"])
chk(f"новорічна (смуги): усі 6 «ny»-назв (внесок 5 проти 400+) потрапили, по одній у смузі ({sum('Новоріч' in p_['name'] for p_ in nb)})", sum("Новоріч" in p_["name"] for p_ in nb) == 6 and len(nb) == 36)
# РЕАЛЬНИЙ випадок (аудит #1630): внесок росте разом із ціною. «Найкращі за внеском» у цілій смузі липнуть до верху смуги (199×6…); під-смуги дають ціни по всій смузі
cor = [P(f"Коре «Кр{b_}x{j_}»", 100 + b_ * 100 + j_ * 2 + (b_ % 2), f"Кр{b_}-{j_}", "", contrib=0.2 * (100 + b_ * 100 + j_ * 2)) for b_ in range(6) for j_ in range(50)]
for slug_ in ("podarunok-na-mykolaia", "novorichnyi-podarunok-dytyni"):
    kc = bs.gift_pick(cor, by_slug[slug_])
    chk(f"{slug_}: внесок росте з ціною — 36 карток, по 6 у кожній смузі", len(kc) == 36 and all(sum(1 for p_ in kc if 100 + b_ * 100 <= p_["price"] < 200 + b_ * 100 or (b_ == 5 and p_["price"] == 700)) == 6 for b_ in range(6)))
kc = bs.gift_pick(cor, by_slug["podarunok-na-mykolaia"])
for b_ in (0, 3, 5):
    pr_ = [p_["price"] for p_ in kc if 100 + b_ * 100 <= p_["price"] < 200 + b_ * 100]
    chk(f"внесок росте з ціною: смуга {100 + b_ * 100}–{200 + b_ * 100} розтягнута по смузі ({min(pr_)}–{max(pr_)}), не купка біля верху", len(pr_) == 6 and min(pr_) <= 100 + b_ * 100 + 17 and max(pr_) >= 200 + b_ * 100 - 20)
# під-смуга/смуга без кандидатів добирається в МЕЖАХ смуги (аудит #1630: мутація «без добору в смузі» виживала)
one = [P(f"Одна смуга «Ода{j_}ббб»", 395 + j_ % 5, f"Од{j_}", "", contrib=100 - j_) for j_ in range(8)]
one += [p_ for p_ in cor if not (300 <= p_["price"] < 400)]
ko = bs.gift_pick(one, by_slug["podarunok-na-mykolaia"])
chk(f"смуга 300–400 має кандидатів лише в одній під-смузі (395–399): усе одно рівно 6 карток смуги ({sum(300 <= p_['price'] < 400 for p_ in ko)}) із цієї смуги", sum(300 <= p_["price"] < 400 for p_ in ko) == 6 and len(ko) == 36)
# кілька «ny»-назв в одній під-смузі: беруться ВСІ (≤ місць у смузі), а не по одній на під-смугу
nyc = [P(n_, 105 + i_, f"НрЦ{i_}", "", contrib=3) for i_, n_ in enumerate(("Новорічна кулька Зоря", "Новорічний дзвоник Сніжинка", "Новорічна гірлянда Промінь", "Новорічна свічка Метелик"))] + cor
kn = bs.gift_pick(nyc, by_slug["novorichnyi-podarunok-dytyni"])
chk(f"новорічна: 4 «ny»-назви з однієї під-смуги (105–108) усі в добірці ({sum('Новоріч' in p_['name'] for p_ in kn)}), смуга 100–200 лишається з 6 карток", sum("Новоріч" in p_["name"] for p_ in kn) == 4 and sum(100 <= p_["price"] < 200 for p_ in kn) == 6)
# ny-назв у смузі БІЛЬШЕ за місця (аудит #1630: мутація «без ліміту ny у смузі» виживала): рівно 6 у кожній смузі, надлишок ny не витісняє інші смуги
many_ny = [P(f"Новорічна прикраса «Нр{i_}ббб» ялинкова", 105 + i_, f"НрМ{i_}", "", contrib=7) for i_ in range(10)] + cor
km = bs.gift_pick(many_ny, by_slug["novorichnyi-podarunok-dytyni"])
cm = [sum(1 for p_ in km if 100 + b_ * 100 <= p_["price"] < 200 + b_ * 100 or (b_ == 5 and p_["price"] == 700)) for b_ in range(6)]
chk(f"новорічна: 10 «ny»-назв у смузі 100–200 (місць 6) — смуги лишаються по 6: {cm}", cm == [6] * 6 and len(km) == 36)
# насичення категорій у смузі і дублі «основи назви» (аудит #1620: мутації «без ліміту категорії»/«без _pick_key»/«другий прохід в обхід take» виживали)
sat = [P(f"Насичена {W[(b_ * 5 + j_) % 20]}{b_}y{j_} {W[(j_ * 3) % 20]}", 110 + b_ * 100 + j_, "Одна й та сама категорія", "", contrib=900 - j_) for b_ in range(6) for j_ in range(8)]
sat += [P(f"Інша {W[(b_ + j_) % 20]}{b_}z{j_} {W[(j_ * 11) % 20]}", 150 + b_ * 100 + j_ * 7, f"Інша{b_}-{j_}", "", contrib=50 - j_) for b_ in range(6) for j_ in range(4)]
sk = bs.gift_pick(sat, by_slug["podarunok-na-mykolaia"])
chk(f"смуги: «чужа» категорія з ≥8 товарів у кожній смузі дає на сторінці ≤{bs.GIFT_PER_CAT} (другий прохід теж дотримується ліміту): {sum(p_['category'] == 'Одна й та сама категорія' for p_ in sk)}",
    sum(p_["category"] == "Одна й та сама категорія" for p_ in sk) <= bs.GIFT_PER_CAT and len(sk) >= bs.GIFT_MIN_ITEMS)
dup = [P(f"Набір «Єдина Лінійка» варіант {j_}", 120 + (j_ % 6) * 100 + j_, f"ДублК{j_}", "", contrib=900 - j_) for j_ in range(18)]
dup += [P(f"Звичайна {W[i_ % 20]}{i_} {W[(i_ * 3) % 20]}", 130 + (i_ % 6) * 100 + i_ // 6, f"ЗвичК{i_}", "", contrib=20 + i_ % 5) for i_ in range(60)]
dk = bs.gift_pick(dup, by_slug["podarunok-na-mykolaia"])
chk(f"смуги: однакова «основа назви» (лінійка в лапках) — не більше 1 картки на сторінці: {sum('Єдина Лінійка' in p_['name'] for p_ in dk)}", sum("Єдина Лінійка" in p_["name"] for p_ in dk) <= 1)
# ── збірка сторінок ──
out = Path(tempfile.mkdtemp())
bs.OUT = str(out)
plan = bs.gift_plan(prods, lt)
slugs = [s for s, _h, _l, _r, _i in plan]
chk(f"план: сторінки з ≥{bs.GIFT_MIN_ITEMS} товарів (є «до 100», 1/3/5 років, Миколай, новорічна…): {slugs}", "podarunok-do-100-hrn" in slugs and "podarunok-na-3-roky" in slugs and "podarunok-na-5-rokiv" in slugs and "podarunok-na-1-rik" in slugs)
chk("план: «на 10 років» (нема таких товарів) не будується — менше 12", "podarunok-na-10-rokiv" not in slugs)
urls = bs.write_gift_pages(prods, lt)
files = {u for u, _p, _f in urls}
chk(f"записано: усі сторінки плану + хаб; sitemap-кортежі (файл, пріоритет, частота): {len(files)}", files == {f"{s}.html" for s in slugs} | {"podarunky.html"} and all(len(t) == 3 for t in urls))
chk("GIFT_BUILT = побудовані сторінки (для футера/чипа)", [s for s, _h, _l in bs.GIFT_BUILT] == slugs)
pg = (out / "podarunok-na-3-roky.html").read_text(encoding="utf-8")
chk("H1 = запит, canonical на себе, title містить запит", '<h1 class="page">Подарунок дитині на 3 роки</h1>' in pg and 'rel="canonical" href="https://plutustoys.com.ua/podarunok-na-3-roky.html"' in pg and "<title>Подарунок дитині на 3 роки" in pg)
chk("не noindex", "noindex" not in pg)
chk("вступ: абзаци з тексту", "<p>Вступ для podarunok-na-3-roky. Другий абзац.</p>" in pg and "<p>Третє речення.</p>" in pg)
lds = [json.loads(x.replace("\\u003c", "<")) for x in re.findall(r'<script type="application/ld\+json">(.*?)</script>', pg, re.S)]
types = [d["@type"] for d in lds]
chk(f"розмітка: BreadcrumbList, ItemList, FAQPage ({types})", {"BreadcrumbList", "ItemList", "FAQPage"} <= set(types))
il = next(d for d in lds if d["@type"] == "ItemList")
n_cards = pg.count('<a class="card"')
chk(f"ItemList = видимі картки ({len(il['itemListElement'])} = {n_cards})", len(il["itemListElement"]) == n_cards and n_cards >= bs.GIFT_MIN_ITEMS)
fq = next(d for d in lds if d["@type"] == "FAQPage")
vis = re.findall(r"<h3>(.*?)</h3><p>(.*?)</p>", pg)
chk("FAQPage: питання й відповіді в розмітці = видимі на сторінці", [(q["name"], q["acceptedAnswer"]["text"]) for q in fq["mainEntity"]] == vis and len(vis) == 3)
chk("посилання на сусідні добірки й на хаб", 'href="podarunok-na-5-rokiv.html"' in pg and 'href="podarunky.html"' in pg and 'href="podarunok-na-3-roky.html"' not in pg.split('class="gift-links"')[1])
# ── SEO 30.11: на сторінці Миколая текст посилань на добірки за бюджетом і віком — із «на Миколая»; на інших сторінках без змін ──
chk("mykolai_anchor: бюджет → «Подарунок на Миколая до 200 грн»", bs.mykolai_anchor("Подарунок дитині до 200 грн") == "Подарунок на Миколая до 200 грн")
chk("mykolai_anchor: вік → «Подарунок на Миколая дитині 3 роки / 1 рік / 5 років»", bs.mykolai_anchor("Подарунок дитині на 3 роки") == "Подарунок на Миколая дитині 3 роки" and bs.mykolai_anchor("Подарунок дитині на 1 рік") == "Подарунок на Миколая дитині 1 рік" and bs.mykolai_anchor("Подарунок дитині на 5 років") == "Подарунок на Миколая дитині 5 років")
chk("mykolai_anchor: інші H1 не чіпає (Новорічний подарунок, адвент, сторінка Миколая)", all(bs.mykolai_anchor(x) == x for x in ("Новорічний подарунок дитині", "Адвент-календарі для дітей", "Подарунок на Миколая дитині", "Подарунок дитині")))
mk_pg = (out / "podarunok-na-mykolaia.html").read_text(encoding="utf-8")
mk_nav = mk_pg.split('aria-label="Інші добірки подарунків"')[1]
chk("Миколай: анкори до 200 грн / до 300 грн — «Подарунок на Миколая …»; адреси ті самі", 'href="podarunok-do-200-hrn.html">Подарунок на Миколая до 200 грн</a>' in mk_nav and 'href="podarunok-na-3-roky.html">Подарунок на Миколая дитині 3 роки</a>' in mk_nav)
chk("Миколай: старих анкорів «Подарунок дитині …» у блоці добірок немає", "Подарунок дитині до" not in mk_nav and "Подарунок дитині на" not in mk_nav)
chk("Миколай: одне речення про садочок і школу з посиланням на добірку до 200 грн", mk_nav.count("в садочок чи в школу") == 1 and 'добірки до 200 грн</a>' in mk_nav.split("<ul>")[0])
pg3 = (out / "podarunok-na-3-roky.html").read_text(encoding="utf-8")
chk("інші сторінки: анкори й речення про садочок — без змін", "Подарунок дитині до 200 грн</a>" in pg3 and "в садочок чи в школу" not in pg3 and "Подарунок на Миколая до 200 грн" not in pg3)
# ── SEO 01.12: новорічна сторінка — анкори «Новорічний подарунок …» + садочок; нова сторінка Різдва без повторів товарів Миколая/Нового року ──
chk("season_anchor: Новий рік — бюджет і вік", bs.season_anchor("novorichnyi-podarunok-dytyni", "Подарунок дитині до 300 грн") == "Новорічний подарунок до 300 грн" and bs.season_anchor("novorichnyi-podarunok-dytyni", "Подарунок дитині на 2 роки") == "Новорічний подарунок дитині 2 роки")
chk("season_anchor: Різдво — бюджет і вік; інші сторінки без змін", bs.season_anchor("podarunok-na-rizdvo", "Подарунок дитині до 200 грн") == "Подарунок на Різдво до 200 грн" and bs.season_anchor("podarunok-na-rizdvo", "Подарунок дитині на 7 років") == "Подарунок на Різдво дитині 7 років" and bs.season_anchor("podarunok-na-3-roky", "Подарунок дитині до 200 грн") == "Подарунок дитині до 200 грн")
ny_pg = (out / "novorichnyi-podarunok-dytyni.html").read_text(encoding="utf-8")
ny_nav = ny_pg.split('aria-label="Інші добірки подарунків"')[1]
chk("Новий рік: анкори «Новорічний подарунок до 200 грн / дитині 3 роки», старих «Подарунок дитині …» нема", 'href="podarunok-do-200-hrn.html">Новорічний подарунок до 200 грн</a>' in ny_nav and 'href="podarunok-na-3-roky.html">Новорічний подарунок дитині 3 роки</a>' in ny_nav and "Подарунок дитині до" not in ny_nav and "Подарунок дитині на" not in ny_nav)
chk("Новий рік: речення про садочок і школу з посиланням на добірку до 200 грн", ny_nav.count("в садочок чи в школу") == 1 and 'добірки до 200 грн</a>' in ny_nav.split("<ul>")[0])
chk("Різдво: сторінка збудована, H1, canonical на себе, не noindex", "podarunok-na-rizdvo" in slugs and (out / "podarunok-na-rizdvo.html").is_file())
rz_pg = (out / "podarunok-na-rizdvo.html").read_text(encoding="utf-8")
chk("Різдво: H1 «Подарунок на Різдво дитині»; анкори «Подарунок на Різдво до 200 грн»; посилання на Миколая й Новий рік; без речення про садочок", '<h1 class="page">Подарунок на Різдво дитині</h1>' in rz_pg and 'rel="canonical" href="https://plutustoys.com.ua/podarunok-na-rizdvo.html"' in rz_pg and "noindex" not in rz_pg and "Подарунок на Різдво до 200 грн</a>" in rz_pg and 'href="podarunok-na-mykolaia.html"' in rz_pg and 'href="novorichnyi-podarunok-dytyni.html"' in rz_pg and "в садочок чи в школу" not in rz_pg)
_ids = lambda sl: {str(p["id"]) for s_, _h, _l, _r, items in plan if s_ == sl for p in items}
chk("Різдво: добірка не повторює товари Миколая й Нового року", _ids("podarunok-na-rizdvo") and not (_ids("podarunok-na-rizdvo") & (_ids("podarunok-na-mykolaia") | _ids("novorichnyi-podarunok-dytyni"))))
chk("Різдво: у sitemap-кортежах і на хабі; нові анкори Миколая лишились", "podarunok-na-rizdvo.html" in files and 'href="podarunok-na-rizdvo.html"' in (out / "podarunky.html").read_text(encoding="utf-8") and "Подарунок на Миколая до 200 грн" in (out / "podarunok-na-mykolaia.html").read_text(encoding="utf-8"))
hub = (out / "podarunky.html").read_text(encoding="utf-8")
chk("хаб: усі побудовані сторінки, H1, canonical, ItemList", all(f'href="{s}.html"' in hub for s in slugs) and "<h1" in hub and 'rel="canonical" href="https://plutustoys.com.ua/podarunky.html"' in hub and '"ItemList"' in hub)
chk("футер сторінки з хабом: «Подарунки дитині»", 'href="podarunky.html">Подарунки дитині</a>' in pg)
bs.GIFT_BUILT[:] = []
chk("без побудованих сторінок футер не має посилання на хаб", "podarunky.html" not in bs.footer())
bs.GIFT_BUILT[:] = [(s, h, lb) for s, h, lb, _r, _i in plan]

# ── порожній/кривий текст і малий каталог ──
chk("нема тексту → сторінок немає", bs.gift_plan(prods, {}) == [] and bs.write_gift_pages(prods, {}) == [] and bs.GIFT_BUILT == [])
bad = Path(tempfile.mkdtemp()) / "gift_pages.json"
bad.write_text(json.dumps({"podarunok-do-100-hrn": {"intro": "x", "faq": [{"q": "a", "a": "b"}]}, "podarunok-do-200-hrn": {"intro": "", "faq": []}, "_note": "x"}), encoding="utf-8")
chk("кривий текст (мало питань / порожній вступ) пропускається голосно", bs._load_gift_texts(str(bad)) == {})
bad2 = Path(tempfile.mkdtemp()) / "gift_pages.json"
bad2.write_text(json.dumps({"podarunok-do-100-hrn": {"intro": "x", "faq": 5}, "podarunok-do-200-hrn": {"intro": "y", "faq": [1, 2, 3]}}), encoding="utf-8")
chk("faq не список / елементи не об'єкти: збірка НЕ падає, запис пропущено (аудит #1505)", bs._load_gift_texts(str(bad2)) == {})
bad3 = Path(tempfile.mkdtemp()) / "gift_pages.json"
bad3.write_text("[1, 2]", encoding="utf-8")
chk("корінь-масив: {} без падіння", bs._load_gift_texts(str(bad3)) == {})
chk("нема файлу → {}", bs._load_gift_texts(str(Path(tempfile.mkdtemp()) / "no.json")) == {})
few = prods[:5]
chk("замало товарів → жодної сторінки і хаба", bs.write_gift_pages(few, lt) == [])

# ── хаб не обіцяє відсутнього ──
hub_txt = (out / "podarunky.html").read_text(encoding="utf-8")
chk("хаб: опис складено з побудованого (є вік і ціна; «від 1 до 10 років» не захардкожено)", "за віком" in hub_txt and "до 100–500 грн" not in hub_txt and "від 1 до 10 років" not in hub_txt)

# ── чип «Миколай і Новий рік» і крок прибирання ──
chk("файли подарунків відомі кроку прибирання застарілих", "podarunky.html" in bs.GIFT_PAGE_FILES and "podarunok-na-3-roky.html" in bs.GIFT_PAGE_FILES)
src = Path(bs.__file__).read_text(encoding="utf-8")
chk("крок прибирання: gift-файли, яких збірка не будує, видаляються окремою гілкою; початок оригінального if лишився (тест gsc_verification)", "elif (fn in GIFT_PAGE_FILES or fn in PORADY_FILES or fn in BRAND_PAGE_FILES or fn in COLORING_PAGE_FILES or fn in SELECTION_PAGE_FILES) and fn not in _gift_files:" in src and "        if (fn.startswith((\"product-\"" in src)
bs.HELOVIN_JSON = str(Path(tempfile.mkdtemp()) / "none.json")
os.environ["SITE_PICK_DATE"] = "2026-12-02"
ny_prods = [P(f"Новорічна ялинка «{W[i % 20]}{i}»", 250, f"Ялинки{i}", "", contrib=70) for i in range(40)] + [P(f"Звичайна іграшка «{W[i % 20]}{i}»", 300 + i, f"Звич{i}", "", contrib=150) for i in range(14)]
ny_cats = {}
for p_ in ny_prods:
    ny_cats.setdefault(p_["category"], []).append(p_)
ny_cl = sorted(ny_cats)
ny_slug = {c: bs.slugify(c) for c in ny_cats}
bs.GIFT_BUILT[:] = [(s, h, lb) for s, h, lb, _r, _i in plan]
w_ny = bs.write_chip_pages(ny_prods, ny_cl, ny_slug)
chip_file = bs.CHIP_PAGE_FILES["ny"]
chk(f"чип «Миколай і Новий рік» ({chip_file}): є посилання на хаб подарунків, коли хаб побудовано", chip_file in w_ny and 'href="podarunky.html"' in (out / chip_file).read_text(encoding="utf-8"))
bs.GIFT_BUILT[:] = []
bs.write_chip_pages(ny_prods, ny_cl, ny_slug)
chk("чип: без хаба посилання нема", 'href="podarunky.html"' not in (out / chip_file).read_text(encoding="utf-8"))

# ── статті-поради ──
real_t = bs._load_gift_texts()
real_p = bs._load_porady()
HUB_KEY = "podarunky"   # текст хабу podarunky.html (SEO 15.12, AI4): не slug сторінки
chk(f"реальний site/gift_pages.json: усі {len(bs.GIFT_PAGES)} slug з текстом (вступ 80–150 слів, ≥3 питань) + текст хабу окремим ключем", set(real_t) - {HUB_KEY} == {s_ for s_, _h, _l, _r in bs.GIFT_PAGES if not _r.get("curated") or s_ in bs._load_curated()} and all(80 <= len(v["intro"].split()) <= 150 and len(v["faq"]) >= 3 for k_, v in real_t.items() if k_ != HUB_KEY))
AGE_SLUGS = ("podarunok-na-1-rik", "podarunok-na-2-roky", "podarunok-na-3-roky", "podarunok-na-4-roky", "podarunok-na-5-rokiv", "podarunok-na-6-rokiv", "podarunok-na-7-rokiv", "podarunok-na-8-rokiv", "podarunok-na-9-rokiv", "podarunok-na-10-rokiv")
_NO_MYK = ("podarunok-na-4-roky", "podarunok-na-6-rokiv", "podarunok-na-8-rokiv", "podarunok-na-9-rokiv")   # SEO 20.12 (рішення власника 05.12): питання «Що подарувати на Миколая…» із вікових сторінок прибрано (8→7 FAQ)
_AI4 = AGE_SLUGS   # SEO 15.12 (AI4F/AI4J): на ВСІХ вікових сторінках 1–10 — 6 FAQ, «хлопчику» і «дівчинці» окремо (динамічні відповіді #2813 чіпають лише питання такої форми)
chk("вікові сторінки: усі 1–10 років — 9 FAQ (8 + «онуку чи онуці», SEO 26.12; 6 + GIFT10 + похреснику): окремі «хлопчику на N» і «дівчинці на N» + «похреснику/похресниці» шостим; ≤ GIFT_FAQ_MAX, без кутових дужок",
    all(("<" not in str(real_t[s_]["faq"]) and ">" not in str(real_t[s_]["faq"]) and len(real_t[s_]["faq"]) <= bs.GIFT_FAQ_MAX and any("похреснику чи похресниці" in q_ for q_, _a in real_t[s_]["faq"])) for s_ in AGE_SLUGS)
    and all(len(real_t[s_]["faq"]) == (7 if s_ in _NO_MYK and s_ not in ("podarunok-na-4-roky", "podarunok-na-6-rokiv", "podarunok-na-8-rokiv", "podarunok-na-9-rokiv") else 9) and sum(q_.startswith("Що подарувати хлопчику на ") for q_, _a in real_t[s_]["faq"]) == 1 and sum(q_.startswith("Що подарувати дівчинці на ") for q_, _a in real_t[s_]["faq"]) == 1 for s_ in _AI4))
chk("онуки (SEO 26.12): на кожній сторінці 1–12 років і хлопчику/дівчинці 3–10 — рівно одне питання про онука/онуку/онуці, воно останнє; loader лишає 9 питань і відсікає 10-те",
    all(sum(("онуку" in q_ or "онуці" in q_) for q_, _a in real_t[s_]["faq"]) == 1 and ("онук" in real_t[s_]["faq"][-1][0] or "онуц" in real_t[s_]["faq"][-1][0]) for s_ in list(AGE_SLUGS) + ["podarunok-na-11-rokiv", "podarunok-na-12-rokiv", "podarunok-khlopchyku-na-3-5-rokiv", "podarunok-divchynci-na-3-5-rokiv", "podarunok-khlopchyku-na-6-7-rokiv", "podarunok-divchynci-na-6-7-rokiv", "podarunok-khlopchyku-na-8-10-rokiv", "podarunok-divchynci-na-8-10-rokiv"]) and bs.GIFT_FAQ_MAX == 9)
chk("GIFT10: вікові 1–10 років — останні 2 FAQ (питання про тип іграшки/вибір за віком або бюджет), без «на цій сторінці», «Миколай», кутових дужок і літери-заглушки «N»", all(all("на цій сторінці" not in a_.lower() and "Микола" not in q_ + a_ and "<" not in a_ and ">" not in a_ and "на N років" not in a_ for q_, a_ in real_t[s_]["faq"][-2:]) and (s_ not in _NO_MYK or "Микола" not in json.dumps(real_t[s_]["faq"], ensure_ascii=False)) for s_ in AGE_SLUGS))
_SEX_SLUGS = ("podarunok-na-mykolaia-khlopchyku", "podarunok-na-mykolaia-divchynci")
_GIFT2 = ("taiemnyi-santa-do-150-hrn", "taiemnyi-santa-do-200-hrn", "podarunok-na-den-narodzhennia")   # SEO 17.12 (GIFT2): Таємний Санта до 150/200 і день народження — вступ + 5 FAQ
_TEEN = ("podarunok-na-11-rokiv", "podarunok-na-12-rokiv")   # SEO 18.12 (GIFT4, слово власника 18.12, SEO_CHANNEL.md 14:04): вікові добірки за категоріями (rule teen), вступ + 5 FAQ
_GIFT3 = ("podarunok-do-400-hrn", "podarunok-do-1000-hrn")   # SEO 18.12 (GIFT3): добірки до 400 і до 1000 грн (GA4: ChatGPT веде на бюджетні добірки) — вступ + 5 FAQ
_GIFT6 = ("podarunok-do-200-hrn", "podarunok-do-300-hrn", "podarunok-do-500-hrn")   # SEO 19.12 (GIFT6): +3 FAQ хлопчику/дівчинці/похреснику на головних сторінках входу з ChatGPT; типи — рівень каталогу
_GIFT8 = ("novorichnyi-podarunok-dytyni", "podarunok-na-rizdvo")   # SEO 19.12 (GIFT8): +3 FAQ (бюджет/вік/родина) на новорічній і різдвяній сторінках (без ручних), 3→6; типи — рівень каталогу
_GIFT8B = ("novorichnyi-podarunok-khlopchyku", "novorichnyi-podarunok-divchynci", "podarunok-na-rizdvo-khlopchyku", "podarunok-na-rizdvo-divchynci")   # SEO 19.12 (GIFT8b): +3 FAQ (інтерес/вік/родина-канікули) на 4 ручних сторінках, 3→6; перше питання без грошових слів (грошовий стоп test_site_gift_curated)
_SEXAGE = tuple(f"podarunok-{sx}-na-{band}-rokiv" for sx in ("khlopchyku", "divchynci") for band in ("3-5", "6-7", "8-10"))   # SEO 20.12 (GIFT11/12): стать×вік 3–5, 6–7, 8–10, інтро + 6 FAQ; правила і склад — test_site_gift_sexage.py
_BUDGET_NEW = ("podarunok-do-150-hrn", "podarunok-do-250-hrn")   # SEO 17.12: дві нові цінові добірки — вступ + 5 FAQ (Копірайтер, GEO-аудит)
chk("GIFT2: Санта 150/200 {pmin:0,pmax} з distinct_from; день народження {100–700, bands 6} з distinct_from усіх 9 зимових добірок; текст — 8 FAQ (5 + GIFT9/GIFT13), без «<», Миколай лише не в Санті", all(len(real_t[k]["faq"]) == 8 and "<" not in json.dumps(real_t[k], ensure_ascii=False) for k in _GIFT2) and by_slug["taiemnyi-santa-do-150-hrn"] == {"pmin": 0, "pmax": 150, "distinct_from": ("podarunok-do-150-hrn",)} and by_slug["taiemnyi-santa-do-200-hrn"]["distinct_from"] == ("podarunok-do-200-hrn", "taiemnyi-santa-do-150-hrn") and by_slug["podarunok-na-den-narodzhennia"]["bands"] == 6 and set(by_slug["podarunok-na-den-narodzhennia"]["distinct_from"]) == set(bs.BDAY_DISTINCT_FROM) and len(bs.BDAY_DISTINCT_FROM) == 9 and not any("Микола" in real_t[k]["intro"] for k in _GIFT2))
chk("GIFT3: до 400 і до 1000 грн — правило {pmin:0, pmax:400/1000}, у GIFT_PAGES після 300/500, текст 8 FAQ (5 + GIFT7) без «<», без Миколая, без «від N грн»/«найдешевш»", all(by_slug[k] == {"pmin": 0, "pmax": int(k.split("-")[2])} and len(real_t[k]["faq"]) == 8 and "<" not in json.dumps(real_t[k], ensure_ascii=False) and ">" not in json.dumps(real_t[k], ensure_ascii=False) and "Микола" not in json.dumps(real_t[k], ensure_ascii=False) and "найдешевш" not in json.dumps(real_t[k], ensure_ascii=False) and "рівномірно" not in json.dumps(real_t[k], ensure_ascii=False) for k in _GIFT3) and [s_ for s_, _h, _l, _r in bs.GIFT_PAGES].index("podarunok-do-400-hrn") == [s_ for s_, _h, _l, _r in bs.GIFT_PAGES].index("podarunok-do-300-hrn") + 1 and [s_ for s_, _h, _l, _r in bs.GIFT_PAGES].index("podarunok-do-1000-hrn") == [s_ for s_, _h, _l, _r in bs.GIFT_PAGES].index("podarunok-do-500-hrn") + 1)
chk("GIFT4: на 11 і на 12 років — rule {teen, distinct_from}, без age, текст 9 FAQ (5 + хлопчику/дівчинці/похреснику, GIFT5, + онуку/онуці SEO 26.12) без кутових дужок і без Миколая", all(by_slug[k].get("teen") is True and "age" not in by_slug[k] and len(real_t[k]["faq"]) == 9 and "хлопчику" in real_t[k]["faq"][5][0] and "дівчинці" in real_t[k]["faq"][6][0] and "похреснику" in real_t[k]["faq"][7][0] and "<" not in json.dumps(real_t[k], ensure_ascii=False) and ">" not in json.dumps(real_t[k], ensure_ascii=False) and "Микола" not in json.dumps(real_t[k], ensure_ascii=False) for k in _TEEN) and by_slug["podarunok-na-11-rokiv"]["distinct_from"] == ("podarunok-na-10-rokiv",) and by_slug["podarunok-na-12-rokiv"]["distinct_from"] == ("podarunok-na-10-rokiv", "podarunok-na-11-rokiv"))
chk("GIFT6/13: до 200/300/500 грн — 8 FAQ (3 + хлопчику/дівчинці/похреснику + 2 за віком, GIFT13), питання «до N грн», без «на цій сторінці», без кутових дужок", all(len(real_t[k]["faq"]) == 8 and "хлопчику до" in real_t[k]["faq"][3][0] and "дівчинці до" in real_t[k]["faq"][4][0] and "похреснику чи похресниці до" in real_t[k]["faq"][5][0] and all("на цій сторінці" not in a_ and "<" not in a_ and ">" not in a_ for _q, a_ in real_t[k]["faq"]) for k in _GIFT6))
_G13Q = {"podarunok-do-200-hrn": ("5 років до 200 грн", "7 років до 200 грн"), "podarunok-do-300-hrn": ("3 років до 300 грн", "8 років до 300 грн"), "podarunok-do-500-hrn": ("10 років до 500 грн", "двом дітям, якщо на обох 500 грн"), "taiemnyi-santa-do-150-hrn": ("якщо дитина малознайома", "дівчинці до 150 грн", "хлопчику до 150 грн"), "taiemnyi-santa-do-200-hrn": ("класі чи садочку", "дівчинці до 200 грн", "хлопчику до 200 грн")}
chk("GIFT13 (SEO 20.12): +12 FAQ на до-200/300/500 і Санті 150/200 (до 100 грн не додано: сторінки не будуємо — внесок ≥ 0 не проходить), питання на місці, без грошових слів поза «до N грн», «на цій сторінці», Миколая, «<», 2-ї особи; do-100 лишилась із 3 FAQ", all(any(m_ in q_ for q_, _a in real_t[k]["faq"]) for k, ms_ in _G13Q.items() for m_ in ms_) and all("на цій сторінці" not in json.dumps(real_t[k], ensure_ascii=False) and "Микола" not in json.dumps(real_t[k], ensure_ascii=False) for k in _G13Q) and len(real_t["podarunok-do-100-hrn"]["faq"]) == 3)
chk("решта сторінок подарунків лишилась із 3 FAQ (нові FAQ — лише на вікових, статевих, хабі Миколая і добірках до 150/200/250/300/400/500/1000 грн та на 11/12 років)", all(len(v["faq"]) == 3 for k, v in real_t.items() if k not in AGE_SLUGS and k not in _SEX_SLUGS and k not in _BUDGET_NEW and k not in _GIFT2 and k not in _GIFT3 and k not in _GIFT6 and k not in _GIFT8 and k not in _GIFT8B and k not in _SEXAGE and k not in _TEEN and k not in ("podarunok-na-mykolaia", HUB_KEY)))
chk("добірки до 150 і до 250 грн: у GIFT_PAGES правило {pmin:0, pmax:150/250}, текст із 8 FAQ (5 + GIFT7) без кутових дужок, без Миколая", all(any(s_ == k and r_ == {"pmin": 0, "pmax": int(k.split("-")[2])} for s_, _h, _l, r_ in bs.GIFT_PAGES) and len(real_t[k]["faq"]) == 8 and "<" not in str(real_t[k]) and ">" not in str(real_t[k]) and "Микола" not in str(real_t[k]) for k in _BUDGET_NEW))
chk("GIFT7: на do-150/250/400/1000 FAQ 6–8 — хлопчику/дівчинці/похреснику до N грн, на do-200/300/500 + do-150/250/400/1000 нема «на цій сторінці» і літери-заглушки «на N років»", all("хлопчику до" in real_t[k]["faq"][-3][0] and "дівчинці до" in real_t[k]["faq"][-2][0] and "похреснику чи похресниці до" in real_t[k]["faq"][-1][0] for k in _BUDGET_NEW + _GIFT3) and all("на цій сторінці" not in json.dumps(real_t[k], ensure_ascii=False) and "на N років" not in json.dumps(real_t[k], ensure_ascii=False) for k in _BUDGET_NEW + _GIFT3 + _GIFT6))
chk("DEKOR2: різдвяна сторінка — 8 FAQ без Миколая; на 8 і 9 років +1 FAQ (8)", len(real_t["podarunok-na-rizdvo"]["faq"]) == 8 and not any("Миколай" in q_ or "Миколая" in a_ or "Миколай" in a_ for q_, a_ in real_t["podarunok-na-rizdvo"]["faq"]))
chk("DEKOR1/AIPAGES1: новорічна сторінка — 8 FAQ без питань про Миколая (рішення власника 05.12), немає «Чим новорічний подарунок відрізняється від подарунка на Миколая?»", len(real_t["novorichnyi-podarunok-dytyni"]["faq"]) == 8 and not any("Миколая" in q_ or "Миколай" in a_ for q_, a_ in real_t["novorichnyi-podarunok-dytyni"]["faq"]))
chk("GIFT8: новорічні/різдвяні сторінки — 6 FAQ (3 + бюджет/вік/родина; на новорічній 8 — DEKOR1 21.12: −Миколай, +2, AIPAGES1 22.12: +1; на різдвяній 8 — DEKOR2: −Миколай, +3), є питання «до N грн», без «на цій сторінці», літери-заглушки «на N років» і кутових дужок", all(len(real_t[k]["faq"]) == {"novorichnyi-podarunok-dytyni": 8, "podarunok-na-rizdvo": 8}.get(k, 6) and any("до " in q_ and " грн" in q_ for q_, _a in real_t[k]["faq"]) and all("на цій сторінці" not in a_ and "<" not in a_ and ">" not in a_ and "на N років" not in a_ for _q, a_ in real_t[k]["faq"]) for k in _GIFT8))
chk("GIFT11/12: 6 сторінок стать×вік (3–5, 6–7, 8–10) — інтро + 7 FAQ (6 + онуку/онуці, SEO 26.12), без «на цій сторінці», Миколая, кутових дужок, літери-заглушки «N»", all(len(real_t[k]["faq"]) == 7 and "на цій сторінці" not in json.dumps(real_t[k], ensure_ascii=False).lower() and "Микола" not in json.dumps(real_t[k], ensure_ascii=False) and "<" not in json.dumps(real_t[k], ensure_ascii=False) and ">" not in json.dumps(real_t[k], ensure_ascii=False) and "на N років" not in json.dumps(real_t[k], ensure_ascii=False) for k in _SEXAGE))
chk("GIFT8b: 4 ручні новорічні/різдвяні сторінки — 6 FAQ (3 + інтерес/вік/родина-канікули), без грошових слів, «на цій сторінці», літери-заглушки «на N років», кутових дужок і «фенічок»", all(len(real_t[k]["faq"]) == 6 and all(not re.search(r"₴|грн|гривн|\bціна\b|\bціни\b|\bціну\b|коштує|коштують|знижк|дешев", q_ + a_, re.I) and "на цій сторінці" not in a_ and "<" not in a_ and ">" not in a_ and "на N років" not in a_ and "фенічок" not in a_ for q_, a_ in real_t[k]["faq"]) for k in _GIFT8B))
_hub = real_t[HUB_KEY]
chk("хаб подарунків (SEO 15.12): вступ + 7 FAQ (5 + 2 з GIFT9; питання про Миколая на хаб не пускаємо — рішення власника 05.12), без кутових дужок; не згадує бюджетну добірку «до 100 грн», якої нема (podarunok-do-100-hrn не будується)",
    len(_hub["faq"]) == 7 and 30 <= len(_hub["intro"].split()) <= 120 and "<" not in str(_hub) and ">" not in str(_hub) and not re.search(r"до 100(?!\d)", str(_hub)))
chk("GIFT9: хаб podarunky — 7 FAQ без Миколая і вікова межа «до 12 років» (без «від 1 до 10 років»), бюджетні добірки 150–1000 названо, 11/12 років — за категоріями; день народження — 8 FAQ, «Ця добірка охоплює», без «на цій сторінці» у нових питаннях", len(_hub["faq"]) == 7 and "Микола" not in str(_hub) and "від 1 до 10 років" not in str(_hub) and "1 до 12 років" in _hub["intro"] and "11 і 12 років" in _hub["faq"][0][1] and all(x in _hub["faq"][2][1] for x in ("до 150", "до 250", "до 400", "до 1000")) and "за категоріями каталогу" in _hub["faq"][3][1] and "категоріями каталогу" in _hub["faq"][0][1] and len(real_t["podarunok-na-den-narodzhennia"]["faq"]) == 8 and "Ця добірка охоплює" in real_t["podarunok-na-den-narodzhennia"]["faq"][6][1] and all("на цій сторінці" not in a_.lower() for _q, a_ in real_t["podarunok-na-den-narodzhennia"]["faq"][5:]) and all("на цій сторінці" not in a_.lower() for _q, a_ in _hub["faq"][5:]))
chk("Миколай (SEO 01.12): хаб — 5 FAQ із садочком/«Таємним Миколаєм», «ребенку» один раз; сторінки хлопчику/дівчинці — 4 FAQ, без кутових дужок",
    len(real_t["podarunok-na-mykolaia"]["faq"]) == 5 and real_t["podarunok-na-mykolaia"]["intro"].count("подарок на Николая ребенку") == 1 and "Таємн" in str(real_t["podarunok-na-mykolaia"]["faq"])
    and all(len(real_t[s_]["faq"]) == 4 and "<" not in str(real_t[s_]) and ">" not in str(real_t[s_]) for s_ in _SEX_SLUGS))
chk("реальний site/porady.json: 3 статті, ≥3 розділів, дата РРРР-ММ-ДД", set(real_p) == set(bs.PORADY_SLUGS) and all(len(v["sections"]) >= 3 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v["published"]) for v in real_p.values()))
_sec = re.compile(r"\b[а-яіїєґ'ʼ]{1,}(?:єш|еш|иш|їш)(?:ся)?\b", re.I)
_bad = re.compile(r"безпечн|ліценз|оригінал|офіційн|найкращ|гарн|приємн|чудов", re.I)
_nm = lambda v: re.sub(r"вкладиш\w*", "", str(v))   # «вкладиш» (дерев'яний пазл-вкладиш) — назва типу товару, не 2-га особа
chk("тексти Копірайтера: без 2-ї особи й заборонених слів (STOP-скан)", not any(_sec.search(_nm(v)) or _bad.search(str(v)) for v in list(real_t.values()) + list(real_p.values())))
bs.GIFT_BUILT[:] = [(s_, h, lb) for s_, h, lb, _r, _i in plan]
out2 = Path(tempfile.mkdtemp())
bs.OUT = str(out2)
bs.GIFT_ARTICLES_BUILT[:] = [(s_, real_p[s_]["title"]) for s_ in bs.PORADY_SLUGS if s_ in real_p]
gu = bs.write_gift_pages(prods, lt)
pu = bs.write_porady(real_p)
chk(f"write_porady: 3 файли, кортежі sitemap (файл, пріоритет, частота): {[u for u, _p, _f in pu]}", sorted(u for u, _p, _f in pu) == sorted(f"{s_}.html" for s_ in bs.PORADY_SLUGS) and all(len(x) == 3 for x in pu))
ar = (out2 / "porady-podarunok-na-5-rokiv.html").read_text(encoding="utf-8")
alds = [json.loads(x.replace("\\u003c", "<")) for x in re.findall(r'<script type="application/ld\+json">(.*?)</script>', ar, re.S)]
atypes = [d["@type"] for d in alds]
art_ld = next(d for d in alds if d["@type"] == "Article")
chk(f"стаття: розмітка Article + BreadcrumbList + FAQPage ({atypes}); автор PlutusToys; дата з файлу", {"Article", "BreadcrumbList", "FAQPage"} <= set(atypes) and art_ld["author"]["name"] == "PlutusToys" and art_ld["datePublished"] == real_p["porady-podarunok-na-5-rokiv"]["published"])
chk("стаття: H1 = title, canonical, не noindex; питання FAQPage видимі на сторінці",
    f'<h1 class="page">{bs.esc(real_p["porady-podarunok-na-5-rokiv"]["title"])}</h1>' in ar and 'rel="canonical" href="https://plutustoys.com.ua/porady-podarunok-na-5-rokiv.html"' in ar and "noindex" not in ar
    and all(bs.esc(q["name"]) in ar for d in alds if d["@type"] == "FAQPage" for q in d["mainEntity"]))
chk("стаття: кожен розділ — підзаголовок-питання + коротка відповідь першою", ar.count('<p class="porady-short">') == len(real_p["porady-podarunok-na-5-rokiv"]["sections"]) and ar.count("<h2>") >= len(real_p["porady-podarunok-na-5-rokiv"]["sections"]))
chk("стаття веде на побудовані добірки подарунків (5 років) і на хаб", 'href="podarunok-na-5-rokiv.html"' in ar and 'href="podarunky.html"' in ar)
g5 = (out2 / "podarunok-na-5-rokiv.html").read_text(encoding="utf-8")
chk("сторінка подарунків на 5 років лінкує на свою статтю й на статтю про настільні ігри", 'href="porady-podarunok-na-5-rokiv.html"' in g5 and 'href="porady-yak-vybraty-nastilnu-hru.html"' in g5)
hb = (out2 / "podarunky.html").read_text(encoding="utf-8")
chk("хаб лінкує на 3 статті", all(f'href="{s_}.html"' in hb for s_ in bs.PORADY_SLUGS))
mt = re.search(r"<title>(.*?)</title>", ar, re.S).group(1)
chk(f"title статті: бренд додається лише коли вміщається в {bs.TITLE_MAX} ({len(mt)})", len(mt) <= bs.TITLE_MAX + 14)
bs.GIFT_ARTICLES_BUILT[:] = []
bs.GIFT_BUILT[:] = [(s_, h, lb) for s_, h, lb, _r, _i in plan]
bs.write_gift_pages(prods, lt)
chk("без статей сторінки подарунків НЕ лінкують на неіснуючі porady-*", "porady-" not in (out2 / "podarunok-na-5-rokiv.html").read_text(encoding="utf-8"))
bad_p = Path(tempfile.mkdtemp()) / "porady.json"
bad_p.write_text(json.dumps({"porady-podarunok-na-5-rokiv": {"title": "x", "published": "2026-11-15", "lead": "y", "sections": 5}, "porady-чужа": {"title": "x"}, "porady-yak-vybraty-nastilnu-hru": {"title": "T", "published": "15.11.2026", "lead": "l", "sections": [{"h": "a", "short": "b"}] * 3}}), encoding="utf-8")
chk("кривий porady.json (sections не список, чужий slug, дата не ISO): збірка НЕ падає, записи пропущено", bs._load_porady(str(bad_p)) == {})
chk("файли статей відомі кроку прибирання застарілих", all(f"{s_}.html" in bs.PORADY_FILES for s_ in bs.PORADY_SLUGS) and "elif (fn in GIFT_PAGE_FILES or fn in PORADY_FILES or fn in BRAND_PAGE_FILES or fn in COLORING_PAGE_FILES or fn in SELECTION_PAGE_FILES)" in src)

# ── SEO 05.12 (зовнішній аудит): побутове/сезонне — не подарунок ──
_ng = [P("Набір латексних пустушок (6 міс+)", 263, "Соски і прорізувачі"), P("Дитячий слинявчик «Бичок»", 320, "Дитячий посуд"), P("Ланчбокс пластиковий 420 мл", 67, "Блокноти"), P("Термосумка для пляшечок", 313, "Дитячий посуд"),
       P("Поїльник-непроливайка", 150, "Дитячий посуд"), P("Пляшечка для годування", 120, "Дитячий посуд"), P("Рюкзак шкільний", 400, "Рюкзаки"), P("Сумка поясна", 300, "Сумочки та гаманці"),P("Надувний басейн «Ананаси» 132 х 28 см", 545, "Басейни"), P("Матрац надувний «Квіти-2»", 294, "Надувні матраси"), P("Ланчбокс круглий 450 мл", 178, "Ланчбокси"),
       P("Горщик дитячий", 200, "Горщики і ванночки"), P("Назальний аспіратор дитячий", 180, "Термометри та аспіратори"), P("Зубна щітка для немовлят", 119, "Зубні щітки та мочалки"), P("Стільчик для годування", 900, "Стільчики для годування"), P("Силіконова ложка «Хрюшка»", 90, "Дитячий посуд"), P("Дитячі манікюрні ножиці", 80, "Ножиці дитячі"), P("Пустушка силіконова", 115, "Соски і прорізувачі"), P("Круг надувний «Фрукти»", 338, "Круги і жилети"), P("Термосумка", 250, "Термосумки")]
_ok_ = [P("Іграшка-рюкзак «Стіч» рожевий", 300, "Рюкзаки"), P("Пупс із пустушкою «Софійка»", 300, "Пупси"), P("Прорізувач дерев'яний «Ведмедик»", 150, "Соски і прорізувачі"), P("Конструктор «Місто»", 300, "Пластикові конструктори")]
chk("не подарунок: басейни, матраци, ланчбокси, горщики, пустушки, надувні круги, термосумки, зубні щітки не проходять _gift_ok", not any(bs._gift_ok(p_) for p_ in _ng))
chk("подарунок лишається: пупс із пустушкою, дерев'яний прорізувач, конструктор проходять _gift_ok", all(bs._gift_ok(p_) for p_ in _ok_))
# SEO 23.12: недитяче на дитячих добірках — насос, розпалювач/пальник (спирт), «Казино», категорія «Товари до блекауту»
_ng2 = [P("Насос електричний/від прикурювача 220-240/12 вольт /6/", 300, "Спортивні аксесуари"), P("Насос ручний для м'ячів", 100, "Спортивні аксесуари"), P("Пальник спиртовой розпалювач \"Міні-піч обігрівач Мамо\" 230мл", 120, "Товари до блекауту"), P("Грілки термохімічні для рук 2 шт", 90, "Товари до блекауту"), P("Настільна гра \"Казино\", 35 в 1", 350, "Азартні")]
_ok2 = [P("М'яч футбольний з насосом", 300, "Спортивні аксесуари"), P("Іграшка «Водяний насос»", 150, "Іграшки для купання"), P("Настільна гра \"Фортуна\" велика, укр", 250, "Азартні")]
chk("не дитячий подарунок: насос, пальник/розпалювач, «Казино», «Товари до блекауту» не проходять _gift_ok", not any(bs._gift_ok(p_) for p_ in _ng2))
chk("лишається подарунком: м'яч з насосом, іграшка «Водяний насос», настільна гра «Фортуна»", all(bs._gift_ok(p_) for p_ in _ok2))
# SEO 24.12: канцелярія/офіс і товари до Гелловіну — не подарунок (за категорією постачальника; пенали й маркери лишаються)
_ng3 = [P("Папір А4 EKON COPY 80г/м2 500 арк", 389, "Кольоровий папір та картон"), P("Етикетка самоклеюча 101*101,5 ECO (500 шт)", 386, "Витратні матеріали"),
        P("Скотч пакувальний45мм*1000м, 50мкм", 244, "Скотч, цінники та касові стрічки"), P("Зошит 48л лінія \"Міста\", 16 примірників", 476, "Зошит лінійка"),
        P("Зошит 36л клітинка \"Міста\", 16 примірників", 377, "Зошит клітинка"), P("Зошит кольоровий 18 аркушів, лінія (20 штук в упаковці)", 199, "Зошити"),
        P("Папка на блискавці A4+, NT", 192, "Пенали та папки"), P("Файл А4 30мкр (100шт)", 150, "Пенали та папки"), P("Підставка для книг пластикова \"Irbis\" (зелена)", 160, "Пенали та папки"), P("Підвісний LED декор на Хеллоуїн", 180, "Іграшки з підсвічуванням"), P("Картонний бокс для паперу (9 х 9 см)", 210, "Пенали та папки"),
        P("Ручка гелева пише - стирає BIA0,5мм, синя", 147, "Ручки і коректори"), P("Стрижень гелевий для ручки CR-707F", 185, "Ручки і коректори"),
        P("Збірник завдань \"Пізнаємо природу. Бліцоцінювання. 6 клас\" (укр)", 150, "Підготовка до школи"),
        P("Гірлянда Halloween", 139, "Геловін"), P("Підвіс з фетру 3мм \"Привид\"", 235, "Геловін"), P("Підвіска з фетру, \"Happy Halloween: Гарбузи\"", 235, "Аплікації та орігамі"),
        P("Книга \"Наша столітня: Короткі нариси про довгу війну\" (укр)", 458, "Енциклопедії"), P("Набір конвертів \"Новорічний\" (20шт)", 218, "День Народження")]
_ok3 = [P("Пенал Kite 642-11", 183, "Пенали та папки"), P("Пенал мʼякий \"Yes\" синій, \"Oxford\" 20х9.5х5 см", 276, "Пенали та папки"),
        P("Маркери 12 кольорів, акриловий, тригранний", 195, "Олівці та фломастери"), P("Збірник завдань \"Що вміє мій малюк. Від 2-х років\" (укр)", 150, "Підготовка до школи"),
        P("Кольоровий папір А4 \"Пастель\" 8 аркушів (8кол.) скоба", 120, "Кольоровий папір та картон"), P("Енциклопедія \"Динозаври\" (укр)", 300, "Енциклопедії")]
chk("не дитячий подарунок: офісний папір, етикетки, скотч, зошити, ручки/стрижні, папки/бокси, шкільні збірники, Гелловін, воєнні нариси, конверти не проходять _gift_ok", not any(bs._gift_ok(p_) for p_ in _ng3))
chk("лишається подарунком: пенали, маркери, збірник для малюка, кольоровий папір для творчості, енциклопедія", all(bs._gift_ok(p_) for p_ in _ok3))
# SEO 25.12: медичне/гігієна й листівки співчуття — не подарунок (podarunok-do-300-hrn: бандаж на коліно, «With Sympathy»)
_ng4 = [P("Бандаж на коліно, (розмір M), сірий", 302, "Спортивні аксесуари"), P("Листівка 167х118 мм \"With Sympathy\" набір 10 шт", 291, "День Народження"),
        P("Багаторазова 4-х шарова захисна маска", 147, "Маски захисні"), P("Вологі серветки Tenera, у кількості 120шт", 295, "Гігієнічні вироби"),
        P("Рідкий пластирь Cristal 50мл", 313, "Косметичні засоби"), P("Листівка співчуття 10 шт", 300, "День Народження")]
_ok4 = [P("Листівка \"З днем народження\" набір 10 шт", 290, "День Народження"), P("Валіза \"Великий мандрівник\" медичний, Набір дитячий", 306, "Лікарські набори"),
        P("Боксерські бинти 3м чорні", 302, "Спортивні аксесуари"), P("Медбол 1 кг (медичний мʼяч для йоги)", 298, "Тренажери та масажери")]
chk("не подарунок: бандаж, листівки співчуття, захисні маски, гігієнічні серветки, пластир не проходять _gift_ok", not any(bs._gift_ok(p_) for p_ in _ng4))
chk("лишається подарунком: листівка «З днем народження», ігровий медичний набір, боксерські бинти, медбол", all(bs._gift_ok(p_) for p_ in _ok4))
# листівка співчуття без слова в назві (291023): у реальній збірці p["desc"] — опис постачальника («Бренд: FIESTA…»), а «WITH SYMPATHY» лише в тексті картки site/product_texts.json (_PRODUCT_TEXTS) — _gift_ok і home_pick її не беруть; звичайна листівка лишається
bs._load_product_texts()
_real = {"id": "291023", "name": "Листівка 167х118 мм, набір 10 шт", "category": "День Народження", "price": 284, "contribution": 60, "stock": 5, "photo": IMG, "old_price": None, "desc": "<b>Бренд:</b> FIESTA<br/><b>Країна виробник:</b> Україна"}
_sy = P("Листівка 167х118 мм, набір 10 шт", 284, "День Народження", desc="<b>Бренд:</b> FIESTA")
_bd = P("Листівка 167х118 мм, набір 10 шт", 284, "День Народження", desc="<b>Бренд:</b> FIESTA")
bs._PRODUCT_TEXTS[_sy["id"]] = "На фото листівка з рожевою квіткою й табличкою «WITH SYMPATHY»."
bs._PRODUCT_TEXTS[_bd["id"]] = "На фото листівка з рожевою квіткою й написом «Happy Birthday»."
chk("листівка співчуття лише в тексті картки: не _gift_ok і не home_pick; з «Happy Birthday» — _gift_ok", not bs._gift_ok(_sy) and bs._gift_ok(_bd) and _sy not in bs.home_pick([_sy], pmin=150, pmax=700, min_contrib=0) and _bd in bs.home_pick([_bd], pmin=150, pmax=700, min_contrib=0))
chk("реальна 291023 (опис постачальника без слова, текст картки з «WITH SYMPATHY»): не _gift_ok, не home_pick", "WITH SYMPATHY" in (bs._PRODUCT_TEXTS.get("291023") or "") and not bs._gift_ok(_real) and _real not in bs.home_pick([_real], pmin=150, pmax=700, min_contrib=0))

# ── CSS (власник 19.11): вступ/FAQ добірок на всю ширину контенту; посилання в сірому тексті не зливаються з описом ──
_css = (HERE / "site" / "assets" / "styles.css").read_text(encoding="utf-8")
_m = re.search(r"\.gift-intro\{[^}]*\}", _css)
_f = re.search(r"\.gift-faq\{[^}]*\}", _css)
chk(".gift-intro і .gift-faq без вузького max-width (на всю ширину .wrap)", bool(_m and _f) and "max-width:none" in _m.group(0) and "max-width:none" in _f.group(0))
_l = re.search(r"\.gift-hub-lead a,\.sale-lead a,\.gift-intro a(?:,\.porady-sec a,\.gift-faq a)?\{[^}]*\}", _css)
chk("посилання в .gift-hub-lead/.sale-lead/.gift-intro: усі три селектори в одному правилі, підкреслені, темний колір #8a3b00 (контраст ≥ AA на світлому фоні)", bool(_l) and "underline" in _l.group(0) and "#8a3b00" in _l.group(0))
_p = re.search(r"\.porady-sec\{[^}]*\}", _css)
chk("статті порад: .porady-sec теж без вузького max-width (рівна розкладка з лідом і FAQ)", bool(_p) and "max-width:none" in _p.group(0))

# ── SEO 01.12: різновиди запитів Миколая — стать лише з прямої вказівки, добірки «хлопчику/дівчинці», вікові 4/6/8/9, чип ──
G_ = bs._gift_sex
chk("_gift_sex: «для хлопчиків» → m; «для дівчаток» → f; обидва (унісекс) → None; нічого → None",
    G_({"name": "Набір для хлопчиків"}) == "m" and G_({"name": "Лялька", "desc": "Іграшка для дівчаток від 3 років"}) == "f"
    and G_({"name": "Набір", "desc": "для хлопчиків і для дівчаток"}) is None and G_({"name": "Лялька Аліса", "category": "Ляльки"}) is None)
chk("_gift_sex: стать за типом іграшки не припускається («машинка», «лялька» → None); HTML не заважає",
    G_({"name": "Машинка"}) is None and G_({"name": "Лялька барбі"}) is None and G_({"name": "X", "desc": "<p>Для&nbsp;дівчаток</p>"}) == "f")
# аудит #2196: унісекс у будь-якому формулюванні, «не для…», дорослі «для дівчини/хлопця» — None
UNI = ("Для хлопчиків і дівчаток", "для дівчаток і хлопчиків", "для хлопчиків та дівчат", "для хлопців та дівчат", "для дівчат і хлопців", "для хлопчика чи дівчинки",
       "хлопцям і дівчатам", "для хлопчиків/дівчаток", "для хлопчиків або дівчаток", "для хлопчиків, дівчаток", "Не для хлопчиків", "Не для дівчаток", "подарунок для дівчини", "подарунок для хлопця")
chk("_gift_sex: унісекс/заперечення/дорослі формулювання → None: " + ", ".join(x for x in UNI if G_({"name": "Набір", "desc": x}) is not None),
    all(G_({"name": "Набір", "desc": x}) is None for x in UNI))
chk("_gift_sex: однозначні форми → m/f («хлопчикам», «для хлопців», «дівчаткам», «для дівчинки»)",
    G_({"name": "Набір", "desc": "Подарунок хлопчикам"}) == "m" and G_({"name": "Набір", "desc": "Для хлопців від 5 років"}) == "m"
    and G_({"name": "Набір", "desc": "Призначено дівчаткам"}) == "f" and G_({"name": "Набір", "desc": "Подарунок для дівчинки"}) == "f")
BOYC = ("Пластикові машинки", "Металеві моделі", "Спецтехніка", "Пластикові конструктори", "Залізниці і треки", "Динозаври та дракони", "Роботи", "Наукові ігри")
GIRC = ("Ляльки + лялькові набори", "Пупси", "Ляльки м'які", "Кухні і посуд", "М'які іграшки", "Косметика", "LOL")
_b = [P(f"Іграшка «{W[i % 20]}{i}» набір", 200, BOYC[i % 8], "Від 3 років") for i in range(20)]   # без слів про стать — лише категорія
_g = [P(f"Іграшка «{W[i % 20]}{i}» набір", 220, GIRC[i % 7], "Від 3 років") for i in range(20, 50)]
_x = [P("Лялька «Принцеса Х» зі світлом", 210, "Пластикові машинки", "Від 3 років"), P("Машинка для дівчаток «Рожева»", 210, "Пластикові машинки", "Для дівчаток від 3 років"),
      P("Пупс для хлопчиків «Х»", 230, "Пупси", "Для хлопчиків від 3 років"), P("Рюкзак шкільний", 240, "Рюкзаки", "Від 3 років"), P("Іграшка «Старша» набір", 215, "Роботи", "Від 14 років")]
sx = _b + _g + _x + many("Звичайна «{}»", 40, 260, "ЗвС{}", "від 4 років", start=11) + many("Школа «{}»", 24, 280, "ШкС{}", "від 7 років", start=2)
out_sx = Path(tempfile.mkdtemp())
bs.OUT = str(out_sx)
pl_sx = bs.gift_plan(sx, lt)
sl_sx = [s_ for s_, _h, _l, _r, _i in pl_sx]
chk("стать: обидві сторінки збудовано (добірка за категоріями ≥ 12)", "podarunok-na-mykolaia-khlopchyku" in sl_sx and "podarunok-na-mykolaia-divchynci" in sl_sx)
_it = lambda sl: [p_ for s_, _h, _l, _r, i_ in pl_sx if s_ == sl for p_ in i_]
_bn = {p_["name"] for p_ in _it("podarunok-na-mykolaia-khlopchyku")}
_gn = {p_["name"] for p_ in _it("podarunok-na-mykolaia-divchynci")}
chk("хлопчику: лише категорії хлопчачого списку, ≤2 з категорії, без «для дівчаток», без жіночих образів у назві, без віку > 12",
    _it("podarunok-na-mykolaia-khlopchyku") and all(bs._cat_key(p_["category"]) in bs.GIFT_SEX_CATS["myk_boy"] for p_ in _it("podarunok-na-mykolaia-khlopchyku"))
    and max(__import__("collections").Counter(p_["category"] for p_ in _it("podarunok-na-mykolaia-khlopchyku")).values()) <= 2
    and not ({"Машинка для дівчаток «Рожева»", "Лялька «Принцеса Х» зі світлом", "Іграшка «Старша» набір"} & _bn) and len(_bn) == len(_it("podarunok-na-mykolaia-khlopchyku")))
chk("дівчинці: лише категорії дівчачого списку, ≤2 з категорії, без «для хлопчиків» і без товарів поза списком",
    _it("podarunok-na-mykolaia-divchynci") and all(bs._cat_key(p_["category"]) in bs.GIFT_SEX_CATS["myk_girl"] for p_ in _it("podarunok-na-mykolaia-divchynci"))
    and max(__import__("collections").Counter(p_["category"] for p_ in _it("podarunok-na-mykolaia-divchynci")).values()) <= 2
    and "Пупс для хлопчиків «Х»" not in _gn and "Рюкзак шкільний" not in _gn)
chk("_cat_key: регістр і апострофи (М'які / Мʼякі / М’які) не мають значення", bs._cat_key("М'які іграшки") == bs._cat_key("Мʼякі іграшки") == bs._cat_key("М’які ІГРАШКИ"))
bs._set_collection_rules(pl_sx, [], [])
chk("картка: сторінки Миколая «хлопчику/дівчинці» не потрапляють у budget-колекції (правило 50–700 раніше хибно підходило); бюджетні сторінки там є",
    bool(bs.COLLECTION_RULES["budget"]) and all(slug not in [x[2] for x in bs.COLLECTION_RULES["budget"]] for slug in ("podarunok-na-mykolaia-khlopchyku", "podarunok-na-mykolaia-divchynci")))
bs.write_gift_pages(sx, lt)
mk2 = (out_sx / "podarunok-na-mykolaia.html").read_text(encoding="utf-8")
chk("Миколай: речення «Окремі добірки» з посиланнями на обидві сторінки (є в побудованих)", "Окремі добірки:" in mk2 and 'href="podarunok-na-mykolaia-khlopchyku.html">подарунок на Миколая хлопчику</a>' in mk2 and 'href="podarunok-na-mykolaia-divchynci.html">подарунок на Миколая дівчинці</a>' in mk2)
kh = (out_sx / "podarunok-na-mykolaia-khlopchyku.html").read_text(encoding="utf-8")
chk("хлопчику: H1 «Подарунок на Миколая хлопчику», canonical на себе, не noindex; анкори як на Миколаї", '<h1 class="page">Подарунок на Миколая хлопчику</h1>' in kh and 'rel="canonical" href="https://plutustoys.com.ua/podarunok-na-mykolaia-khlopchyku.html"' in kh and "noindex" not in kh and ("Подарунок на Миколая до 200 грн" in kh or "Подарунок на Миколая дитині 3 роки" in kh))
chk("вікові 4/6/8/9: anchors на сезонних сторінках", bs.season_anchor("podarunok-na-mykolaia", "Подарунок дитині на 4 роки") == "Подарунок на Миколая дитині 4 роки" and bs.season_anchor("podarunok-na-mykolaia", "Подарунок дитині на 9 років") == "Подарунок на Миколая дитині 9 років")
chk("вікові 4/6/8/9: сторінки збудовано (товари «від 4/7 років» у діапазонах), вік 8 і 9 не плутаються з 4/6", all(x in sl_sx for x in ("podarunok-na-4-roky", "podarunok-na-6-rokiv", "podarunok-na-8-rokiv", "podarunok-na-9-rokiv")) and all("від 7 років" in (p_.get("desc") or "") or "від 4 років" in (p_.get("desc") or "") or "від 3 років" in (p_.get("desc") or "") for p_ in _it("podarunok-na-8-rokiv")))
_SP = ("podarunok-na-mykolaia", "novorichnyi-podarunok-dytyni", "podarunok-na-rizdvo", "podarunok-na-mykolaia-khlopchyku", "podarunok-na-mykolaia-divchynci", "novorichnyi-podarunok-khlopchyku", "novorichnyi-podarunok-divchynci", "podarunok-na-rizdvo-khlopchyku", "podarunok-na-rizdvo-divchynci")
chk("сезонні сторінки (_SEASON_PAGES) і зв'язки статей зі статевими сторінками й новими віковими", set(bs._SEASON_PAGES) == set(_SP) and all("porady-shcho-podaruvaty-na-mykolaia" in bs.PORADY_FOR_GIFT[x] for x in ("podarunok-na-mykolaia-khlopchyku", "podarunok-na-mykolaia-divchynci", "podarunok-na-4-roky", "podarunok-na-6-rokiv", "podarunok-na-8-rokiv", "podarunok-na-9-rokiv")))
real_t_ = bs._load_gift_texts()
chk("вікові 4/6/8/9: у FAQ граматично «від N років» (не «від 2 роки»)", all(f"від {n_} років" in str(real_t_[k_]["faq"][1]) for n_, k_ in ((2, "podarunok-na-4-roky"), (4, "podarunok-na-6-rokiv"), (6, "podarunok-na-8-rokiv"), (7, "podarunok-na-9-rokiv"))))
# без дівчаток: сторінки дівчинці нема → у реченні на Миколаї лише хлопчику; жодного посилання на неіснуючу сторінку
sx2 = [p_ for p_ in sx if bs._cat_key(p_["category"]) not in bs.GIFT_SEX_CATS["myk_girl"]]
out_sx2 = Path(tempfile.mkdtemp())
bs.OUT = str(out_sx2)
bs.write_gift_pages(sx2, lt)
mk3 = (out_sx2 / "podarunok-na-mykolaia.html").read_text(encoding="utf-8")
chk("без дівчаток: на Миколаї посилання лише на «хлопчику», на неіснуючу сторінку «дівчинці» нема, файлу нема", 'href="podarunok-na-mykolaia-khlopchyku.html"' in mk3 and "podarunok-na-mykolaia-divchynci" not in mk3 and not (out_sx2 / "podarunok-na-mykolaia-divchynci.html").exists())
sx3 = [p_ for p_ in sx if bs._cat_key(p_["category"]) not in bs.GIFT_SEX_CATS["myk_girl"] and bs._cat_key(p_["category"]) not in bs.GIFT_SEX_CATS["myk_boy"]]
out_sx3 = Path(tempfile.mkdtemp())
bs.OUT = str(out_sx3)
bs.write_gift_pages(sx3, lt)
mk4 = (out_sx3 / "podarunok-na-mykolaia.html").read_text(encoding="utf-8")
chk("без статевих товарів: речення «Окремі добірки» немає", "Окремі добірки" not in mk4)
chk("чип «Миколай і Новий рік»: сповіщення містить «до дня святого Миколая»", "до дня святого Миколая" in bs.GIFT_CHIP_NOTICE and 'href="podarunky.html"' in bs.GIFT_CHIP_NOTICE)
art = bs._load_porady()["porady-shcho-podaruvaty-na-mykolaia"]
chk("стаття Миколая: розділи хлопчику / дівчинці / садочок-«Таємний Миколай» / підлітку на місці, кутових дужок нема", all(any(h in s_[0] for s_ in art["sections"]) for h in ("хлопчику", "дівчинці", "Таємного Миколая", "підлітку")) and "<" not in str(art) and ">" not in str(art))

# ── SEO 15.12 (AI4): хаб podarunky.html — вступ і FAQ із gift_pages.json["podarunky"]; без запису хаб як раніше ──
out_hub = Path(tempfile.mkdtemp()); bs.OUT = str(out_hub)
_hub_txt = dict(lt); _hub_txt[bs.GIFT_HUB_TEXT_KEY] = {"intro": "Вступ хабу.\n\nДругий абзац хабу.", "faq": [(f"Питання хабу {i}?", f"Відповідь хабу {i}.") for i in range(4)]}
_tf = Path(tempfile.mkdtemp()) / "gift_pages.json"
_tf.write_text(json.dumps({k: {"intro": v["intro"], "faq": [{"q": q, "a": a} for q, a in v["faq"]]} for k, v in _hub_txt.items()}, ensure_ascii=False), encoding="utf-8")
_hub_lt = bs._load_gift_texts(str(_tf))
bs.GIFT_ARTICLES_BUILT[:] = []
bs.write_gift_pages(prods, _hub_lt)
_hb = (out_hub / "podarunky.html").read_text(encoding="utf-8")
_hld = [json.loads(x.replace("\\u003c", "<")) for x in re.findall(r'<script type="application/ld\+json">(.*?)</script>', _hb, re.S)]
chk("хаб: вступ (2 абзаци) після H1, FAQ видимий, FAQPage у розмітці з тими самими питаннями",
    '<div class="gift-intro"><p>Вступ хабу.</p><p>Другий абзац хабу.</p></div>' in _hb and "</h1><div class=\"gift-intro\">" in _hb
    and all(f"<h3>Питання хабу {i}?</h3><p>Відповідь хабу {i}.</p>" in _hb for i in range(4))
    and sum(1 for d in _hld if d["@type"] == "FAQPage") == 1 and len(next(d for d in _hld if d["@type"] == "FAQPage")["mainEntity"]) == 4)
out_hub2 = Path(tempfile.mkdtemp()); bs.OUT = str(out_hub2)
bs.write_gift_pages(prods, lt)
_hb2 = (out_hub2 / "podarunky.html").read_text(encoding="utf-8")
chk("хаб без тексту: без вступу, FAQ і FAQPage (поведінка як раніше), навігація на місці", "gift-intro" not in _hb2 and "gift-faq" not in _hb2 and "FAQPage" not in _hb2 and 'aria-label="Добірки подарунків"' in _hb2)
chk("хаб-текст не потрапляє в сторінки: ключ podarunky не є slug-ом GIFT_PAGES", bs.GIFT_HUB_TEXT_KEY not in {s_ for s_, _h, _l, _r in bs.GIFT_PAGES})

# ── SEO 15.12 (AI4): явне «Вік: N» старше за межу сторінки — картка не береться на вікову сторінку (248950 Funko POP: «від 3 років» у тексті, «Вік: 16 років» у характеристиках) ──
_ex = bs.gift_explicit_age_max
chk("явний вік: «Вік: 16 років» → 16; «Вік: 6 міс» → 0,5; найбільший з кількох; «від 3 років» без поля «Вік:» → None; HTML і <br> не заважають",
    _ex("Рекомендовано від 3 років.<br>Вік: 16 років<br>Бренд: X") == 16.0 and abs(_ex("Вік: 6 міс") - 0.5) < 1e-9 and _ex("Вік: 3 роки. Вік: 5 років") == 5.0 and _ex("Для дітей від 3 років") is None and _ex("") is None and _ex(None) is None)
_ok_cards = many("Іграшка вік3 «{}»", 14, 150, "ВікЯв-{}", "Рекомендовано для дітей від 3 років<br>Вік: 3 роки", start=2)
_funko = [P("Іграшка героїня «Одинадцять»", 160, "ВікЯв-Фанко", "Рекомендовано для дітей від 3 років<br>Бренд: X<br>Вік: 16 років", contrib=500)]
_pl4 = bs.gift_plan(_ok_cards + _funko, {"podarunok-na-4-roky": {"intro": "Вступ.", "faq": [("п1", "в1"), ("п2", "в2"), ("п3", "в3")]}})
_ids4 = {p["id"] for _s, _h, _l, _r, its in _pl4 for p in its}
chk(f"вікова сторінка «на 4 роки»: картка з «від 3 років» у тексті, але «Вік: 16 років» у характеристиках НЕ потрапляє ({len(_ids4)} карток), решта 14 — так",
    len(_ids4) == 14 and _funko[0]["id"] not in _ids4 and all(p["id"] in _ids4 for p in _ok_cards))

# ── SEO 25.12: необов'язкові поля title / description в gift_pages.json перекривають згенеровані ──
_t2 = {s: dict(v) for s, v in texts.items()}
_t2["podarunok-na-3-roky"].update({"title": "Подарунок на 3 роки: ідеї та добірка |  PlutusToys", "description": "Що подарувати дитині на 3 роки:\n добірка іграшок у наявності."})
_t2["podarunok-na-5-rokiv"].update({"description": "Д" * 400})
_t2["podarunok-do-100-hrn"].update({"title": 123, "description": "   "})
_tf2 = Path(tempfile.mkdtemp()) / "gift_pages.json"
_tf2.write_text(json.dumps(_t2, ensure_ascii=False), encoding="utf-8")
_lt2 = bs._load_gift_texts(str(_tf2))
chk("завантажувач: title/description беруться лише як непорожні рядки, пробіли стискаються; без них ключів у записі нема",
    _lt2["podarunok-na-3-roky"]["title"] == "Подарунок на 3 роки: ідеї та добірка | PlutusToys" and _lt2["podarunok-na-3-roky"]["description"] == "Що подарувати дитині на 3 роки: добірка іграшок у наявності."
    and "title" not in _lt2["podarunok-do-100-hrn"] and "description" not in _lt2["podarunok-do-100-hrn"] and "title" not in _lt2["podarunok-na-1-rik"])
_out2 = Path(tempfile.mkdtemp())
bs.OUT = str(_out2)
bs.write_gift_pages(prods, _lt2)
def _meta(slug):
    h = (_out2 / f"{slug}.html").read_text(encoding="utf-8")
    return re.search(r"<title>(.*?)</title>", h, re.S).group(1), re.search(r'<meta name="description" content="(.*?)"', h, re.S).group(1)
_t3, _d3 = _meta("podarunok-na-3-roky")
chk(f"ручні поля: <title> і meta description з gift_pages.json ({_t3!r})", _t3 == "Подарунок на 3 роки: ідеї та добірка | PlutusToys" and _d3 == "Що подарувати дитині на 3 роки: добірка іграшок у наявності.")
_t5, _d5 = _meta("podarunok-na-5-rokiv")
chk(f"занадто довгий description обрізається до DESC_MAX ({len(_d5)})", len(_d5) <= bs.DESC_MAX + 1 and _d5.startswith("Д") and _d5 != "Д" * 400)
_t1, _d1 = _meta("podarunok-do-100-hrn")
chk("некоректні поля (число / пробіли) ігноруються: title і description як раніше", _t1 == "Подарунок дитині до 100 грн — ідеї та добірка | PlutusToys" and _d1.startswith("Вступ для podarunok-do-100-hrn."))
_t0, _d0 = _meta("podarunok-na-1-rik")
chk("без полів — як раніше (згенеровані з H1 і вступу)", _t0.endswith("— ідеї та добірка | PlutusToys") and _d0.startswith("Вступ для podarunok-na-1-rik."))

if F:
    print(f"\n❌ FAIL: {len(F)}")
    sys.exit(1)
print("\n✅ Сторінки подарунків — усі перевірки коректні.")
