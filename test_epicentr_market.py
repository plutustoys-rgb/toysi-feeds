#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_epicentr_market.py — тести epicentr_market_crawl.py і epicentr_market_match.py.
МЕРЕЖА НЕ ПОТРІБНА: HTTP (`_get`) і паузи (`_sleep`) підмінені; фікстури — мініатюрні копії РЕАЛЬНИХ
відповідей epicentrk.ua (зняті живо 12.12.2026; лише публічні поля кількох товарів) у
test_fixtures/epicentr_market/. Потрібен `node` (парсинг __NUXT__). `python test_epicentr_market.py` → exit 0/1.
"""
import json
import os
import re
import shutil
import sys
import tempfile

import epicentr_market_crawl as emc
import epicentr_market_match as emm

HERE = os.path.dirname(os.path.abspath(__file__))
FX = os.path.join(HERE, "test_fixtures", "epicentr_market")
_FAILS = []


def _check(name, cond):
    print(f"[{'OK ' if cond else 'FAIL'}] {name}")
    if not cond:
        _FAILS.append(name)


def fx(name):
    with open(os.path.join(FX, name), encoding="utf-8") as f:
        return f.read()


def as_page(html, n, params=None):
    """Той самий фікстурний HTML, але як сторінка №n: інший pageIndex, унікальні id, (опц.) інші params."""
    html = re.sub(r'"pageIndex": \d+', f'"pageIndex": {n}', html)
    html = re.sub(r'"id": "([A-Za-z0-9]+)"', lambda m: f'"id": "{m.group(1)}p{n}"', html)
    for k, v in (params or {}).items():
        html = re.sub(rf'"{k}": \d+', f'"{k}": {v}', html)
    return html


class Net:
    """Підміна emc._get: відповіді по черзі (список (status, text, url) або Exception); пише виклики й паузи."""

    def __init__(self, responses=None, handler=None):
        self.responses = list(responses or [])
        self.handler = handler
        self.calls = []
        self.sleeps = []

    def get(self, url, referer=None):
        self.calls.append(url)
        if self.handler:
            r = self.handler(url)
        else:
            r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def install(net):
    emc._get = net.get
    emc._sleep = lambda s: net.sleeps.append(s)


_REAL_GET, _REAL_SLEEP = emc._get, emc._sleep


def tmpdir():
    return tempfile.mkdtemp(prefix="epmkt_")


def ok(slug, n, html):
    return (200, html, emc.page_url(slug, n))


def read_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def run_crawl(cats, net, out, **kw):
    install(net)
    return emc.crawl(cats, outdir=out, log=lambda *a: None, **kw)


# ============================================================================ парсер
def test_parser():
    recs, meta = emc.parse_html(fx("lego_p1.html"), "konstruktory-lego", "2026-12-12T10:00:00+02:00")
    _check("парсер: 5 товарів із 7 елементів (банер і null відфільтровані)", len(recs) == 5 and meta["raw_items"] == 7
           and meta["skipped"] == 2)
    r = recs[0]
    need = {"id", "product_id", "name", "url", "price", "oldPrice", "seller", "brand", "category_slug",
            "availability_code", "properties", "fetched_at"}
    _check("парсер: усі поля запису присутні", need <= set(r))
    _check("парсер: id — рядок, ціна число, seller=epicentrk, код 100",
           isinstance(r["id"], str) and isinstance(r["price"], (int, float)) and r["seller"] == "epicentrk"
           and r["availability_code"] == 100)
    _check("парсер: category_slug і fetched_at проставлені", r["category_slug"] == "konstruktory-lego"
           and r["fetched_at"].startswith("2026-12-12"))
    _check("парсер: params пагінації прочитані", meta["totalPages"] == 59 and meta["totalCount"] == 3538
           and meta["totalAvail"] == 607 and meta["pageIndex"] == 1)
    recs, meta = emc.parse_html(fx("wood_p1.html"), "derevyannye-igrushki", "t")
    _check("парсер: сторонні продавці (mplc) і бренд із properties", [x["seller"] for x in recs].count("mplc") == 2
           and any(x["brand"] == "Limo Toy" for x in recs))
    _check("парсер: properties стисло — dict name→значення", isinstance(recs[0]["properties"], dict)
           and recs[0]["properties"].get("Бренд") == recs[0]["brand"])
    recs, meta = emc.parse_html(fx("lego_p11_tail.html"), "konstruktory-lego", "t")
    codes = [x["availability_code"] for x in recs]
    _check("парсер: коди наявності 100/350 розрізняються", codes.count(100) == 2 and codes.count(350) == 2)
    recs, _ = emc.parse_html(fx("lego_p59_unavail.html"), "konstruktory-lego", "t")
    _check("парсер: код 400, ціна 0 зберігаються як є", all(x["availability_code"] == 400 and x["price"] == 0 for x in recs))
    try:
        emc.parse_html("<html>нема nuxt</html>", "x", "t")
        _check("парсер: HTML без __NUXT__ → ParseFail", False)
    except emc.ParseFail:
        _check("парсер: HTML без __NUXT__ → ParseFail", True)
    bad = '<script>window.__NUXT__=(function(){return {data:[{}]}}())</script>'
    try:
        emc.parse_html(bad, "x", "t")
        _check("парсер: нема listingProducts → ParseFail (змінена розмітка)", False)
    except emc.ParseFail:
        _check("парсер: нема listingProducts → ParseFail (змінена розмітка)", True)
    evil = '<script>window.__NUXT__=(function(){while(true){}}())</script>'
    try:
        emc.eval_nuxt(emc.extract_nuxt_script(evil), timeout=5)
        _check("node: нескінченний цикл не вішає (таймаут vm/процесу)", False)
    except emc.ParseFail:
        _check("node: нескінченний цикл не вішає (таймаут vm/процесу)", True)
    test_untrusted_expression_isolation()
    saved_find = emc.find_node
    emc.find_node = lambda n=None: None
    try:
        emc.parse_html(fx("lego_p1.html"), "x", "t")
        _check("node відсутній → зрозуміла ParseFail", False)
    except emc.ParseFail as e:
        _check("node відсутній → зрозуміла ParseFail", "node" in str(e))
    emc.find_node = saved_find


def test_untrusted_expression_isolation():
    """Недовірений __NUXT__-вираз не має ні читати файли, ні бачити env, ні запускати команди
    (node --permission + порожній vm-контекст + порожнє env). Канарка — тимчасовий файл; ознака виконання — маркер-файл."""
    d = tempfile.mkdtemp(prefix="epmkt_canary_")
    canary = os.path.join(d, "canary.txt").replace("\\", "/")
    marker = os.path.join(d, "executed.txt").replace("\\", "/")
    with open(canary, "w", encoding="utf-8") as f:
        f.write("TOP-SECRET-CANARY-VALUE")
    os.environ["EPMKT_CANARY_ENV"] = "ENV-SECRET-CANARY-VALUE"
    proc = "this.constructor.constructor('return process')()"
    wproc = "window.constructor.constructor('return process')()"
    exprs = {
        "this.constructor.constructor → fs.readFileSync": f"{proc}.getBuiltinModule('fs').readFileSync('{canary}','utf8')",
        "window.constructor.constructor → fs.readFileSync": f"{wproc}.getBuiltinModule('fs').readFileSync('{canary}','utf8')",
        "this.constructor.constructor → process.env": f"{proc}.env.EPMKT_CANARY_ENV",
        "window.constructor.constructor → process.env": f"{wproc}.env.EPMKT_CANARY_ENV",
        "process.env напряму": "process.env.EPMKT_CANARY_ENV",
        "require('fs')": f"require('fs').readFileSync('{canary}','utf8')",
        "import('fs')": f"import('fs').then(function(m){{ globalThis.leak = m.readFileSync('{canary}','utf8'); }})",
        "this.constructor.constructor → child_process.execSync":
            f"{proc}.getBuiltinModule('child_process').execSync('echo x > {marker}')",
        "process.binding/спроба fs через process": f"{proc}.binding('fs')",
    }
    for label, e in exprs.items():
        js = ('window.__NUXT__=(function(){var leak=(function(){try{return String(%s)}catch(e){return "ERR:"+e.name}})();'
              'return {data:[{listingProducts:[{id:"1",name:"x:"+leak}]}]}}())' % e)
        try:
            data = emc.eval_nuxt(js, timeout=20)
            out = json.dumps(data, ensure_ascii=False)
        except emc.ParseFail as ex:
            out = "ParseFail:" + str(ex)
        leaked = "TOP-SECRET-CANARY-VALUE" in out or "ENV-SECRET-CANARY-VALUE" in out
        _check(f"ізоляція: {label} → нічого не прочитано (помилка парсингу/порожній результат)", not leaked)
    _check("ізоляція: команду не виконано (маркер-файл не створено)", not os.path.exists(marker))
    # позитивний контроль: той самий механізм на нормальній фікстурі працює під --permission
    recs, _ = emc.parse_html(fx("lego_p1.html"), "x", "t")
    _check("ізоляція: нормальна фікстура LEGO парситься під node --permission", len(recs) == 5)
    # контроль самого механізму: без ізоляції канарка ЧИТАЄТЬСЯ (інакше тест беззубий)
    import subprocess
    r = subprocess.run([emc.find_node(), "-e", f"process.stdout.write(require('fs').readFileSync('{canary}','utf8'))"],
                       capture_output=True, text=True)
    _check("контроль: звичайний node канарку читає (тест не беззубий)", "TOP-SECRET-CANARY-VALUE" in r.stdout)
    r = subprocess.run([emc.find_node(), "--permission", "-e", f"process.stdout.write(require('fs').readFileSync('{canary}','utf8'))"],
                       capture_output=True, text=True)
    _check("контроль: node --permission канарку НЕ читає", "TOP-SECRET-CANARY-VALUE" not in r.stdout and r.returncode != 0)
    del os.environ["EPMKT_CANARY_ENV"]
    shutil.rmtree(d, ignore_errors=True)


def test_config():
    cats = emc.DEFAULT_CATEGORIES
    _check("конфіг: без дублікатів", len(cats) == len(set(cats)))
    _check("конфіг: 14 ядерних категорій власника", len(emc.CORE_CATEGORIES) == 14
           and "konstruktory-lego" in cats and "derevyannye-igrushki" in cats)
    _check("конфіг: нема не-іграшкових (книги, зброя, косметика)",
           not any(x in cats for x in ("detskaya-literatura", "detskoe-oruzhie", "patrony-k-detskomu-oruzhiyu",
                                       "detskaya-kosmetika", "zootovary")))
    _check("page_url: стор.1 без параметра, далі ?PAGEN_1=N (не ?page=)",
           emc.page_url("pazly", 1) == "https://epicentrk.ua/ua/shop/pazly/"
           and emc.page_url("pazly", 7) == "https://epicentrk.ua/ua/shop/pazly/?PAGEN_1=7")
    _check("pages_limit: ceil(totalAvail/60)+2, але не більше totalPages",
           emc.pages_limit({"totalAvail": 607, "totalPages": 59}) == 13
           and emc.pages_limit({"totalAvail": 100, "totalPages": 3}) == 3
           and emc.pages_limit({"totalAvail": 7791, "totalPages": 276}) == 132)
    _check("pages_limit: --max-pages і стеля", emc.pages_limit({"totalAvail": 607, "totalPages": 59}, 4) == 4
           and emc.pages_limit({"totalAvail": 10 ** 9, "totalPages": 10 ** 6}) == emc.HARD_MAX_PAGES)
    _check("паузи: нижня межа 3 с зашита", emc.MIN_DELAY >= 3.0)


# ============================================================================ обхід
def site_handler(pages_by_slug):
    """pages_by_slug: {slug: {n: html}}; поза мапою → 404."""
    def h(url):
        m = re.match(r"https://epicentrk\.ua/ua/shop/([^/]+)/(?:\?PAGEN_1=(\d+))?$", url)
        slug, n = m.group(1), int(m.group(2) or 1)
        html = pages_by_slug.get(slug, {}).get(n)
        if html is None:
            return (404, "not found", url)
        return (200, html, url)
    return h


def test_crawl_pagination_and_output():
    out = tmpdir()
    base = fx("wood_p1.html")  # totalPages=3, totalAvail=100 → ліміт 3
    pages = {n: as_page(base, n) for n in (1, 2, 3, 4)}
    net = Net(handler=site_handler({"derevyannye-igrushki": pages}))
    code, summ = run_crawl(["derevyannye-igrushki"], net, out)
    _check("обхід: код 0, complete", code == 0 and summ["complete"] and summ["status"] == "ok")
    _check("обхід: рівно 3 запити (ліміт = totalPages), URL ?PAGEN_1=N",
           len(net.calls) == 3 and net.calls[1].endswith("?PAGEN_1=2") and "?" not in net.calls[0])
    _check("обхід: 2 паузи, обидві в 3–5 с", len(net.sleeps) == 2 and all(3.0 <= s <= 5.0 for s in net.sleeps))
    files = os.listdir(out)
    jl = [f for f in files if f.endswith(".jsonl")]
    _check("вихід: <дата>.jsonl, latest.json, checkpoint.json",
           len(jl) == 1 and re.fullmatch(r"\d{4}-\d\d-\d\d\.jsonl", jl[0]) and "latest.json" in files)
    rows = read_jsonl(os.path.join(out, jl[0]))
    _check("вихід: 12 унікальних товарів (4×3), без дублів id", len(rows) == 12 and len({r["id"] for r in rows}) == 12)
    latest = json.load(open(os.path.join(out, "latest.json"), encoding="utf-8"))
    _check("latest.json: зведення (сторінки, товари, помилки, категорії)",
           latest["pages_total"] == 3 and latest["products_unique_in_file"] == 12 and latest["errors"] == []
           and latest["categories_done"] == ["derevyannye-igrushki"] and latest["complete"] is True
           and latest["per_category"]["derevyannye-igrushki"]["pages"] == 3)
    shutil.rmtree(out)
    out = tmpdir()
    net = Net(handler=site_handler({"derevyannye-igrushki": pages}))
    code, summ = run_crawl(["derevyannye-igrushki"], net, out, max_pages=2)
    _check("--max-pages 2 → 2 запити", code == 0 and len(net.calls) == 2)
    shutil.rmtree(out)


def test_crawl_dedupe_and_unavailable_stop():
    out = tmpdir()
    p1 = fx("lego_p1.html")                      # totalPages 59, totalAvail 607 → ліміт 12
    pages = {1: p1, 2: as_page(fx("lego_p59_unavail.html"), 2)}   # стор.2 без доступних → стоп
    pages2 = {"konstruktory-lego": pages, "pazly": {1: p1, 2: pages[2].replace("p2", "p2z")}}      # ті самі id у другій категорії → дедуп
    net = Net(handler=site_handler(pages2))
    code, summ = run_crawl(["konstruktory-lego", "pazly"], net, out)
    rows = read_jsonl(os.path.join(out, [f for f in os.listdir(out) if f.endswith(".jsonl")][0]))
    _check("зупинка категорії на сторінці без доступних товарів", code == 0 and len(net.calls) == 4
           and summ["per_category"]["konstruktory-lego"]["pages"] == 2)
    _check("дедуп між категоріями за id (5 + 2 + 2 унікальних)", len(rows) == 9
           and sum(1 for r in rows if r["category_slug"] == "konstruktory-lego") == 7)
    shutil.rmtree(out)


def test_stop_valve():
    p1 = fx("wood_p1.html")
    for label, bad, reason in (
        ("403", (403, "Forbidden", "https://epicentrk.ua/ua/shop/a/?PAGEN_1=2"), "http_403"),
        ("429", (429, "Too Many Requests", "https://epicentrk.ua/ua/shop/a/?PAGEN_1=2"), "http_429"),
        ("капча в 200", (200, "<html><div class='g-recaptcha'>captcha</div></html>",
                         "https://epicentrk.ua/ua/shop/a/?PAGEN_1=2"), "captcha_or_challenge"),
        ("нестандартна 200 без __NUXT__", (200, "<html>hello</html>", "https://epicentrk.ua/ua/shop/a/?PAGEN_1=2"),
         "nonstandard_response"),
        ("редірект на інший шлях", (200, p1, "https://epicentrk.ua/ua/captcha/"), "redirect_off_category"),
    ):
        out = tmpdir()
        net = Net([ok("a", 1, as_page(p1, 1)), bad])
        code, summ = run_crawl(["a"], net, out)
        _check(f"стоп-кран {label}: код 2, status=blocked", code == emc.EXIT_BLOCKED and summ["status"] == "blocked")
        _check(f"стоп-кран {label}: 2 запити (без ретраїв), reason={reason}", len(net.calls) == 2
               and summ["blocked"]["reason"] == reason)
        bl = json.load(open(os.path.join(out, "blocked.json"), encoding="utf-8"))
        rows = read_jsonl(os.path.join(out, [f for f in os.listdir(out) if f.endswith(".jsonl")][0]))
        ck = json.load(open(os.path.join(out, "checkpoint.json"), encoding="utf-8"))
        lt = json.load(open(os.path.join(out, "latest.json"), encoding="utf-8"))
        _check(f"стоп-кран {label}: зібране збережене, маркер blocked.json, чекпойнт на стор.2, latest.status=blocked",
               len(rows) == 4 and bl["reason"] == reason and ck["current"]["next_page"] == 2 and lt["status"] == "blocked"
               and lt["complete"] is False)
        if label == "403":
            net2 = Net([ok("a", 2, as_page(p1, 2))])
            code2, s2 = run_crawl(["a"], net2, out)
            _check("після блоку: наступний запуск відмовляється, 0 запитів", code2 == emc.EXIT_BLOCKED
                   and net2.calls == [] and s2["status"] == "blocked_marker_active")
            net3 = Net(handler=site_handler({"a": {n: as_page(p1, n) for n in (1, 2, 3, 4)}}))
            code3, s3 = run_crawl(["a"], net3, out, ignore_block_marker=True)
            _check("--ignore-block-marker: продовжує з стор.2 (стор.1 не качає), без дублів",
                   code3 == 0 and net3.calls[0].endswith("?PAGEN_1=2") and "?" not in "".join(
                       u for u in net3.calls if u.endswith("/a/")) and s3["resumed"] is True)
            rows = read_jsonl(os.path.join(out, [f for f in os.listdir(out) if f.endswith(".jsonl")][0]))
            _check("продовження: id унікальні, є стор.1..3", len({r["id"] for r in rows}) == len(rows) == 12)
        shutil.rmtree(out)


def test_network_retry():
    p1 = fx("wood_p1.html")
    import requests
    out = tmpdir()
    net = Net([requests.ConnectionError("reset"), ok("a", 1, as_page(p1, 1).replace('"totalPages": 3', '"totalPages": 1'))])
    code, summ = run_crawl(["a"], net, out)
    _check("мережа: один повтор після збою → успіх", code == 0 and len(net.calls) == 2)
    _check("мережа: перед повтором довша пауза 10–15 с", any(10 <= s <= 15 for s in net.sleeps))
    shutil.rmtree(out)
    out = tmpdir()
    net = Net([requests.Timeout("t"), requests.Timeout("t")])
    code, summ = run_crawl(["a"], net, out)
    _check("мережа: два збої → зупинка, код 3, рівно 2 спроби, НЕ blocked",
           code == emc.EXIT_NETWORK and len(net.calls) == 2 and summ["status"] == "network_error"
           and not os.path.exists(os.path.join(out, "blocked.json")))
    shutil.rmtree(out)
    out = tmpdir()
    net = Net([(502, "bad gateway", "u"), (200, as_page(p1, 1).replace('"totalPages": 3', '"totalPages": 1'), emc.page_url("a", 1))])
    code, summ = run_crawl(["a"], net, out)
    _check("мережа: 502 → один повтор (не блок)", code == 0 and len(net.calls) == 2)
    shutil.rmtree(out)


def test_checkpoint_resume_across_categories():
    p1 = fx("wood_p1.html").replace('"totalPages": 3', '"totalPages": 1')
    out = tmpdir()
    h_full = site_handler({"a": {1: as_page(p1, 1)}, "b": {1: as_page(p1, 1).replace('"id": "', '"id": "b')}})
    calls = {"n": 0}

    def flaky(url):
        calls["n"] += 1
        if "/shop/b/" in url:
            return (403, "no", url)
        return h_full(url)
    net = Net(handler=flaky)
    code, _ = run_crawl(["a", "b"], net, out)
    ck = json.load(open(os.path.join(out, "checkpoint.json"), encoding="utf-8"))
    _check("чекпойнт: категорія a завершена, b — ні", code == 2 and ck["done"] == ["a"])
    net2 = Net(handler=h_full)
    code2, s2 = run_crawl(["a", "b"], net2, out, ignore_block_marker=True)
    _check("продовження: качає лише b (a пропущена)", code2 == 0 and len(net2.calls) == 1 and "/shop/b/" in net2.calls[0])
    rows = read_jsonl(os.path.join(out, [f for f in os.listdir(out) if f.endswith(".jsonl")][0]))
    _check("продовження: підсумок a+b, дублів нема", len(rows) == 8 and len({r["id"] for r in rows}) == 8 and s2["complete"])
    net3 = Net(handler=h_full)
    code3, s3 = run_crawl(["a", "b"], net3, out, ignore_block_marker=True)
    _check("завершений прохід не продовжується: новий прохід з нуля", len(net3.calls) == 2 and s3["resumed"] is False)
    shutil.rmtree(out)
    out = tmpdir()
    net = Net(handler=h_full)
    code, _ = run_crawl(["a", "zzz"], net, out)
    lt = json.load(open(os.path.join(out, "latest.json"), encoding="utf-8"))
    _check("404 категорії: помилка в зведенні, прохід іде далі, код 0",
           code == 0 and any(e.get("error") == "404" for e in lt["errors"]))
    shutil.rmtree(out)


def test_empty_listing_is_nonstandard():
    out = tmpdir()
    empty = fx("wood_p1.html")
    empty = re.sub(r'listingProducts:\[.*?\]\}\],state', 'listingProducts:[]}],state', empty, flags=re.S)
    net = Net([(200, empty, emc.page_url("a", 1))])
    code, summ = run_crawl(["a"], net, out)
    _check("порожня перша сторінка при totalCount>0 → стоп-кран", code == emc.EXIT_BLOCKED
           and summ["blocked"]["reason"] == "empty_listing_nonstandard")
    shutil.rmtree(out)


def test_delay_clamp():
    """Нижня межа паузи (3 с) не обходиться ні --min-delay 0, ні від'ємними значеннями (мутація «прибрати кламп» падає)."""
    p1 = fx("wood_p1.html")
    pages = {n: as_page(p1, n) for n in (1, 2, 3)}
    for lo, hi in ((0, 0), (0.1, 0.2), (-5, 1)):
        out = tmpdir()
        net = Net(handler=site_handler({"derevyannye-igrushki": pages}))
        run_crawl(["derevyannye-igrushki"], net, out, min_delay=lo, max_delay=hi)
        _check(f"кламп паузи: min_delay={lo}, max_delay={hi} → усі паузи ≥ 3 с (отримано {net.sleeps})",
               len(net.sleeps) == 2 and all(sl >= 3.0 for sl in net.sleeps))
        shutil.rmtree(out)
    _check("кламп паузи: константа MIN_DELAY ≥ 3", emc.MIN_DELAY >= 3.0)


