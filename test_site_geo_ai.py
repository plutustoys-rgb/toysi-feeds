# -*- coding: utf-8 -*-
"""Регрес (SEO 17.12, запит власника «geo під усі ші сервіси»): robots.txt з явними блоками ШІ-ботів і /llms-full.txt (розділи llms.txt + FAQ категорій і груп + умови)."""
import re, sys, tempfile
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

WANT = ["GPTBot", "OAI-SearchBot", "ChatGPT-User", "PerplexityBot", "Perplexity-User", "ClaudeBot", "Claude-SearchBot", "Claude-User",
        "Google-Extended", "Bingbot", "Applebot", "Applebot-Extended", "meta-externalagent", "DuckAssistBot", "MistralAI-User", "Amazonbot"]
r = bs.robots_txt()
groups = [g for g in r.split("\n\n") if g.strip()]
uas = [re.match(r"User-agent: (\S+)\n", g).group(1) for g in groups if g.startswith("User-agent:")]
chk("robots.txt: перша група «*», далі 16 ШІ-ботів у заданому порядку", uas == ["*"] + WANT)
chk("кожна група: Allow: / і ті самі 4 Disallow, що в «*»",
    all(g.count("Allow: /\n") == 1 and all(f"Disallow: {d}\n" in g + "\n" for d in ("/cart.html", "/thanks.html", "/review.html", "/search.html")) for g in groups if g.startswith("User-agent:")))
chk("Sitemap — один раз, в кінці, абсолютний", r.count("Sitemap:") == 1 and r.rstrip().endswith("Sitemap: https://plutustoys.com.ua/sitemap.xml"))
chk("перша група байт-в-байт як було до зміни (*)", r.startswith("User-agent: *\nAllow: /\nDisallow: /cart.html\nDisallow: /thanks.html\nDisallow: /review.html\nDisallow: /search.html\n"))
chk("жодного «Disallow: /» (весь сайт)", not re.search(r"^Disallow: /\s*$", r, re.M))

with tempfile.TemporaryDirectory() as d:
    out = Path(d)
    for f in ("catalog.html", "about.html", "delivery.html", "returns.html", "category-skvishi.html", "category-hidden.html", "group-konstruktory.html"):
        (out / f).write_text("x", encoding="utf-8")
    (out / "category-hidden.html").write_text('<meta name="robots" content="noindex,follow">', encoding="utf-8")
    old = (bs.OUT, dict(bs._CATEGORY_SEO), dict(bs._GROUP_FAQ), list(bs.SITE_GROUPS))
    bs.OUT = str(out)
    bs._CATEGORY_SEO.clear(); bs._GROUP_FAQ.clear()
    bs._CATEGORY_SEO.update({"skvishi": {"h1": "Сквіші", "faq": [("Що таке сквіш?", "М'яка іграшка."), ("Скільки?", "Різно.")]},
                             "hidden": {"h1": "Прихована", "faq": [("Питання?", "Відповідь.")]},
                             "nopage": {"h1": "Без сторінки", "faq": [("Питання?", "Відповідь.")]}})
    bs._GROUP_FAQ.update({"group-konstruktory": [("Із чого конструктор?", "З деталей.")], "group-nema": [("Q?", "A.")]})
    bs.SITE_GROUPS[:] = [{"file": "group-konstruktory.html", "display": "Конструктори"}]
    try:
        bs.write_llms_full()
        bs.write_llms()
    finally:
        bs.OUT = old[0]; bs._CATEGORY_SEO.clear(); bs._CATEGORY_SEO.update(old[1]); bs._GROUP_FAQ.clear(); bs._GROUP_FAQ.update(old[2]); bs.SITE_GROUPS[:] = old[3]
    t = (out / "llms-full.txt").read_text(encoding="utf-8")
    s = (out / "llms.txt").read_text(encoding="utf-8")

chk("llms-full: заголовок і розділи llms.txt (лише збудовані)", t.startswith("# PlutusToys") and "](https://plutustoys.com.ua/catalog.html)" in t and "category-fihurky" not in t)
chk("умови: доставка (Нова Пошта, ТТН) і повернення (14 днів) із тих самих текстів сторінок", "### Доставка й оплата" in t and "Нова Пошта" in t and "ТТН" in t and "### Повернення й обмін" in t and "14 днів" in t)
chk("умови без HTML-тегів і сутностей", "<" not in t and ">" not in t.replace("> Інтернет", "") and "&nbsp;" not in t and "&amp;" not in t)
chk("FAQ категорії: питання й відповідь, адреса сторінки", "### Сквіші" in t and "Сторінка: https://plutustoys.com.ua/category-skvishi.html" in t and "**Що таке сквіш?**\nМ'яка іграшка." in t)
chk("FAQ категорії без сторінки або з noindex не потрапляє", "Без сторінки" not in t and "Прихована" not in t)
chk("FAQ розділу каталогу: назва з SITE_GROUPS, ключ без сторінки пропущено", "### Конструктори" in t and "Із чого конструктор?" in t and "group-nema" not in t)
chk("llms.txt: є посилання на llms-full.txt, коли файл збудовано", "](https://plutustoys.com.ua/llms-full.txt)" in s)
chk("CRLF немає", "\r" not in t)
print("\nALL OK" if not F else f"\nFAIL: {len(F)}")
sys.exit(1 if F else 0)
