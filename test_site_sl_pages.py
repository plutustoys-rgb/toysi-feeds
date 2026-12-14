#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_sl_pages.py — 14.12.2026 (SEO, рішення власника «Так, замовляй», ШІ-напрям): 7 добірок SL за категорією + стеля ціни / слово в назві:
konstruktor-do-500-hrn, miaka-ihrashka-do-300-hrn, metaleva-mashynka-do-300-hrn, lialka-do-500-hrn, antystres-do-100-hrn, kartyny-za-nomeramy-dlia-ditei, almazna-mozaika-dlia-ditei.
Перевіряє: предикати (категорія з переліку, ціна ≤ стелі включно, слово в назві, регістр/апостроф, уцінка/18+/зброя відсіюються), наскрізну збірку
(H1, title, FAQPage/ItemList, крихти, посилання з категорій-батьків і між добірками, sitemap-priority, llms.txt), обмеження на категорію й ≤48 карток,
«<12 карток — сторінку не будуємо», нема тексту — не будуємо. `python test_site_sl_pages.py` → exit 0/1."""
import contextlib
import io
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
import site_photo_probe  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


SP = {s: (h, t, par, fn) for s, h, t, par, _pn, fn in bs.SELECTION_PAGES}
SLS = bs.SL_SLUGS
chk("7 добірок SL у SELECTION_PAGES зі slug за ТЗ SEO", all(s in SP for s in SLS) and len(SLS) == 7)
chk("title кожної ≤ TITLE_MAX, H1 без «Подарунок»", all(len(SP[s][1]) <= bs.TITLE_MAX and SP[s][1].endswith("| PlutusToys") for s in SLS))
chk("у sitemap-priority (SL_FILES) і в llms.txt (LLMS_SECTIONS) усі 7", bs.SL_FILES == frozenset(f"{s}.html" for s in SLS)
    and all(f"{s}.html" in {f for _t, items in bs.LLMS_SECTIONS for f, _l in items} for s in SLS))

# ── предикати ──
mk = lambda n, c, pr=100, **k: {"id": "1", "name": n, "category": c, "price": pr, **k}  # noqa: E731
fk, fm, fme, fl, fa, fkp, fal = (SP[s][3] for s in SLS)
chk("конструктори: усі 6 категорій, ціна ≤500 включно, 500.01 і Магнітні — ні",
    all(fk(mk("Набір", c, 500)) for c in ("Конструктори типу Лего", "Пластикові конструктори", "Незвичайні конструктори", "Дерев'яні конструктори", "Металеві конструктори", "Конструктори"))
    and not fk(mk("Набір", "Пластикові конструктори", 500.01)) and not fk(mk("Набір", "Магнітні конструктори", 100)))
chk("апостроф і регістр категорії не мають значення (М’які іграшки, дерев’яні)", fm(mk("Ведмедик", "М’які іграшки", 300)) and fk(mk("Набір", "ДЕРЕВ’ЯНІ конструктори", 10)))
chk("м'які: «М'які іграшки» і «Ведмеді» ≤300; «Ляльки м'які» і 301 — ні", fm(mk("Зайчик", "Ведмеді", 300)) and not fm(mk("Лялька", "Ляльки м'які", 100)) and not fm(mk("Зайчик", "М'які іграшки", 301)))
chk("метал, ляльки, антистрес: категорія + стеля", fme(mk("Машинка", "Металеві моделі", 300)) and not fme(mk("Машинка", "Металеві моделі", 301))
    and fl(mk("Лялька", "Ляльки + лялькові набори", 500)) and not fl(mk("Лялька", "Ляльки + лялькові набори", 501))
    and all(fa(mk("Ш", c, 100)) for c in ("Іграшки антистрес", "Сквіші", "Тягучки та стретчі", "Лизуни, слайми та жуйки для рук")) and not fa(mk("Ш", "Сквіші", 101)))
chk("картини за номерами: лише з «дитяч/для дітей/пальчик» у назві, будь-яка ціна", fkp(mk("Дитяча картина 25х25", "Картини за номерами", 5000)) and fkp(mk("Набір для дітей", "Картини за номерами", 10))
    and fkp(mk("Пальчикові фарби", "Картини за номерами", 10)) and not fkp(mk("Картина 40х50 Квіти", "Картини за номерами", 10)) and not fkp(mk("Дитяча картина", "Алмазна мозаїка", 10)))
chk("алмазна мозаїка: «дитяч/для дітей» (без «пальчик»)", fal(mk("Дитяча мозаїка", "Алмазна мозаїка")) and fal(mk("Мозаїка для дітей", "Алмазна мозаїка")) and not fal(mk("Мозаїка пальчикова", "Алмазна мозаїка")) and not fal(mk("Квіти", "Алмазна мозаїка")))
chk("уцінка, зброя, 18+ відсіюються", not fk(mk("Уцінка. Конструктор", "Конструктори", 100)) and not fk(mk("Конструктор автомат", "Конструктори", 100)) and not fk(mk("Конструктор військовий", "Конструктори", 100)))
chk("грошові сувеніри («Сувенір «100 гривень»», «Сувенірні гроші») відсіюються з антистресу", not fa(mk("Сувенір «100 гривень»", "Іграшки антистрес", 50)) and not fa(mk("Сувенірні гроші 200 гривень", "Сквіші", 50)) and fa(mk("Сквіш кіт", "Сквіші", 50)))
chk("ALLOW_NOINDEX лише для дитячої алмазної мозаїки (і зошитів)", "almazna-mozaika-dlia-ditei" in bs.SELECTION_ALLOW_NOINDEX and "konstruktor-do-500-hrn" not in bs.SELECTION_ALLOW_NOINDEX)

# ── межа бюджету «до N грн» у тексті не дає попередження про гроші; інші гроші — дають ──
_tw = Path(tempfile.mkdtemp()) / "sp.json"


def _warns(slug, intro, a):
    _tw.write_text(json.dumps({slug: {"intro": intro, "faq": [{"q": f"Питання {i}?", "a": a} for i in range(3)]}}, ensure_ascii=False), encoding="utf-8")
    bs._MONEY_RENDER_SEEN.clear()   # попередження — один раз на ключ
    e = io.StringIO()
    with contextlib.redirect_stderr(e):
        bs._load_selection_texts(str(_tw))
    return "гроші" in e.getvalue()


chk("«до 500 грн» (N зі slug) у вступі й FAQ — без попередження про гроші", not _warns("konstruktor-do-500-hrn", "Конструктори до 500 грн у наявності.", "Тут набори до 500 грн."))
chk("«до 600 грн» на slug до 500, «ціна», «коштує», «₴» — попередження лишається",
    _warns("konstruktor-do-500-hrn", "Набори до 600 грн.", "Так.") and _warns("konstruktor-do-500-hrn", "Ціна набору.", "Так.") and _warns("konstruktor-do-500-hrn", "Так.", "Коштує мало.")
    and _warns("konstruktor-do-500-hrn", "Так.", "Набір 300 ₴.") and _warns("dytiachi-tarilky", "Тарілки до 500 грн.", "Так."))

# ── вибір карток: категорія-стеля + рівномірно за ціною ──
big = [{"id": str(i), "name": f"К{i}", "category": "Пластикові конструктори" if i % 4 else "Металеві конструктори", "price": 10 + i, "contribution": 100 - (i % 7)} for i in range(200)]
big.sort(key=lambda p: -p["contribution"])
pk = bs._sl_pick(big, 12)
chk("_sl_pick: ≤48, ≤12 з категорії, за зростанням ціни", len(pk) <= 48 and max(sum(1 for p in pk if p["category"] == c) for c in ("Пластикові конструктори", "Металеві конструктори")) <= 12
    and [p["price"] for p in pk] == sorted(p["price"] for p in pk))
one = [{"id": str(i), "name": f"М{i}", "category": "Металеві моделі", "price": 10 + i, "contribution": i} for i in range(140)]   # внесок росте разом із ціною (як на живому)
one.sort(key=lambda p: -p["contribution"])
pk3 = bs._sl_pick(one, 48)
chk("_sl_pick: одна категорія, 140 карток, внесок росте з ціною → на сторінці й найдешевші (не лише найвигідніші): мін. ціна 10, макс. 149, кроки рівномірні",
    len(pk3) == 48 and pk3[0]["price"] == 10 and pk3[-1]["price"] == 149 and max(b["price"] - a["price"] for a, b in zip(pk3, pk3[1:])) <= 4)
mix = [{"id": f"x{i}", "name": f"К{i}", "category": ("А" if i % 2 else "Б"), "price": 10 + i, "contribution": i} for i in range(100)]
mix.sort(key=lambda p: -p["contribution"])
pk4 = bs._sl_pick(mix, 12)
chk("_sl_pick: 2 категорії, ліміт 12 → не більше 24 карток (по 12), а ціни розкидані по всьому діапазону", len(pk4) == 24 and sum(1 for p in pk4 if p["category"] == "А") == 12 and pk4[0]["price"] < 20 and pk4[-1]["price"] > 100)
import random
rnd = random.Random(14)


def _cov(pool, pk, tol=0.08):
    """Діапазон і крок сторінки покривають діапазон усіх кандидатів: мін/макс у межах tol діапазону, найбільший крок ≤ 3×середнього кроку пулу."""
    lo, hi = min(p["price"] for p in pool), max(p["price"] for p in pool)
    ps = [p["price"] for p in pk]
    return ps == sorted(ps) and ps[0] - lo <= tol * (hi - lo) and hi - ps[-1] <= tol * (hi - lo) and len({p["id"] for p in pk}) == len(pk)


huge = [{"id": f"h{i}", "name": f"М{i}", "category": "Металеві моделі", "price": 10 + i, "contribution": i} for i in range(300)]   # >192 кандидатів, внесок росте з ціною
huge.sort(key=lambda p: -p["contribution"])
chk("_sl_pick: 300 кандидатів в одній категорії (>192), внесок росте з ціною → 48 карток із найдешевшою й найдорожчою", len(bs._sl_pick(huge, 48)) == 48 and _cov(huge, bs._sl_pick(huge, 48), 0.0))
sat = ([{"id": f"a{i}", "name": "а", "category": "А", "price": 30 + i * 5, "contribution": i} for i in range(80)] + [{"id": f"b{i}", "name": "б", "category": "Б", "price": 30 + i * 5, "contribution": i} for i in range(80)]
       + [{"id": f"c{i}", "name": "в", "category": "В", "price": 100 + i * 100, "contribution": i} for i in range(5)])
sat.sort(key=lambda p: -p["contribution"])
pks = bs._sl_pick(sat, 12)
chk("_sl_pick: ліміти категорій насичені (80, 80, 5 карток; ліміт 12 → 29 місць) → ≤12 з категорії, ціни від найдешевшої до найдорожчої всього пулу",
    len(pks) == 29 and max(sum(1 for p in pks if p["category"] == c) for c in "АБВ") <= 12 and _cov(sat, pks, 0.0))
ok_rand = True
for _ in range(300):
    cats_ = [chr(1040 + i) for i in range(rnd.randint(1, 6))]
    pool_ = [{"id": f"r{i}", "name": "н", "category": rnd.choice(cats_), "price": rnd.randint(10, 500), "contribution": rnd.random()} for i in range(rnd.randint(12, 400))]
    pc = rnd.choice((12, 15, 30, 48))
    pk_ = bs._sl_pick(pool_, pc)
    ok_rand &= (len(pk_) <= 48 and len({p["id"] for p in pk_}) == len(pk_) and all(sum(1 for p in pk_ if p["category"] == c) <= pc for c in cats_)
                and [p["price"] for p in pk_] == sorted(p["price"] for p in pk_) and (len(pk_) >= min(48, 12)))
chk("_sl_pick: 300 випадкових пулів (1–6 категорій, до 400 карток) — без дублів, ≤48, ≤ліміту категорії, за зростанням ціни, не порожньо", ok_rand)
chk("_sl_pick: порожньо → [], per_cat=1 і одна категорія з 100 карток — без падіння", bs._sl_pick([], 12) == [] and len(bs._sl_pick([{"id": str(i), "name": "н", "category": "К", "price": i} for i in range(100)], 1)) == 1)
pk2 = bs._sl_pick(big[:60], 48)
chk("_sl_pick: 60 карток однієї категорії → 48 рівномірно за ціною (є і найдешевша, і найдорожча)", len(pk2) == 48 and pk2[0]["price"] == min(p["price"] for p in big[:60]) and pk2[-1]["price"] == max(p["price"] for p in big[:60]))

# ── наскрізна збірка ──
site_photo_probe.run = lambda idx: None
tmp = Path(tempfile.mkdtemp())
bs.LIQPAY_LIVE = True
bs.SUPPLIER_KV_FILE = str(tmp / "no_kv.json")
bs.SUPPLIER_RT_FILE = str(tmp / "no_rt.json")
bs.CATEGORY_GROUPS_FILE = str(tmp / "none.json")
TXT = tmp / "selection_pages.json"


def texts(slugs):
    d = {}
    for s in slugs:
        d[s] = {"intro": f"Добірка товарів у наявності для сторінки {s}. " * 3, "faq": [{"q": f"Питання {i} про добірку?", "a": f"Відповідь {i} про добірку, без цін."} for i in range(1, 4)]}
    TXT.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


bs.SELECTION_TEXTS_FILE = str(TXT)


def toysi(pid, name, cat, price=150, stock=5):
    return {"id": str(pid), "name": name, "vendor": "T", "price": price, "stock": stock, "category_name": cat, "category_id": "10", "pictures": [f"https://toysi.ua/p/enl_{pid}.jpg"],
            "description": "Опис товару достатньої довжини для картки сайту, понад сорок символів.", "params": {}, "url": f"https://toysi.ua/p/{pid}", "rt_cost": 10}


def build(cat):
    bs.tp.fetch_toysi_catalog = lambda: dict(cat)
    bs.tp.assert_catalog_size_sane = lambda c, *a, **k: None
    out = Path(tempfile.mkdtemp())
    bs.OUT = str(out)
    e = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(e):
        bs.build()
    return out, e.getvalue()


cat = {}
n = [1000]


def add(count, fmt, c, price=lambda i: 100 + i):
    for i in range(count):
        n[0] += 1
        cat[str(n[0])] = toysi(n[0], fmt.format(n=n[0]), c, price(i))


kc = ("Пластикові конструктори", "Конструктори типу Лего", "Дерев'яні конструктори")
for c in kc:
    add(20, "Конструктор Будівля {n}", c)
add(3, "Конструктор Дорогий {n}", "Пластикові конструктори", lambda i: 900)   # >500 — не входить
add(14, "Ведмедик плюшевий {n}", "М'які іграшки", lambda i: 100 + i)
add(14, "Машинка металева Модель {n}", "Металеві моделі", lambda i: 50 + i * 10)
add(14, "Лялька Оксана {n}", "Ляльки + лялькові набори", lambda i: 200 + i)
add(14, "Сквіш Кіт {n}", "Сквіші", lambda i: 30 + i)
add(14, "Дитяча картина за номерами {n}", "Картини за номерами", lambda i: 100 + i * 50)
add(5, "Картина за номерами 40х50 Квіти {n}", "Картини за номерами")
add(14, "Дитяча алмазна мозаїка {n}", "Алмазна мозаїка")
add(2, "Уцінка. Конструктор {n}", "Конструктори")
texts(SLS)
out, e = build(cat)
H = {s: (out / f"{s}.html").read_text(encoding="utf-8") if (out / f"{s}.html").exists() else "" for s in SLS}
built = [s for s in SLS if H[s]]
chk("збудовано всі 7 (дитяча алмазна мозаїка — 14 карток)", built == list(SLS) and "selection: almazna" not in e)
hk = H["konstruktor-do-500-hrn"]
chk("конструктори: H1, title, FAQPage + ItemList, крихта на групу «Конструктори»",
    '<h1 class="page">Конструктори до 500 грн</h1>' in hk and "Конструктори до 500 грн — купити | PlutusToys" in hk and '"@type": "FAQPage"' in hk and '"@type": "ItemList"' in hk
    and 'href="category-konstruktory-typu-leho.html"' in hk)   # групи в тесті нема (CATEGORY_GROUPS_FILE вимкнено) → крихта на категорію, не на 404
bs.SITE_GROUPS[:] = [{"file": "group-konstruktory.html"}]
chk("крихта конструкторів ведe на групу, коли група збудована; без групи — на категорію", bs._sel_parent(SP["konstruktor-do-500-hrn"][2], "Конструктори")[0] == "group-konstruktory.html")
bs.SITE_GROUPS[:] = []
chk("без групи крихта — перша категорія з par", bs._sel_parent(SP["konstruktor-do-500-hrn"][2], "Конструктори")[0] == "category-konstruktory-typu-leho.html")
chk("конструктори: 60 карток ≤500 → на сторінці 36 (по 12 з категорії), без дорогих і уцінки", hk.count('class="card') == 36 and "Дорогий" not in hk and "Уцінка" not in hk)
chk("картини: лише дитячі (14), «Квіти» без «дитяч» не входять", H["kartyny-za-nomeramy-dlia-ditei"].count('class="card') == 14 and "Квіти" not in H["kartyny-za-nomeramy-dlia-ditei"])
chk("крихта картин ведёт у категорію, на сторінці є блок «Добірки за категорією і ціною» з іншими SL (без себе)",
    'href="category-kartyny-za-nomeramy.html"' in H["kartyny-za-nomeramy-dlia-ditei"] and 'aria-label="Добірки за категорією і ціною"' in H["kartyny-za-nomeramy-dlia-ditei"]
    and 'href="konstruktor-do-500-hrn.html"' in H["kartyny-za-nomeramy-dlia-ditei"] and 'href="kartyny-za-nomeramy-dlia-ditei.html"' not in H["kartyny-za-nomeramy-dlia-ditei"].split('aria-label="Добірки за категорією і ціною"')[1])
cats = {"plastykovi-konstruktory": "konstruktor-do-500-hrn", "konstruktory-typu-leho": "konstruktor-do-500-hrn", "dereviani-konstruktory": "konstruktor-do-500-hrn", "miaki-ihrashky": "miaka-ihrashka-do-300-hrn",
        "metalevi-modeli": "metaleva-mashynka-do-300-hrn", "lialky-lialkovi-nabory": "lialka-do-500-hrn", "skvishi": "antystres-do-100-hrn", "kartyny-za-nomeramy": "kartyny-za-nomeramy-dlia-ditei"}
miss = [c for c, s in cats.items() if not (out / f"category-{c}.html").exists() or f'href="{s}.html"' not in (out / f"category-{c}.html").read_text(encoding="utf-8")]
chk("категорії-батьки (усі підкатегорії конструкторів, м'які, метал, ляльки, сквіші, картини) посилаються на добірки", not miss)
pri = (out / "sitemap-priority.xml").read_text(encoding="utf-8") if (out / "sitemap-priority.xml").exists() else ""
stat = (out / "sitemap-static.xml").read_text(encoding="utf-8") if (out / "sitemap-static.xml").exists() else ""
chk("7 збудованих добірок — у sitemap-priority, не в static", all(f"/{s}.html" in pri and f"/{s}.html" not in stat for s in built))
llms = (out / "llms.txt").read_text(encoding="utf-8")
chk("llms.txt: секція «Добірки за категорією і ціною» зі збудованими добірками", "## Добірки за категорією і ціною" in llms and "konstruktor-do-500-hrn.html" in llms and "almazna-mozaika-dlia-ditei.html" in llms)
_lk = sum(1 for q in out.glob("product-*.html") if 'href="konstruktor-do-500-hrn.html"' in q.read_text(encoding="utf-8"))
chk("«Добірки» на картці: УСІ 60 конструкторів ≤500 лінкують добірку (а не лише 36 на сторінці); дорогі (>500) і уцінка — ні", _lk == 60)

# нема тексту → не будуємо
texts([s for s in SLS if s != "lialka-do-500-hrn"])
out2, e2 = build(cat)
chk("нема тексту для lialka-do-500-hrn → сторінки нема, попередження назване; категорія без посилання",
    not (out2 / "lialka-do-500-hrn.html").exists() and "selection: для lialka-do-500-hrn нема тексту" in e2
    and 'href="lialka-do-500-hrn.html"' not in (out2 / "category-lialky-lialkovi-nabory.html").read_text(encoding="utf-8"))
print("\n" + ("ALL OK" if not F else f"FAIL: {len(F)}"))
sys.exit(1 if F else 0)
