# -*- coding: utf-8 -*-
"""gsc_report.py — щоденний знімок Google Search Console для SEO-агента (лише читання; запит SEO 15.10.2026, власник дозволив доступ: «даю»).

Сервіс-акаунт plutustoys-gmc-reader@… доданий у GSC властивість https://plutustoys.com.ua/ з рівнем «Обмежений доступ» (read-only); scope webmasters.readonly; ключ той самий, що в gmc_status_report (KEY_FILE).
Потрібно ОДНОРАЗОВО ввімкнути «Google Search Console API» у GCP-проєкті (дія власника в консолі: APIs & Services → Library → Google Search Console API → Enable). Поки API вимкнено — скрипт мовчки пише підказку й завершується кодом 0 (без алерту).

ВИХІД (приватна папка reports/gmc/, не публікується; YYYY-MM-DD = дата запуску):
  • gsc_query_page_YYYY-MM-DD.csv — searchanalytics.query за ОДНУ добу з відставанням 3 дні (дані GSC фінальні з ~2–3 днів): dimensions=query,page; clicks, impressions, ctr, position. До GSC_ROWS_MAX рядків.
  • gsc_daily_YYYY-MM-DD.csv — searchanalytics.query dimensions=date за 90 днів (до «сьогодні−3»): clicks, impressions, ctr, position.
  • gsc_sitemaps_YYYY-MM-DD.csv — sitemaps.list: path, lastSubmitted, lastDownloaded, isPending, errors, warnings, type, submitted (по кожному з 5 sitemap). Поле `indexed` Google позначив deprecated (завжди порожнє/0) — НЕ збираємо: індексацію дивитись у gsc_inspect (coverageState).
  • gsc_90d_by_page_YYYY-MM-DD.csv (з 05.12.2026: ті самі 90 діб, розріз лише по сторінці — без втрати анонімізованих запитів) і gsc_keep_ids.json (щодоби з найновішого 90d-файлу; див. part_keep_ids).
  • gsc_90d_query_page_YYYY-MM-DD.csv + gsc_90d_queries_YYYY-MM-DD.csv (з 15.11.2026) — 90-добовий витяг запит×сторінка / запит для SEO; щопонеділка або якщо найновіший старший за 7 діб; кінець вікна = остання доба з ФІНАЛЬНИМИ даними. query_page: якщо доба «сьогодні−3» порожня (GSC ще не фінальна) — відкат до 3 діб назад, date = реальна доба.
  • gsc_inspect_YYYY-MM-DD.csv — URL Inspection API (urlInspection.index.inspect) для перших INSPECT_N URL з sitemap-priority.xml: coverageState, indexingState, lastCrawlTime, googleCanonical, pageFetchState, robotsTxtState. Лише читання, без «запитів на індексацію».
Кожна частина незалежна: збій однієї не скасовує інших. Збій (не «API вимкнено») — Telegram-алерт з throttle. Код виходу: 0, якщо хоч одна частина записана або API вимкнено; 1 — якщо жодна частина не вдалась через помилку.
CLI: python gsc_report.py [--check]    # --check: один запит sites.list, нічого не пише
"""
import csv
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import gsc_extra

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
KEY_FILE = Path(os.environ.get("GMC_SERVICE_ACCOUNT_FILE", "/opt/plutustoys/.secrets/gmc_service_account.json"))
OUT_DIR = Path(os.environ.get("GMC_REPORT_DIR", str(HERE / "reports" / "gmc")))
SITE_URL = os.environ.get("GSC_SITE_URL", "https://plutustoys.com.ua/")
SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
API = "https://www.googleapis.com/webmasters/v3"
INSPECT_API = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
PRIORITY_SITEMAP = os.environ.get("GSC_PRIORITY_SITEMAP", "https://plutustoys.com.ua/sitemap-priority.xml")
LAG_DAYS = 3
DAILY_DAYS = 90
ROW_LIMIT = 25000            # максимум API на сторінку
ROWS_MAX = int(os.environ.get("GSC_ROWS_MAX", "100000"))     # запобіжник пагінації
INSPECT_N = 100
INSPECT_BUDGET_SEC = int(os.environ.get("GSC_INSPECT_BUDGET_SEC", "700"))      # загальний бюджет часу inspect: служба має TimeoutStartSec=1500 на всі кроки (GMC ≈2–3 хв + Googlebot ≈1 хв + inspect ≈6 с на URL → 100 URL ≈600 с, виміряно живо 15.10); повільний Google не повинен вбити сусідні кроки

