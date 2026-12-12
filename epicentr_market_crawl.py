#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
epicentr_market_crawl.py — повільний ввічливий обхід сторінок КАТЕГОРІЙ публічного epicentrk.ua
для моніторингу цін конкурентів (НЕ пошук: мас-запити пошуком ризикують баном).

Нічого не підключено до пайплайну: окремий модуль, жоден бойовий .py його не імпортує.

Як це працює (звірено живо 12.12.2026, requests + браузерні заголовки, без капчі):
  * https://epicentrk.ua/ua/shop/<slug>/?PAGEN_1=N (сторінка 1 — без параметра) віддає SSR-HTML із
    <script>window.__NUXT__=…</script>; дані — window.__NUXT__.data[0].listingProducts (до 66 елементів,
    з них ~60 товарів; решта — банери/порожні, фільтруються за name) і
    window.__NUXT__.state.pages.shop.products.params {totalPages,totalCount,totalAvail,pageIndex}.
  * Лістинг відсортовано «доступні першими» (availabilityStatus.code 100), далі 350 «недоступний у регіоні»
    і 400 «немає в наявності» (ціна 0). Тому глибина обходу = ceil(totalAvail/60)+2 сторінок, а не totalPages.
  * ?page=2 НЕ працює (віддає ту саму) — лише ?PAGEN_1=N.
  * Парсинг __NUXT__ — через `node --permission` в окремому процесі (без fs/child_process, порожнє env і cwd,
    порожній vm-контекст, таймаут; скрипт іде через stdin, не shell-рядком).

БЕЗПЕКА (стоп-кран): один запит за раз, пауза 3–5 с із джитером (нижня межа 3 с зашита), одна категорія за
раз. 403/429/503, капча, редірект поза категорію, відповідь без __NUXT__ → ЗУПИНКА без ретраїв, зібране
збережено, у epicentr_market/blocked.json ставиться маркер «заблоковано»; наступний запуск відмовляється
працювати, доки маркер не старше BLOCK_COOLDOWN_H годин (або --ignore-block-marker). Жодного обходу блоку.
Мережевий збій (таймаут/розрив/5xx) — одна повторна спроба, потім зупинка (код 3).
Чекпойнт epicentr_market/checkpoint.json: перерваний прохід продовжується з категорії/сторінки.

Вихід (каталог epicentr_market/, у .gitignore): <YYYY-MM-DD>.jsonl (рядок на унікальний товар),
latest.json (зведення останнього запуску), checkpoint.json, blocked.json.

