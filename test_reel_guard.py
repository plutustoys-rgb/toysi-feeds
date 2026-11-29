#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_reel_guard.py — reel_guard.py (щоденний сторож черги рілсів + автозаміна) і видимість утримання (vps_health.collect_reels, health_check.check_reels).

ІНВАРІАНТИ (23.11.2026, слово власника «перевірте та зробіть автоматизацію»):
  - зник товар у рілсі збирача → заміна збирається на ТОЙ САМИЙ слот і ТУ САМУ тему, проходить перевірку publisher'а ДО запису в чергу, старий виселяється ЛИШЕ після успіху;
  - розбіжність, яку лікує publisher (refresh_prices) або спека (ціни без рендера), заміни НЕ викликає;
  - ліміти: ≤1 спроба/добу на слот, ≤2/добу всього, ≤3 невдалі на рілс; масове утримання → стоп; ручні рілси, .publishing, опубліковані, поза горизонтом — недоторкані;
  - збій збірки → старий лишається, у черзі нічого зайвого; дубль-запуск не робить другої заміни; used_ids не повторюються;
  - брама REEL_GUARD вимкнена → лише спостереження (чергу не чіпає); --dry нічого не пише;
  - сповіщення мають префікс «⚠️ reel_guard:» і категорію warning (telegram_digest._classify); health_check піднімає «слот без рілса» й утримані до 🟠.