QP_FIELDS = ["date", "query", "page", "clicks", "impressions", "ctr", "position"]
DAILY_FIELDS = ["date", "clicks", "impressions", "ctr", "position"]
SITEMAP_FIELDS = ["path", "lastSubmitted", "lastDownloaded", "isPending", "isSitemapsIndex", "errors", "warnings", "type", "submitted"]
INSPECT_FIELDS = ["url", "verdict", "coverageState", "indexingState", "lastCrawlTime", "googleCanonical", "userCanonical", "pageFetchState", "robotsTxtState"]


class ApiDisabled(Exception):
    """Search Console API не ввімкнено в GCP-проєкті (SERVICE_DISABLED) — очікувана ситуація до дії власника."""


def _alert(key: str, text: str) -> None:
    try:
        from telegram_notify import send_throttled_alert
        send_throttled_alert(key, text, cooldown_sec=24 * 60 * 60)
    except Exception as e:  # noqa: BLE001
        print(f"[gsc_report] сигнал не надіслано: {type(e).__name__}", file=sys.stderr)


def make_session():
    try:
        from google.oauth2 import service_account
        from google.auth.transport.requests import AuthorizedSession
    except ImportError:
        raise SystemExit("[gsc_report] нема пакета google-auth: /opt/plutustoys/venv/bin/pip install google-auth")
    creds = service_account.Credentials.from_service_account_file(str(KEY_FILE), scopes=[SCOPE])
    return AuthorizedSession(creds)


def _check(r):
    """HTTP-відповідь → дані або виняток; SERVICE_DISABLED → ApiDisabled; без тексту відповіді в винятку (може містити ідентифікатори проєкту, але не секрети)."""
    code = getattr(r, "status_code", 200)
    if code >= 400:
        try:
            err = r.json().get("error", {})
        except Exception:  # noqa: BLE001
            err = {}
        reasons = {str(x.get("reason")) for x in (err.get("errors") or []) if isinstance(x, dict)}
        reasons |= {str(d.get("reason")) for d in (err.get("details") or []) if isinstance(d, dict)}
        if code == 403 and ("accessNotConfigured" in reasons or "SERVICE_DISABLED" in reasons):
            raise ApiDisabled()
        raise RuntimeError(f"HTTP {code}: {str(err.get('message', ''))[:160]}")
    return r.json()


def _site_path(site_url: str) -> str:
    return quote(site_url, safe="")


def query_rows(session, start: str, end: str, dimensions: list, site_url: str = SITE_URL, rows_max: int = ROWS_MAX):
    """searchanalytics.query з пагінацією startRow; повертає список {keys, clicks, impressions, ctr, position}."""
    url = f"{API}/sites/{_site_path(site_url)}/searchAnalytics/query"
    out, start_row = [], 0
    while len(out) < rows_max:
        body = {"startDate": start, "endDate": end, "dimensions": dimensions, "rowLimit": ROW_LIMIT, "startRow": start_row, "dataState": "final"}
        d = _check(session.post(url, json=body, timeout=120))
        rows = d.get("rows") or []
        out.extend(rows)
        if len(rows) < ROW_LIMIT:
            break
        start_row += ROW_LIMIT
    return out[:rows_max]


def _fmt(x, nd=4):
    try:
        return round(float(x), nd)
    except (TypeError, ValueError):
        return ""


