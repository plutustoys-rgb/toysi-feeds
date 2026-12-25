# -*- coding: utf-8 -*-
"""ai_bots_log_report.py — щоденне зведення ШІ-ботів з Apache access-логів VPS (лише читання; запит SEO (GEO) 17.12.2026, рішення власника).

Навіщо: SEO перевірила curl-ом 20 UA з ноутбука (усі 200), але блокування за IP на хостингу так не видно. Лог показує, що боти РЕАЛЬНО отримали
(коди 200/301/304/403/404/410/429/5xx) і куди ходять. Рахує ЛИШЕ рядки, де User-Agent містить токен відомого ШІ-бота (збіг без урахування регістру;
токен у Referer не рахується). IP відвідувачів у вихід не потрапляють (не зберігаються взагалі), query-рядок у шляху відкидається.
Вихід (приватна папка reports/gmc/; SEO_метрики/<дата>/ — через daily_files_to_shared):
  ai_bots_daily_YYYY-MM-DD.csv   — бот × доба: запити, коди, частки типів сторінок, llms/robots/sitemap;
  ai_bots_summary_YYYY-MM-DD.txt — таблиця ботів за період і за останню повну добу, топ-20 шляхів на бота, окремо 403/429/5xx.
Без rDNS-перевірки: UA легко підробити — це «запити з таким UA», не доказ походження. Час відповіді в журналі НЕ логується (формат combined без %D).
Запуск: `python ai_bots_log_report.py [днів=14] [csv] [txt]`; щодня у службі gmc-status-report (крок з «-», той самий таймер 06:30)."""
import csv
import glob
import gzip
import io
import os
import re
import sys
import zlib
from collections import Counter, defaultdict
from datetime import datetime, timedelta

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# (ім'я у звіті, токен UA без урахування регістру). Порядок = пріоритет, якщо в UA кілька токенів.
BOTS = [
    ("OAI-SearchBot", "oai-searchbot"), ("GPTBot", "gptbot"), ("ChatGPT-User", "chatgpt-user"),
    ("PerplexityBot", "perplexitybot"), ("Perplexity-User", "perplexity-user"),
    ("ClaudeBot", "claudebot"), ("Claude-SearchBot", "claude-searchbot"), ("Claude-User", "claude-user"),
    ("bingbot", "bingbot"), ("Applebot", "applebot"), ("meta-externalagent", "meta-externalagent"),
    ("DuckAssistBot", "duckassistbot"), ("Amazonbot", "amazonbot"),
    # безкоштовно в тому ж проході (у логах VPS 17.12 Bytespider — найбільший за обсягом ШІ-краулер):
    ("Bytespider", "bytespider"), ("CCBot", "ccbot"), ("Google-Extended", "google-extended"),
]
TOKENS = [(n, t) for n, t in BOTS]
ALL_TOKENS = tuple(t for _n, t in BOTS)

LOGDIR = os.environ.get("AIBOTS_LOG_DIR") or os.environ.get("GOOGLEBOT_LOG_DIR") or "/usr/local/apps/apache2/logs/"
LINE = re.compile(r'^\S+ \S+ \S+ \[(\d{2})/(\w{3})/(\d{4}):[^\]]+\] "(\S+) (\S+)[^"]*" (\d{3}) \S+ "[^"]*" "([^"]*)"')
MONTHS = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}
CODES = ("200", "301", "302", "304", "403", "404", "410", "429")
CATS = ("product", "category", "catalog", "group", "brand", "llms", "robots", "sitemap", "home", "old_prom", "assets_img", "other")
IPV4 = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")


def bot_of(ua):
    low = ua.lower()
    for name, tok in TOKENS:
        if tok in low:
            return name
    return None


def cat(path):
    p = path.lower()
    if p in ("/llms.txt", "/llms-full.txt"): return "llms"
    if p == "/robots.txt": return "robots"
    if p.startswith("/sitemap") or p.endswith(".xml"): return "sitemap"
    if p == "/" or p.startswith("/index.html"): return "home"
    if re.match(r"^/(ua/|ru/)?[pg]\d+", p): return "old_prom"   # мертві адреси старого Prom (/p123-…, /g45-…): SEO бачить, чи ШІ-боти досі ходять на них
    if p.startswith("/product-"): return "product"
    if p.startswith("/category-"): return "category"
    if re.match(r"^/(catalog(_\d+)?|categories)\.html", p): return "catalog"
    if p.startswith("/group-"): return "group"
    if p.startswith("/brend-"): return "brand"
    if p.startswith(("/img/", "/assets/", "/colorings/")) or p.endswith((".css", ".js", ".png", ".jpg", ".jpeg", ".webp", ".ico", ".svg", ".woff2", ".pdf")): return "assets_img"
    return "other"


