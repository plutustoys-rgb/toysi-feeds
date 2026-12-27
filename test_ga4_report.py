#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_ga4_report.py — ga4_report.py (читач GA4, запит SMM/власника 15.11.2026). Без мережі. `python test_ga4_report.py` → exit 0/1."""
import csv
import json
import os
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["AUDIT_NO_TELEGRAM"] = "1"
import gsc_report as gsc  # noqa: E402
import ga4_report as ga  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


class Resp:
    def __init__(self, code=200, body=None):
        self.status_code = code
        self._b = body if body is not None else {}

    def json(self):
        return self._b


def row(d, src, med, camp, s, u, t, rev):
    return {"dimensionValues": [{"value": v} for v in (d, src, med, camp)], "metricValues": [{"value": str(v)} for v in (s, u, t, rev)]}


class Sess:
    def __init__(self, pages):
        self.pages, self.calls = list(pages), []

    def post(self, url, json=None, timeout=0):
        self.calls.append((url, json))
        return self.pages.pop(0) if self.pages else Resp(200, {"rows": []})


# --- property_id ---------------------------------------------------------------
td = Path(tempfile.mkdtemp())
cfg = td / "ga4_config.json"
chk("нема ні env, ні файлу → None (не налаштовано)", ga.property_id({}, td / "nope.json") is None)
chk("env GA4_PROPERTY_ID=123456789 → '123456789'", ga.property_id({"GA4_PROPERTY_ID": " 123456789 "}, cfg) == "123456789")
chk("Measurement ID G-… (не числовий) відхиляється", ga.property_id({"GA4_PROPERTY_ID": "G-WXC4TYX0VF"}, cfg) is None)
cfg.write_text(json.dumps({"property_id": "987654321"}), encoding="utf-8")
chk("файл ga4_config.json → ID; env має пріоритет", ga.property_id({}, cfg) == "987654321" and ga.property_id({"GA4_PROPERTY_ID": "111"}, cfg) == "111")
cfg.write_text("не json", encoding="utf-8")
chk("зіпсований файл конфігурації → None без винятку", ga.property_id({}, cfg) is None)

# --- to_csv_rows ---------------------------------------------------------------
rows = [row("20261114", "tiktok", "influencer", "irina", 12, 10, 1, "450.5"), row("20261113", "(direct)", "(none)", "(not set)", 40, 35, 0, "0"),
        {"dimensionValues": [{"value": "x"}], "metricValues": []}, "сміття", row("20261114", "google", "cpc", "brand", 5, 5, 2, "1200")]
out = ga.to_csv_rows(rows)
chk("рядки перетворено: дата YYYY-MM-DD, відсортовано; некоректні відкинуто (3 з 5)", len(out) == 3 and out[0][0] == "2026-11-13" and out[1][1] == "google")
tt = next(r for r in out if r[1] == "tiktok")
chk("tiktok-рядок: сесії 12, користувачі 10, покупки 1, дохід 450.5", tt[4:] == ["12", "10", "1", 450.5] and tt[3] == "irina")
chk("'(not set)' і '(direct)' лишаються як факт GA4", any(r[3] == "(not set)" and r[1] == "(direct)" for r in out))

# --- run_report: запит і пагінація ----------------------------------------------
s = Sess([Resp(200, {"rows": [row("20261114", "a", "b", "c", 1, 1, 0, 0)]})])
r = ga.run_report(s, "123", "2026-10-18", "2026-11-14")
u, body = s.calls[0]
chk("URL з ID ресурсу; виміри date/sessionSource/sessionMedium/sessionCampaignName; метрики sessions/activeUsers/transactions/purchaseRevenue",
    u.endswith("/properties/123:runReport") and [d["name"] for d in body["dimensions"]] == ga.DIMENSIONS and [m["name"] for m in body["metrics"]] == ga.METRICS and len(r) == 1)
