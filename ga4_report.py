# -*- coding: utf-8 -*-
"""ga4_report.py — щоденний знімок Google Analytics 4 «звідки приходять сесії і покупки» (лише читання; запит SMM/власника 15.11.2026: виміряти рекламу блогера по utm).

ЧОМУ. Тег GA4 стоїть на сайті з 21.10 (site/build_site.py analytics_head), але ЧИТАЧА не було: цифри з utm_source=tiktok/instagram/… ніхто не міг побачити. Цей скрипт — читач.
ДОСТУП (одноразово, дії ВЛАСНИКА): (1) GA4 → Адміністратор → Доступ до ресурсу → додати e-mail сервіс-акаунта (той самий, що читає Search Console/GMC; `client_email` у gmc_service_account.json) з роллю «Глядач»;
(2) у GCP-проєкті цього акаунта ввімкнути «Google Analytics Data API»; (3) повідомити числовий ID ресурсу GA4 (Адміністратор → Налаштування ресурсу → «Ідентифікатор ресурсу»). Він не секретний — кладеться у ga4_config.json або GA4_PROPERTY_ID у .env.
Без ID скрипт нічого не робить і не тривожить (ще не налаштовано). Не «Measurement ID» G-… — це інше.

ВИХІД (приватна папка reports/gmc/, не публікується): ga4_channels_YYYY-MM-DD.csv — за останні WINDOW_DAYS діб (до вчора): date, source, medium, campaign, sessions, users, transactions, revenue.
Доставляється на ПК у SEO_метрики/ (daily_files_to_shared.PATTERNS). Одиниця — рядок = (доба × source × medium × campaign); сесії/покупки з utm_source=tiktok відфільтровує читач файлу.
Збій (не «не налаштовано») — Telegram-алерт з throttle 24 год. Секретів у виводі й винятках нема.
ВИХІД 3 (27.12.2026): ga4_landing_YYYY-MM-DD.csv — date, landing_page, channel_group, source, medium, sessions, view_item, add_to_cart, begin_checkout, purchase (див. коментар біля LANDING_FIELDS).
CLI: python ga4_report.py [--check] [--landing-probe ФАЙЛ]    # --check: один мінімальний запит, нічого не пише; --landing-probe: лише звіт сторінок входу → вказаний файл (без алертів)
"""
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import gsc_report as gsc

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
KEY_FILE = gsc.KEY_FILE
OUT_DIR = gsc.OUT_DIR
SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
API = "https://analyticsdata.googleapis.com/v1beta"
CONFIG_FILE = Path(os.environ.get("GA4_CONFIG_FILE", str(HERE / "ga4_config.json")))
WINDOW_DAYS = 28
ROW_LIMIT = 10000
ROWS_MAX = 100000
FIELDS = ["date", "source", "medium", "campaign", "sessions", "users", "transactions", "revenue"]
DIMENSIONS = ["date", "sessionSource", "sessionMedium", "sessionCampaignName"]
METRICS = ["sessions", "activeUsers", "transactions", "purchaseRevenue"]
# 2-й звіт (28.11.2026, запит SEO/Shopify-code): події кроків оформлення (begin_checkout, add_shipping_info, add_payment_info, checkout_city_picked,
# checkout_warehouse_picked, checkout_error, purchase …) — де відпадають у формі. Одиниця — рядок = (доба × eventName).
EVENT_FIELDS = ["date", "event", "events", "users"]
EVENT_DIMENSIONS = ["date", "eventName"]
EVENT_METRICS = ["eventCount", "totalUsers"]
# 3-й звіт (27.12.2026, запит SEO): «сторінка входу × канал/джерело → сеанси і кроки воронки» — які сторінки входу й джерела продають, а які дають порожній трафік.
# Одиниця — рядок = (доба × сторінка входу × канал × source × medium). Два запити (подія — вимір eventName, сеанси — без нього) зливаються за ключем.
# Сторінка входу = landingPage (шлях); запит/фрагмент ще раз відрізаємо в коді (fbclid/gclid/e-mail у query — персональні/шумові), рядки, що зійшлись, сумуємо.
# eventCount = КІЛЬКІСТЬ ПОДІЙ (не людей). purchase від серверного Measurement Protocol (ga4_mp_purchase) не має сторінки входу → лишається в рядку «(not set)».
LANDING_FIELDS = ["date", "landing_page", "channel_group", "source", "medium", "sessions", "view_item", "add_to_cart", "begin_checkout", "purchase"]
LANDING_DIMENSIONS = ["date", "landingPage", "sessionDefaultChannelGroup", "sessionSource", "sessionMedium"]
LANDING_SESSION_METRICS = ["sessions"]
LANDING_EVENTS = ["view_item", "add_to_cart", "begin_checkout", "purchase"]
LANDING_EVENT_METRICS = ["eventCount"]