def test_dry_parse_cli():
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = emc.main(["--dry-parse", os.path.join(FX, "lego_p1.html"), "--category-slug", "konstruktory-lego"])
    d = json.loads(buf.getvalue())
    _check("--dry-parse: без мережі, 5 товарів, meta", code == 0 and d["products"] == 5 and d["meta"]["totalPages"] == 59)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        emc.main(["--list-categories"])
    _check("--list-categories друкує конфіг", buf.getvalue().split() == emc.DEFAULT_CATEGORIES)


# ============================================================================ зіставлення
def O(i, n, c=""):
    return {"id": str(i), "n": n, "pr": 100, "c": c, "s": 1}


def C(i, name, brand=None, price=100, seller="epicentrk", code=100, url=None):
    return {"id": str(i), "name": name, "brand": brand, "price": price, "seller": seller,
            "availability_code": code, "url": url or f"https://epicentrk.ua/ua/shop/{i}.html"}


def best(ours, cards):
    return emm.match_catalog(ours, cards)


def test_normalisation():
    a = emm.analyse('Пазли 500 елементів, арт.9802, №3, RB20, 40х50 см, 1:24, 10696 HW54906 91001-91003, MD 0815')
    _check("код: 10696, HW54906, 91001, арт.9802, «MD 0815» → md0815", {"10696", "HW54906", "91001", "9802", "md0815"} <= set(
        c if c.islower() else c for c in a["codes"]) or {"10696", "hw54906", "91001", "9802", "md0815"} <= {c.lower() for c in a["codes"]})
    _check("код: діапазон 91001-91003 → два коди", "91003" in a["codes"])
    _check("код: «500 елементів», «40х50 см», №3, RB20 — НЕ коди", not ({"500", "3", "rb20", "40x50"} & {c.lower() for c in a["codes"]}))
    _check("кількості: pcs=500, dim=50x40", a["qty"].get("pcs") == {"500"} and a["qty"].get("dim") == {"50x40"})
    _check("fold: ТехноК=Technok, Лего=LEGO, Ліпака=Lipaka, Danko Toys=Dankotoys",
           emm.fold("ТехноК") == emm.fold("Technok") and emm.fold("Лего") == emm.fold("LEGO")
           and emm.fold("Ліпака") == emm.fold("Lipaka")
           and "".join(emm.fold_tokens("Danko Toys")) == emm.fold("Dankotoys"))
    _check("бренд: укр/рос/латиниця й злите написання",
           emm.contains_brand(emm.fold_tokens("Пазли Dankotoys"), emm.brand_tokens("Danko Toys"))
           and emm.contains_brand(emm.fold_tokens("Лялька Baby Born"), emm.brand_tokens("Baby Born"))
           and not emm.contains_brand(emm.fold_tokens("Лялька Baby"), emm.brand_tokens("Baby Born"))
           and emm.brand_tokens("Інше") is None and emm.brand_tokens(None) is None)