orig = ga.ROW_LIMIT
ga.ROW_LIMIT = 2
try:
    s2 = Sess([Resp(200, {"rows": [row("20261114", "a", "b", "c", 1, 1, 0, 0)] * 2}), Resp(200, {"rows": [row("20261113", "a", "b", "c", 1, 1, 0, 0)]})])
    r2 = ga.run_report(s2, "123", "x", "y")
finally:
    ga.ROW_LIMIT = orig
chk("пагінація: друга сторінка з offset=2, усього 3 рядки", len(r2) == 3 and s2.calls[1][1]["offset"] == 2)
bad = Sess([Resp(403, {"error": {"message": "User does not have sufficient permissions", "errors": [{"reason": "forbidden"}]}})])
try:
    ga.run_report(bad, "123", "x", "y")
    raised = None
except RuntimeError as e:
    raised = str(e)
chk("403 (немає доступу) → RuntimeError з HTTP 403 (не ApiDisabled)", raised and "HTTP 403" in raised)
dis = Sess([Resp(403, {"error": {"message": "API not enabled", "errors": [{"reason": "accessNotConfigured"}]}})])
try:
    ga.run_report(dis, "123", "x", "y")
    dis_raised = False
except gsc.ApiDisabled:
    dis_raised = True
chk("accessNotConfigured → ApiDisabled", dis_raised)

# --- .env (аудит #1550: служба не має EnvironmentFile, тож ID із .env читаємо самі) ---------
_envdir = Path(tempfile.mkdtemp())
(_envdir / ".env").write_text("GA4_PROPERTY_ID=4242\n", encoding="utf-8")
_saved_home, _saved_cfg = ga.HERE, ga.CONFIG_FILE
os.environ.pop("GA4_PROPERTY_ID", None)
ga.HERE, ga.CONFIG_FILE = _envdir, _envdir / "absent.json"
try:
    chk("до _load_env() ID із .env не видно (немає в оточенні)", ga.property_id() is None)
    ga._load_env()
    chk("після _load_env(): GA4_PROPERTY_ID із .env підхоплено", ga.property_id() == "4242")
finally:
    ga.HERE, ga.CONFIG_FILE = _saved_home, _saved_cfg
    os.environ.pop("GA4_PROPERTY_ID", None)

# --- main ------------------------------------------------------------------------
alerts = []
gsc._alert = lambda key, text: alerts.append((key, text))
ga.OUT_DIR = td / "out"
os.environ.pop("GA4_PROPERTY_ID", None)
ga.CONFIG_FILE = td / "absent.json"
ga.make_session = lambda: (_ for _ in ()).throw(AssertionError("не повинно викликатись без ID"))
chk("без ID: main → 0, сесію не створює, алерту нема, файл не пише", ga.main([]) == 0 and not alerts and not (td / "out").exists())
os.environ["GA4_PROPERTY_ID"] = "555"
ga.make_session = lambda: Sess([Resp(200, {"rows": [row("20261114", "tiktok", "influencer", "irina", 12, 10, 1, "450.5")]})])
code = ga.main([])
files = list((td / "out").glob("ga4_channels_*.csv"))
rd = list(csv.reader(open(files[0], encoding="utf-8-sig"))) if files else []
chk("з ID: файл ga4_channels_<дата>.csv з шапкою і рядком tiktok", code == 0 and rd and rd[0] == ga.FIELDS and rd[1][1] == "tiktok" and rd[1][4] == "12")
sess_check = Sess([Resp(200, {"rows": []})])
ga.make_session = lambda: sess_check
n_before = len(list((td / "out").glob("*")))
chk("--check: один запит, нічого не пише, код 0", ga.main(["--check"]) == 0 and len(sess_check.calls) == 1 and len(list((td / "out").glob("*"))) == n_before)
ga.make_session = lambda: Sess([Resp(403, {"error": {"message": "no access", "errors": [{"reason": "forbidden"}]}})])
alerts.clear()
chk("403: main → 1, алерт ga4_report_fail з підказкою про роль «Глядач»", ga.main([]) == 1 and alerts and alerts[0][0] == "ga4_report_fail" and "Глядач" in alerts[0][1])
ga.make_session = lambda: Sess([Resp(403, {"error": {"message": "x", "errors": [{"reason": "accessNotConfigured"}]}})])
alerts.clear()
chk("API вимкнено: main → 0 (очікувана ситуація), алерт ga4_api_disabled", ga.main([]) == 0 and alerts and alerts[0][0] == "ga4_api_disabled")