def write_csv(path: Path, fields: list, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(fields)
        w.writerows(rows)
    os.replace(tmp, path)


QP_FALLBACK_DAYS = 3      # скільки днів назад шукати останню добу з фінальними даними, якщо «сьогодні−LAG_DAYS» ще порожня (15.11: GSC не віддав фінальні дані за 11.11 на ранок 14.11 → зріз був порожній)


def part_query_page(session, today: datetime, out_dir: Path):
    day = (today - timedelta(days=LAG_DAYS)).strftime("%Y-%m-%d")
    rows = []
    for extra in range(0, QP_FALLBACK_DAYS + 1):
        d = (today - timedelta(days=LAG_DAYS + extra)).strftime("%Y-%m-%d")
        rows = query_rows(session, d, d, ["query", "page"])
        if rows:
            day = d       # колонка date у файлі — реальна доба даних (може бути раніша за «сьогодні−3»)
            break
    data =[[day, r["keys"][0], r["keys"][1], r.get("clicks", 0), r.get("impressions", 0), _fmt(r.get("ctr")), _fmt(r.get("position"), 2)] for r in rows if len(r.get("keys") or []) == 2]
    p = out_dir / f"gsc_query_page_{today:%Y-%m-%d}.csv"
    write_csv(p, QP_FIELDS, data)
    return p, len(data)


def part_daily(session, today: datetime, out_dir: Path):
    end = (today - timedelta(days=LAG_DAYS)).strftime("%Y-%m-%d")
    start = (today - timedelta(days=LAG_DAYS + DAILY_DAYS - 1)).strftime("%Y-%m-%d")
    rows = query_rows(session, start, end, ["date"])
    data = sorted([[r["keys"][0], r.get("clicks", 0), r.get("impressions", 0), _fmt(r.get("ctr")), _fmt(r.get("position"), 2)] for r in rows if r.get("keys")])
    p = out_dir / f"gsc_daily_{today:%Y-%m-%d}.csv"
    write_csv(p, DAILY_FIELDS, data)
    return p, len(data)


def part_sitemaps(session, today: datetime, out_dir: Path, site_url: str = SITE_URL):
    d = _check(session.get(f"{API}/sites/{_site_path(site_url)}/sitemaps", timeout=60))
    data = []
    for s in d.get("sitemap") or []:
        contents = s.get("contents") or [{}]
        for c in contents:
            data.append([s.get("path", ""), s.get("lastSubmitted", ""), s.get("lastDownloaded", ""), s.get("isPending", ""), s.get("isSitemapsIndex", ""), s.get("errors", 0), s.get("warnings", 0), c.get("type", ""), c.get("submitted", "")])
    p = out_dir / f"gsc_sitemaps_{today:%Y-%m-%d}.csv"
    write_csv(p, SITEMAP_FIELDS, data)
    return p, len(data)


def priority_urls(n: int | None = INSPECT_N, sitemap_url: str = PRIORITY_SITEMAP) -> list:
    """Перші n <loc> зі sitemap-priority.xml нашого ж сайту (стабільний порядок файлу; n=None — усі); нема файлу/мережі → []."""
    try:
        with urllib.request.urlopen(sitemap_url, timeout=30) as r:
            xml = r.read().decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001
        print(f"[gsc_report] priority-sitemap не прочитано: {type(e).__name__}", file=sys.stderr)
        return []
    locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml)
    return locs if n is None else locs[:n]


def inspect_url(session, url: str, site_url: str = SITE_URL) -> list:
    d = _check(session.post(INSPECT_API, json={"inspectionUrl": url, "siteUrl": site_url}, timeout=60))
    ix = ((d.get("inspectionResult") or {}).get("indexStatusResult")) or {}
    return [url, ix.get("verdict", ""), ix.get("coverageState", ""), ix.get("indexingState", ""), ix.get("lastCrawlTime", ""), ix.get("googleCanonical", ""), ix.get("userCanonical", ""), ix.get("pageFetchState", ""), ix.get("robotsTxtState", "")]


