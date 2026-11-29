# -*- coding: utf-8 -*-
"""ga4_weekly_report.py — щотижневий звіт GA4 + UTM з Apache для SMM (запит SMM 29.11.2026; лише читання).

Читає GA4 Data API (той самий сервіс-акаунт і ресурс, що ga4_report.py) і Apache access_log; пише markdown `reports/gmc/ga4_weekly_<дата>.md`
(приватна папка; `daily_files_to_shared` доставляє його в SEO_метрики/ і додає запис у MARKETING_CHANNEL.md).

Розділи: (1) сеанси/залучені/ключові події/дохід за sessionSourceMedium — 7 діб і накопичувально з 01.11; (2) сторінки входу (landingPagePlusQueryString) для facebook/instagram/youtube/pinterest/chatgpt;
(3) воронка подіями view_item → add_to_cart → begin_checkout → add_shipping_info → add_payment_info → purchase окремо mobile/desktop (події кроків форми — з 28.11); (4) перегляди «Сторінку не знайдено» за днями і топ pagePath;
(5) Apache: унікальні IP за добу за utm_source (не-боти за User-Agent; груба межа).
Одиниці — як віддає GA4 (сеанс, подія, користувач); число без джерела й діапазону дат не пишемо.

CLI: python ga4_weekly_report.py [--from YYYY-MM-DD --to YYYY-MM-DD] [--print] [--if-monday]
  --from/--to  — діапазон «накопичувально» (за замовчуванням 2026-11-01 … вчора); 7-доба завжди = 7 діб до вчора.
  --print      — вивести в stdout, файл НЕ писати (для разового прогону).
  --if-monday  — виконати лише в понеділок (виклик із щоденного ga4_report.py).
"""
import glob
import gzip
import zlib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import ga4_report as g4
import gsc_report as gsc

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

CUM_START = "2026-11-01"
SOCIAL = ("facebook", "instagram", "youtube", "pinterest", "chatgpt")
FUNNEL = ["view_item", "add_to_cart", "begin_checkout", "add_shipping_info", "add_payment_info", "purchase"]
APACHE_LOGDIR = os.environ.get("GA4W_LOG_DIR", "/usr/local/apps/apache2/logs/")
BOT_RE = re.compile(r"bot|crawl|spider|slurp|facebookexternalhit|meta-external|preview|headless|python-requests|curl|wget|go-http|okhttp|monitor|uptime|ahrefs|semrush|bing|yandex|petal|bytespider|scan|probe|check", re.I)
MONTHS = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}
LOG_LINE = re.compile(r'^(\S+) \S+ \S+ \[(\d+)/(\w+)/(\d+):[^\]]*\] "(\w+) (\S+)[^"]*" (\d+) \S+ "([^"]*)" "([^"]*)"')


def _post(session, prop: str, body: dict) -> list:
    d = gsc._check(session.post(f"{g4.API}/properties/{prop}:runReport", json=body, timeout=120))
    return d.get("rows") or []


def _rows(session, prop, start, end, dims, mets, flt=None, limit=50, order_metric=None):
    body = {"dateRanges": [{"startDate": start, "endDate": end}], "dimensions": [{"name": n} for n in dims], "metrics": [{"name": n} for n in mets], "limit": limit}
    if flt:
        body["dimensionFilter"] = flt
    if order_metric:
        body["orderBys"] = [{"metric": {"metricName": order_metric}, "desc": True}]
    out = []
    for r in _post(session, prop, body):
        try:
            out.append(([x.get("value", "") for x in r["dimensionValues"]], [x.get("value", "") for x in r["metricValues"]]))
        except (KeyError, TypeError, AttributeError):
            continue
    return out


def _or_contains(field: str, words) -> dict:
    return {"orGroup": {"expressions": [{"filter": {"fieldName": field, "stringFilter": {"matchType": "CONTAINS", "value": w, "caseSensitive": False}}} for w in words]}}


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _fmt_n(v) -> str:
    x = _num(v)
    return str(int(x)) if x == int(x) else f"{x:.2f}"


def table(headers, rows) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(str(c).replace("|", "/") for c in r) + " |" for r in rows]
    return "\n".join(out)


def key_events_metric(session, prop, start, end) -> str:
    """keyEvents (нова назва) або conversions (стара) — що приймає ресурс."""
    for name in ("keyEvents", "conversions"):
        try:
            _rows(session, prop, start, end, ["sessionSourceMedium"], [name], limit=1)
            return name
        except Exception:  # noqa: BLE001
            continue
    return ""