# --- інтеграція в доставку/службу -------------------------------------------------
import daily_files_to_shared as dl  # noqa: E402
chk("daily_files_to_shared.PATTERNS містить ga4_channels_ (файл доїде в SEO_метрики)", "ga4_channels_" in dl.PATTERNS)
svc = Path(__file__).resolve().parent / "gmc-status-report.service"
txt = svc.read_text(encoding="utf-8")
chk("gmc-status-report.service: крок ga4_report.py з «-» (збій не валить службу), venv-python, після gsc_report.py",
    "ExecStart=-/opt/plutustoys/venv/bin/python3 /opt/plutustoys/ga4_report.py" in txt and txt.index("ga4_report.py") > txt.index("gsc_report.py"))

# --- 2-й звіт: події кроків оформлення (28.11.2026) -------------------------------------
def erow(d, name, cnt, usr):
    return {"dimensionValues": [{"value": d}, {"value": name}], "metricValues": [{"value": str(cnt)}, {"value": str(usr)}]}
ev = ga.to_event_rows([erow("20261128", "begin_checkout", 5, 4), erow("20261127", "add_shipping_info", 2, 2), {"dimensionValues": [{"value": "x"}], "metricValues": []}, "сміття", erow("20261128", "checkout_error", 1, 1)])
chk("події: дата YYYY-MM-DD, відсортовано за (дата, подія), некоректні відкинуто (3 з 5)",
    ev == [["2026-11-27", "add_shipping_info", "2", "2"], ["2026-11-28", "begin_checkout", "5", "4"], ["2026-11-28", "checkout_error", "1", "1"]])
s2 = Sess([Resp(200, {"rows": [erow("20261128", "begin_checkout", 5, 4)]})])
r2 = ga.run_report(s2, "123", "2026-11-01", "2026-11-27", dims=ga.EVENT_DIMENSIONS, mets=ga.EVENT_METRICS)
u2, b2 = s2.calls[0]
chk("run_report для подій: виміри date/eventName, метрики eventCount/totalUsers; без параметрів лишаються канальні (сумісність)",
    [d["name"] for d in b2["dimensions"]] == ["date", "eventName"] and [m["name"] for m in b2["metrics"]] == ["eventCount", "totalUsers"] and len(r2) == 1
    and ga.EVENT_FIELDS == ["date", "event", "events", "users"])
import daily_files_to_shared as _dfs
chk("доставка в SEO_метрики: шаблон ga4_events_ у PATTERNS і latest_per_pattern бере найновіший файл",
    "ga4_events_" in _dfs.PATTERNS and "ga4_events_2026-11-28.csv" in _dfs.latest_per_pattern(["ga4_events_2026-11-27.csv", "ga4_events_2026-11-28.csv"]))

# --- 3-й звіт: сторінка входу × канал/джерело → воронка (27.12.2026) ------------------------------
def srow(d, land, ch, src, med, s):
    return {"dimensionValues": [{"value": v} for v in (d, land, ch, src, med)], "metricValues": [{"value": str(s)}]}


def lrow(d, land, ch, src, med, ev, n):
    return {"dimensionValues": [{"value": v} for v in (d, land, ch, src, med, ev)], "metricValues": [{"value": str(n)}]}


ses_rows = [srow("20261226", "/product-1.html", "Organic Search", "google", "organic", 30), srow("20261226", "/product-1.html?fbclid=ABC&email=a@b.c", "Organic Search", "google", "organic", 5),
            srow("20261225", "/", "Direct", "(direct)", "(none)", 40), srow("20261225", "", "Direct", "(direct)", "(none)", 2), {"dimensionValues": [{"value": "x"}], "metricValues": []}, "сміття"]