def code_key(code):
    if code in CODES: return code
    return "5xx" if code.startswith("5") else "other_code"


def open_log(p):
    if p.endswith(".gz"):
        return io.TextIOWrapper(gzip.open(p), encoding="utf-8", errors="replace")
    return open(p, encoding="utf-8", errors="replace")


def scan(logdir, since):
    """→ (daily{(день, бот): Counter}, paths{бот: Counter}, bad{бот: Counter((код, шлях))}, files, bad_files). Нічого про IP не зберігає."""
    daily = defaultdict(Counter)
    paths = defaultdict(Counter)
    bad = defaultdict(Counter)
    files = sorted(glob.glob(logdir + "access_log*"))
    bad_files = []
    for p in files:
        try:
            f = open_log(p)
        except OSError:
            continue
        try:
            with f:
                for line in f:
                    low = line.lower()
                    if not any(t in low for t in ALL_TOKENS):
                        continue
                    m = LINE.match(line)
                    if not m:
                        continue
                    d, mon, y, _method, path, code, ua = m.groups()
                    bot = bot_of(ua)
                    if not bot:
                        continue
                    try:
                        day = datetime(int(y), MONTHS[mon], int(d)).date()
                    except (KeyError, ValueError):
                        continue
                    if day < since:
                        continue
                    path = IPV4.sub("x.x.x.x", path.split("?")[0])   # GET http://1.2.3.4/… від сканерів: IP не потрапляє у вихід
                    ck = code_key(code)
                    c = daily[(day.isoformat(), bot)]
                    c["requests"] += 1
                    c[ck] += 1
                    c["cat_" + cat(path)] += 1
                    paths[bot][path] += 1
                    if ck in ("403", "429", "5xx"):
                        bad[bot][(code, path)] += 1
        except (OSError, EOFError, zlib.error, gzip.BadGzipFile):
            bad_files.append(os.path.basename(p))  # обрізаний .gz при ротації: беремо прочитане, не валимо звіт
    return daily, paths, bad, files, bad_files


AI_DEMAND_BOTS = ("ChatGPT-User", "OAI-SearchBot")     # боти, що ходять на сторінку за запитом користувача/пошуку ШІ (попит), не масовий краулінг
_PRODUCT_PATH = re.compile(r"^/product-([1-9][0-9]{0,11})\.html$")


def product_hits(logdir, since, bots=AI_DEMAND_BOTS):
    """{id товару (int): запитів} за ботів `bots` на /product-<id>.html з дати `since` (будь-який код відповіді, зокрема 410 — саме так видно знятий товар
    із попитом; запит Shopify-code 25.12.2026). Лише читання логів Apache; IP/UA не зберігаються. Обрізаний .gz — береться прочитане."""
    hits = Counter()
    want = tuple(t for n, t in BOTS if n in bots)
    for p in sorted(glob.glob(logdir + "access_log*")):
        try:
            if datetime.fromtimestamp(os.path.getmtime(p)).date() < since:
                continue                                      # файл востаннє писали до початку вікна — усі його рядки старші
            f = open_log(p)
        except OSError:
            continue
        try:
            with f:
                for line in f:
                    low = line.lower()
                    if "/product-" not in low or not any(t in low for t in want):
                        continue
                    m = LINE.match(line)
                    if not m:
                        continue
                    d, mon, y, _method, path, _code, ua = m.groups()
                    if bot_of(ua) not in bots:
                        continue
                    try:
                        day = datetime(int(y), MONTHS[mon], int(d)).date()
                    except (KeyError, ValueError):
                        continue
                    if day < since:
                        continue
                    pm = _PRODUCT_PATH.match(path.split("?")[0])
                    if pm:
                        hits[int(pm.group(1))] += 1
        except (OSError, EOFError, zlib.error, gzip.BadGzipFile):
            continue
    return dict(hits)


def write_csv(path, daily):
    cols = ["date", "bot", "requests"] + list(CODES) + ["5xx", "other_code"] + ["cat_" + c for c in CATS]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for (day, bot) in sorted(daily):
            c = daily[(day, bot)]
            w.writerow([day, bot] + [c.get(k, 0) for k in cols[2:]])


