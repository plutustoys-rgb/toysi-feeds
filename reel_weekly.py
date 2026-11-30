# -*- coding: utf-8 -*-
"""reel_weekly.py — щотижнева партія рілсів «сцена першою» у чергу «НА СХВАЛЕННЯ» (SMM за словами власника 21.10.2026: «автоматично щотижня збирає наступну партію; публікація лише після «ок» власника»).

Що робить (запуск на ПК власника, де сцени/шрифти/ffmpeg і де SMM робить QA; нічого не пише на VPS і нічого не публікує):
  1. Читає ЖИВІ дані: опублікований сайт (index-t.json/index-rt.json: наявність і ціна), фід наявності (meta_feed.xml з feed-data), «попит» (demand_featured_auto.json).
  2. Слоти публікації: наступні слоти вт/чт/нд після останнього запланованого рілса (not_before у теці черги) — по `--count` (за замовч. 2; тиждень = 3 слоти).
  3. Тема: за списком reel_themes.json, що НЕ повторювалась у останніх рілсах і має ≥3 придатних товари. Товари: у наявності на сайті І у фіді, є фото, не заборонені (is_forbidden + FEED_EXCLUDED + ключові слова зброї/страшного), без дублю з УСІМА раніше використаними (маніфести в теці + журнал), ціна 80–1500 ₴; пріоритет — «попит» із Search Console, далі помірна ціна; різні вироби (без однакових назв).
  4. Сцена: ротація 6 затверджених несезонних (SCENE_ROTATION; не та сама підряд; сезонні — лише у своєму вікні за ДАТОЮ ПУБЛІКАЦІЇ; браковані — ніколи).
  5. Рендер reel_build (перша карта = лише сцена, 3 товари, картка бренду) + підпис і маніфест reel_batch (ЖИВІ ціни з сайту) → <out>/<name>.{mp4,caption.txt,json} + список «НА_СХВАЛЕННЯ_<дата>.md» (гачки й підписи — ЧЕРНЕТКА за шаблоном: SMM перечитує).
Публікація = окремий явний крок власника (scp у /opt/plutustoys/reels_queue/) після «ок». Журнал: <out>/_weekly_state.json.

Запуск:  python reel_weekly.py build [--count 2] [--out теку] [--dry-run]   (dry-run: лише план і підписи, без рендера)"""
import argparse
import errno
import json
import os
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from reel_seasons import season_not_after, PUBLISH_WEEKDAYS, in_window  # noqa: E402
import reel_library  # noqa: E402  (легкий: numpy/PIL лише в функціях)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SITE = "https://plutustoys.com.ua"
FEED_URL = "https://raw.githubusercontent.com/plutustoys-rgb/toysi-feeds/feed-data/feeds/meta_feed.xml"
THEMES_FILE = os.path.join(HERE, "reel_themes.json")
DEFAULT_OUT = r"C:\Users\smach\Claude\Projects\PlutusToys_avtonomiya\reels_queue_upload"
PRICE_MIN, PRICE_MAX = 80, 1500
ITEMS_PER_REEL = 3
THEME_COOLDOWN = 3          # скільки останніх рілсів тема не повторюється
# ЗАТВЕРДЖЕНІ сцени для ротації (SMM 22.10.2026, QA кадрами за вердиктом по 14 сценах): ЧОРНИЙ СПИСОК — sunglasses, laugh, bubblegum, dustbook, flychase (дефект джерела: водяний знак/вибиті
# ключем кадри/зрізи); tailwag — після виправлення хвоста (поки не в ротації); halloween/snowflake — сезонні, лише вручну під тему/дату.
SCENE_ROTATION = ["noselick", "headshake", "icecream", "nod", "wink", "lookaround"]
SCENE_BLACKLIST = ("sunglasses", "laugh", "bubblegum", "dustbook", "flychase")
END_SCENE = "scene_noselick_RENDER_GREEN.mp4"          # кінцева сцена за замовчуванням — чиста (не sunglasses)
END_SCENE_ALT = "scene_wink_RENDER_GREEN.mp4"          # коли перша сцена — noselick
# слова, через які товар НЕ береться в рілс (зброя, імітації, страшне; доповнення до forbidden_products)
BAD_NAME_RE = re.compile(r"пістолет|пистолет|рушниц|автомат(?!ичн)|меч\b|мечі|\bніж\b|ножі|арбалет|\bлук\b|лук зі|\bграната\b|гранатомет|бомб|кинджал|катан|сокир|\bкров|\bчереп(?!ах|аш)|скелет|джейсон|чакі|вбив|монстр-?трак|страш|сигарет|вейп|алкогол|пиво|горілк|зброя|зброї|бластер|нунчак|кастет|топор|\bшабл(?!он)|\bспис\b|стріл[яь]|снайпер|військов|воєнн|\bтанк(?!ер)|зомбі|вампір|дракул|привид|демон(?!стр)|диявол|\bчорт|відьм|\bтруп|могил|кладовищ|смерт|убивц|вбивц|мафі|гангстер|squid|кальмар|перестріл|\bармі|\bгуль\b|18\+", re.I)
UNIT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(елемент\w*|ел\b|елм|шт\w*|кольор\w*|мл|г\b|см|деталей|деталі|карток|картки|кульок)", re.I)
UNIT_FIX = {"ел": "елементів", "елм": "елементів"}