ev_rows = [lrow("20261226", "/product-1.html", "Organic Search", "google", "organic", "view_item", 20), lrow("20261226", "/product-1.html?x=1", "Organic Search", "google", "organic", "add_to_cart", 2),
           lrow("20261225", "/", "Direct", "(direct)", "(none)", "begin_checkout", 1), lrow("20261225", "/", "Direct", "(direct)", "(none)", "page_view", 99),
           lrow("20261224", "(not set)", "Direct", "(direct)", "(none)", "purchase", 1), {"dimensionValues": [{"value": "x"}], "metricValues": [{"value": "1"}]}]
lr = ga.landing_rows(ses_rows, ev_rows)
chk("злиття: шапка LANDING_FIELDS і 10 колонок у рядку", ga.LANDING_FIELDS == ["date", "landing_page", "channel_group", "source", "medium", "sessions", "view_item", "add_to_cart", "begin_checkout", "purchase"] and all(len(x) == 10 for x in lr))
p1 = next(x for x in lr if x[0] == "2026-12-26")
chk("query/fragment зрізано (персональні дані), збіглі рядки сумуються: сеанси 30+5=35, view_item 20, add_to_cart 2",
    p1[1] == "/product-1.html" and p1[5:] == [35, 20, 2, 0, 0] and not any("?" in x[1] or "@" in x[1] for x in lr))
chk("порожній шлях → (not set), сума з наявним: «/» сеанси 40, begin_checkout 1; (not set) сеанси 2", next(x for x in lr if x[1] == "/")[5:] == [40, 0, 0, 1, 0] and any(x[1] == "(not set)" and x[0] == "2026-12-25" and x[5] == 2 for x in lr))
chk("подія поза списком (page_view) і некоректні рядки ігноруються; ключ лише з подій (purchase) лишається з sessions=0", all(sum(x[6:]) < 90 for x in lr) and next(x for x in lr if x[0] == "2026-12-24")[5:] == [0, 0, 0, 0, 1] and len(lr) == 4)
chk("сортування: дата зростає, всередині — за сеансами спадно", [x[0] for x in lr] == sorted(x[0] for x in lr) and lr[1][5] >= lr[2][5] if len(lr) > 2 else True)

pg = Sess([Resp(200, {"rows": [srow("20261226", "/", "Direct", "(direct)", "(none)", 3)]}), Resp(200, {"rows": [lrow("20261226", "/", "Direct", "(direct)", "(none)", "view_item", 2)]})])
fl = ga.fetch_landing(pg, "123", "2026-11-29", "2026-12-26")
b_s, b_e = pg.calls[0][1], pg.calls[1][1]
chk("fetch_landing: 2 запити; сеанси без eventName і без фільтра; події з eventName і inListFilter по 4 подіях",
    len(pg.calls) == 2 and [d["name"] for d in b_s["dimensions"]] == ga.LANDING_DIMENSIONS and "eventName" not in [d["name"] for d in b_s["dimensions"]] and "dimensionFilter" not in b_s
    and [d["name"] for d in b_e["dimensions"]] == ga.LANDING_DIMENSIONS + ["eventName"] and b_e["dimensionFilter"]["filter"]["inListFilter"]["values"] == ["view_item", "add_to_cart", "begin_checkout", "purchase"]
    and [m["name"] for m in b_s["metrics"]] == ["sessions"] and [m["name"] for m in b_e["metrics"]] == ["eventCount"] and fl == [["2026-12-26", "/", "Direct", "(direct)", "(none)", 3, 2, 0, 0, 0]])