def part_inspect(session, today: datetime, out_dir: Path, urls=None, budget_sec: int = INSPECT_BUDGET_SEC):
    all_urls = None
    if urls is None:
        all_urls = priority_urls(None)                                   # усі priority-URL (≈680)
        urls = gsc_extra.inspect_chunk(all_urls, today.date())           # порція ≈1/7 на сьогодні: за 7 діб — усі (запит SEO 19.10)
    if not urls:
        raise RuntimeError("порожній перелік URL із priority-sitemap")
    data, errs, first_err = [], 0, ""
    t0 = time.monotonic()
    for i, u in enumerate(urls):
        if time.monotonic() - t0 > budget_sec:
            print(f"[gsc_report] inspect: бюджет {budget_sec} с вичерпано, перевірено {i} з {len(urls)} URL", file=sys.stderr)
            break
        try:
            data.append(inspect_url(session, u))
        except ApiDisabled:
            raise
        except Exception as e:  # noqa: BLE001 — один URL не валить решту
            errs += 1
            first_err = first_err or f"{type(e).__name__}: {str(e)[:120]}"
            data.append([u, f"ERROR {type(e).__name__}", "", "", "", "", "", "", ""])
    if data and errs == len(data):
        raise RuntimeError(f"URL Inspection: усі {errs} запитів із помилкою; перша: {first_err}")
    if not data:
        raise RuntimeError("URL Inspection: бюджет часу вичерпано до першого запиту")
    p = out_dir / f"gsc_inspect_{today:%Y-%m-%d}.csv"
    write_csv(p, INSPECT_FIELDS, data)
    # накопичувальна історія «перший день проіндексовано» + щоденний рядок «проіндексовано X з Y»
    hp = out_dir / "gsc_inspect_history.csv"
    hist = gsc_extra.update_inspect_history(gsc_extra.load_inspect_history(hp), data, today.date())
    write_csv(hp, gsc_extra.INSPECT_HISTORY_FIELDS, [[h.get(k, "") for k in gsc_extra.INSPECT_HISTORY_FIELDS] for h in hist.values()])
    line = gsc_extra.indexed_line(hist, len(all_urls) if all_urls is not None else len(urls), today.date())
    (out_dir / f"gsc_inspect_summary_{today:%Y-%m-%d}.txt").write_text(line + "\n", encoding="utf-8")
    print(f"[gsc_report] {line}")
    return p, len(data)


def part_weekly_summary(session, today: datetime, out_dir: Path):
    end = (today - timedelta(days=LAG_DAYS)).date()
    rows = query_rows(session, gsc_extra.FIRST_WEEK.isoformat(), end.isoformat(), ["date", "query", "page"])
    data = gsc_extra.weekly_summary_rows(rows, end, gsc_extra.load_watchlist())
    p = out_dir / f"gsc_weekly_summary_{today:%Y-%m-%d}.csv"
    write_csv(p, gsc_extra.WEEKLY_FIELDS, data)
    return p, len(data)


def part_verification(session, today: datetime, out_dir: Path):
    """Guard верифікацій (інцидент 18.10: зникло підтвердження GSC). 🚩-рядки підхопить daily_files_to_shared → SEO_CHANNEL."""
    try:
        sites = [x.get("siteUrl") for x in (_check(session.get(f"{API}/sites", timeout=60)).get("siteEntry") or [])]
    except ApiDisabled:
        raise
    except Exception as e:  # noqa: BLE001 — збій запиту ≠ «властивості нема»
        sites = None
        sites_err = f"{type(e).__name__}"
    lines = gsc_extra.check_verification(gsc_extra.http_fetch, sites, SITE_URL)       # sites=None → «пропущено», без хибного ✅
    p = out_dir / f"gsc_verification_{today:%Y-%m-%d}.txt"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p, len(lines)


QP90_FIELDS = ["start", "end", "query", "page", "clicks", "impressions", "ctr", "position"]
Q90_FIELDS = ["start", "end", "query", "clicks", "impressions", "ctr", "position"]
PG90_FIELDS = ["start", "end", "page", "clicks", "impressions", "ctr", "position"]


def _latest_final_date(session, today: datetime):
    """Остання доба, за яку GSC вже віддає ФІНАЛЬНІ дані (dimensions=date за останні ~10 діб); None — даних нема."""
    start = (today - timedelta(days=LAG_DAYS + 10)).strftime("%Y-%m-%d")
    end = (today - timedelta(days=LAG_DAYS)).strftime("%Y-%m-%d")
    dates = sorted(r["keys"][0] for r in query_rows(session, start, end, ["date"]) if r.get("keys"))
    return dates[-1] if dates else None