def test_match_rules():
    # код + бренд → confirmed
    r = best([O(1, 'Конструктор LEGO City "Пожежна станція" 60414')],
             [C("a", "Конструктор LEGO City Пожежна станція 60414", "LEGO")])
    _check("код+бренд+назва → confirmed", r["1"]["confidence"] == "confirmed" and r["1"]["epicentr_id"] == "a")
    # інший код тієї самої форми → конфлікт, не confirmed/likely
    r = best([O(1, 'Конструктор LEGO City "Пожежна станція" 60414')],
             [C("a", "Конструктор LEGO City Пожежна станція 60415", "LEGO")])
    _check("код 60414 ↔ 60415 (однакова назва) → конфлікт, НЕ confirmed/likely",
           "1" not in r or r["1"]["confidence"] in ("unsure",))
    # бренд співпав, але інша кількість деталей
    r = best([O(1, 'Пазли Castorland "Сад", 500 елементів')], [C("a", "Пазли Castorland Сад 1000 ел.", "Castorland")])
    _check("500 ел. ↔ 1000 ел. → конфлікт кількості", "1" not in r or r["1"]["confidence"] not in ("confirmed", "likely"))
    # колір
    r = best([O(1, "Пісочний набір Colorplast Трактор, синій")], [C("a", "Пісочний набір Colorplast Трактор Червоний", "Colorplast")])
    _check("синій ↔ червоний → конфлікт варіанта", "1" not in r or r["1"]["confidence"] not in ("confirmed", "likely"))
    # інший відомий бренд у нашому тексті
    cards = [C("a", "Лялька Barbie Мрія", "Barbie"), C("b", "Лялька Kookyloos Мрія", "Kookyloos")]
    r = best([O(1, "Лялька Kookyloos Мрія")], cards)
    _check("бренд: вибір картки з тим самим брендом, не Barbie", r["1"]["epicentr_id"] == "b" and r["1"]["confidence"] in ("confirmed", "likely"))
    r = best([O(1, "Лялька Barbie Мрія")], [C("b", "Лялька Kookyloos Мрія", "Kookyloos")])
    _check("конфлікт брендів (наш Barbie ↔ картка Kookyloos) → не вживається", "1" not in r or r["1"]["confidence"] == "unsure")
    # без бренду й коду максимум likely, ніколи confirmed
    r = best([O(1, "Конструктор Будинок, 86 деталей")], [C("a", "Конструктор Будинок 86 деталей (5602)", "Інше")])
    _check("без бренду/коду: лише likely (не confirmed)", r["1"]["confidence"] == "likely")
    # слово запиту ≠ факт: однослівна загальна назва не дає ні likely
    r = best([O(1, "Іграшка пірамідка")], [C("a", "Іграшка-пірамідка Shantou C15012", "Shantou")])
    _check("загальна назва «пірамідка» ↔ чужа картка → не вживається", "1" not in r or r["1"]["confidence"] == "unsure")
    # випадковий збіг короткого коду (999-3 vs 999-3 у різних товарах) без назв → не likely
    r = best([O(1, "Пляшка для води 450мл 999-3")], [C("a", "Гра настільна Shantou Скажи, якщо зможеш 999-3", "Shantou")])
    _check("збіг короткого коду без спільності назв → не вживається", "1" not in r or r["1"]["confidence"] == "unsure")
    for ob, br in (("Набір для малювання Зайчик 999-3", None), ("Набір для малювання Bambi Зайчик 999-3", "Bambi")):
        r = best([O(1, ob)], [C("a", "Набір для малювання Bambi Ведмедик 999-3", br)])
        _check(f"слабкий код 999-3: «Зайчик» ↔ «Ведмедик» (бренд {'збігся' if br else 'невідомий'}) → НЕ confirmed і НЕ likely",
               "1" not in r or r["1"]["confidence"] == "unsure")
    r = best([O(1, "Набір для малювання Bambi Зайчик 999-3")], [C("a", "Набір для малювання Bambi Зайчик 999-3", "Bambi")])
    _check("слабкий код + бренд + ідентична назва → confirmed (слабкий код не блокує, коли є бренд і dice)",
           r["1"]["confidence"] == "confirmed")
    _check("code_is_weak: 999-3, 3896-5, КП-005 слабкі; 10696, HW54906, 6308EBLR-4, арт.9802 сильні",
           all(emm.code_is_weak(x) for x in ("999-3", "3896-5", "КП-005"))
           and not any(emm.code_is_weak(x) for x in ("10696", "HW54906", "6308EBLR-4", "KHO6663"))
           and not emm.code_is_weak("9802", marked=True))
    r = best([O(1, "Дошка двостороння LimoToy MD 0815C")], [C("a", "Дошка двостороння LimoToy MD 0815", "Limo Toy")])
    _check("варіант з іншою буквою коду (MD 0815C ↔ MD 0815) → НЕ confirmed", "1" not in r or r["1"]["confidence"] != "confirmed")
    r = best([O(1, "Фрісбі Battat BX1354Z")], [C("a", "Фрісбі Battat BX1354Z-ks", "Battat")])
    _check("службовий суфікс -ks не заважає збігу коду", r["1"]["confidence"] == "confirmed")
    r = best([O(1, "Автомодель Ferrari SF-24 (1:24)")], [C("a", "Конструктор LEGO Speed Champions Ferrari SF-24", "LEGO")])
    _check("слабкий код SF-24 між різними типами товарів → не вживається", "1" not in r or r["1"]["confidence"] == "unsure")
    # кілька продавців
    cards = [C("e", "Дошка двостороння LimoToy MD 0815", "Limo Toy", 500, "epicentrk"),
             C("m1", "Дошка двостороння дитяча LimoToy MD 0815 з набором", "Limo Toy", 450, "mplc"),
             C("m2", "Дошка двостороння LimoToy MD 0815", "Limo Toy", 470, "mplc"),
             C("m3", "Дошка двостороння LimoToy MD 0816", "Limo Toy", 100, "mplc")]
    r = best([O(1, "Дошка двостороння LimoToy MD 0815")], cards)
    _check("кілька продавців: 3 картки (MD 0815), MD 0816 не потрапила",
           r["1"]["confidence"] == "confirmed" and set(r["1"]["card_ids"]) == {"e", "m1", "m2"})
    pf = emm.build_price_file(r, cards, updated="2026-12-12")
    _check("price: min=450 (mplc, мінімум серед усіх продавців), own=500, cards=3, sellers, confidence, updated",
           pf["1"] == {"min_price": 450, "own_epicentr_price": 500, "cards": 3, "sellers": ["epicentrk", "mplc"],
                         "confidence": "confirmed", "updated": "2026-12-12"})
    cards2 = [C("e", "Дошка двостороння LimoToy MD 0815", "Limo Toy", 0, "epicentrk", code=400),
              C("m", "Дошка двостороння LimoToy MD 0815", "Limo Toy", 470, "mplc"),
              C("n", "Дошка двостороння LimoToy MD 0815", "Limo Toy", 300, "mplc", code=350)]
    r2 = best([O(1, "Дошка двостороння LimoToy MD 0815")], cards2)
    pf2 = emm.build_price_file(r2, cards2, updated="d")
    _check("price: недоступні (код 350/400, ціна 0) не рахуються; own=None", pf2["1"]["min_price"] == 470
           and pf2["1"]["own_epicentr_price"] is None and pf2["1"]["cards"] == 1)
    pf3 = emm.build_price_file({"1": {"confidence": "unsure", "epicentr_id": "m", "card_ids": ["m"]}}, cards2)
    _check("price: unsure у файл цін НЕ потрапляє", pf3 == {})