chk("виміри: landingPage (не PlusQueryString), канал, source, medium, date", ga.LANDING_DIMENSIONS == ["date", "landingPage", "sessionDefaultChannelGroup", "sessionSource", "sessionMedium"])
s_plain = Sess([Resp(200, {"rows": []})])
ga.run_report(s_plain, "123", "x", "y")
chk("run_report без flt: dimensionFilter у тілі нема (існуючі звіти не змінено)", "dimensionFilter" not in s_plain.calls[0][1])
_orig_rm = ga.ROWS_MAX
ga.ROWS_MAX = 1
try:
    try:
        ga.fetch_landing(Sess([Resp(200, {"rows": [srow("20261226", "/", "Direct", "(direct)", "(none)", 3)]}), Resp(200, {"rows": []})]), "1", "x", "y")
        trunc = False
    except RuntimeError as e:
        trunc = "неповні" in str(e)
finally:
    ga.ROWS_MAX = _orig_rm
chk("ліміт рядків: обрізання → RuntimeError (не пишемо неповні дані мовчки)", trunc)

# main: файл пишеться; збій 3-го звіту не валить інші
os.environ["GA4_PROPERTY_ID"] = "555"
ga.OUT_DIR = td / "out3"
alerts.clear()
ga.make_session = lambda: Sess([Resp(200, {"rows": [row("20261226", "a", "b", "c", 1, 1, 0, 0)]}), Resp(200, {"rows": [erow("20261226", "begin_checkout", 5, 4)]}),
                                Resp(200, {"rows": [srow("20261226", "/product-1.html", "Organic Search", "google", "organic", 7)]}), Resp(200, {"rows": [lrow("20261226", "/product-1.html", "Organic Search", "google", "organic", "add_to_cart", 1)]})])
code3 = ga.main([])
lf = list((td / "out3").glob("ga4_landing_*.csv"))
rl = list(csv.reader(open(lf[0], encoding="utf-8-sig"))) if lf else []
chk("main: ga4_landing_<дата>.csv з шапкою й рядком; канали й події теж записано; алертів нема",
    code3 == 0 and rl and rl[0] == ga.LANDING_FIELDS and rl[1][1] == "/product-1.html" and rl[1][5] == "7" and rl[1][7] == "1" and list((td / "out3").glob("ga4_channels_*.csv")) and list((td / "out3").glob("ga4_events_*.csv")) and not alerts)


class FailOnLanding(Sess):
    def post(self, url, json=None, timeout=0):
        n = len(self.calls)
        self.calls.append((url, json))
        if n >= 2:
            return Resp(500, {"error": {"message": "backend error"}})
        return Resp(200, {"rows": [row("20261226", "a", "b", "c", 1, 1, 0, 0)]}) if n == 0 else Resp(200, {"rows": [erow("20261226", "begin_checkout", 5, 4)]})


ga.OUT_DIR = td / "out4"
alerts.clear()
ga.make_session = lambda: FailOnLanding([])
code4 = ga.main([])
chk("збій звіту сторінок входу: канали й події записано, код 0, алерт ga4_landing_fail, файлу landing нема",
    code4 == 0 and list((td / "out4").glob("ga4_channels_*.csv")) and list((td / "out4").glob("ga4_events_*.csv")) and not list((td / "out4").glob("ga4_landing_*.csv")) and alerts and alerts[0][0] == "ga4_landing_fail")

ga.OUT_DIR = td / "out5"
pf = td / "probe.csv"
alerts.clear()
ga.make_session = lambda: Sess([Resp(200, {"rows": [srow("20261226", "/", "Direct", "(direct)", "(none)", 3)]}), Resp(200, {"rows": []})])
chk("--landing-probe ФАЙЛ: пише лише у файл (не в OUT_DIR), код 0", ga.main(["--landing-probe", str(pf)]) == 0 and pf.exists() and not (td / "out5").exists() and not alerts)
import daily_files_to_shared as _dfs2
chk("доставка: ga4_landing_ у PATTERNS (SEO_метрики/<дата>/), latest_per_pattern бере найновіший; не плутається з ga4_channels_",
    "ga4_landing_" in _dfs2.PATTERNS and _dfs2.latest_per_pattern(["ga4_landing_2026-12-26.csv", "ga4_landing_2026-12-27.csv", "ga4_landing_2026-12-27.csv.tmp"]) == ["ga4_landing_2026-12-27.csv"])


