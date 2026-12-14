#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_gmc_price_competitiveness.py — мітка g:custom_label_1 = vyhidni/ni (рішення власника 13.11 «Реклама лише вигідних»).
Без мережі: сесія Merchant API підмінена. `python test_gmc_price_competitiveness.py` → exit 0/1."""
import json
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ["AUDIT_NO_TELEGRAM"] = "1"
import gmc_price_competitiveness as g  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


alerts = []
g._alert = lambda k, t: alerts.append(k)


def P(units, cur="UAH"):
    return {"amountMicros": str(int(units * 1_000_000)), "currencyCode": cur}


def row(oid, price, bench, country="UA", cur="UAH", bcur=None):
    r = {"offerId": oid, "reportCountryCode": country, "id": f"online~uk~UA~{oid}"}
    if price is not None:
        r["price"] = P(price, cur)
    if bench is not None:
        r["benchmarkPrice"] = P(bench, bcur or cur)
    return r


# ── правило
labels, st = g.classify([row("a", 100, 120), row("b", 100, 100), row("c", 130, 120), row("d", 100, None), row("e", None, 100), row("f", 100, 120, bcur="EUR")])
chk("ціна < контрольної → vyhidni; ціна = контрольній → vyhidni (ціна ≤ benchmark)", labels["a"] == "vyhidni" and labels["b"] == "vyhidni")
chk("дорожче за контрольну → ni", labels["c"] == "ni")
chk("без контрольної ціни → ni (доведено вигідний ≠ не доведено протилежне)", labels["d"] == "ni")
chk("без нашої ціни → ni; інша валюта → ni (не порівнюємо різні валюти)", labels["e"] == "ni" and labels["f"] == "ni")
chk("зведення: units=6 vyhidni=2 ni_pricier=1 ni_no_benchmark=3", st["units"] == 6 and st["vyhidni"] == 2 and st["ni_pricier"] == 1 and st["ni_no_benchmark"] == 3)

# ── одиниця: uk+ru рядки одного товару = один товар
labels2, st2 = g.classify([row("x", 100, 120), row("x", 100, 120), row("y", 100, 120), row("y", 130, 120), row("z", 100, None), row("z", 100, 120)])
chk("два рядки (uk+ru) одного товару — ОДИН товар (units=3, не 6)", st2["units"] == 3 and st2["rows"] == 6)
chk("кілька рядків: vyhidni лише коли жоден рядок із контрольною ціною не дорожчий (x — так, y — ні; z — один рядок без контрольної, інший вигідний → vyhidni)", labels2 == {"x": "vyhidni", "y": "ni", "z": "vyhidni"})
labels3, st3 = g.classify([row("u", 100, 120, country="PL"), row("v", 100, 120), {"price": P(1), "reportCountryCode": "UA"}])
chk("країна ≠ UA пропускається; рядок без offerId пропускається й рахується", "u" not in labels3 and st3["rows_other_country"] == 1 and st3["rows_no_offer"] == 1 and labels3 == {"v": "vyhidni"})
chk("порожній звіт → порожні мітки", g.classify([])[0] == {} and g.classify([])[1]["units"] == 0)

# ── розподіл відхилення (міра; мітки з неї не залежать)
rows_sp = [row("s1", 100, 100), row("s2", 110, 100), row("s3", 95, 100), row("s4", 120, 100), row("s5", 130, 100), row("s6", 200, 100), row("s7", 100, None), row("s8", 104, 100)]
lab_sp, st_sp = g.classify(rows_sp)
sp = st_sp["spread"]
chk("розподіл: n = товари З контрольною ціною (7 з 8; s7 без контрольної не входить)", sp["n"] == 7)
chk("розподіл: відхилення у % від контрольної; медіана (7 значень: −5, 0, 4, 10, 20, 30, 100) = +10", sp["pct"]["p50"] == 10.0 and sp["pct"]["p10"] < 0 < sp["pct"]["p90"])
chk("розподіл: ПРОМІЖКИ перевищення серед дорожчих (≤5: s8=4; 5–10: s2=10 → 5–10 включно; 10–20: s4=20; 20–50: s5=30; >50: s6=100)", sp["pricier_buckets"] == {"le5": 1, "5_10": 1, "10_20": 1, "20_50": 1, "gt50": 1} and sp["pricier_median_pct"] == 20.0)
chk("розподіл не впливає на мітки (ті самі vyhidni/ni)", lab_sp["s1"] == "vyhidni" and lab_sp["s3"] == "vyhidni" and lab_sp["s2"] == "ni" and lab_sp["s7"] == "ni")
chk("кілька рядків одного товару: береться НАЙДОРОЖЧЕ відхилення", g.classify([row("m", 100, 100), row("m", 150, 100)])[1]["spread"]["pct"]["p50"] == 50.0)
chk("порожні/нульові дані: spread_stats не кидає (n=0)", g.spread_stats([])["n"] == 0 and g.spread_stats([0])["n"] == 0)
chk("текст розподілу є в зведенні запуску; для порожнього — порожній рядок", "РОЗПОДІЛ відхилення" in g.summary_text(st_sp, "2026-11-13") and g.spread_text({"spread": None}) == "" and g.spread_text({}) == "")

# ── API: пагінація, кандидати запиту, зведення
class Resp:
    def __init__(self, d, code=200, text=""):
        self.d, self.code, self.text = d, code, text

    def raise_for_status(self):
        if self.code >= 400:
            e = RuntimeError(f"HTTP {self.code}")
            e.response = self
            raise e

    def json(self):
        return self.d


class S:
    def __init__(self, handler):
        self.handler, self.calls = handler, []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        return self.handler(len(self.calls), json)


def wrap(r):
    return {"priceCompetitivenessProductView": r}


def h_ok(n, body):
    if "pageToken" not in body:
        return Resp({"results": [wrap(row("a", 100, 120)), wrap(row("b", 130, 120))], "nextPageToken": "T2"})
    return Resp({"results": [wrap(row("c", 90, None))]})


s = S(h_ok)
rows, variant = g.fetch_any(s)
chk("пагінація nextPageToken: усі 3 рядки зібрано, 2 запити; перший варіант таблиці спрацював", len(rows) == 3 and len(s.calls) == 2 and variant == "price_competitiveness_product_view")
chk("запит: POST reports:search акаунта, SELECT з id, offer_id, report_country_code, price, benchmark_price FROM таблиці (id і країна — обов'язкові в SELECT за документацією)",
    s.calls[0][0].endswith("/accounts/5824264949/reports:search") and all(f in s.calls[0][1]["query"] for f in ("id", "offer_id", "report_country_code", "price", "benchmark_price")) and "FROM price_competitiveness_product_view" in s.calls[0][1]["query"])


def h_second(n, body):
    if "price_competitiveness_product_view" in body["query"]:
        return Resp({}, 400, "INVALID table")
    return Resp({"results": [wrap(row("a", 100, 120))]})


s = S(h_second)
rows, variant = g.fetch_any(s)
chk("перший варіант таблиці відхилено (400) → пробується другий; назва вдалого запам'ятовується", variant == "PriceCompetitivenessProductView" and len(rows) == 1)
s = S(lambda n, b: Resp({}, 403, "no scope"))
try:
    g.fetch_any(s)
    ok = False
except RuntimeError as e:
    ok = "403" in str(e) and "no scope" in str(e)
chk("усі варіанти відхилено → RuntimeError із відповіддю API (для алерту/каналу)", ok)

# ── знімок: запис, свіжість, відмова не перезаписує
tmp = Path(tempfile.mkdtemp()) / "snap.json"
NOW = datetime(2026, 11, 13, 12, 0, 0)
rc = g.run(session=S(h_ok), now=NOW, path=tmp)
d = json.loads(tmp.read_text(encoding="utf-8"))
chk("run: знімок записано (labels, stats, date, query_variant), код 0", rc == 0 and d["labels"] == {"a": "vyhidni", "b": "ni", "c": "ni"} and d["stats"]["units"] == 3 and d["date"] == "2026-11-13" and d["query_variant"])
chk("load_labels: свіжий знімок читається", g.load_labels(tmp, now=NOW + timedelta(days=1)) == d["labels"])
chk("load_labels: старший за 7 діб → {} (застарілі мітки не ставимо)", g.load_labels(tmp, now=NOW + timedelta(days=8)) == {})
chk("load_labels: нема файлу / битий файл → {} без винятку", g.load_labels(Path(tempfile.mkdtemp()) / "none.json") == {} and g.load_labels(Path(__file__)) == {})
before = tmp.read_text(encoding="utf-8")
alerts.clear()
rc = g.run(session=S(lambda n, b: Resp({}, 403, "no scope")), now=NOW, path=tmp)
chk("збій API: код 1, алерт, попередній знімок НЕ перезаписано", rc == 1 and "gmc_price_comp_fail" in alerts and tmp.read_text(encoding="utf-8") == before)
alerts.clear()
rc = g.run(session=S(lambda n, b: Resp({"results": []})), now=NOW, path=tmp)
chk("порожній звіт: код 1, алерт, знімок не перезаписано", rc == 1 and "gmc_price_comp_empty" in alerts and tmp.read_text(encoding="utf-8") == before)
txt = g.summary_text(d["stats"], d["date"], d["query_variant"])
chk("зведення називає одиницю (товар offerId), дату знімка і три числа", "ОДИНИЦЯ — товар" in txt and "2026-11-13" in txt and "vyhidni" in txt and "контрольної ціни нема" in txt)

# ── refresh_if_stale
calls = []
g._REFRESH_DONE = False
g.refresh_if_stale(now=NOW + timedelta(hours=1), path=tmp, runner=lambda: calls.append(1))
chk("refresh_if_stale: знімок свіжий (<20 год) → не оновлюємо", calls == [])
g._REFRESH_DONE = False
g.refresh_if_stale(now=NOW + timedelta(hours=30), path=tmp, runner=lambda: calls.append(1))
chk("refresh_if_stale: знімок старий → оновлюємо раз", calls == [1])
g.refresh_if_stale(now=NOW + timedelta(hours=30), path=tmp, runner=lambda: calls.append(1))
chk("refresh_if_stale: раз за процес", calls == [1])
g._REFRESH_DONE = False


def boom():
    raise SystemExit("нема google-auth")


g.refresh_if_stale(now=NOW + timedelta(hours=30), path=tmp, runner=boom)
chk("refresh_if_stale: SystemExit/виняток у runner не валить виклик (фід-генерація)", True)
g._REFRESH_DONE = True

# ── раннє попередження про застарілий/відсутній знімок (SEO 14.11: без міток кампанія не покаже жодного товару)
fresh_tmp = Path(tempfile.mkdtemp()) / "s.json"
g.write_snapshot({"a": "vyhidni"}, {"units": 1}, "t", NOW, fresh_tmp)
alerts.clear()
chk("знімок свіжий (5 год) → сигналу нема", g.check_freshness_alert(fresh_tmp, NOW + timedelta(hours=5), key_exists=True) is None and alerts == [])
alerts.clear()
chk("знімок 40 год → попередження gmc_price_comp_old (мітки ще діють)", g.check_freshness_alert(fresh_tmp, NOW + timedelta(hours=40), key_exists=True) == "old" and alerts == ["gmc_price_comp_old"])
alerts.clear()
chk("знімок старший за 7 діб → gmc_price_comp_expired (мітки зникли)", g.check_freshness_alert(fresh_tmp, NOW + timedelta(days=8), key_exists=True) == "expired" and alerts == ["gmc_price_comp_expired"])
alerts.clear()
none_tmp = Path(tempfile.mkdtemp()) / "none.json"
chk("знімка нема, ключ є → gmc_price_comp_missing", g.check_freshness_alert(none_tmp, NOW, key_exists=True) == "missing" and alerts == ["gmc_price_comp_missing"])
alerts.clear()
chk("знімка нема, ключа нема (Windows/тест) → мовчимо", g.check_freshness_alert(none_tmp, NOW, key_exists=False) is None and alerts == [])
g._alert = lambda k, t: (_ for _ in ()).throw(RuntimeError("x"))
chk("збій відправки сигналу не кидає назовні", g.check_freshness_alert(fresh_tmp, NOW + timedelta(hours=40), key_exists=True) is None)
g._alert = lambda k, t: alerts.append(k)

# ── фід: _build_xml ставить custom_label_1, custom_label_0 лишається
import generate_google_feed as gf  # noqa: E402


def item(pid, price="100.00 UAH", band="100-250"):
    return {"id": pid, "title": f"Товар {pid}", "description": "d", "link": f"https://plutustoys.com.ua/product-{pid}.html", "image_link": "https://plutustoys.com.ua/i.jpg", "price": price,
            "availability": "in_stock", "condition": "new", "brand": "B", "google_product_category": "1", "category_name": "Іграшки", "price_band": band}


gf._price_labels = lambda: {"1": "vyhidni", "2": "ni"}
root = gf._build_xml([item("1"), item("2"), item("3")])
NS = "{http://base.google.com/ns/1.0}"
ent = {e.findtext(NS + "id"): e for e in root.iter("item")}
chk("XML: товар 1 → vyhidni, 2 → ni, 3 (нема в свіжому знімку = контрольної ціни нема) → ni", ent["1"].findtext(NS + "custom_label_1") == "vyhidni" and ent["2"].findtext(NS + "custom_label_1") == "ni" and ent["3"].findtext(NS + "custom_label_1") == "ni")
chk("XML: custom_label_0 (цінова смуга) не зачеплено", all(e.findtext(NS + "custom_label_0") == "100-250" for e in ent.values()))
gf._price_labels = lambda: {}
root = gf._build_xml([item("1")])
chk("нема міток (знімка нема/старий) → фід без custom_label_1, як було", next(root.iter("item")).find(NS + "custom_label_1") is None)
import importlib  # noqa: E402
importlib.reload(gf)
orig = g.labels_for_feed
g.labels_for_feed = lambda: (_ for _ in ()).throw(RuntimeError("x"))
chk("_price_labels: збій модуля мітки → {} без винятку (фід не падає)", gf._price_labels() == {})
g.labels_for_feed = orig

# ── побаркодний знімок цін для SEO (запит 15.11: розділити «дорожчі» і «нема контрольної ціни»)
det = {}
labs2, st2 = g.classify([row("a", 100, 120), row("c", 130, 120), row("d", 100, None), row("e", None, 100), row("m", 100, 100), row("m", 90, 100), row("w", 110, 100), row("w", 100, 100)], detail=det)
labs0, st0 = g.classify([row("a", 100, 120), row("c", 130, 120), row("d", 100, None), row("e", None, 100), row("m", 100, 100), row("m", 90, 100), row("w", 110, 100), row("w", 100, 100)])
chk("detail НЕ змінює labels/stats (з detail і без — ідентично)", labs2 == labs0 and st2 == st0)
chk("detail: класи vyhidni / pricier / no_benchmark збігаються з міткою (a vyhidni, c pricier, d і e no_benchmark)", det["a"]["class"] == "vyhidni" and det["c"]["class"] == "pricier" and det["d"]["class"] == "no_benchmark" and det["e"]["class"] == "no_benchmark")
chk("detail: ціни в гривнях, a=100/120, c=130/120", (det["a"]["price"], det["a"]["benchmark"]) == (100.0, 120.0) and (det["c"]["price"], det["c"]["benchmark"]) == (130.0, 120.0))
chk("detail: без контрольної — наша ціна є, контрольної нема (d: 100/None); без нашої ціни — обидва None (e)", det["d"]["price"] == 100.0 and det["d"]["benchmark"] is None and det["e"]["price"] is None and det["e"]["benchmark"] is None)
chk("detail: кілька рядків товару → найгірший (найдорожчий відносно контрольної): w=110/100 pricier, m=100/100 vyhidni", (det["w"]["price"], det["w"]["class"]) == (110.0, "pricier") and (det["m"]["price"], det["m"]["class"]) == (100.0, "vyhidni"))
detz = {}
g.classify([row("z", 100, 100), row("z", 120, 100)], detail=detz)
chk("detail: найгірший рядок СТОЇТЬ ДРУГИМ (z: 100/100, потім 120/100) → price=120, pricier (тест відрізняє «найгірший» від «першого», аудит #1551)", (detz["z"]["price"], detz["z"]["class"]) == (120.0, "pricier"))
tdet = Path(tempfile.mkdtemp())
pth = g.write_detail_csv(det, NOW, tdet)
import csv as _csv2  # noqa: E402
rdd = list(_csv2.reader(open(pth, encoding="utf-8-sig"))) if pth else []
chk("write_detail_csv: файл gmc_price_detail_<дата>.csv, шапка, рядок на offerId (6), відсортовано", pth and pth.name == "gmc_price_detail_2026-11-13.csv" and rdd[0] == g.DETAIL_FIELDS and len(rdd) == 7 and [r[0] for r in rdd[1:]] == sorted(det))
rc_ = {r[0]: r for r in rdd[1:]}
chk("CSV: c=130/120 pricier; d порожня контрольна; e обидві порожні; жодної колонки собівартості/опту", rc_["c"][1:3] == ["130.0", "120.0"] and rc_["c"][4] == "pricier" and rc_["d"][2] == "" and rc_["e"][1] == "" and all(("cost" not in h and "wholesale" not in h) for h in rdd[0]))
chk("write_detail_csv: порожній detail → None, файл не створено", g.write_detail_csv({}, NOW, tdet / "x") is None and not (tdet / "x").exists())
tmp3 = Path(tempfile.mkdtemp()) / "snap.json"
rc3 = g.run(session=S(h_ok), now=NOW, path=tmp3)
chk("run: поруч зі знімком з'являється gmc_price_detail_<дата>.csv", rc3 == 0 and (tmp3.parent / "gmc_price_detail_2026-11-13.csv").exists())
orig_w = g.write_detail_csv
g.write_detail_csv = lambda *a, **k: (_ for _ in ()).throw(OSError("disk"))
tmp4 = Path(tempfile.mkdtemp()) / "snap.json"
try:
    rc4 = g.run(session=S(h_ok), now=NOW, path=tmp4)
finally:
    g.write_detail_csv = orig_w
chk("збій запису detail НЕ ламає знімок міток: код 0, snap.json записано", rc4 == 0 and tmp4.exists())
_huge = {"offerId": "H", "reportCountryCode": "UA", "price": {"amountMicros": str(10 ** 400), "currencyCode": "UAH"}, "benchmarkPrice": {"amountMicros": "1000000", "currencyCode": "UAH"}}
try:
    dh = {}
    lh, sh = g.classify([_huge, row("a", 100, 120)], detail=dh)
    lh0, sh0 = g.classify([_huge, row("a", 100, 120)])
    ok_h = lh == lh0 and sh == sh0 and dh["H"]["class"] == "pricier"
except Exception:  # noqa: BLE001
    ok_h = False
chk("величезні micros (OverflowError у p/b) НЕ обвалюють classify, labels/stats ті самі що без detail (регресія аудиту #1551)", ok_h)
import daily_files_to_shared as _dl  # noqa: E402
chk("daily_files_to_shared.PATTERNS містить gmc_price_detail_ (доїде в SEO_метрики)", "gmc_price_detail_" in _dl.PATTERNS)


# ── утримання контрольної ціни (рішення власника 13.12.2026, BENCH_HOLD_DAYS з виміряного розподілу)
import csv as _csvh
def _wr(d, date, rows_):
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f"gmc_price_detail_{date}.csv", "w", encoding="utf-8-sig", newline="") as fh:
        w_ = _csvh.writer(fh); w_.writerow(g.DETAIL_FIELDS)
        for oid_, b_ in rows_:
            w_.writerow([oid_, "100.0", "" if b_ is None else b_, "", "x"])
chk("BENCH_HOLD_DAYS = 4 (виміряне: 91,1 % зникнень ≤4 діб)", g.BENCH_HOLD_DAYS == 4)
TD = Path(tempfile.mkdtemp()); NH = datetime(2026, 12, 13, 19, 0, 0)
_wr(TD, "2026-12-09", [("old5", 500.0)])                                 # 4 доби тому → на межі, тримаємо
_wr(TD, "2026-12-08", [("old5d", 500.0)])                                # 5 діб → ні
_wr(TD, "2026-12-11", [("h", 1209.58), ("both", 300.0), ("both2", 300.0), ("emp", None), ("zero", 0.0)])
_wr(TD, "2026-12-12", [("both", 310.0), ("both2", 310.0)])                                 # новіший файл виграє
(TD / "gmc_price_detail_garbage.csv").write_text("x", encoding="utf-8")
(TD / "gmc_price_detail_2026-12-14.csv").write_text("offer_id,our_price_uah,benchmark_price_uah,ratio,class\nfut,1,999,1,x\n", encoding="utf-8")   # майбутнє — ігнор
out_, n_ = g.hold_missing_bench({"fresh": 10.0, "both": 320.0}, NH, TD)
chk("утримання: зниклий h береться з CSV 11.12 (1209.58); межа 4 доби вкл.; 5 діб — ні", out_.get("h") == 1209.58 and out_.get("old5") == 500.0 and "old5d" not in out_)
chk("утримання: свіжа контрольна перемагає утримувану (both=320, не 310/300); порожня контрольна не береться; майбутній/зіпсований файл ігноруються", out_["both"] == 320.0 and out_["both2"] == 310.0 and "emp" not in out_ and "zero" not in out_ and "fut" not in out_ and out_["fresh"] == 10.0)
chk("утримання: лічильник = h, both2, old5 (3)", n_ == 3)
_in = {"z": 1.0}; g.hold_missing_bench(_in, NH, TD)
chk("утримання не мутує вхідний словник", _in == {"z": 1.0})
chk("утримання: теки нема / збій → bench як є, 0", g.hold_missing_bench({"a": 1.0}, NH, TD / "nope") == ({"a": 1.0}, 0))
out0, n0 = g.hold_missing_bench({"a": 1.0}, NH, TD, hold_days=0)
chk("hold_days=0 → нічого не береться зі старих файлів", n0 == 0 and out0 == {"a": 1.0})
# повний цикл run: зник товар, що був учора → у snapshot.bench утриманий, у свіжому CSV його НЕ має (без ланцюжка)
TR = Path(tempfile.mkdtemp()); _wr(TR, "2026-11-12", [("zz", 777.0)])
rcr = g.run(session=S(h_ok), now=NOW, path=TR / "snap.json")
dr = json.loads((TR / "snap.json").read_text(encoding="utf-8"))
csvn = (TR / "gmc_price_detail_2026-11-13.csv").read_text(encoding="utf-8-sig")
chk("run: зниклий zz утримано у snapshot.bench (777.0), load_benchmarks його віддає", rcr == 0 and dr["bench"].get("zz") == 777.0 and dr["stats"].get("bench_held") == 1 and g.load_benchmarks(TR / "snap.json", now=NOW).get("zz") == 777.0)
chk("run: свіжий CSV містить лише сирі дані (zz у ньому нема) — утримання не ланцюжиться", "zz" not in csvn)
TR2 = Path(tempfile.mkdtemp()); _wr(TR2, "2026-11-08", [("zz", 777.0)])
g.run(session=S(h_ok), now=NOW, path=TR2 / "snap.json")
chk("run: контрольна старша 4 діб НЕ утримується", "zz" not in json.loads((TR2 / "snap.json").read_text(encoding="utf-8")).get("bench", {}))

print("\nFAIL:" if F else "\nOK: усі перевірки пройдені", *F, sep="\n")
sys.exit(1 if F else 0)