Коди виходу: 0 ок · 1 помилка запуску · 2 заблоковано · 3 мережа · 4 парсинг/node.
"""
import argparse
import datetime
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time

try:
    import requests
except ImportError:  # pragma: no cover — requests є в усіх середовищах репо
    requests = None

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "epicentr_market")

BASE = "https://epicentrk.ua/ua/shop/{slug}/"
PER_PAGE = 60
PAGE_SLACK = 2            # запас сторінок понад ceil(totalAvail/60)
HARD_MAX_PAGES = 400      # абсолютна стеля на категорію (захист від зациклення)
MIN_DELAY = 3.0           # нижня межа паузи між запитами — не знижувати
MAX_DELAY = 5.0
RETRY_DELAY = (10.0, 15.0)
REQUEST_TIMEOUT = 30
NODE_TIMEOUT = 60
BLOCK_COOLDOWN_H = 12
CHECKPOINT_MAX_AGE_H = 48
AVAILABLE_CODE = 100      # availabilityStatus.code «Готовий до відправки»

# Ядро: 14 категорій, виміряних і названих власником 12.12.2026.
CORE_CATEGORIES = [
    "konstruktory-lego", "myagkie-igrushki", "kollektsionnye-figurki", "detskie-igrovye-nabory",
    "igrushki-dlya-malyshey", "konstruktory", "igrushechnye-mashinki-i-tekhnika", "kukly",
    "interaktivnye-igrushki", "pazly", "radioupravlyaemye-igrushki", "elektronnye-igrushki",
    "igrushki-dlya-pesochnitsy-i-plyazha", "derevyannye-igrushki",
]
# Додаткові іграшкові підкатегорії: взято зі списку дочірніх категорій https://epicentrk.ua/ua/shop/detskie-igrushki/
# (state.filters.list.top, звірено живо 12.12.2026). Виключено: книги, косметика, прикраси, ящики/кошики,
# запчастини/акумулятори РУ-моделей, патрони, дитяча зброя (не іграшка для каталогу), поза-іграшкові розділи.
# nastolnye-igry-dlya-detey — підкатегорія зі списку; відкривається за цим slug (200, 7791 доступних, живо).
EXTRA_CATEGORIES = [
    "nastolnye-igry-dlya-detey", "detskaya-lepka", "detskoe-risovanie", "detskoe-rukodelie",
    "detskaya-mozaika", "detskaya-applikatsiya", "detskoe-mylovarenie", "3d-ruchki",
    "opyty-i-eksperimenty", "pupsy", "aksessuary-dlya-kukol-i-pupsov", "koliasky-dlia-lialky",
    "masshtabnye-modeli", "modelirovanie", "kvadrokoptery", "detskaya-zheleznaya-doroga",
    "detskie-muzykalnye-instrumenty", "detskie-myachi", "spinnery", "pupyrki", "igrovye-stoly",
    "detskie-nakleyki-i-tatu",
]
DEFAULT_CATEGORIES = CORE_CATEGORIES + EXTRA_CATEGORIES

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    "Upgrade-Insecure-Requests": "1",
}

BLOCK_MARKERS = re.compile(
    r"captcha|cf-challenge|cf-chl|just a moment|access denied|unusual traffic|are you a robot|"
    r"perimeterx|incapsula|verify you are human", re.I)

EXIT_OK, EXIT_ERR, EXIT_BLOCKED, EXIT_NETWORK, EXIT_PARSE = 0, 1, 2, 3, 4


class Blocked(Exception):
    """Стоп-кран: 403/429/503/капча/нестандартна відповідь. Не ретраїти."""

    def __init__(self, reason, status=None, url=None):
        super().__init__(reason)
        self.reason, self.status, self.url = reason, status, url


class NetworkFail(Exception):
    pass


class ParseFail(Exception):
    pass


# ----------------------------------------------------------------------------- HTTP (підміняється в тестах)

_SESSION = None


def _sleep(sec):
    time.sleep(sec)


def _get(url, referer=None):
    """Єдина точка HTTP. Повертає (status, text, final_url). Мережеві винятки пробрасывает requests."""
    global _SESSION
    if requests is None:
        raise NetworkFail("модуль requests недоступний")
    if _SESSION is None:
        _SESSION = requests.Session()
        _SESSION.headers.update(HEADERS)
    h = {"Referer": referer} if referer else None
    r = _SESSION.get(url, headers=h, timeout=REQUEST_TIMEOUT)
    return r.status_code, r.text, r.url


# ----------------------------------------------------------------------------- парсинг __NUXT__ через node

_NODE_RUNNER = r"""
const vm = require('vm');
let src = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', d => { src += d; });
process.stdin.on('end', () => {
  // Порожній контекст без host-об'єктів: global з null-прототипом, window створюється ВСЕРЕДИНІ контексту,
  // тож this.constructor.constructor / window.constructor.constructor дають Function контексту, а не процесу.
  const ctx = vm.createContext(Object.create(null));
  vm.runInContext('var window = {};', ctx);
  vm.runInContext(src, ctx, { timeout: 20000 });
  const out = vm.runInContext(
    "(function(){var n=window.__NUXT__||{};var d0=(n.data&&n.data[0])||{};var p=null;" +
    "try{p=n.state.pages.shop.products.params}catch(e){}var k={};" +
    "if(p){['totalPages','totalCount','totalAvail','pageIndex','h1','sectionId'].forEach(function(x){k[x]=p[x]})}" +
    "return JSON.stringify({listingProducts:d0.listingProducts||null,params:p?k:null})})()", ctx,
    { timeout: 20000 });
  process.stdout.write(String(out));
});
"""


def _node_env(node):
    """Мінімальне оточення для node: жодних секретів із батьківського env (лише те, без чого node не стартує)."""
    env = {}
    for k in ("SystemRoot", "SYSTEMROOT", "windir"):  # Windows: без цього node не ініціалізує криптографію/мережу ОС
        if os.environ.get(k):
            env[k] = os.environ[k]
    env["PATH"] = os.path.dirname(node or "") or "/usr/bin"
    return env


def find_node(explicit=None):
    cands = [explicit] if explicit else []
    cands += [shutil.which("node"), r"C:\Program Files\nodejs\node.exe", "/usr/bin/node", "/usr/local/bin/node"]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def extract_nuxt_script(html):
    """Текст `window.__NUXT__=…` до закриття <script>. None, якщо нема."""
    i = html.find("window.__NUXT__=")
    if i < 0:
        return None
    j = html.find("</script>", i)
    if j < 0:
        return None
    return html[i:j]


def eval_nuxt(script, node=None, timeout=NODE_TIMEOUT):
    """Виконує недовірений вираз у ОКРЕМОМУ процесі node --permission (без fs/child_process/worker), з порожнім
    env і порожнім cwd, у порожньому vm-контексті; скрипт іде через stdin, таймаут. Повертає {'listingProducts','params'}."""
    node = find_node(node)
    if not node:
        raise ParseFail("node не знайдено: встановіть Node.js або вкажіть --node ШЛЯХ (парсинг __NUXT__ потребує його)")
    try:
        # --permission без жодних --allow-*: ні читання/запису файлів, ні child_process, ні worker, ні addons;
        # env мінімальний, cwd — порожній тимчасовий каталог.
        with tempfile.TemporaryDirectory(prefix="epmkt_node_") as cwd:
            r = subprocess.run([node, "--permission", "-e", _NODE_RUNNER], input=script, capture_output=True,
                               text=True, encoding="utf-8", timeout=timeout, env=_node_env(node), cwd=cwd)
    except subprocess.TimeoutExpired:
        raise ParseFail(f"node: таймаут {timeout} с")
    except OSError as e:
        raise ParseFail(f"node не запустився: {e}")
    if r.returncode != 0:
        raise ParseFail("node: код %s: %s" % (r.returncode, (r.stderr or "")[:300].strip()))
    try:
        return json.loads(r.stdout)
    except ValueError as e:
        raise ParseFail(f"node: некоректний JSON на виході: {e}")


def _brand_of(props):
    for p in props or []:
        if isinstance(p, dict) and str(p.get("name", "")).strip().lower() == "бренд":
            v = p.get("values")
            if isinstance(v, list):
                v = ", ".join(str(x) for x in v)
            return (str(v).strip() or None) if v is not None else None
    return None


def _compact_props(props, limit=14):
    out = {}
    for p in props or []:
        if not isinstance(p, dict) or not p.get("name"):
            continue
        v = p.get("values")
        if isinstance(v, list):
            v = ", ".join(str(x) for x in v)
        out[str(p["name"]).strip()] = str(v)[:80] if v is not None else None
        if len(out) >= limit:
            break
    return out


def to_record(item, category_slug, fetched_at):
    st = item.get("availabilityStatus") or {}
    return {
        "id": str(item.get("id")),
        "product_id": item.get("productId"),
        "name": item.get("name"),
        "url": item.get("url"),
        "price": item.get("price"),
        "oldPrice": item.get("oldPrice"),
        "seller": item.get("seller"),
        "brand": _brand_of(item.get("properties")),
        "category_slug": category_slug,
        "availability_code": st.get("code") if isinstance(st, dict) else None,
        "properties": _compact_props(item.get("properties")),
        "fetched_at": fetched_at,
    }


def parse_html(html, category_slug, fetched_at, node=None):
    """HTML → (records, meta). records — лише товари (x && x.name && id); порожні/банери відфільтровані.
    meta: totalPages/totalCount/totalAvail/pageIndex/raw_items/skipped."""
    script = extract_nuxt_script(html)
    if script is None:
        raise ParseFail("у відповіді нема window.__NUXT__")
    data = eval_nuxt(script, node=node)
    lp = data.get("listingProducts")
    if not isinstance(lp, list):
        raise ParseFail("window.__NUXT__.data[0].listingProducts відсутній — змінилась розмітка сайту?")
    recs = []
    for x in lp:
        if isinstance(x, dict) and x.get("name") and x.get("id") is not None:
            recs.append(to_record(x, category_slug, fetched_at))
    params = data.get("params") or {}
    meta = {"totalPages": params.get("totalPages"), "totalCount": params.get("totalCount"),
            "totalAvail": params.get("totalAvail"), "pageIndex": params.get("pageIndex"),
            "raw_items": len(lp), "skipped": len(lp) - len(recs)}
    return recs, meta


# ----------------------------------------------------------------------------- класифікація відповіді

def classify_response(status, text, final_url, slug):
    """Кидає Blocked на 403/429/503/капчу/нестандарт. 404 → ParseFail('404'). Ок → None."""
    if status in (403, 429, 503):
        raise Blocked(f"http_{status}", status, final_url)
    if status == 404:
        raise ParseFail("404")
    if status >= 500:
        raise NetworkFail(f"http_{status}")
    if status != 200:
        raise Blocked(f"http_{status}", status, final_url)
    path = re.sub(r"^https?://[^/]+", "", final_url or "")
    if "epicentrk.ua" not in (final_url or "") or "captcha" in path.lower() or f"/shop/{slug}" not in path:
        raise Blocked("redirect_off_category", status, final_url)
    if "window.__NUXT__=" not in text:
        if BLOCK_MARKERS.search(text[:200000]):
            raise Blocked("captcha_or_challenge", status, final_url)
        raise Blocked("nonstandard_response", status, final_url)


def page_url(slug, n):
    u = BASE.format(slug=slug)
    return u if n <= 1 else f"{u}?PAGEN_1={n}"


def pages_limit(meta, max_pages=None):
    ta, tc, tp = meta.get("totalAvail"), meta.get("totalCount"), meta.get("totalPages")
    basis = ta if isinstance(ta, int) and ta >= 0 else tc
    lim = HARD_MAX_PAGES
    if isinstance(basis, int):
        lim = min(lim, int(math.ceil(basis / PER_PAGE)) + PAGE_SLACK)
    if isinstance(tp, int) and tp > 0:
        lim = min(lim, tp)
    if max_pages:
        lim = min(lim, max_pages)
    return max(1, lim)


# ----------------------------------------------------------------------------- файли стану

def _now():
    return datetime.datetime.now().astimezone()


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def _atomic_write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _age_hours(iso):
    try:
        return (_now() - datetime.datetime.fromisoformat(iso)).total_seconds() / 3600.0
    except (TypeError, ValueError):
        return 1e9


def load_seen_ids(path):
    seen = set()
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        seen.add(str(json.loads(line).get("id")))
                    except ValueError:
                        pass  # напівзаписаний рядок після аварії — ігноруємо
    return seen


# ----------------------------------------------------------------------------- обхід

def crawl(categories, outdir=OUT_DIR, max_pages=None, node=None, fresh=False, ignore_block_marker=False,
          min_delay=MIN_DELAY, max_delay=MAX_DELAY, log=print):
    """Обхід. Повертає (exit_code, summary)."""
    os.makedirs(outdir, exist_ok=True)
    min_delay = max(MIN_DELAY, float(min_delay))
    max_delay = max(min_delay, float(max_delay))
    p_block = os.path.join(outdir, "blocked.json")
    p_ckpt = os.path.join(outdir, "checkpoint.json")
    p_latest = os.path.join(outdir, "latest.json")

    marker = _read_json(p_block)
    if marker and not ignore_block_marker and _age_hours(marker.get("at")) < BLOCK_COOLDOWN_H:
        log(f"ЗАБЛОКОВАНО раніше ({marker.get('at')}, {marker.get('reason')}): пауза {BLOCK_COOLDOWN_H} год. "
            f"Не запускаю. Ручне зняття — видалити {p_block} або --ignore-block-marker.")
        return EXIT_BLOCKED, {"status": "blocked_marker_active", "marker": marker}

    t0 = _now()
    ck = None if fresh else _read_json(p_ckpt)
    if ck and (ck.get("complete") or ck.get("categories") != list(categories)
               or _age_hours(ck.get("started_at")) > CHECKPOINT_MAX_AGE_H):
        ck = None
    resumed = ck is not None
    if ck is None:
        ck = {"pass_date": t0.date().isoformat(), "started_at": _iso(t0), "categories": list(categories),
              "done": [], "current": None, "per_category": {}, "pages": 0, "errors": [], "complete": False}
    p_data = os.path.join(outdir, ck["pass_date"] + ".jsonl")
    seen = load_seen_ids(p_data)
    run = {"requests": 0, "new_products": 0, "errors": []}
    last_req_at = [None]
    state = {"first_request": True}

    def save_ck():
        _atomic_write(p_ckpt, ck)

    def polite_wait():
        if state["first_request"]:
            state["first_request"] = False
            return
        _sleep(random.uniform(min_delay, max_delay))

    def fetch(url, slug, referer):
        """Один запит + один повтор для мережевих збоїв. Blocked/ParseFail не ретраїмо."""
        for attempt in (1, 2):
            polite_wait() if attempt == 1 else _sleep(random.uniform(*RETRY_DELAY))
            run["requests"] += 1
            try:
                status, text, final = _get(url, referer)
                classify_response(status, text, final, slug)
                return text
            except (NetworkFail,) as e:
                err = str(e)
            except Exception as e:  # requests.RequestException та ін. мережеві
                if isinstance(e, (Blocked, ParseFail)):
                    raise
                err = f"{type(e).__name__}: {e}"
            if attempt == 2:
                raise NetworkFail(err)
            log(f"  мережевий збій ({err}) — одна повторна спроба")

    def finish(code, status, extra=None):
        t1 = _now()
        total = len(seen)
        summary = {
            "status": status, "complete": bool(ck.get("complete")), "exit_code": code,
            "pass_date": ck["pass_date"], "resumed": resumed, "started_at": ck["started_at"],
            "run_started_at": _iso(t0), "finished_at": _iso(t1), "requests": run["requests"],
            "pages_total": ck["pages"], "products_unique_in_file": total, "products_new_this_run": run["new_products"],
            "categories_done": list(ck["done"]), "categories_planned": list(categories),
            "per_category": ck["per_category"], "errors": ck["errors"] + run["errors"],
            "data_file": p_data if os.path.isfile(p_data) else None,
        }
        if extra:
            summary.update(extra)
        prev = _read_json(p_latest) or {}
        if not summary["complete"]:
            summary["last_complete"] = prev.get("last_complete") if not prev.get("complete") else {
                "pass_date": prev.get("pass_date"), "finished_at": prev.get("finished_at"),
                "products_unique_in_file": prev.get("products_unique_in_file"), "data_file": prev.get("data_file")}
        _atomic_write(p_latest, summary)
        return code, summary

    try:
        for slug in categories:
            if slug in ck["done"]:
                continue
            cur = ck["current"] if ck["current"] and ck["current"].get("slug") == slug else None
            page = cur["next_page"] if cur else 1
            limit = cur.get("limit") if cur else None
            pc = ck["per_category"].setdefault(slug, {"pages": 0, "products": 0, "status": "in_progress"})
            log(f"[{slug}] старт зі сторінки {page}")
            prev_url = page_url(slug, page - 1) if page > 1 else None
            while True:
                url = page_url(slug, page)
                try:
                    html = fetch(url, slug, prev_url)
                except ParseFail as e:
                    if str(e) == "404":
                        pc["status"] = "not_found"
                        run["errors"].append({"category": slug, "page": page, "error": "404"})
                        log(f"[{slug}] 404 — категорії нема, пропускаю")
                        break
                    raise
                fetched_at = _iso(_now())
                recs, meta = parse_html(html, slug, fetched_at, node=node)
                ck["pages"] += 1
                pc["pages"] += 1
                if page == 1:
                    pc["total_count"], pc["total_avail"] = meta.get("totalCount"), meta.get("totalAvail")
                    pc["total_pages"] = meta.get("totalPages")
                    limit = pages_limit(meta, max_pages)
                    pc["pages_limit"] = limit
                    if not recs and (meta.get("totalCount") or 0) > 0:
                        raise Blocked("empty_listing_nonstandard", 200, url)
                pi = meta.get("pageIndex")
                if isinstance(pi, int) and pi != page:
                    pc["status"] = "pagination_mismatch"
                    run["errors"].append({"category": slug, "page": page, "error": f"pageIndex={pi}"})
                    log(f"[{slug}] сторінка {page} віддала pageIndex={pi} — зупиняю категорію")
                    break
                new = [r for r in recs if r["id"] not in seen]
                if new:
                    with open(p_data, "a", encoding="utf-8") as f:
                        for r in new:
                            f.write(json.dumps(r, ensure_ascii=False) + "\n")
                        f.flush()
                    seen.update(r["id"] for r in new)
                    run["new_products"] += len(new)
                pc["products"] += len(recs)
                avail = sum(1 for r in recs if r["availability_code"] == AVAILABLE_CODE)
                log(f"[{slug}] стор. {page}/{limit}: {len(recs)} товарів, доступних {avail}, нових {len(new)}")
                done_cat = (not recs) or avail == 0 or page >= (limit or 1)
                if done_cat:
                    break
                page += 1
                prev_url = url
                ck["current"] = {"slug": slug, "next_page": page, "limit": limit}
                save_ck()
            if pc["status"] == "in_progress":
                pc["status"] = "done"
            ck["done"].append(slug)
            ck["current"] = None
            save_ck()
        ck["complete"] = True
        save_ck()
        return finish(EXIT_OK, "ok")
    except Blocked as e:
        marker = {"at": _iso(_now()), "reason": e.reason, "http_status": e.status, "url": e.url,
                  "note": "стоп-кран: жодного обходу блоку; повторити не раніше ніж через %d год" % BLOCK_COOLDOWN_H}
        _atomic_write(p_block, marker)
        run["errors"].append({"error": "blocked", "reason": e.reason, "http_status": e.status, "url": e.url})
        save_ck()
        log(f"ЗАБЛОКОВАНО: {e.reason} (HTTP {e.status}) {e.url} — зупинка, зібране збережено")
        return finish(EXIT_BLOCKED, "blocked", {"blocked": marker})
    except NetworkFail as e:
        run["errors"].append({"error": "network", "detail": str(e)})
        save_ck()
        log(f"МЕРЕЖА: {e} — зупинка, зібране збережено")
        return finish(EXIT_NETWORK, "network_error")
    except ParseFail as e:
        run["errors"].append({"error": "parse", "detail": str(e)})
        save_ck()
        log(f"ПАРСИНГ: {e} — зупинка")
        return finish(EXIT_PARSE, "parse_error")


# ----------------------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description="Повільний обхід категорій epicentrk.ua для моніторингу цін.")
    ap.add_argument("--categories", help="slug-и через кому (за замовчуванням — увесь конфіг)")
    ap.add_argument("--max-pages", type=int, help="ліміт сторінок на категорію (поверх авто-ліміту)")
    ap.add_argument("--dry-parse", metavar="FILE.html", help="розібрати збережений HTML без мережі")
    ap.add_argument("--category-slug", default="dry-parse", help="slug для --dry-parse")
    ap.add_argument("--outdir", default=OUT_DIR)
    ap.add_argument("--node", help="шлях до node")
    ap.add_argument("--fresh", action="store_true", help="ігнорувати чекпойнт, почати прохід заново")
    ap.add_argument("--ignore-block-marker", action="store_true", help="ігнорувати blocked.json (лише свідомо)")
    ap.add_argument("--min-delay", type=float, default=MIN_DELAY)
    ap.add_argument("--max-delay", type=float, default=MAX_DELAY)
    ap.add_argument("--list-categories", action="store_true")
    a = ap.parse_args(argv)

    if a.list_categories:
        for s in DEFAULT_CATEGORIES:
            print(s)
        return EXIT_OK
    if a.dry_parse:
        try:
            with open(a.dry_parse, encoding="utf-8") as f:
                html = f.read()
            recs, meta = parse_html(html, a.category_slug, _iso(_now()), node=a.node)
        except (OSError, ParseFail) as e:
            print(f"ПОМИЛКА: {e}", file=sys.stderr)
            return EXIT_PARSE
        print(json.dumps({"meta": meta, "products": len(recs),
                          "sample": recs[:3]}, ensure_ascii=False, indent=2))
        return EXIT_OK
    cats = [c.strip() for c in a.categories.split(",") if c.strip()] if a.categories else list(DEFAULT_CATEGORIES)
    if not cats:
        print("порожній список категорій", file=sys.stderr)
        return EXIT_ERR
    code, summary = crawl(cats, outdir=a.outdir, max_pages=a.max_pages, node=a.node, fresh=a.fresh,
                          ignore_block_marker=a.ignore_block_marker, min_delay=a.min_delay, max_delay=a.max_delay)
    print(json.dumps({k: summary.get(k) for k in ("status", "complete", "requests", "pages_total",
                                                  "products_unique_in_file", "products_new_this_run")},
                     ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