# --- зауваження аудиту PR #3040: probe без алертів, стабільна пагінація, тести на мутації -----------------------
# 1) --landing-probe: збій → stderr, код 1, БЕЗ _alert, файлу нема
import contextlib  # noqa: E402
import io  # noqa: E402
ga.OUT_DIR = td / "out6"
pf2 = td / "probe_fail.csv"
alerts.clear()
ga.make_session = lambda: Sess([Resp(400, {"error": {"message": "Field landingPage is not a valid dimension https://secret.example/x?key=ABC", "errors": [{"reason": "badRequest"}]}})])
err = io.StringIO()
with contextlib.redirect_stderr(err):
    rc_pf = ga.main(["--landing-probe", str(pf2)])
chk("--landing-probe: HTTP 400 → код 1, алерт НЕ викликано, файлу нема, OUT_DIR не створено", rc_pf == 1 and not alerts and not pf2.exists() and not (td / "out6").exists())
chk("--landing-probe: у stderr тип винятку і обрізане повідомлення (≤140 символів тексту)", "RuntimeError" in err.getvalue() and len(err.getvalue().split(": ", 2)[-1].strip()) <= 140 + 1)
ga.make_session = lambda: (_ for _ in ()).throw(RuntimeError("збій авторизації"))
alerts.clear()
with contextlib.redirect_stderr(io.StringIO()):
    rc_pf2 = ga.main(["--landing-probe", str(pf2)])
chk("--landing-probe: збій створення сесії → код 1 без алерту", rc_pf2 == 1 and not alerts and not pf2.exists())
with contextlib.redirect_stderr(io.StringIO()):
    rc_pf3 = ga.main(["--landing-probe"])
chk("--landing-probe без шляху → код 2, без алерту", rc_pf3 == 2 and not alerts)

# 2) стабільна пагінація: повний порядок за всіма вимірами лише для звіту сторінок входу
_pg = Sess([Resp(200, {"rows": []}), Resp(200, {"rows": []})])
ga.fetch_landing(_pg, "123", "2026-11-29", "2026-12-26")
_ord = lambda b: [o["dimension"]["dimensionName"] for o in b["orderBys"]]  # noqa: E731
chk("landing: сеанси — orderBys за date, landingPage, sessionDefaultChannelGroup, sessionSource, sessionMedium", _ord(_pg.calls[0][1]) == ["date", "landingPage", "sessionDefaultChannelGroup", "sessionSource", "sessionMedium"])
chk("landing: події — ті самі п'ять + eventName; порядок = виміри запиту", _ord(_pg.calls[1][1]) == ["date", "landingPage", "sessionDefaultChannelGroup", "sessionSource", "sessionMedium", "eventName"]
    and _ord(_pg.calls[1][1]) == [d["name"] for d in _pg.calls[1][1]["dimensions"]] and _ord(_pg.calls[0][1]) == [d["name"] for d in _pg.calls[0][1]["dimensions"]])
_ch, _evs = Sess([Resp(200, {"rows": []})]), Sess([Resp(200, {"rows": []})])
ga.run_report(_ch, "123", "2026-10-18", "2026-11-14")
ga.run_report(_evs, "123", "2026-10-18", "2026-11-14", dims=ga.EVENT_DIMENSIONS, mets=ga.EVENT_METRICS)
chk("канали: тіло запиту ідентичне master (orderBys лише date, без dimensionFilter)", _ch.calls[0][1] == {"dateRanges": [{"startDate": "2026-10-18", "endDate": "2026-11-14"}], "dimensions": [{"name": n} for n in ["date", "sessionSource", "sessionMedium", "sessionCampaignName"]],
    "metrics": [{"name": n} for n in ["sessions", "activeUsers", "transactions", "purchaseRevenue"]], "limit": 10000, "offset": 0, "orderBys": [{"dimension": {"dimensionName": "date"}}]})