def part_90d(session, today: datetime, out_dir: Path):
    """90-добовий витяг «запит×сторінка» й «запит» для SEO (запит 15.11: щотижня, формат як 10.11). Пишеться в понеділок, а також якщо такого файлу в теці ще нема.
    Кінець вікна = остання доба з фінальними даними (а не сліпо «сьогодні−3»)."""
    stamps = [datetime.strptime(m.group(1), "%Y-%m-%d") for m in (re.search(r"(\d{4}-\d{2}-\d{2})", f.name) for f in out_dir.glob("gsc_90d_query_page_*.csv")) if m]
    if today.weekday() != 0 and stamps and (today - max(stamps)).days < 7:      # не понеділок і свіжий файл (<7 діб) є; якщо понеділкова спроба впала — повторюємо щодня, поки найновіший не молодший за 7 діб (аудит #1499)
        return out_dir / "gsc_90d_query_page_(пропущено: свіжий є)", 0
    end_s = _latest_final_date(session, today)
    if not end_s:
        raise RuntimeError("GSC не віддав жодної фінальної доби за останні ~10 діб")
    end_d = datetime.strptime(end_s, "%Y-%m-%d")
    start_s = (end_d - timedelta(days=89)).strftime("%Y-%m-%d")
    qp = [[start_s, end_s, r["keys"][0], r["keys"][1], r.get("clicks", 0), r.get("impressions", 0), _fmt(r.get("ctr")), _fmt(r.get("position"), 2)]
          for r in query_rows(session, start_s, end_s, ["query", "page"]) if len(r.get("keys") or []) == 2]
    q = [[start_s, end_s, r["keys"][0], r.get("clicks", 0), r.get("impressions", 0), _fmt(r.get("ctr")), _fmt(r.get("position"), 2)]
         for r in query_rows(session, start_s, end_s, ["query"]) if len(r.get("keys") or []) == 1]
    write_csv(out_dir / f"gsc_90d_queries_{today:%Y-%m-%d}.csv", Q90_FIELDS, q)
    p = out_dir / f"gsc_90d_query_page_{today:%Y-%m-%d}.csv"
    write_csv(p, QP90_FIELDS, qp)                                  # спершу два старі файли (їх читає SEO): збій нового розрізу нижче їх не зачіпає
    # розріз ЛИШЕ по сторінці (05.12.2026, аудит #2557): у запит×сторінка GSC прибирає анонімізовані запити — на вікні 28 діб (23.09–20.10, SEO_метрики/2026-10-22) там лише 532 із 2433 старих адрес Prom із показами;
    # keep_ids бере цей файл як джерело, query_page лишається запасним. Збій цього запиту не валить частину: два файли вище вже записані, алерт іде окремо.
    try:
        pg = [[start_s, end_s, r["keys"][0], r.get("clicks", 0), r.get("impressions", 0), _fmt(r.get("ctr")), _fmt(r.get("position"), 2)]
              for r in query_rows(session, start_s, end_s, ["page"]) if len(r.get("keys") or []) == 1]
        write_csv(out_dir / f"gsc_90d_by_page_{today:%Y-%m-%d}.csv", PG90_FIELDS, pg)
    except ApiDisabled:
        raise
    except Exception as e:  # noqa: BLE001
        print(f"[gsc_report] 90d by_page: збій {type(e).__name__}: {str(e)[:150]}", file=sys.stderr)
        _alert("gsc_report_by_page", f"⚠️ gsc_report: 90-добовий розріз по сторінках не зібрано ({type(e).__name__}) — gsc_keep_ids.json лишається на запасному джерелі query_page (вужчий список).")
    return p, len(qp)


KEEP_IDS_FILE = "gsc_keep_ids.json"
LINKS_CACHE = Path(os.environ.get("GSC_LINKS_CACHE", str(HERE / "own_product_links_cache.json")))      # {toysi_id: {prom_id, url_text}}
_SITE_PAGE_RE = re.compile(r"^https?://[^/]+/product-([1-9][0-9]{0,11})\.html$")      # НОВІ адреси сайту /product-<id>.html (id = pid збірки; запит Shopify-code 25.12.2026)
AI_DEMAND_DAYS = 14                                                    # вікно запитів ШІ-ботів (ChatGPT-User, OAI-SearchBot) для keep_ids
_PROM_PAGE_RE = re.compile(r"^https?://[^/]+/(?:(?:ua|ru)/)?p(\d+)-")      # старі адреси Prom: /p<id>-…, /ua/p<id>-…, /ru/p<id>-… (як RewriteRule у deploy/activate_site_apache.sh; регістрозалежно, як в Apache)