def property_id(env=None, config_file: Path = None) -> str | None:
    """Числовий ID ресурсу GA4: GA4_PROPERTY_ID (.env) → ga4_config.json {"property_id": "…"}; None — не налаштовано. Лише цифри (захист від «G-…» і сміття)."""
    env = os.environ if env is None else env
    cand = str(env.get("GA4_PROPERTY_ID") or "").strip()
    if not cand:
        try:
            cand = str(json.loads(Path(config_file or CONFIG_FILE).read_text(encoding="utf-8")).get("property_id") or "").strip()
        except (OSError, ValueError, AttributeError):
            cand = ""
    return cand if cand.isdigit() else None


def _load_env() -> None:
    """GA4_PROPERTY_ID із /opt/plutustoys/.env (як у telegram_notify/site_chat_bot: службі не дано EnvironmentFile). Викликається з main(), не на імпорті; нема python-dotenv/файлу → мовчки далі (лишається ga4_config.json)."""
    try:
        from dotenv import load_dotenv
        load_dotenv(HERE / ".env")
    except Exception:  # noqa: BLE001
        pass


def make_session():
    try:
        from google.oauth2 import service_account
        from google.auth.transport.requests import AuthorizedSession
    except ImportError:
        raise SystemExit("[ga4_report] нема пакета google-auth: /opt/plutustoys/venv/bin/pip install google-auth")
    creds = service_account.Credentials.from_service_account_file(str(KEY_FILE), scopes=[SCOPE])
    return AuthorizedSession(creds)


def run_report(session, prop: str, start: str, end: str, rows_max: int = ROWS_MAX, dims: list = None, mets: list = None, flt: dict = None, order_dims: list = None) -> list:
    """runReport з пагінацією offset → список {dimensionValues:[…], metricValues:[…]}. flt — необов'язковий dimensionFilter (за замовчуванням нема → поведінка не змінена).
    order_dims — необов'язковий повний порядок за вимірами для стабільної пагінації offset (без нього — лише за date, як було; для звітів із понад ROW_LIMIT рядків передавати всі виміри запиту)."""
    url = f"{API}/properties/{prop}:runReport"
    out, offset = [], 0
    while len(out) < rows_max:
        body = {"dateRanges": [{"startDate": start, "endDate": end}], "dimensions": [{"name": n} for n in (dims or DIMENSIONS)], "metrics": [{"name": n} for n in (mets or METRICS)],
                "limit": ROW_LIMIT, "offset": offset, "orderBys": [{"dimension": {"dimensionName": n}} for n in (order_dims or ["date"])]}
        if flt:
            body["dimensionFilter"] = flt
        d = gsc._check(session.post(url, json=body, timeout=120))
        rows = d.get("rows") or []
        out.extend(rows)
        if len(rows) < ROW_LIMIT:
            break
        offset += ROW_LIMIT
    return out[:rows_max]


def to_csv_rows(rows: list) -> list:
    """GA4 рядки → [date(YYYY-MM-DD), source, medium, campaign, sessions, users, transactions, revenue]. Некоректні рядки (не 4 виміри/4 метрики) відкидаються. (not set) лишаємо як є — це факт GA4."""
    data = []
    for r in rows:
        try:
            dv = [x.get("value", "") for x in r["dimensionValues"]]
            mv = [x.get("value", "") for x in r["metricValues"]]
        except (KeyError, TypeError, AttributeError):
            continue
        if len(dv) != 4 or len(mv) != 4:
            continue
        d = dv[0]
        if len(d) == 8 and d.isdigit():
            d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        data.append([d, dv[1], dv[2], dv[3], mv[0], mv[1], mv[2], gsc._fmt(mv[3], 2)])
    data.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
    return data


def to_event_rows(rows: list) -> list:
    """GA4 рядки (date, eventName × eventCount, totalUsers) → [date(YYYY-MM-DD), event, events, users]. Некоректні рядки (не 2 виміри/2 метрики) відкидаються."""
    data = []
    for r in rows:
        try:
            dv = [x.get("value", "") for x in r["dimensionValues"]]
            mv = [x.get("value", "") for x in r["metricValues"]]
        except (KeyError, TypeError, AttributeError):
            continue
        if len(dv) != 2 or len(mv) != 2:
            continue
        d = dv[0]
        if len(d) == 8 and d.isdigit():
            d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        data.append([d, dv[1], mv[0], mv[1]])
    data.sort(key=lambda x: (x[0], x[1]))
    return data