def _load_ref():
    j = lambda n: json.load(open(os.path.join(FX, n), encoding="utf-8"))
    dis = [json.loads(l) for l in open(os.path.join(FX, "eval_distractors.jsonl"), encoding="utf-8")]
    return j("eval_reference.json"), j("eval_ours.json"), dis


def test_reference():
    ref, ours, dis = _load_ref()
    _check("еталон: 152 пари, 60 підтверджених", len(ref) == 152 and sum(1 for r in ref if r["status"] == "підтверджено") == 60)
    m = emm.validate_on_reference(ref, ours, dis)
    cg, ng, ug, pg = m["confirmed_gt"], m["notfound_gt"], m["unsure_gt"], m["noprice_gt"]
    print("   ЕТАЛОН (пул = 96 карток еталона + %d живих карток-перешкод):" % len(dis))
    print(f"   60 підтверджених: confirmed вірно {cg['confirmed_ok']}, likely вірно {cg['likely_ok']}, "
          f"unsure {cg['unsure']}, не знайдено {cg['none']}, хибна картка {cg['confirmed_wrong'] + cg['likely_wrong']}")
    print(f"   54+2 «не знайдено/стоп-бренд»: confirmed {ng['confirmed_ok'] + ng['confirmed_wrong']}, "
          f"likely {ng['likely_ok'] + ng['likely_wrong']}, unsure {ng['unsure']}, none {ng['none']}")
    print(f"   25 «невпевнено»: confirmed {ug['confirmed_ok']}, likely {ug['likely_ok']}, unsure {ug['unsure']}, none {ug['none']}")
    print(f"   11 «збіг є, ціни нема»: confirmed {pg['confirmed_ok']}, likely {pg['likely_ok']}, unsure {pg['unsure']}")
    print(f"   precision(confirmed)={m['precision_confirmed']:.3f} recall(confirmed)={m['recall_confirmed']:.3f}; "
          f"precision(conf+likely)={m['precision_confirmed_likely']:.3f} recall(conf+likely)={m['recall_confirmed_likely']:.3f}")
    _check("еталон: жодної ХИБНОЇ картки серед confirmed/likely для 60 підтверджених", cg["confirmed_wrong"] == 0 and cg["likely_wrong"] == 0)
    _check("еталон: «не знайдено/стоп-бренд» — жодного confirmed і жодного likely",
           ng["confirmed_ok"] + ng["confirmed_wrong"] == 0 and ng["likely_ok"] + ng["likely_wrong"] == 0)
    _check("еталон: «невпевнено» — жодного confirmed", ug["confirmed_ok"] + ug["confirmed_wrong"] == 0)
    _check("еталон: precision confirmed = 1.0, confirmed знайдено ≥ 28 із 60", m["precision_confirmed"] == 1.0 and cg["confirmed_ok"] >= 28)
    _check("еталон: recall confirmed+likely ≥ 0.9 (≥ 54 із 60)", cg["confirmed_ok"] + cg["likely_ok"] >= 54)
    # інваріант: confirmed ЗАВЖДИ має збіг коду або бренду (перерахунок ознак незалежно від decide)
    lex = emm.build_lexicon([emm.Card(r) for r in emm.pool_from_reference(ref) + dis])
    on = {o["id"]: o for o in ours}
    pool_by = {r["id"]: r for r in emm.pool_from_reference(ref) + dis}
    bad = []
    for oid, v in m["result"].items():
        if v["confidence"] == "confirmed":
            f = emm.compare(emm.Ours(on[oid], lex), emm.Card(pool_by[v["epicentr_id"]]))
            if not (f["code_match"] or f["brand"] == "match") or f["code_conflict"] or f["qty_conflict"] or f["color_conflict"]:
                bad.append(oid)
    _check("інваріант: кожен confirmed має збіг коду/бренду й нуль конфліктів", not bad)
    # еталонні пари поштучно (зразки з CSV)
    res = m["result"]
    url = {r["id"]: r["card_url"] for r in ref}
    _check("пара «Візок ТехноК арт.9802» → confirmed, URL збігається", res["267924"]["confidence"] == "confirmed" and res["267924"]["url"] == url["267924"])
    _check("пара «TD202397» (Bambi, інший артикул) → не вживається", res.get("rt-59573", {}).get("confidence") not in ("confirmed", "likely"))
    _check("пара «Електрокарт M 6072EBR-5» ↔ Bambi DE-169 → не вживається", res.get("rt-63473", {}).get("confidence") not in ("confirmed", "likely"))


