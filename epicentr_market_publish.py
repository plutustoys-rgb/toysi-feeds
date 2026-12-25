"""Публікує ціни конкурентів на Епіцентрі (epicentr_market/epicentr_market_price.json) у гілку `epicentr-market-data` — звідти їх тягне
генератор фіду на VPS (краулер потребує node, якого на VPS нема; тому збір — на ноутбуці, раз на тиждень).

БЕЗПЕКА: гілка публічна (репо публічне). Публікуємо ЛИШЕ дозволені поля запису (min_price, own_epicentr_price, cards, sellers, confidence,
updated) — це ціни чужих публічних карток; собівартості/маржі тут нема й бути не може (поля поза білим списком відкидаються). Файл
порожній/биттий/занадто малий -> нічого не публікуємо (попередня версія в гілці лишається).

Публікація: тимчасовий git-каталог -> один коміт -> `git push --force` у refs/heads/epicentr-market-data (історія не потрібна).

Запуск:  python epicentr_market_publish.py [--src epicentr_market/epicentr_market_price.json] [--dry-run]
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SRC = os.path.join(HERE, "epicentr_market", "epicentr_market_price.json")
BRANCH = "epicentr-market-data"
PUBLISH_MARK = os.path.join(HERE, "epicentr_market", "last_publish.json")
ALLOWED_FIELDS = ("min_price", "own_epicentr_price", "cards", "sellers", "confidence", "updated")
MIN_ENTRIES = 100          # менше — збій збирання, а не реальний стан (на 20.12.2026 було 5 242)


def sanitize(data) -> dict:
    """Лише білий список полів; запис не-словник або без min_price відкидається."""
    out = {}
    if not isinstance(data, dict):
        return out
    for pid, rec in data.items():
        if not isinstance(rec, dict) or "min_price" not in rec:
            continue
        out[str(pid)] = {k: rec[k] for k in ALLOWED_FIELDS if k in rec}
    return out


def _git(args, cwd, env=None):
    return subprocess.run(["git"] + args, cwd=cwd, check=True, capture_output=True, text=True, env=env)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--src", default=DEFAULT_SRC)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--remote", default="", help="URL віддаленого репо (за замовч. origin репо цього файлу)")
    a = ap.parse_args(argv)
    try:
        with open(a.src, encoding="utf-8") as f:
            data = sanitize(json.load(f))
    except (OSError, ValueError) as e:
        print(f"не читається {a.src}: {e}", file=sys.stderr)
        return 2
    if len(data) < MIN_ENTRIES:
        print(f"у файлі {len(data)} записів (< {MIN_ENTRIES}) — не публікую", file=sys.stderr)
        return 3
    remote = a.remote or _git(["remote", "get-url", "origin"], HERE).stdout.strip()
    print(f"записів: {len(data)}; гілка {BRANCH}; dry-run={a.dry_run}")
    if a.dry_run:
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        _git(["init", "-q", "-b", BRANCH], tmp)
        with open(os.path.join(tmp, "epicentr_market_price.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        _git(["add", "epicentr_market_price.json"], tmp)
        _git(["-c", "user.name=plutustoys", "-c", "user.email=plutustoys-rgb@users.noreply.github.com",
              "commit", "-q", "-m", "ціни конкурентів на Епіцентрі (без собівартості)"], tmp)
        r = subprocess.run(["git", "push", "--force", remote, f"HEAD:refs/heads/{BRANCH}"], cwd=tmp, capture_output=True, text=True)
        if r.returncode != 0:
            print(r.stderr[-500:], file=sys.stderr)
            return 4
    try:                                          # мітка успішної публікації для health_check (Publish окремою задачею; mtime файла Match про це не каже)
        with open(PUBLISH_MARK, "w", encoding="utf-8") as f:
            json.dump({"published_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"), "entries": len(data)}, f)
    except OSError as e:
        print(f"мітку публікації не записано: {e}", file=sys.stderr)
    print("опубліковано")
    return 0


if __name__ == "__main__":
    sys.exit(main())
