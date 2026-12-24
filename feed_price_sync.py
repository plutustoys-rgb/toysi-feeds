#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
feed_price_sync.py — вирівнює ЦІНУ й НАЯВНІСТЬ у готових фідах Google/Meta/Pinterest з тим, що на сайті
(site/index.json: id/pr/s) — без повторної генерації фідів.

ЧОМУ (завдання власника 24.12.2026 через SMM; замір 24.12 08:58): сайт перебудовується щодві години
(site-rebuild.timer), а feed-pipeline — раз на 6 год і сам триває ~3 год, тож ціна у фіді відстає до 9 год.
Ціна збіглась: Google 66 %, Meta 85 %, Pinterest 86 %; у Google 15,6 % товарів розходились >2 %
(прогін 01:01 24.12 не оновив Google — «Каталог порожній», тайм-аут Toysi — і лишився фід 14-годинної давності).
Фід майже завжди ДОРОЖЧИЙ за сайт (сайт знижує ціни між генераціями) — ризик відхилень GMC «розбіжність ціни».

ЩО РОБИТЬ. Для кожного <item> у списку фідів: <g:price> = pr з index.json (формат «636.00 UAH»), товар, якого
нема в індексі (на сайті нема в наявності) → availability out_of_stock («out of stock» для Meta/Pinterest),
повернувся → in stock. Склад фіду (які товари включено) НЕ змінює — це справа генерації.
Сумісність id: у фідах RT/KV мають публічний префікс (`y123` = index `rt-123`, `k123` = `kv-123`;
site/build_site.py PUBLIC_SLUG_PREFIX).

ЗАХИСТ (запобіжники, не пороги якості; у нормі не спрацьовують): index.json має ≥ MIN_INDEX_ITEMS товарів;
частка товарів фіду, яких нема в індексі, ≤ MAX_MISSING_SHARE; частка змінених цін ≤ MAX_CHANGED_SHARE
(виміряно 24.12: відсутніх 0,2 %, змінених до 34 % у найстарішому фіді). Порушення → фід НЕ чіпаємо, код виходу 2,
тротлінговий алерт. Запис фіду — атомарний (tmp + os.replace); без змін — файл не переписується.

Звіт кожного прогону дописується у --log (jsonl): частка розбіжностей ДО вирівнювання — це міра відставання
фіду (з неї беруться пороги сторожа, не з голови).

Запуск: feed_price_sync.py --feeds-dir DIR [--index site/index.json] [--files a.xml,b.xml] [--dry-run] [--log F]
Коди: 0 ок/без змін · 2 запобіжник/немає індексу · 1 збій.
"""
import argparse
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET

DEFAULT_FILES = ("google_merchant_feed.xml", "google_merchant_feed_ru.xml", "meta_feed.xml", "pinterest_feed.xml")
MIN_INDEX_ITEMS = 10000
MAX_MISSING_SHARE = 0.10
MAX_CHANGED_SHARE = 0.50
PUBLIC_PREFIX = {"y": "rt-", "k": "kv-"}        # дзеркало site/build_site.py PUBLIC_SLUG_PREFIX (rt-→y, kv-→k)

_ITEM_RE = re.compile(r"<item>.*?</item>", re.S)
_ID_RE = re.compile(r"<g:id>\s*([^<\s]+)\s*</g:id>")
_PRICE_RE = re.compile(r"<g:price>\s*([\d.,]+)\s*UAH\s*</g:price>")
_AVAIL_RE = re.compile(r"<g:availability>\s*([^<]+?)\s*</g:availability>")


def load_index(path: str) -> dict:
    """{id(str): {pr, s}} з index.json. Порожній/биті → {}."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for x in data if isinstance(data, list) else []:
        if isinstance(x, dict) and x.get("id") is not None and x.get("pr") is not None:
            try:
                out[str(x["id"])] = {"pr": float(x["pr"]), "s": 1 if x.get("s", 1) else 0}
            except (TypeError, ValueError):
                continue
    return out


def site_key(feed_id: str, index: dict):
    """id товару у фіді → ключ в index.json (None, якщо нема)."""
    if feed_id in index:
        return feed_id
    pref = PUBLIC_PREFIX.get(feed_id[:1])
    if pref and (pref + feed_id[1:]) in index:
        return pref + feed_id[1:]
    return None


def _fmt_price(v: float) -> str:
    return f"{v:.2f} UAH"


def _avail_variant(old: str, in_stock: bool) -> str:
    """Зберігає написання платформи: Google `in_stock`/`out_of_stock`, Meta/Pinterest `in stock`/`out of stock`."""
    underscore = "_" in old
    if in_stock:
        return "in_stock" if underscore else "in stock"
    return "out_of_stock" if underscore else "out of stock"