Мережі/ffmpeg/Telegram/Instagram нема: рендер — мок, ціни — словник, сповіщення — список. `python test_reel_guard.py` → exit 0/1."""
import hashlib
import json
import os
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

os.environ["AUDIT_NO_TELEGRAM"] = "1"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["TELEGRAM_CHAT_ID"] = ""
os.environ.pop("REEL_GUARD", None)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).parent))

import numpy as np
from PIL import Image

import reel_batch
import reel_guard as rg
import reel_library as rl
import reel_weekly as rw
import telegram_digest as td
import vps_health as vh
import health_check as hc

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


# ── фікстури ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
tmp = Path(tempfile.mkdtemp(prefix="reel_guard_test_"))
rg.LOG_FILE = str(tmp / "reel_guard_log.jsonl")


def make_lib(root):
    root = Path(root)
    (root / "first_card").mkdir(parents=True, exist_ok=True)
    (root / "end_mascot").mkdir(parents=True, exist_ok=True)
    png = np.zeros((40, 50, 4), np.uint8)
    png[10:30, 15:35] = (200, 120, 60, 255)
    scenes = {}
    for key in ("wink", "nod", "noselick", "icecream"):
        (root / "first_card" / f"{key}.mp4").write_bytes(b"clip-" + key.encode() * 50)
        ent = {"status": "approved", "file": f"first_card/{key}.mp4"}
        if key != "icecream":
            Image.fromarray(png, "RGBA").save(root / "end_mascot" / f"{key}_f1.png")
            ent["end_mascot_png"] = f"end_mascot/{key}_f1.png"
        scenes[key] = ent
    (root / "manifest.json").write_text(json.dumps({"scenes": scenes}), encoding="utf-8")
    lines = [f"{hashlib.sha256((root / e['file']).read_bytes()).hexdigest()}  {e['file']}" for e in scenes.values()]
    lines += [f"{hashlib.sha256((root / e['end_mascot_png']).read_bytes()).hexdigest()}  {e['end_mascot_png']}" for e in scenes.values() if "end_mascot_png" in e]
    (root / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


lib = make_lib(tmp / "lib")
os.environ["PLUTUS_SCENE_LIBRARY"] = str(lib)
ENDS = rw.library_end_choices()

THEMES = json.load(open(rw.THEMES_FILE, encoding="utf-8"))["themes"]
words = ["Альфа", "Браво", "Чарлі", "Дельта", "Ехо", "Фокстрот", "Гольф", "Готель", "Індія", "Джульєт", "Кіло", "Ліма"]
ITEMS = []
for t_i, th in enumerate(THEMES[:6]):       # puzzles 500.., dough 600.., squish 700.., bubbles 800.., games 900.., builders 1000..
    cat = th["categories"][0]
    ITEMS += [{"id": str(500 + t_i * 100 + i), "n": f"{w}{chr(1040 + i)}{t_i} виріб {i}", "c": cat, "pr": 150 + i, "s": 1} for i, w in enumerate(words)]
FILLER = [{"id": str(2000 + i), "n": f"Філер{chr(1040 + i % 30)}{i}", "c": "Інше", "pr": 200, "s": 1} for i in range(1100)]
FEED = {x["id"]: {"avail": "in stock", "image": "http://x"} for x in ITEMS + FILLER}
BIG = {x["id"]: int(x["pr"]) for x in ITEMS + FILLER}
assert len(BIG) >= 1000
TH = {t["key"]: t for t in THEMES}
EMPTY_SPECS = str(tmp / "empty_specs")
os.makedirs(EMPTY_SPECS)

NOW = datetime(2026, 11, 23, 12, 0)         # понеділок; найближчий слот — вт 24.11 18:30; горизонт до пт 27.11
SLOT = date(2026, 11, 24)


def ids_of(theme_idx, a, b):
    return [str(500 + theme_idx * 100 + i) for i in range(a, b)]


def new_env(name):
    q, s = tmp / f"{name}_q", tmp / f"{name}_s"
    q.mkdir()
    (s / "_specs").mkdir(parents=True)
    (q / "published.json").write_text("[]", encoding="utf-8")
    return q, s


def mk_built(q, s, name, theme_key, ids, nb, prices=None, publishing=False, mp4=True):
    """Рілс, зібраний автозбирачем: спека в staging/_specs, mp4/підпис/маніфест у черзі з цінами `prices` на момент збірки."""
    prices = prices or BIG
    its = [x for x in ITEMS if x["id"] in ids]
    spec = rw.make_spec(TH[theme_key], its, date.fromisoformat(nb), "scene_wink_RENDER_GREEN.mp4", name, end_choices=ENDS)
    (s / "_specs" / f"{name}.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    if mp4:
        (q / f"{name}.mp4").write_bytes(b"video-" + name.encode())
    (q / f"{name}.caption.txt").write_text(reel_batch.build_caption(spec, prices) + "\n", encoding="utf-8")
    (q / f"{name}.json").write_text(json.dumps(reel_batch.build_manifest(spec, prices), ensure_ascii=False), encoding="utf-8")
    if publishing:
        (q / f"{name}.publishing").write_text("x", encoding="utf-8")
    return spec


def mk_manual(q, name, ids, nb, prices=None):
    """Ручний (SMM) рілс: у staging спеки нема."""
    prices = prices or BIG
    (q / f"{name}.mp4").write_bytes(b"video")
    (q / f"{name}.caption.txt").write_text("Добірка: " + ", ".join(f"{prices.get(i, 1)} грн" for i in ids), encoding="utf-8")
    (q / f"{name}.json").write_text(json.dumps({"verify": [{"id": i, "price": prices.get(i, 1)} for i in ids], "not_before": nb + "T00:00"}), encoding="utf-8")


def gone(prices, *ids):
    return {k: v for k, v in prices.items() if k not in ids}


# мок рендера: той самий формат, що в reel_batch.process, але без ffmpeg; ціни — з BIG (site_prices підмінено)
real_process, real_prices = reel_batch.process, reel_batch.site_prices
calls = {"n": 0, "specs": []}
fail_mode = {"on": False, "bad_caption": False}


def fake_process(spec_path, out_dir, feed_path, prices, render=True):
    calls["n"] += 1
    if fail_mode["on"]:
        sys.exit("[reel_batch] СТОП: тест — рендер не вдався")
    spec = json.load(open(spec_path, encoding="utf-8"))
    calls["specs"].append(spec)
    name = spec["queue_name"]
    Path(out_dir, name + ".mp4").write_bytes(b"video-" + name.encode())
    cap = "Без цін у підписі" if fail_mode["bad_caption"] else reel_batch.build_caption(spec, prices)
    Path(out_dir, name + ".caption.txt").write_text(cap + "\n", encoding="utf-8")
    Path(out_dir, name + ".json").write_text(json.dumps(reel_batch.build_manifest(spec, prices), ensure_ascii=False), encoding="utf-8")
    return name


reel_batch.process = fake_process
reel_batch.site_prices = lambda: dict(CUR["prices"])
CUR = {"prices": BIG}


def bkw(vanished=()):
    """Дані для run_build: індекс сайту без зниклих товарів (як у житті: їх нема в наявності), фід, без «попиту»."""
    idx = [dict(x, s=0) if x["id"] in vanished else x for x in ITEMS] + FILLER
    return {"index": idx, "feed": FEED, "demand": set(), "now_forbidden": lambda it: False}


def run_guard(q, s, now=NOW, prices=None, enabled=False, dry=False, vanished=(), alerts=None):
    al = alerts if alerts is not None else []
    return rg.run(str(q), str(s), now=now, dry=dry, enabled=enabled, prices=prices if prices is not None else CUR["prices"], alert=lambda k, t: al.append((k, t)), build_kw=bkw(vanished))


def snapshot_dir(d):
    out = {}
    for dp, _dn, fns in os.walk(d):
        for fn in fns:
            p = os.path.join(dp, fn)
            out[os.path.relpath(p, d)] = (os.path.getsize(p), hashlib.sha1(open(p, "rb").read()).hexdigest())
    return out


def queue_names(q):
    return sorted(n for n, _ in rw._queue_manifests(str(q)))


# ── 1. спостереження (брама вимкнена): видимість є, змін у черзі нема ──────────────────────────────────────────────────────────────
q, s = new_env("obs")
vanished_ids = ids_of(0, 0, 3)[:1]                      # 500 зник з наявності
P1 = gone(BIG, *vanished_ids)
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), "2026-11-24")                 # збирач, зник товар 500
mk_built(q, s, "dough_01", "dough", ids_of(1, 0, 3), "2026-11-27")                      # збирач, усе гаразд
mk_manual(q, "squish_02", ids_of(2, 0, 3), "2026-11-17", prices=P1 | {"700": 100})        # ручний, товар 700 є; ціна збігається
mk_manual(q, "manual_gone", ["500", "501"], "2026-11-17", prices=BIG)                    # ручний: у підписі ціни BIG, а 500 зник
before = snapshot_dir(q)
before_s = snapshot_dir(s)
al = []
calls["n"] = 0
CUR["prices"] = P1
r = run_guard(q, s, enabled=False, alerts=al, vanished=vanished_ids)
chk("спостереження: режим observe, слот 24.11", r["mode"] == "observe" and r["slot"] == "2026-11-24")
chk("спостереження: утримано puzzles_01 (збирач) і manual_gone (ручний); dough_01 і squish_02 придатні", sorted(r["held"]) == ["manual_gone", "puzzles_01"] and sorted(r["ok"]) == ["dough_01", "squish_02"])
chk("спостереження: причина — «товару 500 немає в каталозі»", any("500" in p and "немає в каталозі" in p for p in r["held"]["puzzles_01"]["problems"]))
chk("спостереження: збирач replaceable, ручний — ні (manual=True)", r["held"]["puzzles_01"]["replaceable"] is True and r["held"]["puzzles_01"]["manual"] is False
    and r["held"]["manual_gone"]["manual"] is True and r["held"]["manual_gone"]["replaceable"] is False)
chk("спостереження: ЧЕРГА не змінилась ні на байт, рендер не викликався, нічого не виселено", snapshot_dir(q) == before and calls["n"] == 0 and not (s / "_evicted").exists())
st_ = json.load(open(s / "_guard_state.json", encoding="utf-8"))
chk("спостереження: стан для vps_health записано в staging/_guard_state.json (не в черзі), held із first_seen", set(st_["held"]) == {"manual_gone", "puzzles_01"} and st_["held"]["puzzles_01"]["first_seen"] and not (q / "_guard_state.json").exists())
chk("спостереження: решта staging не змінилась (лише додано _guard_state.json)", {k: v for k, v in snapshot_dir(s).items() if k != "_guard_state.json"} == before_s)
logrows = [json.loads(x) for x in open(rg.LOG_FILE, encoding="utf-8")]
chk("журнал reel_guard_log.jsonl: run + held(2)", [x["event"] for x in logrows].count("run") == 1 and [x["event"] for x in logrows].count("held") == 2)
chk("сповіщення: ключі reel_guard_held:<ім'я> для обох утриманих", sorted(k for k, _ in al) == ["reel_guard_held:manual_gone", "reel_guard_held:puzzles_01"])
chk("сповіщення: префікс «⚠️ reel_guard:» і категорія warning у telegram_digest._classify (потрапляє в алерти знімка VPS)", all(t.startswith("⚠️ reel_guard:") and td._classify(t) == "warning" for _, t in al))
chk("ручний рілс: підказка «SMM», збирач у спостереженні: «після ввімкнення REEL_GUARD=1»", any("SMM" in t for k, t in al if k.endswith("manual_gone")) and any("REEL_GUARD=1" in t for k, t in al if k.endswith("puzzles_01")))

# ── 2. --dry: нічого не пише ───────────────────────────────────────────────────────────────────────────────────────────────────────
q, s = new_env("dry")
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), "2026-11-24")
b_q, b_s = snapshot_dir(q), snapshot_dir(s)
logsize = os.path.getsize(rg.LOG_FILE)
al = []
r = run_guard(q, s, enabled=True, dry=True, alerts=al, vanished=vanished_ids)
chk("dry: режим dry, утримано puzzles_01, але черга/staging/журнал/сповіщення — без змін", r["mode"] == "dry" and "puzzles_01" in r["held"] and snapshot_dir(q) == b_q and snapshot_dir(s) == b_s
    and os.path.getsize(rg.LOG_FILE) == logsize and al == [] and calls["n"] == 0 and not (s / "_guard.lock").exists())

# ── 3. АКТИВНИЙ режим: зник товар → заміна на той самий слот і тему ──────────────────────────────────────────────────────────────────
q, s = new_env("act")
old_nb = "2026-11-24"
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), old_nb)                      # зникне 500
mk_built(q, s, "dough_01", "dough", ids_of(1, 0, 3), "2026-11-27")
mk_manual(q, "squish_02", ids_of(2, 0, 3), "2026-11-17")
old_mtime = 1_700_000_000
os.utime(q / "puzzles_01.json", (old_mtime, old_mtime))
al = []
calls["n"], calls["specs"] = 0, []
CUR["prices"] = P1
r = run_guard(q, s, enabled=True, alerts=al, vanished=vanished_ids)
new_name = r["replaced"][0][1] if r["replaced"] else None
chk("заміна: puzzles_01 → нова (та сама тема puzzles), старий виселено", r["replaced"] and r["replaced"][0][0] == "puzzles_01" and new_name.startswith("puzzles_") and new_name != "puzzles_01")
chk("заміна: старий у staging/_evicted/ (json+caption+mp4), у черзі його нема; нова в черзі (mp4+caption+json), без *.incoming",
    all((s / "_evicted" / f"puzzles_01{e}").is_file() for e in (".json", ".caption.txt", ".mp4")) and not (q / "puzzles_01.json").exists()
    and all((q / f"{new_name}{e}").is_file() for e in (".json", ".caption.txt", ".mp4")) and not list(q.glob("*.incoming")))
nm = json.load(open(q / f"{new_name}.json", encoding="utf-8"))
chk("заміна: той самий слот — not_before = 2026-11-24T00:00; 3 товари теми puzzles, без зниклого 500 і без id старого рілса",
    nm["not_before"] == "2026-11-24T00:00" and len(nm["verify"]) == 3 and "500" not in {v["id"] for v in nm["verify"]} and not ({v["id"] for v in nm["verify"]} & set(ids_of(0, 0, 3)))
    and all(int(v["id"]) // 100 == 5 for v in nm["verify"]))
chk("заміна: збирач викликано РІВНО один раз (одна збірка), сцена з бібліотеки, ендсцена з PNG, не та сама", calls["n"] == 1 and calls["specs"][0]["first_scene"] in rw.library_rotation()
    and calls["specs"][0]["endscene"] in ENDS and calls["specs"][0]["endscene"] != calls["specs"][0]["first_scene"])
chk("заміна: успадкувала mtime старого рілса (місце в черзі publisher'а)", int(os.path.getmtime(q / f"{new_name}.json")) == old_mtime)
import reel_autopublish as ra
idx = {k: {"price": float(v), "name": ""} for k, v in P1.items()}
chk("заміна проходить ті самі перевірки publisher'а (check_queue_item → порожньо) у черзі", rw.check_queue_item(str(q), new_name, str(q / f"{new_name}.json"), nm, idx) == [])
chk("ручний і придатний рілси недоторкані; черга: dough_01, нова, squish_02", queue_names(q) == sorted(["dough_01", new_name, "squish_02"]))
chk("після заміни held порожній, слот закрито; сповіщення про заміну з префіксом і категорією warning", r["held"] == {} and r["slot_covered"] is True
    and any(k == "reel_guard_done:puzzles_01" for k, _ in al) and all(td._classify(t) == "warning" for _, t in al))
chk("слот-сповіщення «нема придатного рілса» НЕ надіслано (заміна його закрила)", not any(k.startswith("reel_guard_slot") for k, _ in al))
wst = json.load(open(s / "_weekly_state.json", encoding="utf-8"))
chk("used_ids: ids нового рілса записано; id старого й зниклого лишаються «використаними» (повторно не беруться)", set(v["id"] for v in nm["verify"]) <= set(wst["used_ids"]))
gst = json.load(open(s / "_guard_state.json", encoding="utf-8"))
chk("стан сторожа: спроба {old, new, slot, ok} записана; журнал: replaced", gst["attempts"][-1]["old"] == "puzzles_01" and gst["attempts"][-1]["new"] == new_name and gst["attempts"][-1]["ok"] is True
    and gst["attempts"][-1]["slot"] == "2026-11-24" and any(json.loads(x)["event"] == "replaced" for x in open(rg.LOG_FILE, encoding="utf-8")))

# ── 4. дубль-запуск не створює другої заміни; used_ids не зациклюється ───────────────────────────────────────────────────────────────
calls["n"] = 0
al = []
r2 = run_guard(q, s, now=NOW + timedelta(minutes=5), enabled=True, alerts=al, vanished=vanished_ids)
chk("дубль-запуск: нічого не утримано, нічого не збирається, нічого не виселяється", r2["replaced"] == [] and r2["held"] == {} and calls["n"] == 0 and queue_names(q) == sorted(["dough_01", new_name, "squish_02"]))
used_before = set(wst["used_ids"])
r3 = run_guard(q, s, now=NOW + timedelta(days=1), enabled=True, alerts=al, vanished=vanished_ids)
wst3 = json.load(open(s / "_weekly_state.json", encoding="utf-8"))
chk("наступної доби без нових проблем used_ids не росте (збірка не зациклюється)", set(wst3["used_ids"]) == used_before and calls["n"] == 0)

# ── 5. перерване виселення: нова вже в черзі, старий лишився → лише виселення, друга збірка не робиться ─────────────────────────────────
q, s = new_env("crash")
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), old_nb)
calls["n"] = 0
real_evict = rw.evict_to_staging


def boom_evict(*a, **k):
    raise OSError(5, "диск")


rw.evict_to_staging = boom_evict
try:
    try:
        run_guard(q, s, enabled=True, vanished=vanished_ids, prices=P1)
        crashed = False
    except OSError:
        crashed = True
finally:
    rw.evict_to_staging = real_evict
chk("збій виселення після запису заміни: виняток піднято, стан спроби вже збережено (ok=True, new=...)", crashed and json.load(open(s / "_guard_state.json", encoding="utf-8"))["attempts"][-1]["ok"] is True
    and not (s / "_guard.lock").exists())
n_after_crash = calls["n"]
r = run_guard(q, s, now=NOW + timedelta(hours=1), enabled=True, vanished=vanished_ids, prices=P1)
chk("повторний запуск: другої збірки НЕМАЄ (calls те саме), старий виселено, у черзі рівно одна нова", calls["n"] == n_after_crash == 1 and r["evict_finished"] == ["puzzles_01"] and not (q / "puzzles_01.json").exists()
    and len(queue_names(q)) == 1 and queue_names(q)[0].startswith("puzzles_") and (s / "_evicted" / "puzzles_01.json").is_file())

# ── 6. refresh_prices-лікована розбіжність і ціна, що лікується зі спеки → заміни нема ────────────────────────────────────────────────
q, s = new_env("heal")
mk_built(q, s, "dough_01", "dough", ids_of(1, 0, 3), "2026-11-24")
P_drift = dict(BIG)
for i in ids_of(1, 0, 3):
    P_drift[i] = BIG[i] + 40                               # ціни на сайті змінились: publisher виправить сам (refresh_prices)
b_q = snapshot_dir(q)
calls["n"] = 0
r = run_guard(q, s, enabled=True, prices=P_drift)
chk("ціна змінилась, refresh_prices лікує → рілс придатний, held порожній, заміни/збірки/змін у черзі нема", r["held"] == {} and r["replaced"] == [] and calls["n"] == 0 and snapshot_dir(q) == b_q)
q, s = new_env("heal2")
a_, b_id, c_ = ids_of(1, 0, 3)
P_build = dict(BIG)
P_build[a_] = P_build[b_id] = 246                           # при збірці дві різні ціни збігались (246/246)...
mk_built(q, s, "dough_01", "dough", [a_, b_id, c_], "2026-11-24", prices=P_build)
P_site = dict(BIG)
P_site[a_], P_site[b_id] = 250, 260                         # ...а тепер сайт розвів їх: refresh_prices неоднозначну заміну НЕ вгадує (як dough_03)
idx_amb = {k: {"price": float(v), "name": ""} for k, v in P_site.items()}
chk("передумова: publisher бачить неоднозначну ціну як проблему (refresh_prices не лікує)", rw.check_queue_item(str(q), "dough_01", str(q / "dough_01.json"), json.load(open(q / "dough_01.json", encoding="utf-8")), idx_amb) != [])
b_q = snapshot_dir(q)
calls["n"] = 0
al = []
r = run_guard(q, s, enabled=False, prices=P_site, alerts=al)
chk("спостереження: неоднозначна ціна збирача — утримано, але НЕ replaceable (лікується зі спеки), чергу не чіпає", "dough_01" in r["held"] and r["held"]["dough_01"]["replaceable"] is False and snapshot_dir(q) == b_q)
r = run_guard(q, s, enabled=True, prices=P_site, alerts=al)
mf = json.load(open(q / "dough_01.json", encoding="utf-8"))
cap = (q / "dough_01.caption.txt").read_text(encoding="utf-8")
chk("активний: ціни переписано зі спеки БЕЗ рендера й без заміни (verify 250/260, підпис оновлено, not_before збережено), рілс придатний",
    r["healed"] == ["dough_01"] and r["replaced"] == [] and calls["n"] == 0 and {v["id"]: v["price"] for v in mf["verify"]}[a_] == 250 and {v["id"]: v["price"] for v in mf["verify"]}[b_id] == 260
    and "250 грн" in cap and "260 грн" in cap and mf["not_before"] == "2026-11-24T00:00" and r["held"] == {} and queue_names(q) == ["dough_01"])

# ── 7. ручні/службові рілси, опубліковані, поза горизонтом, .publishing — недоторкані при ввімкненій брамі ────────────────────────────
q, s = new_env("untouch")
mk_manual(q, "manual_gone", ["500", "501"], "2026-11-17")                                 # ручний, 500 зник
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), "2026-12-10")                    # збирач, 500 зник, але not_before поза горизонтом (>27.11)
mk_built(q, s, "dough_01", "dough", ids_of(1, 0, 3), "2026-11-24", publishing=True)       # є .publishing: стан невідомий — людина
mk_built(q, s, "squish_01", "squish", ids_of(2, 0, 3), "2026-11-24")                      # у published.json: publisher його пропускає
(q / "published.json").write_text(json.dumps([{"name": "squish_01", "media_id": "1", "at": "2026-11-20T18:31:00"}]), encoding="utf-8")
# збирач із ПІДРОБЛЕНОЮ спекою: спека є, але id не збігаються з verify → вважаємо ручним
mk_built(q, s, "bubbles_01", "bubbles", ids_of(3, 0, 3), "2026-11-24")
sp = json.load(open(s / "_specs" / "bubbles_01.json", encoding="utf-8"))
sp["items"][0]["id"] = "999999"
(s / "_specs" / "bubbles_01.json").write_text(json.dumps(sp, ensure_ascii=False), encoding="utf-8")
P_x = gone(BIG, "500", "800")
b_q = snapshot_dir(q)
calls["n"] = 0
al = []
r = run_guard(q, s, enabled=True, prices=P_x, alerts=al, vanished=("500", "800"))
chk("брама ON: ручний, .publishing, спека з чужими id — утримано, але НЕ replaceable; far/published не перевіряються; збірки нема, черга без змін",
    sorted(r["held"]) == ["bubbles_01", "dough_01", "manual_gone"] and not any(v["replaceable"] for v in r["held"].values()) and calls["n"] == 0 and snapshot_dir(q) == b_q and r["replaced"] == []
    and "puzzles_01" not in r["held"] and "squish_01" not in r["held"] and "squish_01" not in r["ok"])
chk(".publishing: причина — «результат публікації невідомий»; усі сповіщення — warning", any("publishing" in p for p in r["held"]["dough_01"]["problems"]) and all(td._classify(t) == "warning" for _, t in al))

# ── 8. ліміти ───────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
chk("значення лімітів за замовчуванням: ≤2/добу всього, ≤1/добу на слот, ≤3 невдалі, горизонт 3 доби", rg.MAX_PER_DAY == 2 and rg.MAX_PER_SLOT_DAY == 1 and rg.MAX_FAILED_PER_REEL == 3 and rg.HORIZON_DAYS == 3)
q, s = new_env("lim")
mk_built(q, s, "squish_01", "squish", ids_of(2, 0, 3), "2026-11-17")                       # минулий not_before → слот заміни 24.11
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), "2026-11-24")                     # той самий слот 24.11
for k, (th, ix) in enumerate((("dough", 1), ("bubbles", 3), ("games", 4))):
    mk_built(q, s, f"{th}_01", th, ids_of(ix, 0, 3), "2026-11-27")
P_l = gone(BIG, "500", "700")
al = []
calls["n"] = 0
r = run_guard(q, s, enabled=True, prices=P_l, alerts=al, vanished=("500", "700"))
chk("ліміт на слот: два утримані на ОДИН слот → за добу замінено лише один (старіший за not_before), другому сповіщення reel_guard_limit", len(r["replaced"]) == 1 and r["replaced"][0][0] == "squish_01"
    and any(k == "reel_guard_limit:puzzles_01" for k, _ in al) and "puzzles_01" in r["held"] and (q / "puzzles_01.json").exists() and calls["n"] == 1)
r = run_guard(q, s, now=NOW + timedelta(hours=3), enabled=True, prices=P_l, alerts=al, vanished=("500", "700"))
chk("через 3 год — ще ліміт (доба не минула), збірок більше нема", r["replaced"] == [] and calls["n"] == 1)
r = run_guard(q, s, now=NOW + timedelta(hours=25), enabled=True, prices=P_l, alerts=al, vanished=("500", "700"))
chk("через 25 год — друга заміна дозволена", len(r["replaced"]) == 1 and r["replaced"][0][0] == "puzzles_01" and calls["n"] == 2)
used_ids_all = [v["id"] for n in queue_names(q) for v in json.load(open(q / f"{n}.json", encoding="utf-8"))["verify"]]
chk("used_ids: у черзі жоден товар не повторюється між рілсами (заміни не беруть уже використані)", len(used_ids_all) == len(set(used_ids_all)))
# ліміт на добу ВСЬОГО (патч константи: у межах горизонту лише два слоти)
q, s = new_env("lim2")
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), "2026-11-24")
mk_built(q, s, "squish_01", "squish", ids_of(2, 0, 3), "2026-11-27")
for th, ix in (("dough", 1), ("bubbles", 3), ("games", 4)):
    mk_built(q, s, f"{th}_01", th, ids_of(ix, 0, 3), "2026-11-27")
real_cap = rg.MAX_PER_DAY
rg.MAX_PER_DAY = 1
try:
    al = []
    r = run_guard(q, s, enabled=True, prices=P_l, alerts=al, vanished=("500", "700"))
finally:
    rg.MAX_PER_DAY = real_cap
chk("ліміт на добу всього (=1 у цьому тесті): два утримані на РІЗНІ слоти → замінено один, другому reel_guard_limit", len(r["replaced"]) == 1 and any(k.startswith("reel_guard_limit:") for k, _ in al))

# ── 9. збій збірки: старий лишається, нічого зайвого; повтори; здаємося після 3 невдалих ────────────────────────────────────────────────
q, s = new_env("fail")
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), "2026-11-24")
for th, ix in (("dough", 1), ("bubbles", 3), ("games", 4)):
    mk_built(q, s, f"{th}_01", th, ids_of(ix, 0, 3), "2026-11-27")
b_q = snapshot_dir(q)
fail_mode["on"] = True
calls["n"] = 0
al = []
try:
    r = run_guard(q, s, enabled=True, prices=P1, alerts=al, vanished=vanished_ids)
finally:
    fail_mode["on"] = False
chk("збій рендера: старий рілс ЛИШИВСЯ в черзі, черга побайтово та сама, у staging нема недоплетених mp4/caption/json і спеки невдалої заміни",
    r["replaced"] == [] and r["failed"] == ["puzzles_01"] and snapshot_dir(q) == b_q and not (s / "_evicted").exists()
    and sorted(os.listdir(s / "_specs")) == sorted(f"{n}.json" for n in ["puzzles_01", "dough_01", "bubbles_01", "games_01"]) and not [f for f in os.listdir(s) if f.endswith((".mp4", ".caption.txt")) or (f.endswith(".json") and not f.startswith("_"))])
chk("збій: сповіщення reel_guard_fail з причиною (warning), спроба ok=False, старий усе ще held", any(k == "reel_guard_fail:puzzles_01" and "СТОП" in t and td._classify(t) == "warning" for k, t in al)
    and json.load(open(s / "_guard_state.json", encoding="utf-8"))["attempts"][-1]["ok"] is False and "puzzles_01" in r["held"])
calls["n"] = 0
r = run_guard(q, s, now=NOW + timedelta(hours=2), enabled=True, prices=P1, alerts=al, vanished=vanished_ids)
chk("повтор за 2 год — ліміт доби: збірки нема", calls["n"] == 0 and r["failed"] == [])
fail_mode["on"] = True
try:
    for h in (25, 50):
        run_guard(q, s, now=NOW + timedelta(hours=h), enabled=True, prices=P1, alerts=al, vanished=vanished_ids)
    attempts_failed = sum(1 for a in json.load(open(s / "_guard_state.json", encoding="utf-8"))["attempts"] if not a["ok"])
    n3 = calls["n"]
    al.clear()
    run_guard(q, s, now=NOW + timedelta(hours=75), enabled=True, prices=P1, alerts=al, vanished=vanished_ids)
finally:
    fail_mode["on"] = False
chk("3 невдалі спроби (1-ша + через 25 і 50 год) → на 4-й добі НЕ пробуємо (сповіщення reel_guard_giveup, збірок більше нема; зациклення нема)",
    attempts_failed == 3 and calls["n"] == n3 and any(k == "reel_guard_giveup:puzzles_01" for k, _ in al) and (q / "puzzles_01.json").exists())
# заміна не пройшла перевірку publisher'а (підпис без ціни) → у чергу не потрапила
q, s = new_env("badcap")
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), "2026-11-24")
for th, ix in (("dough", 1), ("bubbles", 3), ("games", 4)):
    mk_built(q, s, f"{th}_01", th, ids_of(ix, 0, 3), "2026-11-27")
b_q = snapshot_dir(q)
fail_mode["bad_caption"] = True
al = []
try:
    r = run_guard(q, s, enabled=True, prices=P1, alerts=al, vanished=vanished_ids)
finally:
    fail_mode["bad_caption"] = False
chk("зібрана заміна не пройшла перевірку publisher'а (у підписі нема ціни) → у чергу НЕ записана, старий лишився, сповіщення з причиною",
    r["replaced"] == [] and snapshot_dir(q) == b_q and any(k == "reel_guard_fail:puzzles_01" and "перевірку publisher" in t for k, t in al))

# ── 10. масове утримання, замок, ціни неповні, бібліотека ──────────────────────────────────────────────────────────────────────────────
q, s = new_env("mass")
for th, ix in (("puzzles", 0), ("dough", 1), ("squish", 2), ("bubbles", 3)):
    mk_built(q, s, f"{th}_01", th, ids_of(ix, 0, 3), "2026-11-24")
P_m = gone(BIG, "500", "600", "700")
b_q = snapshot_dir(q)
calls["n"] = 0
al = []
r = run_guard(q, s, enabled=True, prices=P_m, alerts=al, vanished=("500", "600", "700"))
chk("масове утримання (3 з 4 рілсів збирача) → заміни зупинено (схоже на проблему даних), сповіщення reel_guard_mass, чергу не чіпає",
    r["replaced"] == [] and calls["n"] == 0 and snapshot_dir(q) == b_q and any(k == "reel_guard_mass" for k, _ in al))
q, s = new_env("lock")
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), "2026-11-24")
(s / "_guard.lock").write_text("x")
r = run_guard(q, s, enabled=True, prices=P1, vanished=vanished_ids)
chk("замок _guard.lock свіжий → «інший запуск ще триває», нічого не робить", r["skipped"] and "триває" in r["skipped"] and (q / "puzzles_01.json").exists() and (s / "_guard.lock").exists())
os.utime(s / "_guard.lock", (1, 1))
r = run_guard(q, s, enabled=False, prices=P1, vanished=vanished_ids)
chk("застарілий замок (>3 год) знімається, запуск іде; після запуску замка нема", r["skipped"] is None and not (s / "_guard.lock").exists())
q, s = new_env("smallprices")
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), "2026-11-24")
al = []
r = run_guard(q, s, enabled=True, prices={k: v for k, v in list(BIG.items())[:50]}, alerts=al)
chk("ціни сайту неповні (<1000) → перевірку пропущено, сповіщення reel_guard_prices, нічого не змінено", r["skipped"] and (q / "puzzles_01.json").exists() and [k for k, _ in al] == ["reel_guard_prices"] and td._classify(al[0][1]) == "warning")
q, s = new_env("nolib")
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), "2026-11-24")
for th, ix in (("dough", 1), ("bubbles", 3), ("games", 4)):
    mk_built(q, s, f"{th}_01", th, ids_of(ix, 0, 3), "2026-11-27")
os.environ["PLUTUS_SCENE_LIBRARY"] = str(tmp / "no_such_lib")
b_q = snapshot_dir(q)
al = []
calls["n"] = 0
try:
    r = run_guard(q, s, enabled=True, prices=P1, alerts=al, vanished=vanished_ids)
finally:
    os.environ["PLUTUS_SCENE_LIBRARY"] = str(lib)
chk("бібліотеки схвалених сцен нема → заміну НЕ збираємо (fail-closed), сповіщення reel_guard_lib, чергу не чіпає", r["replaced"] == [] and calls["n"] == 0 and snapshot_dir(q) == b_q and any(k == "reel_guard_lib" for k, _ in al))

# ── 11. слот без придатного рілса → сповіщення; порожня/відсутня черга ─────────────────────────────────────────────────────────────────
q, s = new_env("empty")
al = []
r = run_guard(q, s, enabled=False, prices=BIG, alerts=al)
chk("порожня черга: слот не закрито → сповіщення reel_guard_slot:2026-11-24 (warning)", r["slot_covered"] is False and any(k == "reel_guard_slot:2026-11-24" and td._classify(t) == "warning" for k, t in al))
chk("немає теки черги → skipped, без падіння", rg.run(str(tmp / "nope_q"), str(tmp / "nope_s"), now=NOW, enabled=False, prices=BIG, alert=lambda k, t: None)["skipped"])
chk("next_slot_date (вт/чт/нд): пн 12:00 → вт 24.11; вт 18:29 → вт; вт 18:30 → чт 26.11; пт 27.11 19:00 → нд 29.11; нд 29.11 19:00 → вт 01.12",
    rg.next_slot_date(datetime(2026, 11, 23, 12, 0)) == date(2026, 11, 24) and rg.next_slot_date(datetime(2026, 11, 24, 18, 29)) == date(2026, 11, 24)
    and rg.next_slot_date(datetime(2026, 11, 24, 18, 30)) == date(2026, 11, 26) and rg.next_slot_date(datetime(2026, 11, 27, 19, 0)) == date(2026, 11, 29)
    and rg.next_slot_date(datetime(2026, 11, 29, 19, 0)) == date(2026, 12, 1))
chk("replacement_slot: not_before у минулому → найближчий слот; 25.11 (серед) → чт 26.11; сьогодні вт після 18:30 → чт",
    rg.replacement_slot(date(2026, 11, 17), NOW) == date(2026, 11, 24) and rg.replacement_slot(date(2026, 11, 25), NOW) == date(2026, 11, 26)
    and rg.replacement_slot(date(2026, 11, 24), datetime(2026, 11, 24, 19, 0)) == date(2026, 11, 26))

# ── 12. reel_weekly поводиться як раніше: publishable_count через спільний check_queue_item; run_build без нових параметрів ────────────────
q, s = new_env("regr")
mk_built(q, s, "dough_01", "dough", ids_of(1, 0, 3), "2026-11-24")
mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), "2026-11-24")
ok_n, held_n = rw.publishable_count(str(q), P1)
chk("reel_weekly.publishable_count (рефакторинг через check_queue_item): 1 придатний, 1 притриманий", ok_n == 1 and held_n == ["puzzles_01"])
out_dir = tmp / "regr_out"
b_plain = rw.run_build(1, str(out_dir), today=date(2026, 11, 23), index=ITEMS + FILLER, feed=FEED, demand=set(), now_forbidden=lambda it: False, specs_dir=EMPTY_SPECS,
                       state_dir=str(out_dir), on_built=lambda spec: None, failures=[])
chk("run_build без slots/prefer_theme: слот = наступний (вт/чт/нд) ПІСЛЯ today (24.11), тема за звичайним pick_theme (перша: puzzles)", len(b_plain) == 1 and b_plain[0]["publish_date"] == "2026-11-24" and b_plain[0]["queue_name"].startswith("puzzles_"))
b_slots = rw.run_build(1, str(tmp / "regr_out2"), today=date(2026, 11, 23), index=ITEMS + FILLER, feed=FEED, demand=set(), now_forbidden=lambda it: False, specs_dir=EMPTY_SPECS,
                       state_dir=str(tmp / "regr_out2"), on_built=lambda spec: None, failures=[], slots=[date(2026, 11, 27)], prefer_theme="squish")
chk("run_build(slots=[27.11], prefer_theme=squish): слот 27.11, тема squish (а не перша за списком), журнал тем не дублюється", b_slots[0]["publish_date"] == "2026-11-27" and b_slots[0]["queue_name"].startswith("squish_")
    and json.load(open(tmp / "regr_out2" / "_weekly_state.json", encoding="utf-8"))["themes"] == [])
# prefer_theme без достатку товарів → звичайний вибір теми
few = [x for x in ITEMS if not x["id"].startswith("7")] + [x for x in ITEMS if x["id"] in ("700", "701")] + FILLER
b_fb = rw.run_build(1, str(tmp / "regr_out3"), today=date(2026, 11, 23), index=few, feed=FEED, demand=set(), now_forbidden=lambda it: False, specs_dir=EMPTY_SPECS,
                    state_dir=str(tmp / "regr_out3"), on_built=lambda spec: None, failures=[], slots=[date(2026, 11, 24)], prefer_theme="squish")
chk("prefer_theme: у темі лише 2 придатні → фолбек на звичайний pick_theme (слот не пропадає)", len(b_fb) == 1 and not b_fb[0]["queue_name"].startswith("squish_"))

# ── 13. видимість: vps_health.collect_reels + health_check.check_reels ──────────────────────────────────────────────────────────────────────
app = tmp / "vpsapp"
(app / "reels_queue").mkdir(parents=True)
(app / "reels_pending").mkdir()
rq = app / "reels_queue"
for n, nb in (("a_01", "2026-11-24T00:00"), ("b_01", "2026-11-27T00:00")):
    (rq / f"{n}.json").write_text(json.dumps({"verify": [], "not_before": nb}), encoding="utf-8")
    (rq / f"{n}.mp4").write_bytes(b"v")
    (rq / f"{n}.caption.txt").write_text("c", encoding="utf-8")
(rq / "c_01.json").write_text("{не json", encoding="utf-8")
(rq / "_junk.json").write_text("{}", encoding="utf-8")
(rq / "published.json").write_text(json.dumps([{"name": "z", "at": "2026-11-20T18:31:00"}, {"name": "y", "at": "2026-11-17T18:31:00"}]), encoding="utf-8")
(app / "reels_pending" / "_guard_state.json").write_text(json.dumps({"at": "2026-11-23T12:00:05", "mode": "observe", "slot": "2026-11-24", "checked": 2, "ok": ["b_01"], "attempts": [{"x": 1}],
                                                                       "held": {"a_01": {"first_seen": "2026-11-20T12:00:00", "problems": ["товару 22118 немає в каталозі сайту"], "manual": False, "replaceable": True}}, "slot_covered": False}), encoding="utf-8")
os.environ.pop("REEL_QUEUE_DIR", None)
os.environ.pop("REEL_STAGING_DIR", None)
cr = vh.collect_reels(str(app))
chk("collect_reels: черга без _junk і published.json (a_01, b_01, c_01), нечитабельний c_01 позначено, останній published = 2026-11-20", [q_["name"] for q_ in cr["queue"]] == ["a_01", "b_01", "c_01"]
    and cr["queue"][2]["readable"] is False and cr["queue"][0]["has_mp4"] and cr["queue"][0]["not_before"] == "2026-11-24T00:00" and cr["last_published_at"] == "2026-11-20T18:31:00")
chk("collect_reels: стан сторожа (без attempts — лише потрібні поля); нема теки черги → queue_present False; у collect() ключ reels є", cr["guard"]["held"]["a_01"]["problems"] and "attempts" not in cr["guard"]
    and vh.collect_reels(str(tmp / "no_app"))["queue_present"] is False and "reels" in vh.collect(app_dir=str(app), run=lambda *a, **k: ""))

H_NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)


def hiso(h_ago):
    return (H_NOW - timedelta(hours=h_ago)).isoformat()


def hq(name, nb="2026-11-24T00:00", **kw):
    d = {"name": name, "not_before": nb, "readable": True, "name_ok": True, "has_mp4": True, "has_caption": True, "publishing": False}
    d.update(kw)
    return d


def hsnap(queue, guard=None, alerts=None, timers=None, present=True):
    return {"generated_at": hiso(0.5), "units": {"services": {"ok.service": {"active": "inactive", "result": "success"}}, "timers": timers or {}, "failed": []}, "host_stats": {"disk_used_pct": 40.0},
            "state_files": {}, "alerts": alerts or [], "reels": {"queue_present": present, "queue": queue, "last_published_at": "2026-11-20T18:31:00", "guard": guard}}


def hctx(snapshot, now=None):
    return hc.Ctx(now=now or H_NOW, vps_snapshot=lambda: (snapshot, None), master=lambda: ("", ""), feed_meta=lambda: {}, eva_date=lambda: "", tasks=lambda: [], local_alerts=lambda: [], critical=lambda: {})


iss = hc.check_vps(hctx(hsnap([])))
chk("health_check: порожня черга за ≤48 год до слота (пн 12:00 → вт 18:30) → 🟠 vps:reel_slot:2026-11-24", any(i["id"] == "vps:reel_slot:2026-11-24" and i["sev"] == "warn" and not i["owner"] for i in iss))
chk("health_check: рядок звіту (brief) показує 🟠 «нема придатного рілса» (раніше це ℹ️ і не друкувалось)", "нема придатного рілса" in hc.brief(iss, H_NOW))
iss = hc.check_vps(hctx(hsnap([hq("a_01")])))
chk("health_check: є придатний рілс (файли на місці, not_before ≤ слота) → без reel_slot", not any(i["id"].startswith("vps:reel_slot") for i in iss))
iss = hc.check_vps(hctx(hsnap([hq("a_01", nb="2026-11-30T00:00")])))
chk("health_check: єдиний рілс із not_before ПІСЛЯ слота — не кандидат → 🟠", any(i["id"].startswith("vps:reel_slot") for i in iss))
iss = hc.check_vps(hctx(hsnap([hq("a_01", has_mp4=False), hq("b_01", publishing=True), hq("c_01", readable=False), hq("d_01", name_ok=False)])))
chk("health_check: рілси без mp4 / з .publishing / нечитабельні / з поганим іменем — не кандидати → 🟠", any(i["id"].startswith("vps:reel_slot") for i in iss))
H_W = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)      # п'ятниця: до нд 29.11 18:30 — 54,5 год > 48
w_snap = hsnap([])
w_snap["generated_at"] = (H_W - timedelta(hours=1)).isoformat()
iss = hc.check_vps(hctx(w_snap, now=H_W))
chk("health_check: слот далі ніж за 48 год (пт 12:00 → нд 18:30) → ще не тривога", not any(i["id"].startswith("vps:reel_slot") for i in iss))
g_ok = {"at": hiso(1), "mode": "observe", "slot": "2026-11-24", "checked": 1, "ok": [], "slot_covered": False,
        "held": {"a_01": {"first_seen": hiso(24 * 11), "problems": ["товару 22118 немає в каталозі сайту (нема в наявності)"], "manual": False, "replaceable": True}}}
iss = hc.check_vps(hctx(hsnap([hq("a_01")], guard=g_ok)))
chk("health_check: рілс утримано сторожем → 🟠 vps:reel_held:a_01 («11 дн», причина) і слот без придатного (a_01 виключено)", any(i["id"] == "vps:reel_held:a_01" and "11 дн" in i["title"] and "22118" in i["title"] for i in iss)
    and any(i["id"].startswith("vps:reel_slot") for i in iss))
iss = hc.check_vps(hctx(hsnap([hq("a_01")], guard=dict(g_ok, at=hiso(60)))))
chk("health_check: стан сторожа застарів (60 год) — утримані з нього не показуємо як факт; без reel-guard.timer це не помилка сторожа", not any(i["id"].startswith("vps:reel_held") for i in iss)
    and not any(i["id"] == "vps:reel_guard_stale" for i in iss))
iss = hc.check_vps(hctx(hsnap([hq("a_01")], guard=dict(g_ok, at=hiso(60), held={}), timers={"reel-guard.timer": {"enabled": "enabled", "active": "active", "last_trigger_utc": hiso(30)}})))
chk("health_check: reel-guard.timer увімкнено і вже спрацьовував (30 год тому), стан старший за 36 год → 🟠 vps:reel_guard_stale", any(i["id"] == "vps:reel_guard_stale" and i["sev"] == "warn" for i in iss))
for lt, why in ((None, "ще не спрацьовував (одразу після деплою)"), (hiso(1), "спрацював лише годину тому (час на запуск)")):
    iss = hc.check_vps(hctx(hsnap([hq("a_01")], timers={"reel-guard.timer": {"enabled": "enabled", "active": "active", "last_trigger_utc": lt}})))
    chk(f"health_check: стану сторожа ще нема, але таймер {why} → БЕЗ хибного 🟠 vps:reel_guard_stale", not any(i["id"] == "vps:reel_guard_stale" for i in iss))
al_vps = [{"at": "2026-11-23T03:10:00", "source": "reel_autopublish.py", "category": "warning", "muted_in_telegram": True,
           "text": "⚠️ Reel dough_02 НЕ опубліковано, поки: товару 22118 немає в каталозі сайту (нема в наявності). SMM: онови підпис/ціни й маніфест, власник: перезалий файли."}]
iss = hc.check_vps(hctx(hsnap([hq("a_01")], alerts=al_vps)))
chk("health_check: «⚠️ Reel … НЕ опубліковано» з журналу VPS піднято з ℹ️ до 🟠 (vps:reel_hold_alert:dough_02); група ℹ️ лишається", any(i["id"] == "vps:reel_hold_alert:dough_02" and i["sev"] == "warn" for i in iss)
    and any(i["id"].startswith("vps:alert:") and i["sev"] == "info" for i in iss))
chk("справжній текст алерту publisher'а має категорію warning (її бере vps_health.collect_alerts: error/warning/money)", td._classify(al_vps[0]["text"]) == "warning")
snap_old = hsnap([])
del snap_old["reels"]
chk("знімок без ключа reels (VPS на старому коді) → нічого про рілси, без падіння", not any("reel" in i["id"] for i in hc.check_vps(hctx(snap_old))))
chk("queue_present=False → мовчить (нема теки черги)", hc.check_reels(hsnap([], present=False), H_NOW) == [])
chk("next_reel_slot: пн 12:00 → вт 24.11 18:30; вт 19:00 → чт 26.11; пт 27.11 19:00 → нд 29.11", hc.next_reel_slot(H_NOW).date() == date(2026, 11, 24) and hc.next_reel_slot(datetime(2026, 11, 24, 19, 0, tzinfo=timezone.utc)).date() == date(2026, 11, 26) and hc.next_reel_slot(datetime(2026, 11, 27, 19, 0, tzinfo=timezone.utc)).date() == date(2026, 11, 29))

root = Path(__file__).parent


def lock_free(staging):
    """Чи вільний спільний замок збірки (і одразу звільняємо, щоб тест не тримав його)."""
    h = rw.acquire_build_lock(str(staging))
    rw.release_build_lock(h)
    return h is not None


# ── 15. аудит 23.11: жорсткий збій збірки (MemoryError/kill) рахується як невдала спроба ──────────────────────────────────────────────
import shutil
import subprocess


def oom_process(*a, **k):
    calls["n"] += 1
    raise MemoryError()


def stage_four(name):
    q, s = new_env(name)
    mk_built(q, s, "puzzles_01", "puzzles", ids_of(0, 0, 3), "2026-11-24")
    for th, ix in (("dough", 1), ("bubbles", 3), ("games", 4)):
        mk_built(q, s, f"{th}_01", th, ids_of(ix, 0, 3), "2026-11-27")
    return q, s


q, s = stage_four("oom")
specs_orig = sorted(os.listdir(s / "_specs"))
calls["n"] = 0
al = []
statuses = []
reel_batch.process = oom_process
try:
    for day in range(6):
        try:
            run_guard(q, s, now=NOW + timedelta(days=day), enabled=True, prices=P1, vanished=vanished_ids, alerts=al)
            statuses.append("ok")
        except MemoryError:
            statuses.append("oom")
finally:
    reel_batch.process = fake_process
gst = json.load(open(s / "_guard_state.json", encoding="utf-8"))
fails = [a for a in gst["attempts"] if not a["ok"]]
chk("6 щоденних запусків із MemoryError: перші три падають із MemoryError, далі збірку НЕ викликають (calls=3), лічильник невдалих = 3", statuses == ["oom", "oom", "oom", "ok", "ok", "ok"] and calls["n"] == 3 and len(fails) == 3
    and not any(a.get("in_progress") for a in gst["attempts"]))
chk("після MemoryError осиротілі спеки/файли прибрано (used_ids не «згорають»), старий рілс у черзі, замки знято", sorted(os.listdir(s / "_specs")) == specs_orig and "puzzles_01" in queue_names(q) and not (s / "_weekly_state.json").exists()
    and not (s / "_guard.lock").exists() and lock_free(s))
chk("після 3 невдач сповіщення reel_guard_giveup (щодня), у черзі лишається лише старий рілс + 3 придатні", any(k == "reel_guard_giveup:puzzles_01" for k, _ in al) and len(queue_names(q)) == 4)


class Killed(BaseException):
    """Імітація SIGKILL/OOM-killer: жодного finally-коду збирача не мало б виконатись; тут _recover_interrupted вимикаємо вручну."""


def killed_process(spec_path, out_dir, feed_path, prices, render=True):
    calls["n"] += 1
    spec = json.load(open(spec_path, encoding="utf-8"))
    Path(out_dir, spec["queue_name"] + ".mp4").write_bytes(b"half-rendered")
    raise Killed()


q, s = stage_four("kill")
calls["n"] = 0
real_recover = rg._recover_interrupted
reel_batch.process = killed_process
rg._recover_interrupted = lambda *a, **k: 0                                   # справжній kill не встигає нічого прибрати
try:
    try:
        run_guard(q, s, enabled=True, prices=P1, vanished=vanished_ids)
        killed = False
    except Killed:
        killed = True
finally:
    rg._recover_interrupted = real_recover
    reel_batch.process = fake_process
gst = json.load(open(s / "_guard_state.json", encoding="utf-8"))
orph = [n for n in os.listdir(s / "_specs") if n not in ("puzzles_01.json", "dough_01.json", "bubbles_01.json", "games_01.json")]
orph_ids = {i["id"] for i in json.load(open(s / "_specs" / orph[0], encoding="utf-8"))["items"]} if orph else set()
chk("жорсткий kill: у стані лишився запис спроби «in_progress» (ok=False — уже в лімітах), осиротіла спека й напіввідрендерений mp4 на місці",
    killed and gst["attempts"][-1]["in_progress"] is True and gst["attempts"][-1]["ok"] is False and len(orph) == 1 and (s / (orph[0][:-5] + ".mp4")).exists())
al = []
r = run_guard(q, s, now=NOW + timedelta(hours=26), enabled=True, prices=P1, vanished=vanished_ids, alerts=al)
gst2 = json.load(open(s / "_guard_state.json", encoding="utf-8"))
chk("наступний запуск: спроба закрита як невдала («перервано»), осиротілу спеку й mp4 прибрано, ім'я й used_ids не «згоріли» — нова заміна бере ТІ САМІ товари",
    gst2["attempts"][0]["in_progress"] is False and gst2["attempts"][0]["ok"] is False and "перервано" in gst2["attempts"][0]["error"] and len(r["replaced"]) == 1
    and {v["id"] for v in json.load(open(q / f"{r['replaced'][0][1]}.json", encoding="utf-8"))["verify"]} == orph_ids)

# заміна встигла лягти в чергу, а процес убито до запису результату → друга збірка не потрібна
q, s = stage_four("kill2")
calls["n"] = 0
real_pub = rw.publish_to_queue


def pub_then_kill(name, staging, queue):
    real_pub(name, staging, queue)
    raise Killed()


rw.publish_to_queue = pub_then_kill
rg._recover_interrupted = lambda *a, **k: 0
try:
    try:
        run_guard(q, s, enabled=True, prices=P1, vanished=vanished_ids)
    except Killed:
        pass
finally:
    rw.publish_to_queue = real_pub
    rg._recover_interrupted = real_recover
n_after = calls["n"]
r = run_guard(q, s, now=NOW + timedelta(hours=26), enabled=True, prices=P1, vanished=vanished_ids)
chk("kill ПІСЛЯ запису заміни в чергу: наступний запуск визнає заміну (recovered, ok), НЕ збирає другу, лише виселяє старий; у черзі рівно одна puzzles-заміна",
    calls["n"] == n_after == 1 and r["evict_finished"] == ["puzzles_01"] and not (q / "puzzles_01.json").exists() and len([n for n in queue_names(q) if n.startswith("puzzles_")]) == 1)

# ── 16. стан сторожа: .bak і fail-closed при пошкодженні ──────────────────────────────────────────────────────────────────────────────────
q, s = stage_four("state")
fail_mode["on"] = True
try:
    run_guard(q, s, enabled=True, prices=P1, vanished=vanished_ids)
finally:
    fail_mode["on"] = False
chk("save_state ротує попередню валідну версію в _guard_state.json.bak", (s / "_guard_state.json.bak").is_file() and json.load(open(s / "_guard_state.json.bak", encoding="utf-8")) is not None)
(s / "_guard_state.json").write_text("{пошкоджено", encoding="utf-8")
calls["n"] = 0
al = []
b_q = snapshot_dir(q)
r = run_guard(q, s, now=NOW + timedelta(hours=26), enabled=True, prices=P1, vanished=vanished_ids, alerts=al)
st_after = json.load(open(s / "_guard_state.json", encoding="utf-8"))
chk("битий _guard_state.json: лічильники взято з .bak, ЗАМІН у цей запуск немає (fail-closed), сповіщення reel_guard_state (warning), чергу не чіпає",
    r["state_status"] == "recovered" and calls["n"] == 0 and r["replaced"] == [] and snapshot_dir(q) == b_q and any(k == "reel_guard_state" and td._classify(t) == "warning" for k, t in al)
    and any(a["old"] == "puzzles_01" for a in st_after["attempts"]))
r = run_guard(q, s, now=NOW + timedelta(hours=27), enabled=True, prices=P1, vanished=vanished_ids)
chk("наступний запуск: стан знову ок (status=ok), заміни дозволені", r["state_status"] == "ok" and len(r["replaced"]) == 1)
q, s = stage_four("state2")
fail_mode["on"] = True
try:
    run_guard(q, s, enabled=True, prices=P1, vanished=vanished_ids)
finally:
    fail_mode["on"] = False
os.remove(s / "_guard_state.json")                                           # втрата основного файлу при наявному .bak
calls["n"] = 0
r = run_guard(q, s, now=NOW + timedelta(hours=26), enabled=True, prices=P1, vanished=vanished_ids)
chk("втрачений _guard_state.json при наявному .bak → теж recovered: заміни вимкнено на цей запуск", r["state_status"] == "recovered" and calls["n"] == 0)
q, s = stage_four("state3")
r = run_guard(q, s, enabled=False, prices=P1, vanished=vanished_ids)
chk("перший запуск (стану й .bak ніколи не було) — «fresh», не пошкодження", r["state_status"] == "fresh")

# ── 17. масовий стоп вирівняно з reel_weekly (≥2) ───────────────────────────────────────────────────────────────────────────────────────────
chk("MASS_MIN = 2 (як reel_weekly.refresh_queue: ≥2 і ≥ половини)", rg.MASS_MIN == 2)
q, s = new_env("mass2")
for th, ix in (("puzzles", 0), ("squish", 2), ("dough", 1)):
    mk_built(q, s, f"{th}_01", th, ids_of(ix, 0, 3), "2026-11-24")
al = []
calls["n"] = 0
r = run_guard(q, s, enabled=True, prices=gone(BIG, "500", "700"), vanished=("500", "700"), alerts=al)
chk("2 із 3 рілсів збирача утримано → масовий стоп (раніше при MASS_MIN=3 замінило б обидва)", r["replaced"] == [] and calls["n"] == 0 and any(k == "reel_guard_mass" for k, _ in al))

# ── 18. спільний замок збірки reel_weekly ↔ reel_guard ─────────────────────────────────────────────────────────────────────────────────────
CUR["prices"] = P1
q, s = stage_four("blk")
held_lock = rw.acquire_build_lock(str(s))
chk("acquire_build_lock: замок беремо; другий захват того ж замка (інший процес/дескриптор) — None", held_lock is not None and rw.acquire_build_lock(str(s)) is None)
calls["n"] = 0
al = []
b_q = snapshot_dir(q)
r = run_guard(q, s, enabled=True, prices=P1, vanished=vanished_ids, alerts=al)
st_b = json.load(open(s / "_guard_state.json", encoding="utf-8"))
chk("reel_guard при зайнятому замку збірки: заміну НЕ збирає, спроба НЕ рахується, сповіщення reel_guard_busy (warning), чергу не чіпає",
    r["replaced"] == [] and calls["n"] == 0 and st_b["attempts"] == [] and snapshot_dir(q) == b_q and any(k == "reel_guard_busy" and td._classify(t) == "warning" for k, t in al))
al_w = []
b_s_all = snapshot_dir(s)
out_w = rw.run_vps(ensure_slots=8, queue_dir=str(q), staging_dir=str(s), today=date(2026, 11, 23), index=ITEMS + FILLER, feed=FEED, demand=set(), now_forbidden=lambda it: False,
                   specs_dir=EMPTY_SPECS, alert=lambda k, t: al_w.append(k), prices=BIG)
chk("reel_weekly.run_vps при зайнятому замку: нічого не збирає й не чіпає чергу/staging, сигнал reel_weekly_busy, повертає []", out_w == [] and al_w == ["reel_weekly_busy"] and snapshot_dir(q) == b_q
    and {k: v for k, v in snapshot_dir(s).items() if k != "_guard_state.json" and not k.startswith("_guard_state")} == {k: v for k, v in b_s_all.items() if not k.startswith("_guard_state")})
rw.release_build_lock(held_lock)
r = run_guard(q, s, now=NOW + timedelta(hours=1), enabled=True, prices=P1, vanished=vanished_ids)
chk("після звільнення замка reel_guard збирає заміну, і сам замок знімає після запуску", len(r["replaced"]) == 1 and lock_free(s))
CUR["prices"] = BIG
q, s = stage_four("blk2")
out_w = rw.run_vps(ensure_slots=6, queue_dir=str(q), staging_dir=str(s), today=date(2026, 11, 23), index=ITEMS + FILLER, feed=FEED, demand=set(), now_forbidden=lambda it: False,
                   specs_dir=EMPTY_SPECS, alert=lambda k, t: None, prices=BIG)
lk = rw.acquire_build_lock(str(s))
chk("штатний розклад: reel_weekly без конкурента збирає як раніше (добір до 6) і звільняє замок", len(out_w) == 2 and lk is not None)
rw.release_build_lock(lk)
CUR["prices"] = P1

# ── 19. deploy/reel_guard_switch.ps1: дописування REEL_GUARD=1 не склеює останній ключ .env ───────────────────────────────────────────────
ps1_txt = (root / "deploy" / "reel_guard_switch.ps1").read_text(encoding="utf-8")
env_script = ps1_txt.replace("\r\n", "\n").split("$envScript = @'\n", 1)[1].split("\n'@", 1)[0]
bash = shutil.which("bash")
if bash and "system32" in bash.lower():           # WSL-bash не розуміє C:/-шляхів: беремо Git Bash, якщо є
    bash = next((p for p in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files (x86)\Git\bin\bash.exe") if os.path.isfile(p)), None)


def run_env(content, action):
    d = tmp / f"envtest_{abs(hash((content, action, os.urandom(2))))}"
    d.mkdir()
    (d / ".env").write_bytes(content.encode("utf-8"))
    (d / ".env.bak").write_bytes(content.encode("utf-8"))
    script = env_script.replace("__APP__", d.as_posix()).replace("__BAK__", (d / ".env.bak").as_posix()).replace("__ACTION__", action)
    sh = d / "go.sh"
    sh.write_bytes(script.encode("utf-8"))
    out = subprocess.run([bash, sh.as_posix()], capture_output=True, text=True, timeout=60).stdout
    return (d / ".env").read_bytes().decode("utf-8"), out


if bash:
    c, o = run_env("A=1", "On")
    chk("ps1 On: .env без кінцевого \\n («A=1») → «A=1\\nREEL_GUARD=1\\n», попередній ключ цілий (НЕ «A=1REEL_GUARD=1»), рівно один рядок", c == "A=1\nREEL_GUARD=1\n" and "OTHER_KEYS_INTACT" in o and "REEL_GUARD_LINES=1" in o and "REEL_GUARD_ONE=1" in o)
    c, o = run_env("A=1\nREEL_GUARD=0\nB=2\nREEL_GUARD=1\n", "On")
    chk("ps1 On: старі рядки REEL_GUARD (0 і 1) видалено, інші ключі не зачеплено, один новий рядок в кінці", c == "A=1\nB=2\nREEL_GUARD=1\n" and "OTHER_KEYS_INTACT" in o and "REEL_GUARD_LINES=1" in o)
    c, o = run_env("A=1\nREEL_GUARD=1\n", "Off")
    chk("ps1 Off: REEL_GUARD прибрано, інші ключі цілі, рядків 0", c == "A=1\n" and "OTHER_KEYS_INTACT" in o and "REEL_GUARD_LINES=0" in o)
    c, o = run_env("A=1\n", "On")
    c2, o2 = run_env(c, "On")
    chk("ps1 On двічі поспіль ідемпотентний (один рядок REEL_GUARD=1)", c == c2 == "A=1\nREEL_GUARD=1\n" and "REEL_GUARD_LINES=1" in o2)
    c, o = run_env("", "On")
    chk("ps1 On: порожній .env → лише «REEL_GUARD=1\\n»", c == "REEL_GUARD=1\n")
else:
    chk("ps1: bash не знайдено — перевірку скрипта .env пропущено (на CI/VPS є)", True)
chk("ps1: дописування йде через base64 (лапки/переноси не псуються в ssh), перевірка «рівно один рядок» і «інші ключі цілі» є в тексті", "ToBase64String" in ps1_txt and "OTHER_KEYS_INTACT" in ps1_txt and "tail -c1" in ps1_txt)


# ── 20. повторний аудит: відновлення лише під замком, суворе визнання «заміни, що встигла лягти», помилки замка, dry, ps1 ───────────────────────────────────────
def craft_in_progress(q, s, old="puzzles_01", slot="2026-11-24", theme="puzzles"):
    """Стан сторожа зі старою спробою in_progress (процес колись убито): знімок спек і черги — як у реальному записі."""
    specs_before = sorted(f[:-5] for f in os.listdir(s / "_specs") if f.endswith(".json"))
    att = {"at": NOW.isoformat(timespec="seconds"), "slot": slot, "old": old, "new": None, "ok": False, "in_progress": True, "theme": theme,
           "specs_before": specs_before, "queue_before": queue_names(q)}
    rg.save_state(str(s), {"attempts": [att], "held": {}, "at": NOW.isoformat(timespec="seconds")})
    return att


# (1) живий weekly: замок зайнятий, у _specs його спека, у staging його mp4 — guard НІЧОГО не видаляє
q, s = stage_four("recov1")
craft_in_progress(q, s)
live_spec = s / "_specs" / "puzzles_09.json"
live_spec.write_text(json.dumps({"queue_name": "puzzles_09", "items": []}), encoding="utf-8")
live_mp4 = s / "puzzles_09.mp4"
live_mp4.write_bytes(b"weekly-is-rendering-now")
weekly_lock = rw.acquire_build_lock(str(s))
calls["n"] = 0
for enabled in (True, False):
    run_guard(q, s, now=NOW + timedelta(hours=26), enabled=enabled, prices=P1, vanished=vanished_ids)
st1 = json.load(open(s / "_guard_state.json", encoding="utf-8"))
chk("живий замок weekly + його спека в _specs + його mp4 у staging: reel_guard (і з брамою, і без) НІЧОГО не видаляє; стара спроба лишається in_progress; збірки нема",
    live_spec.is_file() and live_mp4.is_file() and st1["attempts"][0]["in_progress"] is True and calls["n"] == 0)
rw.release_build_lock(weekly_lock)
# режим спостереження (без замка) відновлення НЕ запускає
run_guard(q, s, now=NOW + timedelta(hours=27), enabled=False, prices=P1, vanished=vanished_ids)
st1 = json.load(open(s / "_guard_state.json", encoding="utf-8"))
chk("режим спостереження (REEL_GUARD вимкнено), замок вільний: відновлення теж не виконується — in_progress лишається, живі файли на місці", st1["attempts"][0]["in_progress"] is True and live_spec.is_file() and live_mp4.is_file())
# брама ON, замок вільний: відновлення відбувається, але чужі (не з цієї спроби) файли — теж у _specs і не в черзі → це «осиротіле», знімок specs_before їх не містив
run_guard(q, s, now=NOW + timedelta(hours=28), enabled=True, prices=P1, vanished=vanished_ids)
st1 = json.load(open(s / "_guard_state.json", encoding="utf-8"))
chk("брама ON і замок вільний: стара in_progress закрито як невдалу, осиротілу спеку/mp4 (яких не було перед спробою) прибрано під замком", st1["attempts"][0]["in_progress"] is False and not live_spec.exists() and not live_mp4.exists())

# (2) «заміна, що встигла лягти»: легітимний рілс weekly ІНШОЇ теми й ІНШОГО слота не є заміною puzzles_01
q, s = stage_four("recov2")
craft_in_progress(q, s)
mk_built(q, s, "squish_02", "squish", ids_of(2, 3, 6), "2026-12-04")
calls["n"] = 0
r = run_guard(q, s, now=NOW + timedelta(hours=26), enabled=True, prices=P1, vanished=vanished_ids)
a0 = json.load(open(s / "_guard_state.json", encoding="utf-8"))["attempts"][0]
chk("weekly-рілс squish_02 (слот 04.12) не визнано заміною puzzles_01 (слот 24.11): спроба закрита як невдала (new=None); squish_02 у черзі; puzzles_01 виселено лише справжньою новою заміною",
    a0["in_progress"] is False and a0["ok"] is False and a0["new"] is None and (q / "squish_02.json").is_file() and r["evict_finished"] == [] and len(r["replaced"]) == 1 and r["replaced"][0][1].startswith("puzzles_") and calls["n"] == 1)
q, s = stage_four("recov3")
craft_in_progress(q, s)
mk_built(q, s, "puzzles_07", "puzzles", ids_of(0, 3, 6), "2026-12-04")           # та сама тема, але інший слот
calls["n"] = 0
r = run_guard(q, s, now=NOW + timedelta(hours=26), enabled=True, prices=P1, vanished=vanished_ids)
a0 = json.load(open(s / "_guard_state.json", encoding="utf-8"))["attempts"][0]
chk("рілс тієї ж теми, але з іншим not_before (04.12 ≠ слот 24.11) — теж не заміна", a0["ok"] is False and a0["new"] is None and (q / "puzzles_07.json").is_file() and r["evict_finished"] == [])

# (3) помилка відкриття файлу замка: не вбиває weekly і не змінює нічого в guard
for nm in ("lockerr_w", "lockerr_g"):
    (tmp / nm).mkdir()
    (tmp / nm / "reel_build.lock").mkdir()          # замість файла — тека: open() дає IsADirectoryError/PermissionError
try:
    rw.acquire_build_lock(str(tmp / "lockerr_w" / "stg"))
    lock_err = False
except rw.BuildLockError:
    lock_err = True
chk("acquire_build_lock: файл замка не відкривається → BuildLockError (а не «зайнято» і не необроблений виняток)", lock_err)
CUR["prices"] = BIG
q, _s = stage_four("lockerr_src")
stg_w = tmp / "lockerr_w" / "stg"
(stg_w / "_specs").mkdir(parents=True)
shutil.copytree(q, tmp / "lockerr_w" / "q")
al_w = []
try:
    out_w = rw.run_vps(ensure_slots=6, queue_dir=str(tmp / "lockerr_w" / "q"), staging_dir=str(stg_w), today=date(2026, 11, 23), index=ITEMS + FILLER, feed=FEED, demand=set(), now_forbidden=lambda it: False,
                       specs_dir=EMPTY_SPECS, alert=lambda k, t: al_w.append(k), prices=BIG)
    died = False
except Exception:
    died, out_w = True, None
chk("reel_weekly при недоступному файлі замка НЕ вмирає: сигнал reel_weekly_lock_error, добір іде як до введення замка", not died and "reel_weekly_lock_error" in al_w and len(out_w) == 2)
CUR["prices"] = P1
q, s = stage_four("lockerr_g")
stg_g = tmp / "lockerr_g" / "stg"
shutil.copytree(s, stg_g)
al = []
b_q = snapshot_dir(q)
calls["n"] = 0
r = rg.run(str(q), str(stg_g), now=NOW, dry=False, enabled=True, prices=P1, alert=lambda k, t: al.append((k, t)), build_kw=bkw(vanished_ids))
chk("reel_guard при недоступному файлі замка: заміну НЕ збирає (fail-closed), спроба не записана, сигнал reel_guard_lock_error (warning), чергу не чіпає",
    r["replaced"] == [] and calls["n"] == 0 and snapshot_dir(q) == b_q and any(k == "reel_guard_lock_error" and td._classify(t) == "warning" for k, t in al)
    and json.load(open(stg_g / "_guard_state.json", encoding="utf-8"))["attempts"] == [])

# (4) dry-run weekly замок не бере і «зайнято» не сигналить
CUR["prices"] = BIG
q, s = stage_four("dryw")
h = rw.acquire_build_lock(str(s))
al_w = []
out_d = rw.run_vps(ensure_slots=6, queue_dir=str(q), staging_dir=str(s), today=date(2026, 11, 23), dry_run=True, index=ITEMS + FILLER, feed=FEED, demand=set(), now_forbidden=lambda it: False,
                   specs_dir=EMPTY_SPECS, alert=lambda k, t: al_w.append(k))
rw.release_build_lock(h)
chk("run_vps(dry_run=True) при зайнятому замку: замок не береться, reel_weekly_busy не шлеться, план показано (2 рілси)", al_w == [] and len(out_d) == 2)
CUR["prices"] = P1

# (6) ps1: export/відступ у .env, права тимчасових файлів
if bash:
    c, o = run_env("A=1\nexport REEL_GUARD=0\n  REEL_GUARD=2\nB=2", "On")
    chk("ps1 On: `export REEL_GUARD=…` і рядок із відступом теж вважаються рядком REEL_GUARD (видаляються), інші ключі цілі, рівно один новий рядок", c == "A=1\nB=2\nREEL_GUARD=1\n" and "OTHER_KEYS_INTACT" in o and "REEL_GUARD_LINES=1" in o)
    c, o = run_env("A=1\nexport REEL_GUARD=1\n", "Off")
    chk("ps1 Off: `export REEL_GUARD=1` прибрано", c == "A=1\n" and "REEL_GUARD_LINES=0" in o)
    chk("ps1: umask 077 + mktemp + trap для тимчасових копій .env", "umask 077" in env_script and "mktemp" in env_script and "trap " in env_script and "/tmp/reelguard" not in env_script)
else:
    chk("ps1: bash не знайдено — перевірку скрипта .env пропущено", True)


# ── 14. юніти й реєстр ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────
root = Path(__file__).parent
svc = (root / "reel-guard.service").read_text(encoding="utf-8")
tim = (root / "reel-guard.timer").read_text(encoding="utf-8")
chk("reel-guard.service: venv-python (CLAUDE.md), reel_guard.py, Nice/MemoryMax як у reel-weekly; timer щодня 12:00", "/opt/plutustoys/venv/bin/python3 /opt/plutustoys/reel_guard.py" in svc and "MemoryMax=1800M" in svc and "Nice=15" in svc
    and "OnCalendar=*-*-* 12:00:00" in tim and "Persistent=true" in tim)
chk("SYSTEM_MAP: reel-guard у реєстрі vps_units", '"reel-guard"' in (root / "SYSTEM_MAP.md").read_text(encoding="utf-8"))
ps1 = (root / "deploy" / "reel_guard_switch.ps1").read_bytes()
chk("deploy/reel_guard_switch.ps1: лише ASCII", all(b < 128 for b in ps1))

reel_batch.process, reel_batch.site_prices = real_process, real_prices
print(f"\nпровалів: {len(F)}")
sys.exit(1 if F else 0)