def _newest_90d_source(out_dir: Path):
    """Найновіший 90d-файл із датою в імені: gsc_90d_by_page_* (усі сторінки, без анонімізації) має перевагу над gsc_90d_query_page_* при однаковій даті й коли новіший."""
    best = None
    for pat, rank in (("gsc_90d_query_page_*.csv", 0), ("gsc_90d_by_page_*.csv", 1)):
        for f in out_dir.glob(pat):
            m = re.search(r"(\d{4}-\d{2}-\d{2})", f.name)
            if m and (best is None or (m.group(1), rank) > best[0]):
                best = ((m.group(1), rank), f)
    return best[1] if best else None


def _ai_product_hits(today: datetime) -> dict:
    """{id: запитів ChatGPT-User/OAI-SearchBot на /product-<id>.html за AI_DEMAND_DAYS діб} з access_log Apache (ai_bots_log_report.product_hits; будь-який код, і 410).
    Нема логів (ноутбук) чи збій читання → {} і рядок у stderr: keep_ids не падає через необов'язкове джерело."""
    try:
        import ai_bots_log_report as ab
        if not os.path.isdir(ab.LOGDIR):
            return {}
        hits = ab.product_hits(ab.LOGDIR, (today - timedelta(days=AI_DEMAND_DAYS)).date())
        if not hits:
            print(f"[gsc_report] keep_ids: запитів ChatGPT-User/OAI-SearchBot на /product-<id>.html за {AI_DEMAND_DAYS} діб не знайдено (логи {ab.LOGDIR}) — перевірити, що логи читаються", file=sys.stderr)
        return hits
    except Exception as e:  # noqa: BLE001 — необов'язкове джерело
        print(f"[gsc_report] keep_ids: запити ШІ-ботів не прочитано ({type(e).__name__}: {str(e)[:120]})", file=sys.stderr)
        return {}