def sync_text(text: str, index: dict) -> tuple:
    """Чиста функція: текст фіду → (новий текст, статистика). Статистика рахується ДО змін."""
    st = {"items": 0, "matched": 0, "missing": 0, "site_oos": 0, "price_diff": 0, "price_diff_gt2pct": 0, "avail_diff": 0, "patched_items": 0}

    def fix(m):
        block = m.group(0)
        st["items"] += 1
        mid = _ID_RE.search(block)
        if not mid:
            return block
        key = site_key(mid.group(1), index)
        mav = _AVAIL_RE.search(block)
        new = block
        if key is None:
            st["missing"] += 1
            if mav and "out" not in mav.group(1):
                new = new[:mav.start()] + f"<g:availability>{_avail_variant(mav.group(1), False)}</g:availability>" + new[mav.end():]
                st["avail_diff"] += 1
        else:
            st["matched"] += 1
            site = index[key]
            if not site["s"]:
                st["site_oos"] += 1
            mp = _PRICE_RE.search(new)
            if mp:
                try:
                    cur = float(mp.group(1).replace(",", "."))
                except ValueError:
                    cur = None
                if cur is not None and abs(cur - site["pr"]) >= 0.005:
                    st["price_diff"] += 1
                    if site["pr"] and abs(cur - site["pr"]) / site["pr"] > 0.02:
                        st["price_diff_gt2pct"] += 1
                    new = new[:mp.start()] + f"<g:price>{_fmt_price(site['pr'])}</g:price>" + new[mp.end():]
            mav = _AVAIL_RE.search(new)
            if mav and ("out" in mav.group(1)) == bool(site["s"]):
                new = new[:mav.start()] + f"<g:availability>{_avail_variant(mav.group(1), bool(site['s']))}</g:availability>" + new[mav.end():]
                st["avail_diff"] += 1
        if new != block:
            st["patched_items"] += 1
        return new

    return _ITEM_RE.sub(fix, text), st


def guard_reason(st: dict) -> str:
    """Порожній рядок = можна писати; інакше причина відмови (запобіжники)."""
    n = st["items"]
    if n == 0:
        return "у фіді нема <item>"
    if (st["missing"] + st["site_oos"]) / n > MAX_MISSING_SHARE:
        return (f"{st['missing']} відсутні в index.json і {st['site_oos']} із s=0 з {n} товарів фіду "
                f"(> {MAX_MISSING_SHARE:.0%}) — індекс підозрілий")
    if st["price_diff"] / n > MAX_CHANGED_SHARE:
        return f"змінилась би ціна у {st['price_diff']} з {n} товарів (> {MAX_CHANGED_SHARE:.0%}) — індекс підозрілий"
    return ""


def sync_file(path: str, index: dict, dry_run: bool = False) -> dict:
    with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    new, st = sync_text(text, index)
    st["file"] = os.path.basename(path)
    reason = guard_reason(st)
    if reason:
        st["status"] = "guard"
        st["reason"] = reason
        return st
    if new == text:
        st["status"] = "unchanged"
        return st
    if dry_run:
        st["status"] = "would_write"
        return st
    try:                                             # страховка валідності: битий XML не пишемо
        ET.fromstring(new.encode("utf-8"))
    except ET.ParseError as e:
        st["status"] = "guard"
        st["reason"] = f"після патчу XML невалідний ({e}) — файл не змінено"
        return st
    tmp = path + ".sync_tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(new)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):                      # збій запису не лишає .sync_tmp у feeds/ (його підхопив би `git add feeds/`)
            try:
                os.remove(tmp)
            except OSError:
                pass
    st["status"] = "written"
    return st


def _alert(text: str) -> None:
    try:
        from telegram_notify import send_throttled_alert
        send_throttled_alert("feed_price_sync:guard", "🟠 feed_price_sync: " + text, cooldown_sec=6 * 3600)
    except Exception as e:  # noqa: BLE001
        print(f"[feed_price_sync] алерт не надіслано: {type(e).__name__}", file=sys.stderr)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--feeds-dir", required=True)
    ap.add_argument("--index", default=os.path.join("site", "index.json"))
    ap.add_argument("--files", default=",".join(DEFAULT_FILES))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--log", default="")
    args = ap.parse_args(argv)

    index = load_index(args.index)
    if len(index) < MIN_INDEX_ITEMS:
        msg = f"index.json недоступний або малий ({len(index)} < {MIN_INDEX_ITEMS}) — фіди НЕ чіпаю"
        print(f"[feed_price_sync] {msg}", file=sys.stderr)
        _alert(msg)
        return 2
    rc = 0
    results = []
    for name in [x.strip() for x in args.files.split(",") if x.strip()]:
        path = os.path.join(args.feeds_dir, name)
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            print(f"[feed_price_sync] {name}: нема файлу — пропуск")
            continue
        try:
            st = sync_file(path, index, args.dry_run)
        except Exception as e:  # noqa: BLE001
            print(f"[feed_price_sync] {name}: збій {type(e).__name__}: {e}", file=sys.stderr)
            rc = max(rc, 1)
            continue
        results.append(st)
        print(f"[feed_price_sync] {name}: {st['status']} · у фіді {st['items']} · ціна розійшлась {st['price_diff']} "
              f"(>2 %: {st['price_diff_gt2pct']}) · наявність {st['avail_diff']} · нема на сайті {st['missing']}")
        if st["status"] == "guard":
            print(f"[feed_price_sync] {name}: ЗАПОБІЖНИК — {st['reason']}", file=sys.stderr)
            _alert(f"{name}: {st['reason']}")
            rc = max(rc, 2)
    if args.log and results:
        try:
            with open(args.log, "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": int(time.time()), "index_items": len(index), "dry_run": args.dry_run, "feeds": results},
                                   ensure_ascii=False) + "\n")
        except OSError as e:
            print(f"[feed_price_sync] журнал не записано: {e}", file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