def sec_channels(session, prop, start, end, label, km) -> str:
    mets = ["sessions", "engagedSessions"] + ([km] if km else []) + ["purchaseRevenue"]
    rows = _rows(session, prop, start, end, ["sessionSourceMedium"], mets, limit=25, order_metric="sessions")
    data = [[d[0][0]] + [_fmt_n(x) for x in d[1]] for d in rows]
    hdr = ["source / medium", "сеанси", "залучені"] + (["ключові події"] if km else []) + ["дохід"]
    tot = [sum(_num(r[1][i]) for r in rows) for i in range(len(mets))]
    data.append(["**разом (топ-25 рядків)**"] + [_fmt_n(x) for x in tot])
    return f"### (1) Канали, {label}: {start} … {end}\n\n" + table(hdr, data)


def sec_landing(session, prop, start, end) -> str:
    rows = _rows(session, prop, start, end, ["sessionSource", "landingPagePlusQueryString"], ["sessions", "engagedSessions"], flt=_or_contains("sessionSource", SOCIAL), limit=40, order_metric="sessions")
    data = [[d[0][0], d[0][1][:80], _fmt_n(d[1][0]), _fmt_n(d[1][1])] for d in rows[:25]]
    return f"### (2) Сторінки входу з соцмереж/chatgpt: {start} … {end}\n\n" + (table(["source", "сторінка входу", "сеанси", "залучені"], data) if data else "_немає сеансів з цих джерел у вікні_")


def sec_funnel(session, prop, start, end, label) -> str:
    flt = {"filter": {"fieldName": "eventName", "inListFilter": {"values": FUNNEL}}}
    rows = _rows(session, prop, start, end, ["deviceCategory", "eventName"], ["eventCount", "totalUsers"], flt=flt, limit=100)
    by = defaultdict(dict)
    for d, m in rows:
        by[d[1]][d[0]] = (_fmt_n(m[0]), _fmt_n(m[1]))
    devs = ["mobile", "desktop"] + sorted({d[0] for d, _ in rows if d[0] not in ("mobile", "desktop")})      # tablet, smart tv, (not set) тощо — не губимо
    data = []
    for ev in FUNNEL:
        row = [ev]
        for dev in devs:
            c = by.get(ev, {}).get(dev)
            row.append(f"{c[0]} подій / {c[1]} корист." if c else "0")
        data.append(row)
    return f"### (3) Воронка подіями, {label}: {start} … {end}\n\n" + table(["подія"] + devs, data) + "\n\n_Події кроків форми (begin_checkout, add_shipping_info, add_payment_info) існують із 28.11 ≈00:16; до цього їх у GA4 нема._"


def sec_404(session, prop, start, end) -> str:
    flt = {"filter": {"fieldName": "pageTitle", "stringFilter": {"matchType": "CONTAINS", "value": "не знайдено", "caseSensitive": False}}}
    days = _rows(session, prop, start, end, ["date"], ["screenPageViews", "totalUsers"], flt=flt, limit=100)
    top = _rows(session, prop, start, end, ["pagePath"], ["screenPageViews"], flt=flt, limit=20, order_metric="screenPageViews")
    dd = sorted([[(d[0][:4] + "-" + d[0][4:6] + "-" + d[0][6:]) if len(d[0]) == 8 else d[0], _fmt_n(m[0]), _fmt_n(m[1])] for d, m in days])
    tp = [[r[0][0][:90], _fmt_n(r[1][0])] for r in top[:15]]
    return (f"### (4) «Сторінку не знайдено» (pageTitle містить «не знайдено»): {start} … {end}\n\n"
            + (table(["дата", "перегляди", "користувачі"], dd) if dd else "_переглядів нема_") + "\n\n"
            + (table(["pagePath (топ)", "перегляди"], tp) if tp else ""))


def _log_files():
    def key(p):
        m = re.search(r"backup-(\d{4}-\d{2}-\d{2})", os.path.basename(p))
        return (0, m.group(1)) if m else (1, os.path.basename(p))
    return sorted(glob.glob(APACHE_LOGDIR + "access_log*"), key=key)