def build_summary(daily, paths, bad, days, nfiles, bad_files, now):
    last_full = (now.date() - timedelta(days=1)).isoformat()
    tot = defaultdict(Counter)
    lastday = defaultdict(Counter)
    for (day, bot), c in daily.items():
        tot[bot].update(c)
        if day == last_full:
            lastday[bot].update(c)
    L = [f"Запити з UA ШІ-ботів (збіг токена в User-Agent без урахування регістру; БЕЗ rDNS-перевірки — UA можна підробити) за {days} діб з Apache access_log. "
         f"Файлів: {nfiles}. Доба = 00:00–24:00 за часом сервера; поточна доба неповна. Час відповіді в журналі НЕ логується (combined без %D). IP не зберігаються.",
         f"Остання повна доба: {last_full}.", ""]
    hdr = "Бот                 запити  за_доба  200%  3xx%  403  429  5xx  404  410 | product category catalog group brand llms robots sitemap home old_prom img інше"
    L.append(hdr)
    for name, _t in BOTS:
        c = tot.get(name)
        if not c:
            L.append(f"{name:<19} {0:7d}  {0:7d}   — (запитів з цим UA у логах за період нема)")
            continue
        n = c["requests"]
        pc = lambda k: f"{100 * c.get(k, 0) / n:4.0f}%"
        r3 = c.get("301", 0) + c.get("302", 0) + c.get("304", 0)
        L.append(f"{name:<19} {n:7d}  {lastday[name]['requests']:7d} {pc('200')} {100 * r3 / n:4.0f}% {c.get('403', 0):4d} {c.get('429', 0):4d} {c.get('5xx', 0):4d} {c.get('404', 0):4d} {c.get('410', 0):4d} | "
                 f"{pc('cat_product')}   {pc('cat_category')}  {pc('cat_catalog')} {pc('cat_group')} {pc('cat_brand')} {c.get('cat_llms', 0):4d} {c.get('cat_robots', 0):6d} {c.get('cat_sitemap', 0):7d} {pc('cat_home')} {pc('cat_old_prom')} {pc('cat_assets_img')} {pc('cat_other')}")
    L.append("(llms/robots/sitemap — кількість запитів; решта — частка від запитів бота. Google-Extended — токен robots.txt, у User-Agent його зазвичай не буває: 0 запитів ≠ «не ходить». Коди 400/401/405/… — у колонці other_code csv.)")
    L.append("")
    blk = sorted((b, k) for b in bad for k in bad[b])
    n403 = sum(tot[b].get("403", 0) for b in tot); n429 = sum(tot[b].get("429", 0) for b in tot); n5 = sum(tot[b].get("5xx", 0) for b in tot)
    L.append(f"БЛОКУВАННЯ/ЗБОЇ (403/429/5xx) — разом по всіх ботах: 403 {n403}, 429 {n429}, 5xx {n5}.")
    if not (n403 or n429 or n5):
        L.append("  Жодного 403/429/5xx у відповідях цим UA за період: за логом хостинг ботів не ріже.")
    for b in sorted(bad):
        L.append(f"  {b}:")
        for (code, pth), cnt in bad[b].most_common(10):
            L.append(f"    {cnt:6d}  {code}  {pth[:110]}")
    L.append("")
    for name, _t in BOTS:
        if not paths.get(name):
            continue
        L.append(f"ТОП-20 шляхів: {name}")
        for pth, cnt in paths[name].most_common(20):
            L.append(f"  {cnt:6d}  {pth[:110]}")
        L.append("")
    if bad_files:
        L.append("УВАГА: файли, прочитані не повністю (обрізаний/пошкоджений архів): " + ", ".join(bad_files))
    return "\n".join(L) + "\n"


def main(argv=None):
    argv = sys.argv if argv is None else argv
    days = int(argv[1]) if len(argv) > 1 else 14
    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reports", "gmc") if len(argv) <= 3 else ""
    if len(argv) <= 2:
        os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d")
    out_csv = argv[2] if len(argv) > 2 else os.path.join(out_dir, f"ai_bots_daily_{stamp}.csv")
    out_txt = argv[3] if len(argv) > 3 else os.path.join(out_dir, f"ai_bots_summary_{stamp}.txt")
    now = datetime.now()
    daily, paths, bad, files, bad_files = scan(LOGDIR, (now - timedelta(days=days)).date())
    write_csv(out_csv, daily)
    text = build_summary(daily, paths, bad, days, len(files), bad_files, now)
    with open(out_txt, "w", encoding="utf-8") as f:
        f.write(text)
    print("\n".join(text.splitlines()[:24]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
