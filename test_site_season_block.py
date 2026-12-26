# -*- coding: utf-8 -*-
"""Регрес (SEO 25.11, до Миколая 11 днів): сезонні посилання на головній, у шапці й на хабі подарунків — лише ЗБУДОВАНІ сторінки, звичайні <a href>;
шапка: «Подарунки на Миколая» до 4.12, з 5.12 (слово власника 05.12) «Новорічні подарунки» + «Подарунок на Різдво» до 7.01 (з 8.01 — день народження); блок 20.11–10.01."""
import datetime, re, sys
from pathlib import Path
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).parent
sys.path.insert(0, str(HERE / "site"))
import build_site as bs

F = []
def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c: F.append(n)

D = datetime.date
def at(y, m, d):
    bs._today = lambda: D(y, m, d)

# нічого не збудовано → нічого не показуємо (жодних посилань на 404)
bs.GIFT_BUILT[:] = []; bs.GIFT_ARTICLES_BUILT[:] = []; bs.SELECTION_BUILT[:] = []; bs.COLORING_BUILT[:] = []
at(2026, 11, 25)
chk("нічого не збудовано: блок і шапка порожні", bs.season_strip_html() == "" and bs.header_season_html() == "" and bs.season_links() == [])

bs.GIFT_BUILT[:] = [("podarunok-na-mykolaia", "H", "На Миколая"), ("novorichnyi-podarunok-dytyni", "H", "На Новий рік")]
bs.GIFT_ARTICLES_BUILT[:] = [("porady-shcho-podaruvaty-na-mykolaia", "T")]
bs.SELECTION_BUILT[:] = [("advent-kalendari", "H", "__gift")]
bs.COLORING_BUILT[:] = [("rozmalovky", "H"), ("rozmalovky-novorichni", "H")]
s = bs.season_strip_html()
hrefs = re.findall(r'<a href="([^"]+)"', s)
chk("головна 25.11: 5 звичайних <a href> на Миколая, Новий рік, порадник, адвент, новорічні розмальовки",
    hrefs == ["podarunok-na-mykolaia.html", "novorichnyi-podarunok-dytyni.html", "porady-shcho-podaruvaty-na-mykolaia.html", "advent-kalendari.html", "rozmalovky-novorichni.html"])
chk("блок без грошових слів і без кутових дужок у тексті", not re.search(r"грн|₴|безкоштовн|ціна", s, re.I) and "<script" not in s)

bs.COLORING_BUILT[:] = [("rozmalovky", "H")]
bs.GIFT_ARTICLES_BUILT[:] = []
hrefs2 = re.findall(r'<a href="([^"]+)"', bs.season_strip_html())
chk("не збудовані сторінки (порадник, новорічні розмальовки) у блок не потрапляють", hrefs2 == ["podarunok-na-mykolaia.html", "novorichnyi-podarunok-dytyni.html", "advent-kalendari.html"])
bs.GIFT_ARTICLES_BUILT[:] = [("porady-shcho-podaruvaty-na-mykolaia", "T")]; bs.COLORING_BUILT[:] = [("rozmalovky", "H"), ("rozmalovky-novorichni", "H")]

for (y, m, d), want in (((2026, 11, 19), False), ((2026, 11, 20), True), ((2026, 12, 25), True), ((2027, 1, 7), True), ((2027, 1, 8), False), ((2027, 1, 10), False), ((2026, 6, 1), False)):
    at(y, m, d)
    chk(f"сезонний блок {d:02d}.{m:02d}: {'є' if want else 'нема'}", (bs.season_strip_html() != "") == want)

for (y, m, d), want in (((2026, 11, 25), "podarunok-na-mykolaia.html"), ((2026, 12, 4), "podarunok-na-mykolaia.html"), ((2026, 12, 5), "novorichnyi-podarunok-dytyni.html"), ((2026, 12, 7), "novorichnyi-podarunok-dytyni.html"),
                        ((2026, 12, 31), "novorichnyi-podarunok-dytyni.html"), ((2027, 1, 1), "novorichnyi-podarunok-dytyni.html"), ((2027, 1, 7), "novorichnyi-podarunok-dytyni.html"), ((2027, 1, 8), None), ((2026, 10, 15), None)):
    at(y, m, d)
    h = bs.header_season_html()
    chk(f"шапка {d:02d}.{m:02d}: {want or 'нема посилання'}", (want is None and h == "") or (want is not None and f'href="{want}"' in h and 'class="hseason"' in h))