def fetch_json(name):
    with urllib.request.urlopen(f"{SITE}/{name}", timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def norm_stem(name):
    """Основа назви для дедуплікації «однакових виробів» (перші 2 слова без цифр/лапок/кольору в дужках)."""
    n = re.sub(r"\(.*?\)|[«»\"'\d,.\-–/]", " ", (name or "").lower())
    w = [x for x in n.split() if len(x) > 2]
    return " ".join(w[:2])


def short_name(name, limit=26):
    """Коротка назва для гачка: без дужок/розмірів/«укр», до `limit` символів по межі слова."""
    n = re.sub(r"\(.*?\)", " ", (name or "").replace("*", " "))
    n = re.sub(r",\s*(укр|\d).*$", "", n)
    n = re.sub(r"\s+", " ", n).strip(" ,.-")
    if len(n) <= limit:
        return n
    cut = n[:limit].rsplit(" ", 1)[0]
    return cut.strip(" ,.-«»\"") or n[:limit]


def stat_for(item_name, theme):
    m = UNIT_RE.search(item_name or "")
    if m:
        num, unit = m.group(1), m.group(2).lower()
        return f"{num} {UNIT_FIX.get(unit, unit)}"
    return theme["stat_default"]


def next_slots(after, n):
    """n наступних слотів (PUBLISH_WEEKDAYS: вт/чт/нд) СТРОГО після дати `after`."""
    out, d = [], after
    while len(out) < n:
        d += timedelta(days=1)
        if d.weekday() in PUBLISH_WEEKDAYS:
            out.append(d)
    return out


def load_state(out_dir):
    p = os.path.join(out_dir, "_weekly_state.json")
    try:
        st = json.load(open(p, encoding="utf-8"))
        if isinstance(st, dict):
            st.setdefault("used_ids", [])
            st.setdefault("themes", [])
            st.setdefault("scenes", [])
            return st
    except (OSError, ValueError):
        pass
    return {"used_ids": [], "themes": [], "scenes": []}


def save_state(out_dir, st):
    p = os.path.join(out_dir, "_weekly_state.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def folder_used_ids_and_last_date(out_dir, specs_dir=None, extra=()):
    """(множина id, остання дата) з УСІХ маніфестів у теці черги (разом з підтеками: published/ тощо) і з усіх спек репо — джерело правди «що вже було/заплановано».
    Маніфест: verify[].id + not_before; спека: items[].id + publish_date. Нечитабельний файл пропускається."""
    ids, last = set(), None
    roots = [r for r in (out_dir, specs_dir if specs_dir is not None else os.path.join(HERE, "reels_specs"), *extra) if r and os.path.isdir(r)]
    for root in roots:
        for dp, _dn, fns in os.walk(root):
            for fn in fns:
                if not fn.endswith(".json") or fn.startswith("_"):
                    continue
                try:
                    m = json.load(open(os.path.join(dp, fn), encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(m, dict):
                    continue
                ids |= {str(v.get("id")) for v in m.get("verify", []) if isinstance(v, dict)}
                ids |= {str(v.get("id")) for v in m.get("items", []) if isinstance(v, dict)}
                try:
                    d = date.fromisoformat(str(m.get("not_before") or m.get("publish_date") or "")[:10])
                    last = d if last is None or d > last else last
                except ValueError:
                    pass
    return ids, last


_LICENSED_RX = None
# Додаткові марки/персонажі, яких ще нема в feed_licensed_marks.json (прогалини за аудитом 29.11 + слово SMM-власниці 30.11.2026): Baby Shark/Pinkfong, Gabby's Dollhouse,
# Bluey, BTS, Hogwarts, Cat Noir. Лише для рілсів; перелік SEO (фіди) окремо. Слово «dollhouse»/«будиночок» саме по собі НЕ входить (звичайні ляльковi будиночки).
_REEL_EXTRA_LICENSED_RX = re.compile(
    r"baby\s*shark|бебі\s*шарк|беби\s*шарк|pinkfong|пінкфонг|пинкфонг"
    r"|(?<![a-zа-яіїєґ])gabby|(?<![a-zа-яіїєґ])габ{1,2}[іи](?![a-zа-яіїєґ])"
    r"|bluey|блюі|блуі|блюи|блуи"
    r"|(?<![a-zа-яіїєґ])bts(?![a-zа-яіїєґ])|бтс"
    r"|hogwarts|гоґвортс|гогвортс|хогвартс|хогвортс"
    r"|cat\s*noir|кет\s*нуар|кіт\s*нуар",
    re.I)


def _licensed_rx():
    """Регулярка ліцензійних марок/персонажів (feed_licensed_marks.json, та сама, що гейт фідів Google/Meta/Bing). Лениво: generate_google_feed важкий. Збій → виняток (викликач fail-closed)."""
    global _LICENSED_RX
    if _LICENSED_RX is None:
        from generate_google_feed import load_licensed_marks_regex
        _LICENSED_RX = load_licensed_marks_regex()
    return _LICENSED_RX


def candidates(theme, index, feed, used, demand, excluded=frozenset(), forbidden=None):
    """Придатні товари теми: у наявності на сайті в категоріях теми, ціна в межах, у фіді (in stock + фото), не заборонені/використані, назва без «поганих» слів. -> [(score, item)] відсортовано."""
    cats = set(theme["categories"])
    name_re = re.compile(theme["name_re"], re.I) if theme.get("name_re") else None      # тема «за назвою» (newyear): будь-яка категорія, назва відповідає
    excl_re = re.compile(theme["exclude_re"], re.I) if theme.get("exclude_re") else None
    demote = set(theme.get("demote_cats", ()))
    lic_rx = None
    if theme.get("exclude_licensed", True):      # ВСІ теми без чужих марок/персонажів у назві (newyear — SMM 29.11.2026; для всіх тем — слово власника 29.11.2026 ≈20:57 «так» за прочитанням SMM; вимкнути для теми: "exclude_licensed": false)
        try:
            lic_rx = _licensed_rx()
        except Exception as e:  # noqa: BLE001  (fail-closed: без переліку тема не збирається)
            print(f"[reel_weekly] ⚠ перелік ліцензійних марок недоступний ({type(e).__name__}) — тема {theme.get('key')} пропущена (fail-closed: без переліку нові рілси не збираються)", file=sys.stderr)
            return []
    out = []
    for x in index:
        if x.get("s") != 1:
            continue
        if name_re:
            if not name_re.search(x.get("n", "")) or (cats and x.get("c") not in cats):
                continue
            if excl_re and excl_re.search(x.get("n", "")):
                continue
            if x.get("c") in theme.get("exclude_cats", ()):      # декор/гірлянди — не подарунок дитині
                continue
        elif x.get("c") not in cats:
            continue
        i = str(x["id"])
        pr = x.get("pr")
        if i in used or i in excluded or pr is None or not (PRICE_MIN <= float(pr) <= PRICE_MAX):
            continue
        f = feed.get(i)
        if not f or f.get("avail") != "in stock" or not f.get("image"):
            continue
        if BAD_NAME_RE.search(x.get("n", "")):
            continue
        if lic_rx and (lic_rx.search(x.get("n", "")) or _REEL_EXTRA_LICENSED_RX.search(x.get("n", ""))):
            continue
        if forbidden and forbidden({"id": i, "category_name": x.get("c"), "name": x.get("n")}):
            continue
        score = (x.get("c") not in demote, i in demand, 100 <= float(pr) <= 600, -abs(float(pr) - 250))      # demote_cats теми (newyear): картини/книги — у кінці, перший кадр рілса з дитячого товару
        out.append((score, x))
    out.sort(key=lambda t: (t[0], -int(t[1]["id"]) if str(t[1]["id"]).isdigit() else 0), reverse=True)
    return out


def pick_items(cands, n=ITEMS_PER_REEL):
    """n виробів: за рейтингом, без однакових основ назви (різні вироби)."""
    seen, picked = set(), []
    for _, x in cands:
        st = norm_stem(x["n"])
        if st in seen:
            continue
        seen.add(st)
        picked.append(x)
        if len(picked) == n:
            break
    return picked


def _theme_recency(key, recent):
    """-1 = тема ще не траплялась у журналі; інакше індекс її останнього використання (менше = давніше)."""
    for i in range(len(recent) - 1, -1, -1):
        if recent[i] == key:
            return i
    return -1


def pick_theme(themes, recent, index, feed, used, demand, excluded, forbidden=None, on_date=None):
    """Сезонна тема (з `window`, слот у вікні) — першою; далі тема, що ДАВНІШЕ за всіх не використовувалась (ніколи не використана — першою; рівні — у порядку списку), поза cooldown останніх THEME_COOLDOWN,
    з вікном `window` теми (якщо on_date задано — дата слота мусить у нього потрапляти) і ≥ ITEMS_PER_REEL придатних РІЗНИХ виробів.
    LRU замість «перша зі списку» (SMM 29.11.2026): інакше при 3 рілсах на тиждень перші теми списку крутяться, а кінець ніколи не доходить. -> (theme, picked items) або (None, [])."""
    banned = set(recent[-THEME_COOLDOWN:])
    def _in_season(th):      # тема з вікном, і дата слота в ньому: сезонна тема йде першою (інакше newyear стояла б за порядком списку й могла не дійти до слота)
        win = th.get("window")
        return bool(win and on_date is not None and in_window((tuple(win[0]), tuple(win[1])), on_date))
    order = sorted(range(len(themes)), key=lambda i: (0 if _in_season(themes[i]) else 1, _theme_recency(themes[i]["key"], recent), i))
    for i in order:
        th = themes[i]
        if th["key"] in banned:
            continue
        win = th.get("window")
        if win and on_date is not None and not in_window((tuple(win[0]), tuple(win[1])), on_date):
            continue
        picked = pick_items(candidates(th, index, feed, used, demand, excluded, forbidden))
        if len(picked) >= ITEMS_PER_REEL:
            return th, picked
    return None, []


def pick_scene(prev_scenes, publish_date, season_ok, names=None):
    """Наступна сцена за ротацією після останньої використаної, не та сама підряд, сезонні сюди не входять (тільки затверджені несезонні, SCENE_ROTATION)."""
    if names is None:
        names = [f"scene_{n}_RENDER_GREEN.mp4" for n in SCENE_ROTATION]
    names = [n for n in names if season_ok(n, publish_date)]
    last = prev_scenes[-1] if prev_scenes else None
    start = (names.index(last) + 1) % len(names) if last in names else 0
    for k in range(len(names)):
        c = names[(start + k) % len(names)]
        if c != last:
            return c
    return names[0]


def make_spec(theme, items, publish_date, scene, queue_name, end_choices=None):
    end = END_SCENE_ALT if scene == END_SCENE else END_SCENE
    if end_choices:      # режим бібліотеки: ендсцена — схвалена З end_mascot PNG і не та сама, що перша
        end = next((c for c in end_choices if c != scene), end_choices[0])
    its = []
    for x in items:
        sn = short_name(x["n"])
        its.append({"id": str(x["id"]), "hook": f"{theme['hook_verb']} *{sn}*", "name": short_name(x["n"], 44), "spec": [stat_for(x["n"], theme), theme["tail"]],
                    "cap_emoji": theme["emoji"], "cap_text": re.sub(r"\s+", " ", x["n"].replace("*", " ")).strip()[:90]})
    return {"queue_name": queue_name, "publish_date": publish_date.isoformat(), "out": "PlutusToys_reel_" + queue_name, "endline": theme["endline"], "first_scene": scene, "endscene": end,
            "caption": {"intro": theme["intro"], "sub": theme["sub"], "cta": theme["cta"], "hashtags": theme["hashtags"]}, "items": its}


def next_queue_name(theme_key, out_dir, extra_dirs=()):
    """Вільне ім'я <тема>_NN: перевіряє .json і .mp4 у теці виводу, її _specs/, спеках репо та в extra_dirs (черга VPS) разом із їх published/ — щоб не збігтись
    ні з рілсом у черзі, ні з уже опублікованим (publisher мовчки пропустив би його як «done»)."""
    dirs = [out_dir, os.path.join(out_dir, "_specs"), os.path.join(HERE, "reels_specs")]
    for d in extra_dirs:
        dirs += [d, os.path.join(d, "published")]
    k = 1
    while any(os.path.exists(os.path.join(d, f"{theme_key}_{k:02d}{ext}")) for d in dirs for ext in (".json", ".mp4")):
        k += 1
    return f"{theme_key}_{k:02d}"


def approval_note(out_dir, built, today):
    lines = [f"# Рілси НА СХВАЛЕННЯ — зібрано {today.isoformat()} (reel_weekly.py)", "",
             "Публікація — лише після «ок» власника: один scp mp4+caption+json у /opt/plutustoys/reels_queue/. Гачки й підписи — чернетка за шаблоном, SMM перечитує.", ""]
    for b in built:
        na = season_not_after([b.get("first_scene"), b.get("endscene")], date.fromisoformat(b["publish_date"]))
        lines += [f"## {b['queue_name']} — публікація не раніше {b['publish_date']}" + (f", не пізніше {na.isoformat()} (сезонна сцена)" if na else "") + f" (сцена {b['first_scene']}, ендсцена {b['endscene']})",
                  f"Файли: `{b['queue_name']}.mp4`, `{b['queue_name']}.caption.txt`, `{b['queue_name']}.json`", ""]
        for it in b["items"]:
            lines.append(f"- {it['id']}: гачок «{it['hook']}» · {it['name']} · {' / '.join(it['spec'])} · підпис: {it['cap_emoji']} {it['cap_text']}")
        lines.append("")
    p = os.path.join(out_dir, f"НА_СХВАЛЕННЯ_{today.isoformat()}.md")
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    return p


# ───────────────────────── режим VPS (етап 2 автозбирача, рішення власника 25.10.2026) ─────────────────────────
# «Самі рілси збирайте вже з [схваленими першими сторінками] без схвалення»: тижневий таймер добирає чергу автопублікації до ENSURE_SLOTS майбутніх слотів.
# Збірка — у staging (reels_pending/, її НЕ читає автопублікатор), у чергу файли кладуться атомарно: mp4 → caption → json ОСТАННІМ (publisher бере *.json).
# Стан (_weekly_state.json) — НЕ в черзі: publisher трактує будь-який *.json у reels_queue як маніфест.
VPS_QUEUE = "/opt/plutustoys/reels_queue"
VPS_STAGING = "/opt/plutustoys/reels_pending"
VPS_FEED = "/opt/plutustoys/feeds/meta_feed.xml"
ENSURE_SLOTS = 6            # скільки майбутніх слотів (вт/чт/нд) тримаємо заповненими: ≈2 тижні (ціни в підписах старіють; довше — частіше «застряглі» рілси)
MAX_PER_RUN = 4             # не більше рілсів за запуск (навантаження на 2 ядра VPS)
FEED_MAX_AGE_H = 36


def _alert(key, text):
    try:
        from telegram_notify import send_throttled_alert
        send_throttled_alert(key, text, cooldown_sec=24 * 60 * 60)
    except Exception as e:  # noqa: BLE001
        print(f"[reel_weekly] сигнал не надіслано: {type(e).__name__}", file=sys.stderr)


def library_rotation():
    """Ротація першої сцени лише зі СХВАЛЕНИХ власником (порядок SCENE_ROTATION, далі решта схвалених за алфавітом). Сезонні сцени (reel_seasons) сюди не входять:
    publisher не читає not_after, тож рілс із ними міг би вийти після вікна."""
    from reel_seasons import SEASONAL_SCENES
    ok = reel_library.approved_scenes()
    keys = [k for k in SCENE_ROTATION if k in ok] + sorted(k for k in ok if k not in SCENE_ROTATION)
    return [f for f in (f"scene_{k}_RENDER_GREEN.mp4" for k in keys) if f not in SEASONAL_SCENES]


def library_end_choices():
    """Ендсцени: схвалені, з end_mascot PNG; чистіші першими (як END_SCENE/END_SCENE_ALT), далі решта; без сезонних."""
    from reel_seasons import SEASONAL_SCENES
    ok = [k for k in reel_library.approved_scenes() if reel_library.end_mascot_path(k)]
    pref = [k for k in ("noselick", "wink", "nod") if k in ok]
    return [f for f in (f"scene_{k}_RENDER_GREEN.mp4" for k in pref + sorted(k for k in ok if k not in pref)) if f not in SEASONAL_SCENES]


def _queue_manifests(queue_dir):
    """[(ім'я, шлях json)] маніфестів у черзі (без published.json і службових `_*`)."""
    try:
        names = sorted(f for f in os.listdir(queue_dir) if f.endswith(".json") and f != "published.json" and not f.startswith("_"))
    except OSError:
        return []
    return [(f[:-5], os.path.join(queue_dir, f)) for f in names]


def queue_count(queue_dir):
    """Скільки рілсів чекає в черзі (маніфести *.json у теці черги без published.json та службових `_*`)."""
    return len(_queue_manifests(queue_dir))


def check_queue_item(queue_dir, name, mpath, manifest, index):
    """Перевірка ОДНОГО рілса черги так, як її зробить publisher (reel_autopublish.refresh_prices + check_item) на ТИМЧАСОВІЙ КОПІЇ підпису й маніфесту: рілс у черзі не змінюється.
    `index` = {id: {"price": float, "name": ""}} (як fetch_site_index). Повертає список проблем (порожній = publisher пропустить). Збій самої перевірки = fail-closed (проблема «перевірка не вдалась»).
    Винесено з publishable_count без зміни поведінки: той самий код тепер використовує й reel_guard (одне правило, без дубля — аудит #1926)."""
    import shutil
    import tempfile
    from pathlib import Path
    import reel_autopublish as ra
    base = Path(queue_dir) / name
    mp4, cap = base.with_suffix(".mp4"), Path(queue_dir) / f"{name}.caption.txt"
    try:
        with tempfile.TemporaryDirectory(prefix="reelchk_") as td:
            t_m, t_c = Path(td) / f"{name}.json", Path(td) / f"{name}.caption.txt"
            shutil.copyfile(mpath, t_m)
            if cap.is_file():
                shutil.copyfile(cap, t_c)
            try:
                if ra.refresh_prices(name, manifest, t_m, t_c, index):
                    manifest = json.loads(t_m.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 — як у publisher: збій автооновлення цін → далі звичайна перевірка
                pass
            return ra.check_item(name, manifest, mp4, t_c if t_c.is_file() else cap, index)
    except Exception as e:  # noqa: BLE001 — fail-closed, як publisher: перевірка не вдалась = не придатний
        return [f"перевірка не вдалась ({type(e).__name__})"]


def publishable_count(queue_dir, prices, now=None):
    """Скільки рілсів у черзі ПРОЙДЕ перевірку publisher'а. Правила НЕ дублюємо (аудит #1926: дубль розходився — підпис >2200, ціна без «грн» у підписі, неоднозначна ціна,
    не-словник у verify, ім'я файлу, not_before): викликаємо ті самі reel_autopublish.refresh_prices і check_item на ТИМЧАСОВІЙ КОПІЇ підпису й маніфесту (рілс у черзі не змінюється)
    з індексом сайту з `prices` ({id: ціна}, лише в наявності — як fetch_site_index). Порядок і умови — як у reel_autopublish.run_once: ім'я [a-z0-9_-]+, `.publishing`,
    маніфест-об'єкт, not_before (нечитабельний → притриманий; у майбутньому → оцінюємо решту так само: рілс чекає слота, а не «не придатний»), refresh_prices, check_item.
    Притримані (зник товар, неоднозначна ціна, довгий підпис, файли…) у ціль НЕ рахуємо, інакше вони назавжди займають слоти й автозбирач не добирає заміну
    (21.11.2026: dough_02 і squish_02 → публікація стояла з 10.11). Повертає (придатних, [імена притриманих])."""
    from pathlib import Path
    index = {str(i): {"price": float(p), "name": ""} for i, p in prices.items()}
    now = now or datetime.now()
    ok, held = 0, []
    for name, mpath in _queue_manifests(queue_dir):
        if not re.fullmatch(r"[a-z0-9_-]+", name) or (Path(queue_dir) / f"{name}.publishing").exists():
            held.append(name)
            continue
        try:
            manifest = json.loads(Path(mpath).read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                raise ValueError("маніфест має бути об'єктом")
            nb = manifest.get("not_before")
            if nb:
                datetime.fromisoformat(str(nb))                  # нечитабельний not_before — publisher тримає (fail-closed)
        except (OSError, ValueError):
            held.append(name)
            continue
        problems = check_queue_item(queue_dir, name, mpath, manifest, index)
        if problems:
            held.append(name)
        else:
            ok += 1
    return ok, held


def _next_slot_on_or_after(d):
    while d.weekday() not in PUBLISH_WEEKDAYS:
        d += timedelta(days=1)
    return d


def queue_last_slot(queue_dir, today, exclude=()):
    """Дата ОСТАННЬОГО фактичного слоту (вт/чт/нд), який займає черга: симуляція за not_before (publisher віддає один рілс на слот, найстаріший за mtime).
    Нові рілси продовжуються ПІСЛЯ неї (дати not_before у файлах можуть «з'їхати» відносно слотів — спеки репо тут не враховуємо). Порожня черга → None."""
    nbs = []
    for _name, path in _queue_manifests(queue_dir):
        if _name in exclude:
            continue                # притримані (publisher їх не віддасть) слотів не займають — інакше нові рілси лягають на тижні пізніше, ніж треба (аудит #1926)
        try:
            m = json.load(open(path, encoding="utf-8"))
            nbs.append(date.fromisoformat(str(m.get("not_before") or "")[:10]))
        except (OSError, ValueError, AttributeError):
            nbs.append(today)       # нечитабельний not_before = публікується при першому ж слоті
    if not nbs:
        return None
    cur = None
    for nb in sorted(nbs):
        d = max(nb, today, (cur + timedelta(days=1)) if cur else nb)
        cur = _next_slot_on_or_after(d)
    return cur


def seed_state_from_queue(st, queue_dir, theme_keys):
    """Перший запуск на VPS: стану тем нема, а в черзі вже стоять рілси з ПК. Беремо теми з імен (<тема>_NN) за порядком not_before — щоб cooldown
    не повторив тему, яка вже в черзі."""
    if st.get("themes"):
        return st
    seq = []
    for name, path in _queue_manifests(queue_dir):
        try:
            nb = str(json.load(open(path, encoding="utf-8")).get("not_before") or "")
        except (OSError, ValueError, AttributeError):
            nb = ""
        key = name.rsplit("_", 1)[0]
        if key in theme_keys:
            seq.append((nb, key))
    st["themes"] = [k for _nb, k in sorted(seq)]
    return st


def _write_atomic(path, text):
    tmp = path + ".incoming"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def evict_to_staging(queue_dir, staging_dir, name):
    """Виселення рілса з черги в staging/_evicted/ (json ПЕРШИМ: publisher одразу перестає його бачити). Винесено з refresh_queue без зміни поведінки; його ж викликає reel_guard."""
    ev = os.path.join(staging_dir, "_evicted")
    os.makedirs(ev, exist_ok=True)
    for fn in (name + ".json", name + ".caption.txt", name + ".mp4"):
        try:
            os.replace(os.path.join(queue_dir, fn), os.path.join(ev, fn))
        except OSError:
            pass


def refresh_queue(queue_dir, staging_dir, prices, alert):
    """Ціни в підписі/маніфесті фіксуються при збірці й за тижні старіють; publisher правильно НЕ публікує рілс із чужою ціною, але в авто-режимі нікому оновити
    підпис. Для рілсів, зібраних на VPS (спека лежить у staging/_specs/), перед добором звіряємо з живим сайтом: ціна змінилась → переписуємо підпис і verify
    (caption, потім json); товару нема в наявності (KeyError/СТОП build_*) → рілс виселяється в staging/_evicted/ (json першим) + сигнал, замість нього збереться новий.
    Запобіжники: рілс із `<name>.publishing` (стан публікації невідомий, чекає людини) не чіпаємо; тимчасова помилка читання файлу (OSError/ValueError) НЕ виселяє —
    лише сигнал; якщо виселення зачепило б половину й більше рілсів з VPS (≥2) — не виселяємо нічого (схоже на збій даних сайту), лише сигнал.
    Рілси не з VPS (SMM, без спеки тут) не чіпаємо: їх тримає/сигналить publisher. -> (оновлено, виселено)."""
    import reel_batch
    specs_dir = os.path.join(staging_dir, "_specs")
    refreshed, evict, unreadable = [], [], []
    updates = {}
    vps_built = 0
    for name, mpath in _queue_manifests(queue_dir):
        sp = os.path.join(specs_dir, name + ".json")
        if not os.path.isfile(sp):
            continue
        vps_built += 1
        if os.path.exists(os.path.join(queue_dir, name + ".publishing")):
            continue
        try:
            spec = json.load(open(sp, encoding="utf-8"))
            manifest = json.load(open(mpath, encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            unreadable.append(name)
            continue
        if not isinstance(spec, dict) or not isinstance(manifest, dict):      # валідний json, але не об'єкт — теж «нечитабельно», не падіння
            unreadable.append(name)
            continue
        try:
            new_manifest = reel_batch.build_manifest(spec, prices)          # KeyError: товару нема в наявності на сайті
            new_caption = reel_batch.build_caption(spec, prices)            # SystemExit: те саме / підпис задовгий
        except (KeyError, SystemExit):
            evict.append(name)
            continue
        except (TypeError, AttributeError):                                  # спека не тієї форми: не виселяємо, лише сигнал
            unreadable.append(name)
            continue
        if new_manifest.get("verify") != manifest.get("verify"):
            updates[name] = (mpath, manifest, new_manifest["verify"], new_caption)
    evicted = []
    if evict and len(evict) >= 2 and len(evict) * 2 >= vps_built:
        alert("reel_weekly_evict_mass", f"🔴 reel-weekly: виселення {len(evict)} з {vps_built} рілсів VPS ЗУПИНЕНО (схоже на збій даних сайту): " + ", ".join(evict))
    else:
        for name in evict:
            evict_to_staging(queue_dir, staging_dir, name)
            evicted.append(name)
    for name, (mpath, manifest, verify, caption) in updates.items():
        manifest["verify"] = verify
        _write_atomic(os.path.join(queue_dir, name + ".caption.txt"), caption + "\n")
        _write_atomic(mpath, json.dumps(manifest, ensure_ascii=False))
        refreshed.append(name)
    if evicted:
        alert("reel_weekly_evict", "⚠️ reel-weekly: рілси виселено з черги (товару нема в наявності на сайті): " + ", ".join(evicted) + " — збереться заміна")
    if unreadable:
        alert("reel_weekly_unreadable", "⚠️ reel-weekly: не вдалось прочитати спеку/маніфест (пропущено без змін): " + ", ".join(unreadable))
    return refreshed, evicted


def publish_to_queue(name, staging, queue):
    """staging → черга: кожен файл копіюється під тимчасовим іменем (НЕ *.json) і атомарно перейменовується; json — ОСТАННІМ, тож publisher не побачить
    маніфест без відео/підпису. Лише після успіху staging-копії видаляються. Збій посередині (диск, права) → прибираємо ВЛАСНІ часткові файли з черги
    (перед стартом перевірено, що таких імен там не було), щоб наступний запуск не впирався в «у черзі вже є»."""
    import shutil
    os.makedirs(queue, exist_ok=True)
    order = [name + ".mp4", name + ".caption.txt", name + ".json"]
    for fn in order:
        if not os.path.isfile(os.path.join(staging, fn)) or os.path.getsize(os.path.join(staging, fn)) == 0:
            raise RuntimeError(f"[reel_weekly] у staging нема/порожній {fn} — в чергу не кладу")
    for fn in order:
        if os.path.exists(os.path.join(queue, fn)):
            raise RuntimeError(f"[reel_weekly] у черзі вже є {fn} — нічого не перезаписую")
    try:
        for fn in order:
            tmp = os.path.join(queue, fn + ".incoming")
            shutil.copyfile(os.path.join(staging, fn), tmp)
            os.replace(tmp, os.path.join(queue, fn))
    except BaseException:
        for fn in reversed(order):                      # json першим: publisher одразу перестає бачити частковий рілс
            for victim in (os.path.join(queue, fn), os.path.join(queue, fn + ".incoming")):
                try:
                    os.remove(victim)
                except OSError:
                    pass
        raise
    for fn in order:
        try:
            os.remove(os.path.join(staging, fn))
        except OSError:
            pass


def _download(url, path, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "PlutusToys-reel-weekly"})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(path, "wb") as f:
        f.write(r.read())


def run_build(count, out_dir, dry_run=False, today=None, index=None, feed=None, demand=None, now_forbidden=None, feed_path=None, specs_dir=None,
              state_dir=None, scan_dirs=(), feed_file=None, on_built=None, failures=None, last_slot=None, state_seed=None, slots=None, prefer_theme=None):
    """Збирає `count` рілсів. Дані можна підмінити (тести): index/feed/demand. VPS-режим: state_dir (стан поза чергою), scan_dirs (черга — звідки беруться
    використані id і імена), last_slot (дата останнього фактичного слоту черги), state_seed(st) (засів стану), feed_file (локальний meta_feed.xml),
    on_built(spec) (кладе готовий рілс у чергу), failures (список збоїв збірки; у VPS-режимі збій одного рілса не валить партію).
    Лише для reel_guard (заміна рілса): slots — явні дати слотів замість next_slots(...) (заміна лягає на ТОЙ САМИЙ слот), prefer_theme — ключ теми, яку пробуємо першою
    (≥ ITEMS_PER_REEL придатних товарів; інакше звичайний pick_theme). Без них (за замовчуванням None) поведінка бітово як раніше."""
    import reel_build
    import reel_batch
    from forbidden_products import is_forbidden
    from generate_google_feed import FEED_EXCLUDED_PRODUCT_IDS
    vps = on_built is not None or failures is not None
    today = today or date.today()
    os.makedirs(out_dir, exist_ok=True)
    if index is None:
        index = []
        for name in ("index-t.json", "index-rt.json"):
            try:
                index += fetch_json(name)
            except Exception as e:  # noqa: BLE001
                print(f"[reel_weekly] ⚠ {name}: {type(e).__name__}", file=sys.stderr)
    if len([x for x in index if x.get("s") == 1]) < 1000:
        sys.exit("[reel_weekly] СТОП: опублікований каталог сайту недоступний/малий — партію не збираємо")
    if feed is None:
        if feed_file and os.path.isfile(feed_file):
            feed_path = feed_file
        else:
            import tempfile
            tmpd = tempfile.mkdtemp()
            feed_path = os.path.join(tmpd, "meta_feed.xml")
            _download(FEED_URL, feed_path)
        feed = reel_build.live_feed(feed_path)
    if demand is None:
        try:
            demand = set(str(i) for i in fetch_json("demand_featured_auto.json").get("ids", []))
        except Exception:  # noqa: BLE001
            demand = set()
    lib = reel_library.library_dir() is not None
    st = load_state(state_dir or out_dir)
    themes = json.load(open(THEMES_FILE, encoding="utf-8"))["themes"]
    if state_seed:
        st = state_seed(st, {t["key"] for t in themes})
    folder_ids, last_date = folder_used_ids_and_last_date(out_dir, specs_dir, extra=tuple(scan_dirs))
    used = set(st["used_ids"]) | folder_ids
    base = last_slot or last_date
    slots = list(slots) if slots else next_slots(max(today, base) if base else today, count)
    prices = None if dry_run else reel_batch.site_prices()
    built = []
    bad_ids = set()             # товари з невдалої збірки: у цьому запуску їх більше не беремо
    for sd in slots:
        excl = set(FEED_EXCLUDED_PRODUCT_IDS) | bad_ids
        th, items = None, []
        if prefer_theme:      # заміна рілса (reel_guard): та сама тема, якщо в ній ще є ≥ ITEMS_PER_REEL придатних різних товарів
            th0 = next((t for t in themes if t["key"] == prefer_theme), None)
            if th0 and th0.get("window") and not in_window((tuple(th0["window"][0]), tuple(th0["window"][1])), sd):
                th0 = None      # тема з вікном (newyear): заміна на слот поза вікном — звичайний pick_theme
            if th0:
                pk = pick_items(candidates(th0, index, feed, used, demand, excl, now_forbidden or is_forbidden))
                if len(pk) >= ITEMS_PER_REEL:
                    th, items = th0, pk
        if not th:
            th, items = pick_theme(themes, st["themes"], index, feed, used, demand, excl, now_forbidden or is_forbidden, on_date=sd)
        if not th:
            print(f"[reel_weekly] ⚠ для слоту {sd} немає теми з ≥{ITEMS_PER_REEL} придатними товарами — пропускаю", file=sys.stderr)
            if failures is not None:
                failures.append(f"слот {sd}: нема теми з ≥{ITEMS_PER_REEL} придатними товарами")
            continue
        scene = pick_scene(st["scenes"], sd, reel_build.scene_season_ok, names=library_rotation() if lib else None)
        spec = make_spec(th, items, sd, scene, next_queue_name(th["key"], out_dir, extra_dirs=tuple(scan_dirs)), end_choices=library_end_choices() if lib else None)
        if dry_run:
            print(f"[reel_weekly] ПЛАН {spec['queue_name']} на {sd}: {th['key']} · сцена {scene} · " + ", ".join(i["id"] for i in spec["items"]))
        else:
            # спека — у теці виводу (_specs/), НЕ в репо: щотижневі спеки не засмічують git; id з неї враховує folder_used_ids_and_last_date
            sp_dir = os.path.join(out_dir, "_specs")
            os.makedirs(sp_dir, exist_ok=True)
            sp_path = os.path.join(sp_dir, spec["queue_name"] + ".json")
            with open(sp_path, "w", encoding="utf-8", newline="\n") as f:
                json.dump(spec, f, ensure_ascii=False, indent=2)
                f.write("\n")
            try:
                reel_batch.process(sp_path, out_dir, feed_path or os.path.join(HERE, "feeds", "meta_feed.xml"), prices, render=True)
                if on_built:
                    on_built(spec)
            except (Exception, SystemExit) as e:      # СТОП збірки (товар зник, підпис задовгий, сцена/бібліотека) не валить усю VPS-партію; ручний потік — як раніше
                if not vps or isinstance(e, MemoryError):      # OOM-каскад не продовжуємо: наступний рілс так само впаде
                    raise
                msg = f"{spec['queue_name']}: {type(e).__name__}: {e}"
                print(f"[reel_weekly] ⚠ збірка не вдалась — {msg}", file=sys.stderr)
                if failures is not None:
                    failures.append(msg)
                bad_ids |= {i["id"] for i in spec["items"]}
                for fn in (spec["queue_name"] + ".mp4", spec["queue_name"] + ".caption.txt", spec["queue_name"] + ".json"):
                    try:
                        os.remove(os.path.join(out_dir, fn))      # недоплетене в staging не лишаємо (у чергу воно не потрапило)
                    except OSError:
                        pass
                try:
                    os.remove(sp_path)                             # спека невдалого рілса не має «займати» id/дату
                except OSError:
                    pass
                continue
        used |= {i["id"] for i in spec["items"]}
        st["used_ids"] = sorted(used)
        if not (prefer_theme and th["key"] == prefer_theme):      # заміна тієї ж теми: вона вже в журналі тем, дубль стиснув би вікно cooldown
            st["themes"].append(th["key"])
        st["scenes"].append(scene)
        built.append(spec)
        if not dry_run:
            save_state(state_dir or out_dir, st)          # після КОЖНОГО рілса: збій на наступному не губить уже зібрані (інакше повторний запуск знову візьме ті самі id)
    if built and not dry_run and on_built is None:
        print("[reel_weekly] список на схвалення:", approval_note(out_dir, built, today))
    return built


def build_lock_path(staging_dir):
    """Спільний замок збірки рілсів (reel_weekly і reel_guard): файл ПОРУЧ із текою staging (не в ній і не в черзі), на VPS — /opt/plutustoys/reel_build.lock (у .gitignore)."""
    return os.path.join(os.path.dirname(os.path.abspath(staging_dir)), "reel_build.lock")


class BuildLockError(OSError):
    """Файл замка збірки не відкривається / замок не береться НЕ через те, що він зайнятий (права, диск, це тека…)."""


_LOCK_BUSY_ERRNOS = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK, getattr(errno, "EDEADLOCK", errno.EDEADLK)}


def acquire_build_lock(staging_dir):
    """Неблокуюче беремо міжпроцесний замок збірки (flock на Linux/VPS, msvcrt на Windows). Замок знімається сам, коли процес помирає (kill/OOM), тож «осиротілого» замка нема.
    -> дескриптор (тримати до release_build_lock) або None, якщо збірку вже веде інший процес (reel-weekly чи reel-guard: обидва рендерять ffmpeg на 2 ядрах).
    Збій, що НЕ означає «зайнято» (PermissionError/тека/диск), → BuildLockError: викликач вирішує сам (weekly сигналить і працює як до введення замка, guard нічого не змінює)."""
    path = build_lock_path(staging_dir)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fh = open(path, "a+")
    except OSError as e:
        raise BuildLockError(f"замок збірки {path} не відкривається: {type(e).__name__}") from e
    try:
        try:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        return fh
    except OSError as e:
        fh.close()
        if isinstance(e, BlockingIOError) or e.errno in _LOCK_BUSY_ERRNOS:
            return None
        raise BuildLockError(f"замок збірки {path} не береться: {type(e).__name__}") from e


def release_build_lock(fh):
    if fh is None:
        return
    try:
        try:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_UN)
        except ImportError:
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    finally:
        fh.close()


def run_vps(ensure_slots=ENSURE_SLOTS, queue_dir=VPS_QUEUE, staging_dir=VPS_STAGING, today=None, dry_run=False, feed_file=None, alert=None, prices=None, **kw):
    """Тижневий автозбирач на VPS без людського схвалення (лише схвалені власником перші сцени). Добирає чергу до `ensure_slots` майбутніх слотів.
    Бібліотеки нема на VPS → тихо нічого не робить (exit 0): автозбір вмикається самою заливкою бібліотеки. Пошкоджена бібліотека → СТОП + сигнал."""
    alert = alert or _alert
    today = today or date.today()
    if not reel_library.library_dir() or not os.path.isdir(str(reel_library.library_dir())):
        print("[reel_weekly] бібліотеку схвалених сцен не залито (PLUTUS_SCENE_LIBRARY або /opt/plutustoys/plutus_scene_library) — авто-збірка не працює; нічого не роблю")
        return []
    try:
        reel_library.check_integrity(require=True)
        if not library_rotation() or not library_end_choices():
            raise RuntimeError("[reel_library] у бібліотеці нема схвалених несезонних сцен (з end_mascot PNG для ендкартки)")
    except RuntimeError as e:
        alert("reel_weekly_lib", f"🔴 reel-weekly: {e}")
        sys.exit(f"[reel_weekly] СТОП: {e}")
    lock = None
    if not dry_run:       # dry-run нічого не пише й не рендерить: замок не беремо і «зайнято» не сигналимо
        try:
            lock = acquire_build_lock(staging_dir)
            if lock is None:      # reel_guard (заміна рілса) зараз рендерить: не змагаємось за 2 ядра VPS і чергу. Повтору нема: наступний запуск — через тиждень (нд), запас черги ≈2 тижні (ENSURE_SLOTS=4), а порожній слот видно health_check (🟠)
                print("[reel_weekly] збірку веде інший процес (reel_guard тримає замок reel_build.lock) — цього запуску нічого не збираю")
                alert("reel_weekly_busy", "⚠️ reel-weekly: добір черги пропущено — замок збірки зайнятий (reel_guard збирає заміну); наступний запуск — наступної неділі (запас черги ≈2 тижні)")
                return []
        except BuildLockError as e:     # замок недоступний (права/диск): не вбиваємо автозбір — працюємо як до введення замка, але з сигналом
            print(f"[reel_weekly] ⚠ {e} — збираю без замка", file=sys.stderr)
            alert("reel_weekly_lock_error", f"⚠️ reel-weekly: замок збірки недоступний ({e}) — добір іде БЕЗ замка (можливий збіг із reel_guard); перевірити права на reel_build.lock")
    try:
        if prices is None and not dry_run:
            import reel_batch
            prices = reel_batch.site_prices()
        held = []
        if prices is not None and len(prices) >= 1000:
            refresh_queue(queue_dir, staging_dir, prices, alert)
            have, held = publishable_count(queue_dir, prices)      # притримані (товар зник) не займають слоти: інакше заміни не буде (21.11.2026)
        else:
            have = queue_count(queue_dir)                          # ціни сайту неповні — як раніше (не вгадуємо, що придатне)
        need = min(MAX_PER_RUN, ensure_slots - have)
        print(f"[reel_weekly] у черзі {have} рілсів{' придатних до публікації (з ' + str(queue_count(queue_dir)) + ' у черзі)' if held else ''}, ціль {ensure_slots}, добираю {max(0, need)}")
        if held:
            alert("reel_weekly_held", "⚠️ reel-weekly: у черзі рілси, які publisher не пропустить (перевірка check_item: зник товар, неоднозначна ціна, підпис, файли, .publishing…): " + ", ".join(held)
                  + " — вони не рахуються в ціль, заміна добирається; ручні рілси автозбирач не виселяє (SMM: замінити товар у підписі/маніфесті або прибрати)")
        if need <= 0:
            return []
        if feed_file is None and os.path.isfile(VPS_FEED) and (datetime.now().timestamp() - os.path.getmtime(VPS_FEED)) / 3600 <= FEED_MAX_AGE_H:
            feed_file = VPS_FEED
        failures = []
        kw.setdefault("specs_dir", "")        # спеки репо (reels_specs) на VPS не враховуємо: їхні дати застарівають відносно черги
        built = run_build(need, staging_dir, dry_run=dry_run, today=today, state_dir=staging_dir, scan_dirs=(queue_dir,), feed_file=feed_file,
                          last_slot=queue_last_slot(queue_dir, today, exclude=held),
                          state_seed=lambda st, keys: seed_state_from_queue(st, queue_dir, keys),
                          on_built=None if dry_run else (lambda spec: publish_to_queue(spec["queue_name"], staging_dir, queue_dir)), failures=failures, **kw)
        if failures and not dry_run:
            alert("reel_weekly_fail", "⚠️ reel-weekly: частина рілсів не зібрана — " + "; ".join(failures)[:600])
        if built and not dry_run:
            print("[reel_weekly] у чергу додано: " + ", ".join(b["queue_name"] for b in built) + " (публікація — автоматично за слотами вт/чт/нд)")
        return built
    except (Exception, SystemExit) as e:
        alert("reel_weekly_crash", f"🔴 reel-weekly: збій авто-збірки — {type(e).__name__}: {str(e)[:300]}")
        raise
    finally:
        release_build_lock(lock)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build"])
    ap.add_argument("--count", type=int, default=2)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--vps", action="store_true", help="автозбирач на VPS: лише схвалені сцени бібліотеки, без людського схвалення, добирає чергу reels_queue")
    ap.add_argument("--ensure-slots", type=int, default=ENSURE_SLOTS)
    ap.add_argument("--queue-dir", default=VPS_QUEUE)
    ap.add_argument("--staging-dir", default=VPS_STAGING)
    a = ap.parse_args(argv)
    if a.vps:
        run_vps(a.ensure_slots, a.queue_dir, a.staging_dir, dry_run=a.dry_run)
    else:
        run_build(a.count, a.out, dry_run=a.dry_run)


if __name__ == "__main__":
    main()