chk("події: тіло запиту ідентичне master (orderBys лише date)", _evs.calls[0][1] == {"dateRanges": [{"startDate": "2026-10-18", "endDate": "2026-11-14"}], "dimensions": [{"name": "date"}, {"name": "eventName"}],
    "metrics": [{"name": "eventCount"}, {"name": "totalUsers"}], "limit": 10000, "offset": 0, "orderBys": [{"dimension": {"dimensionName": "date"}}]})
chk("тижневий звіт не користується run_report (його запити не змінено)", "run_report" not in (Path(__file__).resolve().parent / "ga4_weekly_report.py").read_text(encoding="utf-8"))

# 3) тести, що ловлять мутації
_ev2 = [lrow("20261226", "/p.html?a=1", "Organic Search", "google", "organic", "view_item", 7), lrow("20261226", "/p.html?b=2", "Organic Search", "google", "organic", "view_item", 5),
        lrow("20261226", "/p.html", "Organic Search", "google", "organic", "view_item", 3)]
_lr = ga.landing_rows([], _ev2)
chk("події: три рядки одного ключа після зрізання query СКЛАДАЮТЬСЯ (7+5+3=15), не перезаписуються", len(_lr) == 1 and _lr[0][6] == 15 and _lr[0][5] == 0)
_lr2 = ga.landing_rows([srow("20261226", "/a.html#frag?x=1", "Direct", "(direct)", "(none)", 4), srow("20261226", "/a.html#other", "Direct", "(direct)", "(none)", 6), srow("20261226", "#only", "Direct", "(direct)", "(none)", 1)],
                       [lrow("20261226", "/a.html#frag", "Direct", "(direct)", "(none)", "add_to_cart", 2)])
chk("fragment (#) зрізано: «/a.html#…» → один рядок сеанси 10, add_to_cart 2; «#only» → (not set)",
    len(_lr2) == 2 and next(x for x in _lr2 if x[1] == "/a.html")[5:] == [10, 0, 2, 0, 0] and any(x[1] == "(not set)" for x in _lr2) and not any("#" in x[1] for x in _lr2))
_orig_rm2 = ga.ROWS_MAX
ga.ROWS_MAX = 2
try:
    _ev_full = [lrow("20261226", "/", "Direct", "(direct)", "(none)", "view_item", 1), lrow("20261226", "/b", "Direct", "(direct)", "(none)", "view_item", 1)]
    _pf4 = td / "probe_ev_limit.csv"
    ga.make_session = lambda: Sess([Resp(200, {"rows": [srow("20261226", "/", "Direct", "(direct)", "(none)", 3)]}), Resp(200, {"rows": _ev_full})])
    alerts.clear()
    with contextlib.redirect_stderr(io.StringIO()) as _e4:
        rc4 = ga.main(["--landing-probe", str(_pf4)])
    chk("ліміт лише на подіях (сеансів 1 < ROWS_MAX, подій 2 = ROWS_MAX): помилка «неповні», файл не пишеться, код 1, алерту нема", rc4 == 1 and "неповні" in _e4.getvalue() and not _pf4.exists() and not alerts)
    _pf5 = td / "probe_under_limit.csv"
    ga.make_session = lambda: Sess([Resp(200, {"rows": [srow("20261226", "/", "Direct", "(direct)", "(none)", 3)]}), Resp(200, {"rows": _ev_full[:1]})])
    rc5 = ga.main(["--landing-probe", str(_pf5)])
    chk("контроль: подій на одну менше за ліміт → файл пишеться, код 0", rc5 == 0 and _pf5.exists())
finally:
    ga.ROWS_MAX = _orig_rm2


print("\nFAIL:" if F else "\nOK: усі перевірки пройдені", *F, sep="\n")
sys.exit(1 if F else 0)
