#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_ai_bots_log_report.py — щоденне зведення ШІ-ботів з Apache-логів (ai_bots_log_report.py, запит SEO (GEO) 17.12.2026).
Інваріанти: (1) рахує ЛИШЕ рядки з UA відомого ШІ-бота (звичайний браузер, Googlebot, токен лише у Referer — ні); (2) по добі й боту: запити, коди 200/301/304/403/404/410/429/5xx;
(3) категорії шляхів: product/category/catalog/group/brand/llms/robots/sitemap/assets_img/other; query-рядок відкидається; (4) читає .gz, обрізаний .gz не валить звіт і названий в УВАГА;
(5) доби поза вікном відкидаються; (6) у вихідних файлах НЕМАЄ IP-адрес; (7) 403/429/5xx винесені окремим блоком; (8) порожній/відсутній каталог не валить скрипт.
Фікстури синтетичні (публічний репозиторій). `python test_ai_bots_log_report.py` → exit 0/1."""
import csv
import gzip
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
SCRIPT = str(HERE / "ai_bots_log_report.py")
F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


def line(day, path, code, ua, ip="203.0.113.5", ref="-"):
    ts = day.strftime("%d/%b/%Y:12:00:00 +0300")
    return f'{ip} - - [{ts}] "GET {path} HTTP/1.1" {code} 1234 "{ref}" "{ua}"\n'


GPT = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; GPTBot/1.1; +https://openai.com/gptbot"
OAI = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot"
CLAUDE = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ClaudeBot/1.0; +claudebot@anthropic.com)"
CUSER = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; Claude-User/1.0"
BING = "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)"
APPLE = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/13.1.1 Safari/605.1.15 (Applebot/0.1; +http://www.apple.com/go/applebot)"
CHROME = "Mozilla/5.0 (Windows NT 10.0) Chrome/120 Safari/537.36"
GBOT = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"

today = datetime.now().date()
d1, d2, d_old = today - timedelta(days=2), today - timedelta(days=1), today - timedelta(days=30)
tmp = Path(tempfile.mkdtemp())
logs = tmp / "logs"
logs.mkdir()
(logs / "access_log").write_text(
    line(d2, "/product-1.html?utm=x", 200, GPT) + line(d2, "/product-2.html", 200, GPT) + line(d2, "/category-toys.html", 301, GPT) + line(d2, "/llms.txt", 200, GPT)
    + line(d2, "/llms-full.txt", 200, GPT) + line(d2, "/robots.txt", 200, GPT) + line(d2, "/sitemap.xml", 200, GPT) + line(d2, "/product-3.html", 403, GPT, ip="198.51.100.9")
    + line(d2, "/group-x.html", 404, GPT) + line(d2, "/brend-lego.html", 200, GPT) + line(d2, "/catalog_2.html", 304, GPT) + line(d2, "/img/t/enl_1.jpg", 200, GPT)
    + line(d2, "/podarunok-na-den.html", 200, GPT) + line(d2, "/product-4.html", 429, GPT) + line(d2, "/product-5.html", 503, GPT) + line(d2, "/product-6.html", 410, GPT)
    + line(d2, "/", 200, GPT) + line(d2, "/p3139-old.html", 301, GPT) + line(d2, "/ua/g55-old", 404, GPT) + line(d2, "http://198.51.100.77/x", 404, GPT) * 3
    + line(d2, "/product-7.html", 200, OAI) + line(d2, "/product-8.html", 200, CLAUDE) + line(d2, "/product-9.html", 200, CUSER)
    + line(d2, "/product-10.html", 200, BING) + line(d2, "/product-11.html", 200, APPLE)
    + line(d2, "/product-20.html", 200, CHROME) + line(d2, "/product-21.html", 200, GBOT)
    + line(d2, "/product-22.html", 200, CHROME, ref="https://x.example/GPTBot"), encoding="utf-8")
with gzip.open(logs / "access_log-backup-old.gz", "wt", encoding="utf-8") as g:
    g.write(line(d1, "/product-30.html", 200, GPT) + line(d1, "/product-31.html", 404, GPT) + line(d_old, "/product-99.html", 200, GPT))
(logs / "access_log-broken.gz").write_bytes(gzip.compress((line(d1, "/product-77.html", 200, GPT) * 50).encode())[:-20])

out_csv, out_txt = tmp / "d.csv", tmp / "s.txt"
env = dict(os.environ, AIBOTS_LOG_DIR=str(logs) + os.sep)
r = subprocess.run([sys.executable, SCRIPT, "14", str(out_csv), str(out_txt)], env=env, capture_output=True, text=True, encoding="utf-8")
chk("скрипт завершується кодом 0", r.returncode == 0)
rows = {(x["date"], x["bot"]): x for x in csv.DictReader(open(out_csv, encoding="utf-8-sig"))}
g2 = rows.get((d2.isoformat(), "GPTBot"))
chk("GPTBot за d-1: 22 запити (Chrome, Googlebot і токен у Referer не рахуються)", g2 is not None and g2["requests"] == "22")
chk("GPTBot коди d-1: 200→10, 301→2, 304→1, 403→1, 404→5, 410→1, 429→1, 5xx→1",
    g2 is not None and tuple(g2[k] for k in ("200", "301", "304", "403", "404", "410", "429", "5xx")) == ("10", "2", "1", "1", "5", "1", "1", "1"))
chk("GPTBot категорії d-1: product 6, category 1, catalog 1, group 1, brand 1, llms 2, robots 1, sitemap 1, home 1, old_prom 2, assets_img 1, other 4",
    g2 is not None and tuple(g2["cat_" + k] for k in ("product", "category", "catalog", "group", "brand", "llms", "robots", "sitemap", "home", "old_prom", "assets_img", "other")) == ("6", "1", "1", "1", "1", "2", "1", "1", "1", "2", "1", "4"))
for bot in ("OAI-SearchBot", "ClaudeBot", "Claude-User", "bingbot", "Applebot"):
    x = rows.get((d2.isoformat(), bot))
    chk(f"{bot} d-1: рівно 1 запит (Applebot не плутається з Safari/AppleWebKit)", x is not None and x["requests"] == "1")
chk("Googlebot у цей звіт не потрапляє", not any(b == "Googlebot" for (_d, b) in rows))
g1 = rows.get((d1.isoformat(), "GPTBot"))
chk(".gz читається: GPTBot d-2 має ≥2 запити (з цілого архіву), 404→1", g1 is not None and int(g1["requests"]) >= 2 and g1["404"] == "1")
chk("доба поза вікном (30 днів тому) відкинута", not any(d == d_old.isoformat() for (d, _b) in rows))
txt = out_txt.read_text(encoding="utf-8")
chk("обрізаний .gz названо в УВАГА", "УВАГА" in txt and "access_log-broken.gz" in txt)
alltext = txt + out_csv.read_text(encoding="utf-8-sig")
chk("у вихідних файлах нема жодної IP-адреси відвідувачів", not re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", alltext))
chk("IP у шляху (GET http://1.2.3.4/…) замасковано: у виході x.x.x.x", "x.x.x.x" in alltext)
chk("query-рядок відкинуто зі шляхів (utm=x немає у виході)", "utm=x" not in alltext)
chk("summary: таблиця ботів, ТОП-20 шляхів GPTBot, блок БЛОКУВАННЯ/ЗБОЇ з 403 і 429 і 503→5xx", "ТОП-20 шляхів: GPTBot" in txt and "БЛОКУВАННЯ/ЗБОЇ" in txt and "403  /product-3.html" in txt and "429  /product-4.html" in txt and "503  /product-5.html" in txt)
chk("summary: бот без запитів названий явно (DuckAssistBot), примітка про відсутній час відповіді і rDNS", "DuckAssistBot" in txt and "запитів з цим UA у логах за період нема" in txt and "НЕ логується" in txt and "rDNS" in txt)

# жодних 403/429/5xx → прямо сказано, що не ріжуть
clean = tmp / "clean"
clean.mkdir()
(clean / "access_log").write_text(line(d2, "/product-1.html", 200, GPT), encoding="utf-8")
r4 = subprocess.run([sys.executable, SCRIPT, "14", str(tmp / "c.csv"), str(tmp / "c.txt")], env=dict(os.environ, AIBOTS_LOG_DIR=str(clean) + os.sep), capture_output=True, text=True, encoding="utf-8")
chk("без 403/429/5xx: у звіті прямо «хостинг ботів не ріже»", r4.returncode == 0 and "хостинг ботів не ріже" in (tmp / "c.txt").read_text(encoding="utf-8"))

empty = tmp / "empty"
empty.mkdir()
r2 = subprocess.run([sys.executable, SCRIPT, "14", str(tmp / "e.csv"), str(tmp / "e.txt")], env=dict(os.environ, AIBOTS_LOG_DIR=str(empty) + os.sep), capture_output=True, text=True, encoding="utf-8")
chk("порожній каталог логів: код 0, без винятку", r2.returncode == 0 and "Traceback" not in r2.stderr)
r3 = subprocess.run([sys.executable, SCRIPT, "14", str(tmp / "n.csv"), str(tmp / "n.txt")], env=dict(os.environ, AIBOTS_LOG_DIR=str(tmp / "нема") + os.sep), capture_output=True, text=True, encoding="utf-8")
chk("відсутній каталог логів: код 0, без винятку", r3.returncode == 0 and "Traceback" not in r3.stderr)

svc = (HERE / "gmc-status-report.service").read_text(encoding="utf-8")
chk("gmc-status-report.service: крок ai_bots_log_report.py з «-» (збій не блокує наступні кроки) і venv-python",
    "ExecStart=-/opt/plutustoys/venv/bin/python3 /opt/plutustoys/ai_bots_log_report.py 14" in svc)
chk("service: крок ai_bots після googlebot і до gsc_report", svc.index("googlebot_log_report.py") < svc.index("ai_bots_log_report.py") < svc.index("gsc_report.py"))
d = (HERE / "daily_files_to_shared.py").read_text(encoding="utf-8")
chk("daily_files_to_shared: ai_bots_daily_/ai_bots_summary_ у PATTERNS (передача у SEO_метрики)", '"ai_bots_daily_"' in d and '"ai_bots_summary_"' in d)

# --- product_hits (запит Shopify-code 25.12.2026): запити ChatGPT-User/OAI-SearchBot на /product-<id>.html, будь-який код
sys.path.insert(0, str(HERE))
import ai_bots_log_report as _ab
_ld = Path(tempfile.mkdtemp())
_today = datetime.now()
def _ln(path, code, ua, days_ago=1):
    t = (_today - timedelta(days=days_ago)).strftime("%d/%b/%Y:10:00:00 +0200")
    return f'1.2.3.4 - - [{t}] "GET {path} HTTP/1.1" {code} 100 "-" "{ua}"\n'
_CG = "Mozilla/5.0 AppleWebKit/537.36 (compatible; ChatGPT-User/1.0; +https://openai.com/bot)"
_OS = "Mozilla/5.0 (compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot)"
_GB = "Mozilla/5.0 (compatible; GPTBot/1.1; +https://openai.com/gptbot)"
(_ld / "access_log").write_text("".join([
    _ln("/product-309003.html", 410, _CG), _ln("/product-309003.html?x=1", 410, _CG), _ln("/product-311704.html", 200, _OS),
    _ln("/product-309003.html", 200, _GB),                      # GPTBot — не попит
    _ln("/product-555.html", 200, _CG, days_ago=30),             # поза вікном
    _ln("/product-rt-9.html", 200, _CG),                         # нечисловий id
    _ln("/category-1.html", 200, _CG),
]), encoding="utf-8")
with gzip.open(_ld / "access_log.1.gz", "wt", encoding="utf-8") as _f:
    _f.write(_ln("/product-311704.html", 410, _CG, 2))
_h = _ab.product_hits(str(_ld) + os.sep, (_today - timedelta(days=14)).date())
chk("product_hits: 309003 → 2 (410, ?query відкинуто, GPTBot не рахується), 311704 → 2 (OAI-SearchBot + .gz); решта (30 діб, rt-, category) ігнорується", _h == {309003: 2, 311704: 2})

print("\nFAIL:" if F else "\nOK: усі перевірки пройдені", *F, sep="\n")
sys.exit(1 if F else 0)
