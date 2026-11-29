# -*- coding: utf-8 -*-
"""test_ga4_weekly_report.py — тижневий звіт GA4 (офлайн, підміна Data API і логів). `python test_ga4_weekly_report.py` -> exit 0/1."""
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ["GA4W_LOG_DIR"] = tempfile.mkdtemp() + os.sep      # порожня тека логів: Apache-розділ не лізе в бойові логи
sys.path.insert(0, str(Path(__file__).parent))
import ga4_weekly_report as gw  # noqa: E402
import daily_files_to_shared as dl  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


class Resp:
    status_code = 200

    def __init__(self, body):
        self._b = body

    def json(self):
        return self._b


def R(dims, mets):
    return {"dimensionValues": [{"value": v} for v in dims], "metricValues": [{"value": str(v)} for v in mets]}


class Sess:
    """Відповідає за ТІЛОМ запиту: який набір вимірів/метрик — такі й рядки; запам'ятовує тіла."""
    def __init__(self, fail_metric=None):
        self.bodies, self.fail_metric = [], fail_metric

    def post(self, url, json=None, timeout=0):
        self.bodies.append(json)
        dims = [d["name"] for d in json["dimensions"]]
        mets = [m["name"] for m in json["metrics"]]
        if self.fail_metric and self.fail_metric in mets:
            return type("E", (), {"status_code": 400, "text": "bad metric", "json": lambda s: {"error": {"message": "bad"}}})()
        if dims == ["sessionSourceMedium"]:
            return Resp({"rows": [R(["google / organic"], [100, 60, 3, 450.5][:len(mets)]), R(["facebook / referral"], [20, 8, 0, 0][:len(mets)])]})
        if dims == ["sessionSource", "landingPagePlusQueryString"]:
            return Resp({"rows": [R(["facebook", "/product-1.html?utm_source=facebook"], [7, 3])]})
        if dims == ["deviceCategory", "eventName"]:
            return Resp({"rows": [R(["mobile", "view_item"], [50, 30]), R(["desktop", "view_item"], [20, 15]), R(["mobile", "begin_checkout"], [4, 3])]})
        if dims == ["date"]:
            return Resp({"rows": [R(["20261128"], [5, 4]), R(["20261127"], [2, 2])]})
        if dims == ["pagePath"]:
            return Resp({"rows": [R(["/product-243022.html"], [3])]})
        return Resp({"rows": []})


s = Sess()
md = gw.build_report(s, "545197615", date(2026, 11, 29), "2026-11-01", "2026-11-28")
chk("звіт містить усі розділи (1)–(5)", all(k in md for k in ("(1) Канали, 7 діб", "(1) Канали, накопичувально", "(2) Сторінки входу", "(3) Воронка подіями, 7 діб", "(4) «Сторінку не знайдено»", "(5) Apache")))
chk("7-доба = 22–28.11 (7 діб до вчора), накопичувально = задане 2026-11-01…2026-11-28", "2026-11-22 … 2026-11-28" in md and "2026-11-01 … 2026-11-28" in md)
chk("канали: рядки й разом (google 100 сеансів, разом 120)", "| google / organic | 100 | 60 | 3 | 450.50 |" in md and "| **разом (топ-25 рядків)** | 120 |" in md)
chk("воронка: mobile/desktop окремо, пропущена подія → 0", "| view_item | 50 подій / 30 корист. | 20 подій / 15 корист. |" in md and "| purchase | 0 | 0 |" in md)
sec4 = md[md.index("(4) «Сторінку не знайдено»"):md.index("(5) Apache")]
chk("404: дати у форматі YYYY-MM-DD, відсортовано, топ pagePath", sec4.index("| 2026-11-27 |") < sec4.index("| 2026-11-28 |") and "/product-243022.html" in sec4)
chk("запит соц-вікон: фільтр CONTAINS за facebook/instagram/youtube/pinterest/chatgpt (orGroup)",
    any("dimensionFilter" in b and len(b["dimensionFilter"]["orGroup"]["expressions"]) == 5 for b in s.bodies if "dimensionFilter" in b and "orGroup" in b["dimensionFilter"]))