# слово власника 05.12: з 5.12 Миколай знято з навігації (шапка й блок), натомість Новий рік і Різдво; сторінки Миколая лишаються, повертаємо на наступний сезон
bs.GIFT_BUILT[:] = [("podarunok-na-mykolaia", "H", "L"), ("novorichnyi-podarunok-dytyni", "H", "L"), ("podarunok-na-rizdvo", "H", "L")]
bs.GIFT_ARTICLES_BUILT[:] = [("porady-shcho-podaruvaty-na-mykolaia", "T"), ("porady-shcho-podaruvaty-dytyni-na-novyi-rik-i-rizdvo", "T")]
at(2026, 12, 4)
chk("4.12: у блоці ще Миколай; Різдва в блоці нема", [f for f, _l in bs.season_links()][:2] == ["podarunok-na-mykolaia.html", "novorichnyi-podarunok-dytyni.html"] and "podarunok-na-rizdvo.html" not in [f for f, _l in bs.season_links()])
at(2026, 12, 5)
_l5 = [f for f, _l in bs.season_links()]
chk("5.12: блок без Миколая (ні сторінки, ні порадника), з Новим роком, Різдвом і порадником «Новий рік і Різдво»", "podarunok-na-mykolaia.html" not in _l5 and "porady-shcho-podaruvaty-na-mykolaia.html" not in _l5 and _l5[:2] == ["novorichnyi-podarunok-dytyni.html", "podarunok-na-rizdvo.html"] and "porady-shcho-podaruvaty-dytyni-na-novyi-rik-i-rizdvo.html" in _l5)
_h5 = bs.header_season_html()
chk("5.12: шапка — «Новорічні подарунки» і «Подарунок на Різдво», без Миколая", 'href="novorichnyi-podarunok-dytyni.html"' in _h5 and 'href="podarunok-na-rizdvo.html"' in _h5 and "mykolaia" not in _h5 and _h5.count('class="hseason"') == 2)
bs.GIFT_BUILT[:] = [("podarunok-na-mykolaia", "H", "L"), ("novorichnyi-podarunok-dytyni", "H", "L")]
chk("5.12, а сторінки Різдва не збудовано → лише «Новорічні подарунки» (без 404)", bs.header_season_html().count('class="hseason"') == 1 and "rizdvo" not in bs.header_season_html())
bs.GIFT_BUILT[:] = [("podarunok-na-mykolaia", "H", "L"), ("novorichnyi-podarunok-dytyni", "H", "L"), ("podarunok-na-rizdvo", "H", "L")]
at(2027, 1, 5)
_l1 = [f for f, _l in bs.season_links()]
chk("5.01 (блок триває до 10.01): без Миколая, з Новим роком і Різдвом", "podarunok-na-mykolaia.html" not in _l1 and "porady-shcho-podaruvaty-na-mykolaia.html" not in _l1 and _l1[:2] == ["novorichnyi-podarunok-dytyni.html", "podarunok-na-rizdvo.html"])
at(2026, 12, 7)
bs.GIFT_BUILT[:] = [("podarunok-na-mykolaia", "H", "L")]
chk("7.12, а сторінки «Новорічні подарунки» не збудовано → в шапці нічого (не 404)", bs.header_season_html() == "")
at(2026, 11, 25)
hd = bs.header()
chk("шапка містить посилання перед пошуком, порядок «логотип → сезон → пошук»", hd.index('class="logo"') < hd.index('class="hseason"') < hd.index('class="search"'))
# SEO 25.12/26.12 (слово власника): з 8.01 до 31.10 — «Подарунок на день народження» (без кінцевої дати); лише коли сторінку збудовано; Миколай/Новий рік у своїх вікнах без змін
_BD = "podarunok-na-den-narodzhennia"
bs.GIFT_BUILT[:] = [("podarunok-na-mykolaia", "H", "L"), ("novorichnyi-podarunok-dytyni", "H", "L"), (_BD, "H", "L")]
for (y, m, d), want in (((2026, 12, 31), "novorichnyi-podarunok-dytyni.html"), ((2027, 1, 1), "novorichnyi-podarunok-dytyni.html"), ((2027, 1, 7), "novorichnyi-podarunok-dytyni.html"), ((2027, 1, 8), "podarunok-na-den-narodzhennia.html"), ((2027, 3, 15), "podarunok-na-den-narodzhennia.html"),
                        ((2026, 10, 31), "podarunok-na-den-narodzhennia.html"), ((2026, 11, 1), "podarunok-na-mykolaia.html"), ((2026, 12, 4), "podarunok-na-mykolaia.html"), ((2026, 12, 5), "novorichnyi-podarunok-dytyni.html")):
    at(y, m, d)
    h = bs.header_season_html()
    _n_h = 2 if want == "podarunok-na-den-narodzhennia.html" else 1   # SEO 26.12: з 8.01 поруч із днем народження — «Подарунки за віком» → podarunky.html
    chk(f"шапка (є сторінка дня народження) {d:02d}.{m:02d}.{y}: {want}", f'href="{want}"' in h and h.count('class="hseason"') == _n_h and (_n_h == 1 or 'href="podarunky.html">Подарунки за віком</a>' in h))
at(2027, 1, 8)
chk("8.01: текст «Подарунок на день народження», без Миколая/Нового року/Різдва", "Подарунок на день народження</a>" in bs.header_season_html() and not re.search(r"mykolaia|novorichn|rizdvo", bs.header_season_html()))
bs.GIFT_BUILT[:] = [("podarunok-na-mykolaia", "H", "L"), ("novorichnyi-podarunok-dytyni", "H", "L")]
bs.GIFT_BUILT[:] = [(_BD, "H", "L")]
at(2026, 11, 1)
chk("1.11, а сторінки Миколая не збудовано, є день народження → в шапці нічого (день народження лише до 31.10)", bs.header_season_html() == "")
at(2027, 1, 8)
bs.GIFT_BUILT[:] = [("podarunok-na-mykolaia", "H", "L"), ("novorichnyi-podarunok-dytyni", "H", "L")]
chk("8.01, а сторінки дня народження не збудовано → в шапці нічого (не 404)", bs.header_season_html() == "")

css = (HERE / "site" / "assets" / "styles.css").read_text(encoding="utf-8")
chk("CSS: .hseason приховано на вузьких екранах, видно від 1100px; .season-strip є", re.search(r"\.hseason\{display:none", css) and "min-width:1100px){.hseason{display:block}" in css and ".season-strip{" in css)
print("\nALL OK" if not F else f"\nFAIL: {len(F)}")
sys.exit(1 if F else 0)