def _clean_landing(v: str) -> str:
    """Шлях сторінки входу без query/fragment (персональні дані й шум). Порожнє → «(not set)»."""
    v = (v or "").split("?", 1)[0].split("#", 1)[0].strip()
    return v or "(not set)"


def _norm_date(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 and d.isdigit() else d


def _num(x) -> int:
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return 0


def landing_rows(session_rows: list, event_rows: list) -> list:
    """Зливає сеанси (5 вимірів×1 метрика) і події (6 вимірів: …, eventName ×1 метрика) у рядки LANDING_FIELDS.
    Ключ = (дата, шлях входу без query, канал, source, medium); рядки, що збіглись після зрізання query, сумуються. Некоректні рядки відкидаються.
    Подія поза LANDING_EVENTS ігнорується; ключ, що є лише в подіях, лишається з sessions=0 (факт GA4, не губимо)."""
    acc = {}

    def key_of(dv):
        return (_norm_date(dv[0]), _clean_landing(dv[1]), dv[2], dv[3], dv[4])

    for r in session_rows:
        try:
            dv = [x.get("value", "") for x in r["dimensionValues"]]
            mv = [x.get("value", "") for x in r["metricValues"]]
        except (KeyError, TypeError, AttributeError):
            continue
        if len(dv) != 5 or len(mv) != 1:
            continue
        acc.setdefault(key_of(dv), dict.fromkeys(["sessions"] + LANDING_EVENTS, 0))["sessions"] += _num(mv[0])
    for r in event_rows:
        try:
            dv = [x.get("value", "") for x in r["dimensionValues"]]
            mv = [x.get("value", "") for x in r["metricValues"]]
        except (KeyError, TypeError, AttributeError):
            continue
        if len(dv) != 6 or len(mv) != 1 or dv[5] not in LANDING_EVENTS:
            continue
        acc.setdefault(key_of(dv), dict.fromkeys(["sessions"] + LANDING_EVENTS, 0))[dv[5]] += _num(mv[0])
    out = [[k[0], k[1], k[2], k[3], k[4], v["sessions"]] + [v[e] for e in LANDING_EVENTS] for k, v in acc.items()]
    out.sort(key=lambda x: (x[0], -x[5], x[1], x[2], x[3], x[4]))
    return out


def fetch_landing(session, prop: str, start: str, end: str) -> list:
    """Два runReport (сеанси; події з dimensionFilter по eventName ∈ LANDING_EVENTS) → злиті рядки. Обрізання на ROWS_MAX → RuntimeError (мовчки неповні дані гірші за збій)."""
    ses = run_report(session, prop, start, end, dims=LANDING_DIMENSIONS, mets=LANDING_SESSION_METRICS, order_dims=LANDING_DIMENSIONS)
    flt = {"filter": {"fieldName": "eventName", "inListFilter": {"values": LANDING_EVENTS}}}
    ev_dims = LANDING_DIMENSIONS + ["eventName"]
    ev = run_report(session, prop, start, end, dims=ev_dims, mets=LANDING_EVENT_METRICS, flt=flt, order_dims=ev_dims)
    if len(ses) >= ROWS_MAX or len(ev) >= ROWS_MAX:
        raise RuntimeError(f"звіт сторінок входу впёрся в ліміт {ROWS_MAX} рядків (сеанси {len(ses)}, події {len(ev)}): дані неповні, файл не записано")
    return landing_rows(ses, ev)


def _landing_probe(argv: list, prop: str) -> int:
    """Пробний запуск 3-го звіту (--landing-probe ФАЙЛ): лише у вказаний файл, БЕЗ алертів (збій probe не має приглушувати справжній алерт throttle-ом 24 год). Збій → stderr (тип + ≤140 символів, без секретів), код 1."""
    i = argv.index("--landing-probe")
    if i + 1 >= len(argv):
        print("[ga4_report] --landing-probe потребує шлях файлу", file=sys.stderr)
        return 2
    target = Path(argv[i + 1])
    try:
        session = make_session()
        today = datetime.now()
        end = (today - timedelta(days=1)).strftime("%Y-%m-%d")
        start = (today - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
        ld = fetch_landing(session, prop, start, end)
        gsc.write_csv(target, LANDING_FIELDS, ld)
    except Exception as e:  # noqa: BLE001      # без _alert; текст винятку обрізано (може містити URL/ідентифікатори)
        print(f"[ga4_report] проба не вдалась: {type(e).__name__}: {str(e)[:140]}", file=sys.stderr)
        return 1
    print(f"[ga4_report] проба {target.name}: {len(ld)} рядків ({start}…{end})")
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    _load_env()
    prop = property_id()
    if not prop:
        print("[ga4_report] GA4_PROPERTY_ID / ga4_config.json не задано — пропуск (ще не налаштовано власником)")
        return 0
    if "--landing-probe" in argv:
        return _landing_probe(argv, prop)
    try:
        session = make_session()
        today = datetime.now()
        end = (today - timedelta(days=1)).strftime("%Y-%m-%d")
        start = (today - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
        if "--check" in argv:
            rows = run_report(session, prop, end, end, rows_max=1)
            print(f"[ga4_report] доступ є, ресурс {prop}, рядків за {end}: {len(rows)}")
            return 0
        data = to_csv_rows(run_report(session, prop, start, end))
        p = OUT_DIR / f"ga4_channels_{today:%Y-%m-%d}.csv"
        gsc.write_csv(p, FIELDS, data)
        print(f"[ga4_report] {p.name}: {len(data)} рядків ({start}…{end})")
        try:    # 2-й звіт не має валити 1-й (канали вже записано): збій → алерт Коду, код виходу 0 (канали збережено)
            ev = to_event_rows(run_report(session, prop, start, end, dims=EVENT_DIMENSIONS, mets=EVENT_METRICS))
            pe = OUT_DIR / f"ga4_events_{today:%Y-%m-%d}.csv"
            gsc.write_csv(pe, EVENT_FIELDS, ev)
            print(f"[ga4_report] {pe.name}: {len(ev)} рядків ({start}…{end})")
        except Exception as e:  # noqa: BLE001
            gsc._alert("ga4_events_fail", f"⚠️ ga4_report: звіт подій не вдався ({type(e).__name__}: {str(e)[:140]}); канали записано.")
            print(f"[ga4_report] збій звіту подій: {type(e).__name__}: {str(e)[:140]}", file=sys.stderr)
        try:    # 3-й звіт (сторінка входу × джерело → воронка): збій не валить попередні (канали/події вже записано) і наступний тижневий
            ld = fetch_landing(session, prop, start, end)
            pl = OUT_DIR / f"ga4_landing_{today:%Y-%m-%d}.csv"
            gsc.write_csv(pl, LANDING_FIELDS, ld)
            print(f"[ga4_report] {pl.name}: {len(ld)} рядків ({start}…{end})")
        except Exception as e:  # noqa: BLE001
            gsc._alert("ga4_landing_fail", f"⚠️ ga4_report: звіт сторінок входу не вдався ({type(e).__name__}: {str(e)[:140]}); канали й події записано.")
            print(f"[ga4_report] збій звіту сторінок входу: {type(e).__name__}: {str(e)[:140]}", file=sys.stderr)
        try:    # щопонеділка — тижневий звіт для SMM (ga4_weekly_report.py); збій не валить попередні звіти
            if datetime.now().weekday() == 0:
                import ga4_weekly_report as gw
                gw.main(["--if-monday"])
        except Exception as e:  # noqa: BLE001
            print(f"[ga4_report] збій тижневого звіту: {type(e).__name__}: {str(e)[:140]}", file=sys.stderr)
        return 0
    except gsc.ApiDisabled:
        gsc._alert("ga4_api_disabled", "ℹ️ ga4_report: «Google Analytics Data API» не ввімкнено в GCP-проєкті сервіс-акаунта (дія власника: APIs & Services → Library → Google Analytics Data API → Enable).")
        print("[ga4_report] Analytics Data API вимкнено", file=sys.stderr)
        return 0
    except Exception as e:  # noqa: BLE001      # без тексту винятку: може містити URL/ідентифікатори
        msg = str(e)
        hint = " Схоже, сервіс-акаунт не доданий у GA4 з роллю «Глядач» (дія власника)." if "403" in msg else ""
        gsc._alert("ga4_report_fail", f"⚠️ ga4_report: збій ({type(e).__name__}: {msg[:140]}).{hint}")
        print(f"[ga4_report] збій: {type(e).__name__}: {msg[:140]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