chk("запит воронки: inListFilter із 6 подіями", any("dimensionFilter" in b and b["dimensionFilter"].get("filter", {}).get("inListFilter", {}).get("values") == gw.FUNNEL for b in s.bodies))
chk("запит 404: pageTitle CONTAINS «не знайдено» без урахування регістру",
    any(b.get("dimensionFilter", {}).get("filter", {}).get("fieldName") == "pageTitle" for b in s.bodies))
s2 = Sess(fail_metric="keyEvents")
chk("keyEvents не приймається → fallback на conversions", gw.key_events_metric(s2, "1", "2026-11-22", "2026-11-28") == "conversions")

# канал: post_weekly — newest-on-top, ідемпотентно, не ламає розбір «## »
with tempfile.TemporaryDirectory() as td:
    ch = Path(td) / "MARKETING_CHANNEL.md"
    ch.write_text("## [SMM → власник] старий запис\nтекст\n", encoding="utf-8")
    ok1 = dl.post_weekly("## GA4 звіт\n### (1) таблиця\nрядок", "2026-11-30", ch)
    t = ch.read_text(encoding="utf-8")
    chk("post_weekly: додав зверху (перед старим записом), заголовок звіту знижено до ####", ok1 and t.startswith("## [Автомат → SMM] GA4 тижневий звіт 2026-11-30") and t.index("старий запис") > t.index("#### GA4 звіт"))
    chk("post_weekly: той самий день удруге не додається", dl.post_weekly("x", "2026-11-30", ch) is False and t.count("GA4 тижневий звіт 2026-11-30") == 1)
    chk("PATTERNS: ga4_weekly_ доставляється, latest_per_pattern бере .md", "ga4_weekly_" in dl.PATTERNS and "ga4_weekly_2026-11-30.md" in dl.latest_per_pattern(["ga4_weekly_2026-11-23.md", "ga4_weekly_2026-11-30.md"]))

# --- follow-up за аудитом #2132 -------------------------------------------------------------------------------------------------------
class SessTab(Sess):
    def post(self, url, json=None, timeout=0):
        dims = [d["name"] for d in json["dimensions"]]
        if dims == ["deviceCategory", "eventName"]:
            self.bodies.append(json)
            return Resp({"rows": [R(["mobile", "view_item"], [5, 4]), R(["tablet", "view_item"], [3, 2]), R(["desktop", "view_item"], [1, 1])]})
        return super().post(url, json, timeout)


fun = gw.sec_funnel(SessTab(), "1", "2026-11-22", "2026-11-28", "7 діб")
chk("воронка: tablet не губиться (колонка і значення)", "| подія | mobile | desktop | tablet |" in fun and "| view_item | 5 подій / 4 корист. | 1 подій / 1 корист. | 3 подій / 2 корист. |" in fun)
chk("у звіті нема зашитої фрази про «стрибок з 21.11»", "стрибок з 21.11" not in md)
import gzip as _gz
with tempfile.TemporaryDirectory() as ld:
    full = '1.2.3.4 - - [25/Nov/2026:10:00:00 +0200] "GET /product-1.html?utm_source=facebook HTTP/1.1" 200 100 "-" "Mozilla/5.0"'+chr(10)
    full = full * 3
    open(os.path.join(ld, "access_log"), "w").write(full)
    raw = _gz.compress((full * 50).encode())
    open(os.path.join(ld, "access_log-backup-2026-11-22-1.gz"), "wb").write(raw[: len(raw) // 2])      # обрізаний .gz (ротація)
    old_dir = gw.APACHE_LOGDIR
    gw.APACHE_LOGDIR = ld + os.sep
    try:
        ap = gw.sec_apache(date(2026, 11, 22), date(2026, 11, 28))
    finally:
        gw.APACHE_LOGDIR = old_dir
    chk("Apache: обрізаний .gz не ламає секцію (EOFError/BadGzipFile) і дані з цілого логу лишаються", "не вдалось" not in ap and "| facebook | 1 |" in ap)

print("\nFAIL:" if F else "\nOK: усі перевірки пройдені", *F, sep="\n")
sys.exit(1 if F else 0)
