#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_group_faq.py — 16.12.2026 (SEO, партія G2): FAQ сторінок груп (group-<slug>.html) із site/group_faq.json {"group-<slug>": {"faq": [{q, a}]}}.
Валідація як у category_seo (≥3 пар, заборонені слова, ім'я постачальника, «<» «>»), кривий запис — голосно; видимий блок .gift-faq під сіткою + FAQPage у head
(ті самі пари); нема запису — сторінка як раніше (без блоку й без FAQPage)."""
import contextlib
import io
import json
import re
import sys
import tempfile
from pathlib import Path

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


def pairs(n, tag="Q"):
    return [{"q": f"{tag}{i}?", "a": f"Відповідь {tag}{i}."} for i in range(n)]


def load(data, raw=None):
    """Повертає (результат, stderr)."""
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "group_faq.json"
        p.write_text(raw if raw is not None else json.dumps(data, ensure_ascii=False), encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            r = bs._load_group_faq(str(p))
    return r, err.getvalue()


# ── валідація ──
r, e = load({"group-konstruktory": {"faq": pairs(3)}})
chk("3 пари: прийнято, без попереджень", list(r) == ["group-konstruktory"] and len(r["group-konstruktory"]) == 3 and not e)
r, e = load({"group-konstruktory": {"faq": pairs(9)}})
chk("більше 6 пар: обрізано до 6", len(r["group-konstruktory"]) == bs.CATEGORY_SEO_FAQ_MAX == 6)
r, e = load({"group-konstruktory": {"faq": pairs(2)}})
chk("2 пари: пропущено ГОЛОСНО", r == {} and "group_faq.json[group-konstruktory]" in e)
bad = pairs(3)
bad[1]["a"] = "Це оригінал."
r, e = load({"group-konstruktory": {"faq": bad}})
chk("«оригінал»: пропущено ГОЛОСНО", r == {} and "заборонене слово" in e)
bad = pairs(3)
bad[0]["q"] = "Що <b>таке</b>?"
r, e = load({"group-konstruktory": {"faq": bad}})
chk("«<» «>»: пропущено ГОЛОСНО", r == {} and "заборонене слово" in e)
bad = pairs(3)
bad[2]["a"] = "Дивіться kv-12345."
r, e = load({"group-konstruktory": {"faq": bad}})
chk("код постачальника kv-<id>: пропущено ГОЛОСНО", r == {} and "заборонене слово" in e)
r, e = load({"konstruktory": {"faq": pairs(3)}, "group-X": {"faq": pairs(3)}})
chk("ключ не «group-<slug>» (категорія, великі літери): пропущено ГОЛОСНО", r == {} and e.count("потрібні ключ") == 2)
r, e = load({"group-konstruktory": pairs(3)})
chk("запис без об'єкта {faq}: пропущено ГОЛОСНО", r == {} and "потрібні ключ" in e)
r, e = load({"group-konstruktory": {"faq": [{"q": "Q?", "a": ""}, {"q": "", "a": "A"}, {"q": "Q2?"}] + pairs(2)}})
chk("порожні/неповні пари не рахуються (лишилось 2 → пропущено)", r == {} and e)
r, e = load({"_note": "службове", "group-konstruktory": {"faq": pairs(3)}, "group-bad": {"faq": pairs(1)}})
chk("поганий запис не псує сусідні; ключ на «_» ігнорується мовчки", list(r) == ["group-konstruktory"] and e.count("group_faq.json[") == 1)
r, e = load(None, raw="{не json")
chk("битий JSON: голосно, порожньо", r == {} and "не читається" in e)
r, e = load(None, raw="[1, 2]")
chk("корінь не об'єкт: голосно, порожньо", r == {} and "корінь не об'єкт" in e)
money = pairs(3)
money[0]["a"] = "Коштує 100 грн."
r, e = load({"group-konstruktory": {"faq": money}})
chk("гроші у відповіді: запис лишається, але є попередження (_warn_money_rendered)", "group-konstruktory" in r and "гроші" in e)
err = io.StringIO()
with contextlib.redirect_stderr(err):
    r = bs._load_group_faq(str(Path(tempfile.gettempdir()) / "nema_takoho_group_faq.json"))
chk("нема файлу: тихо і порожньо", r == {} and err.getvalue() == "")

# ── відображення ──
bs._GROUP_FAQ = {"group-konstruktory": [("Що є <в> групі?", "Є \"набори\" й & деталі."), ("Друге?", "Так."), ("Третє?", "Ні.")]}
h = bs._group_faq_html("group-konstruktory.html")
chk("видимий блок: section.gift-faq, h3/p, HTML екранується", h.startswith('<section class="gift-faq') and "<h3>Що є &lt;в&gt; групі?</h3>" in h and "&amp; деталі" in h and h.count("<h3>") == 3)
chk("група без запису: порожній блок і порожній JSON-LD", bs._group_faq_html("group-knyhy.html") == "" and bs._group_faq_ld("group-knyhy.html") == "")
ld = bs._group_faq_ld("group-konstruktory.html")
m = re.search(r"<script[^>]*>(.*?)</script>", ld, re.S)
j = json.loads(m.group(1).replace("<\\/", "</")) if m else {}
chk("FAQPage JSON-LD: ті самі 3 пари, що й видимі", j.get("@type") == "FAQPage" and [(x["name"], x["acceptedAnswer"]["text"]) for x in j.get("mainEntity", [])] == bs._GROUP_FAQ["group-konstruktory"])
chk("не-група/None не падає", bs._group_faq_html("catalog.html") == "" and bs._group_faq_ld("catalog.html") == "")

# ── інтеграція: write_groups ──
written = {}
bs._write = lambda fname, content: written.__setitem__(fname, content)
bs.grid = lambda prods, eager_n=0, badge=False, buy=False: '<div class="grid">G</div>'
bs._CATEGORY_TEXTS = {}
bs._CATEGORY_SEO = {}
bs._CATEGORY_RU_ALT = {}
cats = {"Кубики": [{"id": "1", "name": "Кубики", "price": 100}]}
groups = [{"name": "Конструктори", "display": "Конструктори", "file": "group-konstruktory.html", "subs": [("Кубики", 1)], "total": 1, "own": None, "main": [("Кубики", 1)], "other": [], "former": []},
          {"name": "Книги", "display": "Книги", "file": "group-knyhy.html", "subs": [("Кубики", 1)], "total": 1, "own": None, "main": [("Кубики", 1)], "other": [], "former": []}]
bs.write_groups(groups, cats, {"Кубики": "kubyky"})
a, b = written["group-konstruktory.html"], written["group-knyhy.html"]
chk("група з FAQ: видимий блок ПІСЛЯ сітки (#cat-static)", 'class="gift-faq' in a and 0 < a.index('id="cat-static"') < a.index('class="gift-faq'))
chk("група з FAQ: FAQPage у head, поряд лишаються BreadcrumbList і ItemList", '"FAQPage"' in a and '"ItemList"' in a and '"BreadcrumbList"' in a)
chk("видимих питань рівно стільки, скільки в розмітці", a.count("<h3>") == 3 and a.count('"@type": "Question"') + a.count('"@type":"Question"') == 3)
chk("група без запису: ні блоку, ні FAQPage (як раніше)", 'gift-faq' not in b and "FAQPage" not in b and '"ItemList"' in b)

print("\nALL OK" if not F else f"\nFAIL: {len(F)}")
sys.exit(1 if F else 0)