def part_keep_ids(session, today: datetime, out_dir: Path):
    """gsc_keep_ids.json (запит Shopify-code/SEO 05.12.2026): toysi_id, у яких старі адреси Prom /p<id>-, /ua/p<id>-, /ru/p<id>- мали покази в 90-добовому вікні — збірка сайту
    ЧИТАТИМЕ цей список (окремий PR Shopify-code), щоб утримувати картки знятих товарів (retained). Нових запитів до API НЕ робить: береться НАЙНОВІШИЙ 90d-файл, який пише part_90d (щопонеділка):
    gsc_90d_by_page_*.csv (розріз лише по сторінці; у запит×сторінка GSC прибирає анонімізовані запити — на виміряному вікні 28 діб там лише 22 % таких адрес), а до першого такого файлу —
    запасний gsc_90d_query_page_*.csv (тоді список вужчий; поле "dimensions" це показує).
    Формат: {"generated","window_days":90,"window_end","source","dimensions","unmapped_prom_ids":N,"items":{"<toysi_id>":{"prom_ids":[…],"impressions":N,"clicks":N}}}, items за toysi_id (рядок) зростанням;
    лише impressions>0; prom_id без запису в own_product_links_cache.json пропускається й лічиться в unmapped_prom_ids. window_end = кінець вікна джерела (generated — дата запуску, не свіжість даних).
    Нема 90d-файлу або кешу посилань, або джерело не дало жодної старої адреси — нічого не пишемо (0 рядків; наявний файл НЕ затирається, збірка сама ігнорує його старше за 14 діб).
    Нема колонок page/impressions у джерелі або непарсовний кеш → виняток (алерт gsc_report_part)."""
    src = _newest_90d_source(out_dir)
    if src is None:
        return out_dir / (KEEP_IDS_FILE + " (пропущено: нема gsc_90d_*)"), 0
    if not LINKS_CACHE.exists():
        print(f"[gsc_report] keep_ids: нема {LINKS_CACHE} — файл не оновлено", file=sys.stderr)
        return out_dir / (KEEP_IDS_FILE + " (пропущено: нема own_product_links_cache.json)"), 0
    cache = json.loads(LINKS_CACHE.read_text(encoding="utf-8"))
    by_prom = {}
    for tid, rec in cache.items():
        pid = str((rec or {}).get("prom_id") or "").strip()
        if pid.isdigit():
            by_prom.setdefault(pid, []).append(str(tid))
    per_prom = {}                                                     # prom_id → [impressions, clicks]
    per_site = {}                                                     # id сайту (з /product-<id>.html) → [impressions, clicks]
    window_end = ""
    with open(src, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        if not {"page", "impressions"} <= set(rd.fieldnames or []):
            raise RuntimeError(f"{src.name}: нема колонок page/impressions (заголовок: {rd.fieldnames}) — формат джерела змінився")
        for r in rd:
            window_end = max(window_end, (r.get("end") or "").strip())
            page = (r.get("page") or "").strip()
            m = _PROM_PAGE_RE.match(page)
            ms = None if m else _SITE_PAGE_RE.match(page)
            if not m and not ms:
                continue
            try:
                imp, clk = int(float(r.get("impressions") or 0)), int(float(r.get("clicks") or 0))
            except (ValueError, OverflowError):
                continue
            a = (per_prom if m else per_site).setdefault((m or ms).group(1), [0, 0])
            a[0] += imp
            a[1] += clk
    if not per_prom and not per_site:
        print(f"[gsc_report] keep_ids: {src.name} без жодної старої адреси Prom — наявний {KEEP_IDS_FILE} не затирається", file=sys.stderr)
        _alert("gsc_report_keep_ids", f"⚠️ gsc_report: {src.name} без жодної старої адреси Prom — {KEEP_IDS_FILE} не оновлено (збірка ігнорує його старше за 14 діб).")
        return out_dir / (KEEP_IDS_FILE + " (пропущено: джерело порожнє)"), 0
    items, unmapped = {}, 0
    for pid, (imp, clk) in per_prom.items():
        if imp <= 0:
            continue
        tids = by_prom.get(pid)
        if not tids:
            unmapped += 1
            continue
        for tid in tids:
            it = items.setdefault(tid, {"prom_ids": [], "impressions": 0, "clicks": 0})
            it["prom_ids"].append(pid)
            it["impressions"] += imp
            it["clicks"] += clk
    if per_prom and not items:                                        # стара адреса Prom була, а жодна не зіставилась (кеш порожній/зіпсований) — як і раніше: алерт, файл не затираємо (аудит #3009)
        print(f"[gsc_report] keep_ids: у {src.name} жодна стара адреса Prom не зіставилась з кешем (unmapped {unmapped}) — наявний {KEEP_IDS_FILE} не затирається", file=sys.stderr)
        _alert("gsc_report_keep_ids", f"⚠️ gsc_report: у {src.name} жодна стара адреса Prom не зіставилась з own_product_links_cache.json (unmapped {unmapped}) — {KEEP_IDS_FILE} не оновлено.")
        return out_dir / (KEEP_IDS_FILE + " (пропущено: нічого не зіставлено)"), 0
    for sid, (imp, clk) in per_site.items():                          # нові адреси сайту: id уже сайтовий, кеш Prom не потрібен
        if imp <= 0:
            continue
        it = items.setdefault(sid, {"prom_ids": [], "impressions": 0, "clicks": 0})
        it["impressions"] += imp
        it["clicks"] += clk
    if not items:
        print(f"[gsc_report] keep_ids: у {src.name} жодна адреса не зіставилась з кешем (unmapped {unmapped}) — наявний {KEEP_IDS_FILE} не затирається", file=sys.stderr)
        _alert("gsc_report_keep_ids", f"⚠️ gsc_report: у {src.name} жодна стара адреса Prom не зіставилась з own_product_links_cache.json (unmapped {unmapped}) — {KEEP_IDS_FILE} не оновлено.")
        return out_dir / (KEEP_IDS_FILE + " (пропущено: нічого не зіставлено)"), 0
    # ШІ-боти (ChatGPT-User/OAI-SearchBot) за 14 діб — ПІСЛЯ перевірки «GSC щось дав»: логи не маскують зламаний GSC-/Prom-конвеєр
    for sid, n in _ai_product_hits(today).items():
        it = items.setdefault(str(sid), {"prom_ids": [], "impressions": 0, "clicks": 0})
        it["impressions"] += max(1, int(n))
    for it in items.values():
        it["prom_ids"].sort()
    doc = {"generated": f"{today:%Y-%m-%d}", "window_days": 90, "window_end": window_end, "source": src.name,
           "dimensions": ["page"] if "by_page" in src.name else ["query", "page"], "unmapped_prom_ids": unmapped,
           "items": {k: items[k] for k in sorted(items)}}
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / KEEP_IDS_FILE
    try:
        old = json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except (OSError, ValueError):
        old = None                                                  # зіпсований попередній — не тримає нового
    if not isinstance(old, dict):
        old = None                                                  # валідний JSON не-словник ([1], null) теж не тримає нового
    if old and old.get("dimensions") == ["page"] and doc["dimensions"] != ["page"]:
        print(f"[gsc_report] keep_ids: {src.name} вужчий за наявний by_page-файл — не затираємо", file=sys.stderr)
        _alert("gsc_report_keep_ids", f"⚠️ gsc_report: джерело {src.name} (запит×сторінка, ≈22 % адрес) лишилось замість by_page — {KEEP_IDS_FILE} не затерто вужчим списком (by_page-розріз не зібрано?).")
        return out_dir / (KEEP_IDS_FILE + " (пропущено: вужче джерело)"), 0
    if old and len(items) < len(old.get("items") or {}):
        print(f"[gsc_report] keep_ids: items {len(old.get('items') or {})} → {len(items)} (вікно {old.get('window_end')} → {window_end})", file=sys.stderr)      # лише слід: поріг стиснення — з виміряного розподілу за кілька понеділків, не з голови
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    os.replace(tmp, p)
    return p, len(items)


PARTS = [("query_page", part_query_page), ("daily", part_daily), ("sitemaps", part_sitemaps), ("90d", part_90d), ("keep_ids", part_keep_ids), ("inspect", part_inspect),
         ("weekly_summary", part_weekly_summary), ("verification", part_verification)]


def run(session=None, out_dir: Path | None = None, now: datetime | None = None) -> int:
    now = now or datetime.now()
    out_dir = Path(out_dir or OUT_DIR)
    if session is None:
        if not KEY_FILE.exists():
            print(f"[gsc_report] нема ключа {KEY_FILE} — звіт не збирається")
            return 0
        try:
            session = make_session()
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001
            print(f"[gsc_report] ключ не прочитано: {type(e).__name__}", file=sys.stderr)
            _alert("gsc_report_key", "⚠️ gsc_report: ключ сервіс-акаунта не прочитано (перевірити файл) — знімок Search Console не зібрано.")
            return 1
    ok, failed = [], []
    for name, fn in PARTS:
        try:
            p, n = fn(session, now, out_dir)
            ok.append(name)
            print(f"[gsc_report] {name}: {n} рядків → {p.name}")
        except ApiDisabled:
            print("[gsc_report] Search Console API не ввімкнено в GCP-проєкті: APIs & Services → Library → «Google Search Console API» → Enable (дія власника). Знімок не зібрано.")
            return 0
        except Exception as e:  # noqa: BLE001
            failed.append(f"{name} ({type(e).__name__}: {str(e)[:140]})")
            print(f"[gsc_report] {name}: збій {type(e).__name__}: {str(e)[:150]}", file=sys.stderr)
    if failed:
        _alert("gsc_report_part", f"⚠️ gsc_report: частини знімка Search Console не зібрано: {', '.join(failed)} (зібрано: {', '.join(ok) or 'нічого'}).")
    return 0 if ok else 1


def check(session=None) -> int:
    session = session or make_session()
    try:
        d = _check(session.get(f"{API}/sites", timeout=60))
    except ApiDisabled:
        print("[gsc_report] API вимкнено (Enable у GCP-консолі)")
        return 2
    sites = [s.get("siteUrl") for s in d.get("siteEntry") or []]
    print(f"[gsc_report] доступні властивості: {sites}; наша {SITE_URL} {'є' if SITE_URL in sites else 'НЕМАЄ'}")
    return 0 if SITE_URL in sites else 1


if __name__ == "__main__":
    sys.exit(check() if "--check" in sys.argv else run())