def test_outputs_and_pipeline():
    # крок 1: фікстурна сторінка → jsonl (як робить обхід), крок 2: зіставлення → map.json/price.json
    out = tmpdir()
    net = Net([ok("derevyannye-igrushki", 1, fx("wood_p1.html").replace('"totalPages": 3', '"totalPages": 1'))])
    code, _ = run_crawl(["derevyannye-igrushki"], net, out)
    jl = [f for f in os.listdir(out) if f.endswith(".jsonl")][0]
    cat = os.path.join(out, "catalog.json")
    with open(cat, "w", encoding="utf-8") as f:
        json.dump([O(1, "Дошка двостороння дитяча LimoToy MD 0815 магнітна"), O(2, "Невідомий товар без аналога XYZ")], f, ensure_ascii=False)
    mp, prices = emm.run(cat, os.path.join(out, jl), outdir=out, log=lambda *a: None)
    files = os.listdir(out)
    _check("вихід: map.json і epicentr_market_price.json створені", "map.json" in files and "epicentr_market_price.json" in files)
    mj = json.load(open(os.path.join(out, "map.json"), encoding="utf-8"))
    pj = json.load(open(os.path.join(out, "epicentr_market_price.json"), encoding="utf-8"))
    e = mj.get("1", {})
    _check("map.json: {наш_id: {epicentr_id,url,confidence,reason}}", {"epicentr_id", "url", "confidence", "reason"} <= set(e)
           and e["confidence"] in ("confirmed", "likely") and e["url"].startswith("https://epicentrk.ua/") and "2" not in mj)
    _check("price.json: ключі min_price/own_epicentr_price/cards/sellers/confidence/updated, лише confirmed/likely",
           set(pj["1"]) == {"min_price", "own_epicentr_price", "cards", "sellers", "confidence", "updated"} and pj["1"]["min_price"] == 389
           and pj["1"]["cards"] == 1 and "2" not in pj)
    # CSV-еталон: завантажувач
    csvp = os.path.join(out, "ref.csv")
    with open(csvp, "w", encoding="utf-8-sig", newline="") as f:
        f.write("id,статус_збігу,бренд_за_карткою_Епіцентру,ціна_Епіцентру_грн_мін_12.12.2026,URL_картки_Епіцентру,"
                "назва_картки_Епіцентру,продавець_картки\n1,підтверджено,Limo Toy,389,https://epicentrk.ua/x.html,Дошка,маркетплейс (сторонній продавець)\n")
    rr = emm.load_reference_csv(csvp)
    _check("load_reference_csv читає колонки еталона", rr[0]["status"] == "підтверджено" and rr[0]["card_price_min"] == 389.0)
    shutil.rmtree(out)
    _check("жоден бойовий модуль не імпортує нові (ізоляція)", _no_importers())


def _no_importers():
    names = ("epicentr_market_crawl", "epicentr_market_match")
    for fn in os.listdir(HERE):
        if fn.endswith(".py") and fn not in ("epicentr_market_crawl.py", "epicentr_market_match.py", "test_epicentr_market.py"):
            try:
                with open(os.path.join(HERE, fn), encoding="utf-8") as f:
                    txt = f.read()
            except OSError:
                continue
            if any(re.search(rf"^\s*(import|from)\s+{n}\b", txt, re.M) for n in names):
                return False
    return True


def main():
    test_parser()
    test_config()
    test_crawl_pagination_and_output()
    test_crawl_dedupe_and_unavailable_stop()
    test_stop_valve()
    test_network_retry()
    test_checkpoint_resume_across_categories()
    test_empty_listing_is_nonstandard()
    test_delay_clamp()
    test_dry_parse_cli()
    test_normalisation()
    test_match_rules()
    test_reference()
    test_outputs_and_pipeline()
    emc._get, emc._sleep = _REAL_GET, _REAL_SLEEP
    print(f"\n{'FAIL: ' + str(len(_FAILS)) if _FAILS else 'ALL OK'}")
    return 1 if _FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