def sec_apache(start: date, end: date) -> str:
    """Унікальні IP за добу за utm_source (GET сторінок, не-боти за UA). Лише лічильники, без IP у виводі."""
    per_day = defaultdict(lambda: defaultdict(set))
    allday = defaultdict(set)
    files = _log_files()
    if not files:
        return "### (5) Apache: логів немає (`" + APACHE_LOGDIR + "`)"
    for p in files:
        try:
            f = gzip.open(p, "rt", errors="replace") if p.endswith(".gz") else open(p, errors="replace")
        except OSError:
            continue
        try:    # обрізаний/битий .gz при ротації — беремо прочитане, секцію не губимо
            with f:
                for line in f:
                    m = LOG_LINE.match(line)
                    if not m:
                        continue
                    ip, d, mon, y, method, path, code, ref, ua = m.groups()
                    try:
                        day = date(int(y), MONTHS[mon], int(d))
                    except (KeyError, ValueError):
                        continue
                    if not (start <= day <= end) or method != "GET" or code[0] in "45" or BOT_RE.search(ua):
                        continue
                    pth = path.split("?")[0]
                    if not (pth == "/" or pth.endswith(".html") or pth.startswith(("/product-", "/category-"))):
                        continue
                    allday[day].add(ip)
                    us = (parse_qs(urlparse(path).query).get("utm_source") or [""])[0].lower()
                    for s in SOCIAL + ("reels",):
                        if us and s in us:
                            per_day[day][s].add(ip)
        except (OSError, EOFError, zlib.error, gzip.BadGzipFile):
            pass
    tot = defaultdict(set)
    for dday, srcs in per_day.items():
        for s, ips in srcs.items():
            tot[s] |= ips
    data = [[s, len(tot.get(s, ()))] for s in SOCIAL + ("reels",)]
    n_days = (end - start).days + 1
    avg = round(sum(len(v) for v in allday.values()) / max(1, n_days))
    return (f"### (5) Apache: унікальні IP за utm_source, {start} … {end}\n\n" + table(["utm_source", "унік. IP за період"], data)
            + f"\n\nВсі не-боти: у середньому {avg} унік. IP/добу (за User-Agent, груба межа).")


def build_report(session, prop: str, today: date, cum_from: str = CUM_START, cum_to: str = None) -> str:
    end7 = today - timedelta(days=1)
    start7 = end7 - timedelta(days=6)
    cum_to = cum_to or end7.isoformat()
    km = key_events_metric(session, prop, start7.isoformat(), end7.isoformat())
    parts = [f"## GA4 + Apache — тижневий звіт {today.isoformat()} (читання; ресурс GA4 {prop})",
             "Джерело GA4 — Data API (сеанси/події як віддає GA4, не унікальні люди); вікна — 7 діб до вчора і накопичувально.",
             sec_channels(session, prop, start7.isoformat(), end7.isoformat(), "7 діб", km),
             sec_channels(session, prop, cum_from, cum_to, "накопичувально", km),
             sec_landing(session, prop, cum_from, cum_to),
             sec_funnel(session, prop, start7.isoformat(), end7.isoformat(), "7 діб"),
             sec_funnel(session, prop, cum_from, cum_to, "накопичувально"),
             sec_404(session, prop, start7.isoformat(), end7.isoformat())]
    try:
        parts.append(sec_apache(start7, end7))
    except Exception as e:  # noqa: BLE001
        parts.append(f"### (5) Apache: не вдалось ({type(e).__name__})")
    return "\n\n".join(parts) + "\n"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--if-monday" in argv and date.today().weekday() != 0:
        return 0
    g4._load_env()
    prop = g4.property_id()
    if not prop:
        print("[ga4_weekly] GA4_PROPERTY_ID не задано — пропуск")
        return 0
    cf = argv[argv.index("--from") + 1] if "--from" in argv else CUM_START
    ct = argv[argv.index("--to") + 1] if "--to" in argv else None
    try:
        session = g4.make_session()
        md = build_report(session, prop, date.today(), cf, ct)
        if "--print" in argv:
            print(md)
            return 0
        p = g4.OUT_DIR / f"ga4_weekly_{date.today():%Y-%m-%d}.md"
        tmp = p.with_suffix(".md.tmp")
        tmp.write_text(md, encoding="utf-8")
        os.replace(tmp, p)
        print(f"[ga4_weekly] {p.name}: {len(md)} символів")
        return 0
    except Exception as e:  # noqa: BLE001
        gsc._alert("ga4_weekly_fail", f"⚠️ ga4_weekly_report: збій ({type(e).__name__}: {str(e)[:140]})")
        print(f"[ga4_weekly] збій: {type(e).__name__}: {str(e)[:140]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
