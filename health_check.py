# -*- coding: utf-8 -*-
"""health_check.py — перевірка стану всієї системи сесією «Код» (рішення власника 01.11.2026).

ВЛАСНИК: «у Telegram нічого окрім замовлень — і це добре; мені не треба контролювати збої: усі збої на себе, контроль VPS теж на себе;
при пробудженні перше — перевірка стану; якщо без мене не виправити — доклад і що робити».

ЩО РОБИТЬ (лише читає; не змінює ні VPS, ні кабінети, ні фіди):
  1. VPS — знімок vps_health.json із приватної гілки ops-health (його публікує VPS щогодини, vps_health.py / publish_vps_health_private.sh):
     failed-сервіси, зупинені таймери, диск, чи доїхав master, збої/попередження з журналу алертів VPS. Знімок застарілий >3 год = «VPS мовчить».
  2. Опубліковані артефакти (публічний feed-data/feeds/feed_meta.json): фіди не старіші за прогін + запас; кількість позицій не нуль.
  3. Локальні Windows-задачі PlutusToys_*: помилка останнього запуску (вимкнені — окремо, інформаційно).
  4. Локальний журнал алертів reports/telegram_alerts.md (скрейпери, десктопні автоматики): збої за останню добу.
  5. Критичний календар (critical_status.json у спільній теці): прострочені/критичні пункти.

ВИХІД: стислий звіт (`--brief`), нові проблеми дописуються у EXECUTOR_CHANNEL.md угорі (`--post`, `## [Автомат → Код] Стан системи …`) один раз:
стан (.local_secrets/health_check_state.json) пам'ятає відкриті проблеми, повторно не пише; зникла проблема → «знято».
Код виходу: 0 — чисто, 1 — є попередження, 2 — є критичне.

ПРОТОКОЛ ПРОБУДЖЕННЯ (CLAUDE.md): перше — `python health_check.py --brief --post`. Що можна виправити самій (код, PR з аудитом, локальні задачі) — виправити.
Що без власника не виправити (вхід у кабінет, запис на VPS) — один доклад власнику: що зламано, чому, яка саме дія.
Сам скрипт НЕ мовчить про власні збої: кожна перевірка в try — збій перевірки стає проблемою `check:<ім'я>`.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from reel_seasons import PUBLISH_WEEKDAYS  # noqa: E402  (дні слотів рілсів — єдине джерело, легкий модуль)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO = Path(__file__).resolve().parent
SHARED = Path(os.environ.get("PLUTUS_SHARED_DIR") or r"C:\Users\smach\Claude\Projects\PlutusToys_avtonomiya")
EXEC_CHANNEL = Path(os.environ.get("HEALTH_CHANNEL_FILE") or SHARED / "EXECUTOR_CHANNEL.md")
STATE_FILE = Path(os.environ.get("HEALTH_STATE_FILE") or REPO / ".local_secrets" / "health_check_state.json")
LAST_BRIEF_FILE = Path(os.environ.get("HEALTH_LAST_BRIEF_FILE") or REPO / ".local_secrets" / "health_check_last.json")
# Хук SessionStart має бюджет 15 с (session-start.sh: `timeout 15`), тож у хуку: спершу кеш звіту (його щогодини оновлює задача), потім «швидка» перевірка з короткими таймаутами.
FAST = os.environ.get("HEALTH_FAST") == "1"
T_NET = 5 if FAST else 45          # мережеві виклики (git fetch, HTTP)
T_PS = 8 if FAST else 60           # PowerShell Get-ScheduledTask
_GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}   # не зависати на запиті пароля, якщо токен у ремоуті не спрацював
PRIVATE_CLONE = Path(os.environ.get("HEALTH_PRIVATE_CLONE") or REPO / ".kodv_ledger_private")
FEED_META_URL = "https://raw.githubusercontent.com/plutustoys-rgb/toysi-feeds/feed-data/feeds/feed_meta.json"
EVA_FEED_URL = "https://raw.githubusercontent.com/plutustoys-rgb/toysi-feeds/feed-data/feeds/eva_feed.xml"
ALERT_WINDOW_HOURS = 26
# Пороги — з ВИМІРЯНИХ каденцій (SYSTEM_MAP.md): знімок VPS — щогодини (+запас на дві пропущені публікації); feed-pipeline стартує кожні 6 год
# і триває 3 год 11 хв – 4 год 30 хв (запас +1,5 год); eva_feed — щогодини (:30).
VPS_SNAPSHOT_MAX_AGE_H = 3
FEED_MAX_AGE_H = 12
EVA_FEED_MAX_AGE_H = 3
VPS_CODE_BEHIND_MIN = 45         # vps-code-sync підтягує master ~15 хв → три цикли
DISK_FULL_PCT = 95
EVA_SESSION_WARN_DAYS = 3        # як lead_days події eva_session у critical_events.json
SELF_TASK = "PlutusToys_HealthCheck"
SELF_OK_RC = (10, 11)             # власні коди виходу main(): 10 = знайшла warn, 11 = знайшла crit. НЕ 1/2: їх дає сам Python (необроблений виняток = 1, argparse/«can't open file» = 2) — інакше падіння сторожа лишилось би непомітним (аудит #1105)
OK_TASK_RESULTS = {0, 267008, 267009, 267011, 2147946720}   # 0 успіх; 0x41300 готова; 0x41301 виконується; 0x41303 ще не запускалась; 0x800710E0 планувальник ПРОПУСТИВ повторний запуск (IgnoreNew, процес ще живий: так сторож PlutusToys_PanelAutostart «стукає» щоп'ять хв) — не збій
SEV_ORDER = {"crit": 0, "warn": 1, "info": 2}
SEV_ICON = {"crit": "🔴", "warn": "🟠", "info": "ℹ️"}
FEED_KEYS = ("google_merchant_feed.xml", "meta_feed.xml", "bing_feed.xml", "prom_feed_top.xml", "epicentr_feed.xml", "epicentr_feed_update.xml")

KEEPALIVE_HINT = ("сесія кабінету протухла: потрібен ручний вхід власника в кабінет (скрейпер сам не логіниться); "
                  "після входу задача сама відновиться")


def issue(iid, sev, title, detail="", hint="", owner=False):
    return {"id": iid, "sev": sev, "title": title, "detail": detail, "hint": hint, "owner": owner}


def _hash(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:10]


def _age_h(iso: str, now: datetime):
    """Вік у годинах для ISO-часу; без таймзони — локальний час цієї машини (VPS і десктоп обидва в Києві). None, якщо не розібрати."""
    try:
        t = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None
    if t.tzinfo is None:
        t = t.astimezone()
    return (now - t).total_seconds() / 3600


def _to_dt(iso, default):
    try:
        t = datetime.fromisoformat(iso)
        return t if t.tzinfo else t.astimezone()
    except (TypeError, ValueError):
        return default


def headline(text: str) -> str:
    """Перший змістовний рядок алерта, цифри згорнуті — щоб «так само, але з іншим числом» був одним ключем."""
    for ln in (text or "").splitlines():
        ln = ln.strip()
        if ln:
            return re.sub(r"\d+", "N", ln)[:110]
    return ""


def group_alerts(alerts, prefix, now, source_label=""):
    """alerts: [{at, source, category, text}] → проблеми за ключем (джерело, заголовок). error → warn, решта → info; «✅ …» (відновлення) пропускаємо."""
    groups = {}
    for a in alerts:
        t = (a.get("text") or "").lstrip()
        if not t or t.startswith("✅") or t.startswith("🛒"):
            continue
        key = (a.get("source", "?"), headline(t))
        g = groups.setdefault(key, {"n": 0, "last": "", "cat": a.get("category"), "text": t})
        g["n"] += 1
        if a.get("at", "") >= g["last"]:
            g["last"], g["text"] = a.get("at", ""), t
        if a.get("category") == "error":
            g["cat"] = "error"
    out = []
    try:
        from telegram_notify import _redact   # у канал/звіт іде перший рядок алерта — теж після редакції секретів
    except Exception:  # noqa: BLE001
        def _redact(x):
            return "[текст приховано: редакція секретів недоступна]"
    for (src, head), g in groups.items():
        first = _redact(g["text"].splitlines()[0])[:160] if g["text"] else head
        out.append(issue(f"{prefix}:alert:{_hash(src + '|' + head)}", "warn" if g["cat"] == "error" else "info",
                         f"{source_label}{src}: {first}", f"{g['n']}× за добу, остання {g['last']}",
                         "розібрати причину за текстом алерта; якщо це відома тимчасова ситуація — вона зникне з вікна доби сама"))
    return out


# ---------- джерела даних (підміняються в тестах) ----------

def fetch_vps_snapshot(clone: Path = PRIVATE_CLONE):
    """→ (dict|None, помилка|None). УВАГА: stderr git НЕ виводимо — у ньому може бути URL ремоуту з токеном."""
    if not (clone / ".git").exists():
        return None, "нема локального клону приватного репо (.kodv_ledger_private)"
    try:
        r = subprocess.run(["git", "-C", str(clone), "fetch", "-q", "origin", "ops-health"], capture_output=True, text=True, timeout=T_NET, errors="replace", env=_GIT_ENV)
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"fetch не виконано ({type(e).__name__})"
    if r.returncode != 0:
        if "find remote ref" in (r.stderr or "").lower():
            return None, "гілка ops-health ще не створена: VPS не опублікував жодного знімка"
        return None, f"fetch не вдався (код {r.returncode})"
    try:
        s = subprocess.run(["git", "-C", str(clone), "show", "origin/ops-health:vps_health.json"], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
        return json.loads(s.stdout), None
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return None, f"знімок не прочитано ({type(e).__name__})"


def fetch_master():
    """→ (sha, iso-час коміту) tip origin/master цього репо."""
    subprocess.run(["git", "-C", str(REPO), "fetch", "-q", "origin", "master"], capture_output=True, timeout=T_NET, env=_GIT_ENV)
    sha = subprocess.run(["git", "-C", str(REPO), "rev-parse", "origin/master"], capture_output=True, text=True, timeout=15).stdout.strip()
    ts = subprocess.run(["git", "-C", str(REPO), "log", "-1", "--format=%cI", "origin/master"], capture_output=True, text=True, timeout=15).stdout.strip()
    return sha, ts


def fetch_feed_meta():
    req = urllib.request.Request(FEED_META_URL, headers={"User-Agent": "plutustoys-health-check"})
    return json.loads(urllib.request.urlopen(req, timeout=T_NET).read().decode("utf-8"))


def fetch_eva_feed_date():
    """Свіжість погодинного EVA-фіда — з `<yml_catalog date="…">` на початку самого файлу (час VPS = Київ). feed_meta.json оновлюється лише
    раз на 6 год (feed-pipeline), погодинний publish_eva_feed_vps.sh його не чіпає — по ньому «EVA застарів» було б хибним (аудит #1068 B3)."""
    req = urllib.request.Request(EVA_FEED_URL, headers={"User-Agent": "plutustoys-health-check"})
    head = urllib.request.urlopen(req, timeout=T_NET).read(3000).decode("utf-8", errors="replace")
    m = re.search(r'yml_catalog date="([^"]+)"', head)
    return m.group(1) if m else None


def fetch_tasks():
    ps = ("Get-ScheduledTask -TaskName 'PlutusToys_*' | ForEach-Object { $i = $_ | Get-ScheduledTaskInfo; "
          "[pscustomobject]@{n=$_.TaskName; s=[string]$_.State; r=[int64]$i.LastTaskResult} } | ConvertTo-Json -Compress")
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True, timeout=T_PS, errors="replace").stdout.strip()
    data = json.loads(out) if out else []
    return [data] if isinstance(data, dict) else data


def read_local_alerts(now: datetime, path: Path = None):
    sys.path.insert(0, str(REPO))
    from telegram_digest import parse_log
    cut = now.replace(tzinfo=None) - timedelta(hours=ALERT_WINDOW_HOURS)
    res = []
    for e in parse_log(path or REPO / "reports" / "telegram_alerts.md"):
        if e["dt"] is not None and e["dt"] >= cut and e["category"] in ("error", "warning", "money"):
            res.append({"at": e["dt"].isoformat(timespec="seconds"), "source": e["source"], "category": e["category"], "text": e["text"]})
    return res


def read_critical(path: Path = None):
    return json.loads((path or SHARED / "reports" / "critical_status.json").read_text(encoding="utf-8"))


class Ctx:
    """Пакет джерел; тести підставляють свої функції."""
    def __init__(self, now=None, **over):
        self.now = now or datetime.now(timezone.utc).astimezone()
        self.vps_snapshot, self.master, self.feed_meta, self.eva_date = fetch_vps_snapshot, fetch_master, fetch_feed_meta, fetch_eva_feed_date
        self.tasks, self.local_alerts, self.critical = fetch_tasks, (lambda: read_local_alerts(self.now)), read_critical
        self.seo_metrics = read_seo_metrics_state
        for k, v in over.items():
            setattr(self, k, v)


# ---------- перевірки ----------

REEL_SLOT_WINDOW_H = 48          # слот вт/чт/нд 18:30 (reel-autopublish.timer): без придатного рілса за 48 год до нього → 🟠 (23.11.2026: слоти 13.11/17.11/20.11 стояли непомітно)
REEL_GUARD_MAX_AGE_H = 36        # reel-guard.timer щодня ≈12:00; стан старший за 36 год = сторож не відпрацював
_REEL_HOLD_RE = re.compile(r"^⚠️ Reel (\S+) НЕ опубліковано")      # текст reel_autopublish.run_once; категорія warning → у group_alerts лише ℹ️ (не друкується) — підіймаємо до 🟠


_NP_RET_RE = re.compile(r"^⚠️ (Повернення НП не доїхало|Відмова без зворотного документа): (\S+)")   # тексти np_returns_watch; при TELEGRAM_ORDERS_ONLY=1 вони лише в журнал (telegram_digest класифікує їх як money/info, не друкується) → підіймаємо до 🟠
NP_RETURN_ALERT_WINDOW_H = 72


def check_np_return_alerts(snap, now: datetime):
    """Алерти контролю зворотних посилок НП (np_returns_watch, 13.12.2026) з журналу алертів VPS → 🟠 (категорія warning у group_alerts лише ℹ️ і не друкується). Остання за часом на (вид, замовлення), у вікні NP_RETURN_ALERT_WINDOW_H."""
    seen = {}
    for a in snap.get("alerts") or []:
        if not isinstance(a, dict):
            continue
        txt = (a.get("text") or "").lstrip()
        m = _NP_RET_RE.match(txt)
        if not m:
            continue
        age = _age_h(a.get("at"), now)
        if age is None or age > NP_RETURN_ALERT_WINDOW_H:
            continue
        key = (m.group(1), m.group(2))
        if a.get("at", "") >= seen.get(key, ("", ""))[0]:
            seen[key] = (a.get("at", ""), txt.splitlines()[0][:220])
    return [issue(f"vps:np_return:{k[1]}:{'stuck' if 'доїхало' in k[0] else 'nodoc'}", "warn", first, f"журнал VPS {at}",
                  "відмова НП без зворотного документа або зворотна посилка не доїхала до постачальника: створити/перевірити повернення в кабінеті НП (дропшип, товар у постачальника)")
            for key, (at, first) in sorted(seen.items()) for k in [key]]


def next_reel_slot(now: datetime):
    """Найближчий (строго після now) слот автопублікації: вт/чт/нд 18:30 у поясі `now`."""
    for d in range(0, 9):
        c = (now + timedelta(days=d)).replace(hour=18, minute=30, second=0, microsecond=0)
        if c > now and c.weekday() in PUBLISH_WEEKDAYS:
            return c
    return None


def check_reels(snap, now: datetime):
    """Рілси за знімком VPS (vps_health.collect_reels): (а) найближчий слот без придатного рілса в черзі за 48 год; (б) рілси, які утримав reel_guard (причини, скільки днів); (в) «Reel … НЕ опубліковано»
    з журналу алертів VPS — як 🟠, а не ℹ️; (г) reel-guard.timer увімкнено і вже спрацьовував (>2 год тому), а стан сторожа старший за 36 год або відсутній (до першого запуску — мовчить). Знімок без секції `reels` (VPS на старому коді) → нічого."""
    r = snap.get("reels")
    if not isinstance(r, dict) or not r.get("queue_present"):
        return []
    out = []
    slot = next_reel_slot(now)
    guard = r.get("guard") if isinstance(r.get("guard"), dict) else None
    g_age = _age_h(guard.get("at"), now) if guard else None
    g_fresh = g_age is not None and g_age <= REEL_GUARD_MAX_AGE_H
    held = guard.get("held") if g_fresh and isinstance(guard.get("held"), dict) else {}
    queue = [q for q in (r.get("queue") or []) if isinstance(q, dict)]
    cands = []
    for q in queue:
        if not (q.get("readable") and q.get("name_ok") and q.get("has_mp4") and q.get("has_caption")) or q.get("publishing") or q.get("name") in held:
            continue
        nb = q.get("not_before")
        if nb:
            nbdt = _to_dt(nb, None)
            if nbdt is None or (slot and nbdt > slot):
                continue            # нечитабельний not_before publisher тримає; майбутній — ще не для цього слота
        cands.append(q.get("name"))
    if slot and (slot - now).total_seconds() / 3600 <= REEL_SLOT_WINDOW_H and not cands:
        out.append(issue(f"vps:reel_slot:{slot:%Y-%m-%d}", "warn", f"Рілси: на слот {slot:%d.%m} 18:30 нема придатного рілса в черзі (у черзі {len(queue)}, утримано сторожем {len(held)})",
                         f"остання публікація {r.get('last_published_at') or 'невідомо'}; стан сторожа: {'свіжий ' + str(guard.get('at')) if g_fresh else 'нема/застарів'}",
                         "reels_queue порожня або всі рілси утримані: причини — у `reels_pending/_guard_state.json` (утримані) і reports/reel_guard_log.jsonl; добір робить reel-weekly (нд 03:40), заміну товару — reel_guard при REEL_GUARD=1; ручні рілси — SMM"))
    for name, h in sorted(held.items()):
        days = (_age_h(h.get("first_seen"), now) or 0) / 24 if isinstance(h, dict) else 0
        probs = "; ".join(h.get("problems") or [])[:200] if isinstance(h, dict) else ""
        kind = "ручний (SMM)" if isinstance(h, dict) and h.get("manual") else "збирач"
        out.append(issue(f"vps:reel_held:{name}", "warn", f"Рілс {name} утримано {days:.0f} дн ({kind}): {probs}", "",
                         "publisher його не опублікує; збирач — reel_guard збере заміну при REEL_GUARD=1; ручний — замінити товар у підписі/маніфесті або прибрати (SMM)"))
    seen = {}
    for a in snap.get("alerts") or []:
        m = _REEL_HOLD_RE.match((a.get("text") or "").lstrip()) if isinstance(a, dict) else None
        if m and m.group(1) not in held and a.get("at", "") >= seen.get(m.group(1), ("", ""))[0]:
            seen[m.group(1)] = (a.get("at", ""), (a.get("text") or "").lstrip().splitlines()[0][:200])
    for name, (at, first) in sorted(seen.items()):
        out.append(issue(f"vps:reel_hold_alert:{name}", "warn", f"Рілс {name} не опубліковано (журнал VPS {at}): {first}", "", "reel_autopublish утримав рілс; без reel_guard це видно лише в журналі алертів VPS"))
    timers = ((snap.get("units") or {}).get("timers") or {})
    tm = timers.get("reel-guard.timer") or {}
    since_trigger = _age_h(tm.get("last_trigger_utc"), now) if tm.get("last_trigger_utc") else None
    # не раніше, ніж таймер СПРАЦЮВАВ хоча б раз і минуло >2 год (час на запуск): одразу після деплою таймер уже enabled, а перший запуск (12:00) ще не був — стану нема, і це не збій
    if tm.get("enabled") == "enabled" and not g_fresh and since_trigger is not None and since_trigger > 2:
        out.append(issue("vps:reel_guard_stale", "warn", f"reel-guard: стан сторожа {'відсутній' if g_age is None else f'старший за {REEL_GUARD_MAX_AGE_H} год ({g_age:.0f} год)'} при увімкненому таймері", "",
                         "reel-guard.service мав відпрацювати щодня ≈12:00: журнал юніта — read-only витяг від власника"))
    return out


def check_vps(ctx):
    snap, err = ctx.vps_snapshot()
    ctx.last_snapshot = snap      # для write_site_build_warnings (без другого git fetch)
    if snap is None:
        return [issue("vps:no_snapshot", "warn", f"Знімок VPS недоступний: {err}", "",
                      "знімок з'являється після мержу PR health-монітора (VPS підтягне код ~15 хв) і першого погодинного EVA-циклу (:30); "
                      "якщо давно — перевірити publish_vps_health_private.sh і deploy-ключ приватного репо")]
    out = []
    age = _age_h(snap.get("generated_at"), ctx.now)
    if age is None or age > VPS_SNAPSHOT_MAX_AGE_H:
        out.append(issue("vps:stale", "crit", f"VPS мовчить: знімок застарів ({'невідомо' if age is None else f'{age:.1f} год'})",
                         f"останній знімок {snap.get('generated_at')}",
                         "публікує його eva-feed щогодини: або зупинився eva-feed/таймер, або не працює публікація (ключ/мережа), або VPS недоступний; "
                         "на VPS мені писати не можна — потрібен власник (read-only: journalctl -u eva-feed)", owner=True))
        return out    # решта знімка вже не «зараз»
    if snap.get("errors"):
        out.append(issue("vps:snapshot_errors", "warn", "Знімок VPS зібрано з помилками: " + "; ".join(str(x) for x in snap["errors"])[:200], "", "порожні секції знімка НЕ означають «усе гаразд»: виправити vps_health.py/доступ до systemctl"))
    u = snap.get("units") or {}
    if not u.get("services"):
        out.append(issue("vps:no_units", "warn", "Знімок VPS без жодного сервісу проєкту (systemctl недоступний або змінився ExecStart)", "", "перевірити vps_health.collect_units на VPS"))
    for name in u.get("failed") or []:
        out.append(issue(f"vps:unit_failed:{name}", "crit", f"VPS: {name} у стані failed", "systemctl --failed", "розібрати журнал юніта (потрібен read-only витяг від власника, якщо причини нема в алертах знімка)", owner=True))
    seen = {i["id"] for i in out}
    for name, s in (u.get("services") or {}).items():
        bad = s.get("active") == "failed" or (s.get("result") not in (None, "", "success") and s.get("active") != "activating")
        iid = f"vps:unit_failed:{name}"
        if bad and iid not in seen:
            out.append(issue(iid, "crit", f"VPS: {name}: {s.get('result')} (код {s.get('exit_status')})", f"останнє завершення {s.get('last_exit_utc')}", "розібрати журнал юніта", owner=True))
    for name, t in (u.get("timers") or {}).items():
        if t.get("enabled") == "enabled" and t.get("active") != "active":
            out.append(issue(f"vps:timer_down:{name}", "warn", f"VPS: таймер {name} увімкнений, але не активний ({t.get('active')}/{t.get('sub')})", "", "перезапуск таймера — запис на VPS, робить власник", owner=True))
    h = snap.get("host_stats") or {}
    if (h.get("disk_used_pct") or 0) >= DISK_FULL_PCT:
        out.append(issue("vps:disk", "crit", f"VPS: диск заповнений на {h['disk_used_pct']}% (вільно {h.get('disk_free_gb')} ГБ)", "", "потрібне очищення на VPS — запис, робить власник; назву великих файлів дам, коли знімок їх покаже", owner=True))
    try:
        sha, ts = ctx.master()
        if sha and h.get("git_head") and h["git_head"] != sha:
            # вік коміту — на момент ЗНІМКА, а не «зараз»: знімок може бути старшим на годину, а VPS уже синхронізований (аудит #1068 N3)
            mage = _age_h(ts, _to_dt(snap.get("generated_at"), ctx.now))
            if mage is not None and mage * 60 > VPS_CODE_BEHIND_MIN:
                out.append(issue("vps:code_behind", "warn", f"VPS не підтягнув master: на VPS {h['git_head'][:7]}, у master {sha[:7]} (на момент знімка коміту було {mage * 60:.0f} хв)", "", "перевірити vps-code-sync (vps_code_sync_state.json у знімку); можливий локальний розбіг гілки на VPS"))
    except Exception:  # noqa: BLE001
        pass   # master недоступний — це не збій VPS
    ev = snap.get("eva_session")
    if ev is not None:
        # сесія EVA на VPS — ОКРЕМА копія від ПК (17.10→31.10 саме вона вмерла непомітно); дату спливання береться з файлу на VPS, значення кук у знімок не потрапляють
        exp = ev.get("sessionid_expires")
        hint = "вхід власника: `python eva_cabinet_scraper.py --login`, потім `deploy\\eva_session_to_vps.ps1` (переносить сесію на VPS і перевіряє)"
        if not ev.get("present") or not isinstance(exp, (int, float)):
            out.append(issue("vps:eva_session", "warn", "VPS: файл сесії EVA відсутній або без дати спливання sessionid", "", hint, owner=True))
        else:
            days = (exp - ctx.now.timestamp()) / 86400
            if days < 0:
                out.append(issue("vps:eva_session", "warn", f"VPS: сесія EVA протухла {-days:.0f} дн тому", "", hint, owner=True))
            elif days <= EVA_SESSION_WARN_DAYS:
                out.append(issue("vps:eva_session", "warn", f"VPS: сесія EVA спливає за {days:.1f} дн", "", hint, owner=True))
    fp = (snap.get("state_files") or {}).get("feed_pipeline_state.json") or {}
    if fp.get("last_status") in ("failed", "degraded"):
        out.append(issue(f"vps:feed_pipeline:{fp['last_status']}", "crit" if fp["last_status"] == "failed" else "warn",
                         f"feed-pipeline: статус {fp['last_status']}", str(fp.get("reason") or "")[:200], "причина — у полі reason; репрайсер/топ-фід провалились, фолбек публікує попередню версію"))
    out += group_alerts(snap.get("alerts") or [], "vps", ctx.now, "VPS ")
    try:
        out += check_np_return_alerts(snap, ctx.now)
    except Exception as e:  # noqa: BLE001
        out.append(issue("vps:np_return_check", "warn", f"Перевірка алертів зворотних посилок НП не відпрацювала: {type(e).__name__}", str(e)[:120], "виправити health_check.check_np_return_alerts"))
    try:
        out += check_reels(snap, ctx.now)
    except Exception as e:  # noqa: BLE001      # помилка в перевірці рілсів не має ховати решту знімка VPS
        out.append(issue("vps:reel_check", "warn", f"Перевірка рілсів за знімком не відпрацювала: {type(e).__name__}", str(e)[:120], "виправити health_check.check_reels"))
    return out


def check_artifacts(ctx):
    meta = ctx.feed_meta()
    out = []
    for k in FEED_KEYS + ("eva_feed.xml",):
        m = meta.get(k)
        if not m:
            out.append(issue(f"art:feed_missing:{k}", "warn", f"У feed_meta нема {k}", "", "перевірити publish-скрипти"))
            continue
        if k != "eva_feed.xml":    # EVA — нижче, за датою у самому файлі (feed_meta для нього оновлюється раз на 6 год)
            age = _age_h(m.get("generated_at"), ctx.now)
            if age is None or age > FEED_MAX_AGE_H:
                out.append(issue(f"art:feed_stale:{k}", "warn", f"Фід {k} застарів: {'невідомо' if age is None else f'{age:.1f} год'} (ліміт {FEED_MAX_AGE_H} год)", f"generated_at {m.get('generated_at')}", "feed-pipeline на VPS не публікує вчасно; деталі — у знімку VPS", owner=True))
        if not m.get("offers"):
            out.append(issue(f"art:feed_empty:{k}", "crit", f"Фід {k}: 0 позицій", "", "порожній фід не має публікуватись (feed_publish_gate) — перевірити", owner=True))
    try:
        eva = ctx.eva_date()
    except Exception as e:  # noqa: BLE001
        out.append(issue("art:eva_unreadable", "warn", f"Дату EVA-фіда не прочитано: {type(e).__name__}", "", "мережа до raw.githubusercontent.com або формат файлу"))
        return out
    # дата в файлі — час VPS без зони (Київ); якщо пояс VPS зміниться на UTC, вік стане хибним — тоді змінити джерело
    age = _age_h(eva.replace(" ", "T") if eva else None, ctx.now)
    if age is None or age > EVA_FEED_MAX_AGE_H:
        out.append(issue("art:feed_stale:eva_feed.xml", "warn", f"EVA-фід застарів: {'дату в файлі не прочитано' if age is None else f'{age:.1f} год'} (ліміт {EVA_FEED_MAX_AGE_H} год)", f"yml_catalog date {eva}", "погодинний eva-feed на VPS не публікує; деталі — у знімку VPS", owner=True))
    return out


def intentionally_disabled(path: Path = None) -> set:
    """Задачі, які власник/Код ВИМКНУЛИ навмисно (реєстр `local_tasks_disabled` у SYSTEM_MAP.md §6) — про них не нагадуємо щоразу."""
    try:
        txt = (path or REPO / "SYSTEM_MAP.md").read_text(encoding="utf-8")
        m = re.search(r'"local_tasks_disabled"\s*:\s*\[(.*?)\]', txt, re.S)
        return set(re.findall(r'"([^"]+)"', m.group(1))) if m else set()
    except OSError:
        return set()


def check_tasks(ctx):
    out = []
    skip = intentionally_disabled()
    for t in ctx.tasks():
        n, st, r = t.get("n"), t.get("s"), t.get("r")
        if st == "Disabled":
            if n in skip:
                continue
            out.append(issue(f"task:disabled:{n}", "info", f"Локальна задача {n} вимкнена", "", "чи вимкнена навмисно — якщо так, ігнорувати; якщо ні — увімкнути"))
        elif r not in OK_TASK_RESULTS and not (n == SELF_TASK and r in SELF_OK_RC):
            keep = n.endswith("Keepalive")
            out.append(issue(f"task:fail:{n}", "warn", f"Локальна задача {n}: помилка останнього запуску (код {r})", "",
                             KEEPALIVE_HINT if keep else "дивитись вихід задачі / reports/*_failure_*", owner=keep))
    return out


def check_local_journal(ctx):
    return group_alerts(ctx.local_alerts(), "loc", ctx.now, "Десктоп ")


def check_critical(ctx):
    d = ctx.critical()
    out = []
    age = _age_h(d.get("generated_at"), ctx.now)
    if age is None or age > 3:
        out.append(issue("crit:stale", "info", "Критичний календар не оновлюється", f"generated_at {d.get('generated_at')}", "перевірити задачу PlutusToys_CriticalCalendar"))
    for e in d.get("events") or []:
        if e.get("state") == "critical" or (e.get("state") == "warn" and e.get("escalate")):
            # пункт, що блокує лише ручний вхід власника (поле blocks починається «лише ручний…»), автоматику не зупиняє → info, не «потрібен власник» щоразу
            manual = str(e.get("blocks") or "").startswith("лише ручний")
            out.append(issue(f"crit:{e.get('id')}", "info" if manual else "warn", f"Критичний календар: {e.get('name')}: {e.get('detail')}", "", (e.get("renewal") or "")[:200], owner=not manual))
    return out


# ---------- SEO_метрики: свіжість доставки файлів VPS → ПК (запит SEO 15.11.2026) ----------
SEO_METRICS_DIR = SHARED / "SEO_метрики"
# Доставку робить локальна задача PlutusToys_MarketplaceActions кожні 6 год (02:30, 08:30, 14:30, 20:30; крок daily_files_to_shared.py). Один пропущений запуск (ПК вимкнений вночі) = розрив до 12 год,
# що НЕ є тривогою; два поспіль — так. Поріг = 2 інтервали + 1 год запасу = 13 год (виміряний інтервал, не вигаданий). Файли VPS-звітів оновлюються щодоби о 06:30, тож їхня дата в імені не може бути старшою за вчорашню+1.
SEO_METRICS_MAX_AGE_H = 13
SEO_FILE_MAX_AGE_DAYS = 2
_SEO_DATE_RE = re.compile(r"_(\d{4}-\d{2}-\d{2})\.(?:csv|txt|json|md)$")


def read_seo_metrics_state(root=None):
    """{newest_mtime (epoch), latest_file_date (ISO), files} лише за файлами, які кладе доставка (daily_files_to_shared.PATTERNS), у 3 найновіших датованих теках; None — теки нема/не прочитано."""
    try:
        import daily_files_to_shared as dl
        prefixes = tuple(dl.PATTERNS) + tuple(dl.FIXED_FILES)
        base = Path(root or SEO_METRICS_DIR)
        dirs = sorted([d for d in base.iterdir() if d.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d.name)], reverse=True)[:3]
    except Exception:  # noqa: BLE001
        return None
    newest, latest, n = None, None, 0
    for d in dirs:
        try:
            for f in d.iterdir():
                if not (f.is_file() and f.name.startswith(prefixes)):
                    continue
                n += 1
                mt = f.stat().st_mtime
                newest = mt if newest is None or mt > newest else newest
                m = _SEO_DATE_RE.search(f.name)
                if m and (latest is None or m.group(1) > latest):
                    latest = m.group(1)
        except OSError:
            continue
    return {"newest_mtime": newest, "latest_file_date": latest, "files": n}


def check_seo_metrics(ctx):
    """Мовчазний збій, якого не ловили інші перевірки (SEO 15.11): ПК вимкнений / ssh недоступний → daily_files_to_shared виходить кодом 0, SEO_метрики старіє без сигналу."""
    st = ctx.seo_metrics()
    if not st or st.get("newest_mtime") is None:
        return [issue("seo:no_files", "warn", "SEO_метрики: файлів доставки VPS→ПК не знайдено", "", "перевірити PlutusToys_MarketplaceActions (крок daily_files_to_shared) і теку SEO_метрики")]
    age = (ctx.now.timestamp() - st["newest_mtime"]) / 3600
    if age > SEO_METRICS_MAX_AGE_H:
        return [issue("seo:delivery_stale", "warn", f"SEO_метрики: доставка файлів VPS→ПК не оновлювалась {age:.0f} год (норма: кожні 6 год; один пропущений запуск = до 12 год)",
                      f"найновіший файл доставки {datetime.fromtimestamp(st['newest_mtime']):%d.%m %H:%M}",
                      "задача PlutusToys_MarketplaceActions (ПК увімкнений? ssh-ключ плутустойс? крок daily_files_to_shared виходить кодом 0 при недоступному ssh — тихо)")]
    ld = st.get("latest_file_date")
    if ld:
        try:
            days = (ctx.now.date() - datetime.strptime(ld, "%Y-%m-%d").date()).days
        except ValueError:
            days = 0
        if days >= SEO_FILE_MAX_AGE_DAYS:
            return [issue("seo:vps_reports_stale", "warn", f"SEO_метрики: найновіший VPS-звіт від {ld} ({days} діб тому) — щоденні звіти 06:30 не оновлюються", "",
                          "gmc-status-report.service на VPS: journalctl, ключ сервіс-акаунта GSC/GMC, GSC API (вимкнений API → код 0 без алерту)")]
    return []


# ---------- %TEMP%: накопичення сміття тестів (20.11.2026: 21 471 тека, 22,4 ГБ → диск ноутбука повний) ----------
TEMP_SCRATCH_MIN_AGE_H = 48    # доба janitor-порогу + період janitor (щодоби) — інакше свіжа доба «старіє» й тривога висить щодня (аудит #1849)
TEMP_SCRATCH_WARN = 500    # тек-сміття старших за 48 год (janitor не працює); нормальний «хвіст» живих тестів — одиниці/десятки, 21 471 було при повному диску


def check_temp(ctx):
    """Лише читає (рахує теки за шаблоном temp_janitor, без розміру). Багато старих → warn з командою прибирання."""
    import temp_janitor as tj
    n = len(tj.find_old_scratch(tj.tempfile.gettempdir(), TEMP_SCRATCH_MIN_AGE_H))
    if n > TEMP_SCRATCH_WARN:
        return [issue("temp:scratch", "warn", f"%TEMP%: {n} тек-сміття тестів старших за {TEMP_SCRATCH_MIN_AGE_H} год (поріг {TEMP_SCRATCH_WARN})", "тести й агенти лишають tmp-теки; Windows їх не чистить",
                      "python temp_janitor.py (dry-run) → python temp_janitor.py --apply")]
    return []


LOCAL_DISK_FULL_PCT = DISK_FULL_PCT   # той самий поріг, що для VPS (95 %): 05.12.2026 C: ноутбука був 98 % (вільно 3,6 ГБ), 0 байт о 14:03 — падали тести й збірки, перевірки диска ноутбука не було


def check_local_disk(ctx):
    """Вільне місце на системному диску ноутбука (shutil.disk_usage). Лише читає."""
    import shutil
    root = os.environ.get("SystemDrive", "C:") + "\\"
    try:
        u = shutil.disk_usage(root)
    except OSError as e:
        return [issue("local:disk_unreadable", "warn", f"диск ноутбука не прочитано: {e}", "", "перевірити диск вручну")]
    pct = round(u.used * 100 / u.total, 1) if u.total else 0
    if pct >= LOCAL_DISK_FULL_PCT:
        return [issue("local:disk", "crit", f"диск {root} ноутбука заповнений на {pct}% (вільно {u.free / 1024**3:.1f} ГБ з {u.total / 1024**3:.0f})",
                      "на повному диску падають тести, збірки й запис файлів агентів",
                      "python temp_janitor.py --apply; великі файли користувача (Завантаження, інсталятори) — лише зі словом власника", owner=False)]
    return []


EPICENTR_MARKET_WARN_DAYS = 9    # тижнева ланка (обхід нд 03:00 → зіставлення 08:00 → публікація 09:00): >9 діб = пропущено тиждень
EPICENTR_MARKET_CRIT_DAYS = 18   # генератор фіду вважає ринкові ціни придатними обмежений час (epicentr_pricing.competitor_usable) — далі всі ціни йдуть за формулою «без конкурента»


def read_epicentr_market_mtime():
    """Найстаріший із mtime: epicentr_market/last_publish.json (мітка успішної публікації, пише epicentr_market_publish.py) і epicentr_market_price.json
    (пише зіставлення Match). Свіжа мітка при старому price.json = Publish перепублікував старе (Crawl/Match зламались) — теж має бути видно. UTC; None — мітки нема."""
    d = Path(__file__).resolve().parent / "epicentr_market"
    try:
        mark = datetime.fromtimestamp((d / "last_publish.json").stat().st_mtime, timezone.utc)
    except OSError:
        return None
    try:
        return min(mark, datetime.fromtimestamp((d / "epicentr_market_price.json").stat().st_mtime, timezone.utc))
    except OSError:
        return mark


def check_epicentr_market(ctx):
    """Свіжість ОПУБЛІКОВАНИХ ринкових цін Епіцентру (мітка last_publish.json; ланка Crawl→Match→Publish PlutusToys_EpicentrMarket*). Лише читає."""
    fn = getattr(ctx, "epicentr_market_mtime", None) or read_epicentr_market_mtime
    m = fn()
    if m is None:
        return [issue("epicentr:market_missing", "warn", "Ринкові ціни Епіцентру: мітки успішної публікації (epicentr_market/last_publish.json) нема", "задача PlutusToys_EpicentrMarketPublish ще не зареєстрована/не запускалась (публікує ціни конкурентів для фіду на VPS)", "зареєструвати deploy/register_epicentr_market_publish_task.ps1; перевірити Crawl/Match/Publish")]
    days = (ctx.now - m).total_seconds() / 86400
    if days > EPICENTR_MARKET_CRIT_DAYS:
        return [issue("epicentr:market_stale", "crit", f"Ринкові ціни Епіцентру застаріли: {days:.0f} діб (ліміт {EPICENTR_MARKET_CRIT_DAYS})",
                      "генератор фіду вже не бачить конкурентів — усі ціни йдуть за формулою «без конкурента»",
                      "перевірити задачі PlutusToys_EpicentrMarketCrawl/Match/Publish (журнал планувальника, blocked.json краулера)")]
    if days > EPICENTR_MARKET_WARN_DAYS:
        return [issue("epicentr:market_stale", "warn", f"Ринкові ціни Епіцентру не оновлювались {days:.0f} діб (очікується щонеділі)",
                      "ланка Crawl→Match→Publish пропустила тиждень", "перевірити PlutusToys_EpicentrMarketCrawl/Match/Publish")]
    return []


CHECKS = (("vps", check_vps), ("artifacts", check_artifacts), ("epicentr_market", check_epicentr_market), ("tasks", check_tasks), ("local_journal", check_local_journal), ("critical", check_critical), ("seo_metrics", check_seo_metrics), ("temp", check_temp), ("local_disk", check_local_disk))


def _run_one(ctx, name, fn):
    try:
        return fn(ctx)
    except Exception as e:  # noqa: BLE001
        if FAST:   # хук SessionStart: короткі таймаути під навантаженням дають хибні збої — не пишемо їх у канал/кеш, лише «не перевірено» (аудит #1068 B6)
            return [issue(f"check:{name}", "info", f"«{name}»: не перевірено у швидкому режимі ({type(e).__name__})", "", "повна перевірка — `python health_check.py --full`")]
        # текст винятку підпроцесу (TimeoutExpired тощо) несе повну команду — у звіт лише тип; для решти — короткий текст
        detail = "" if isinstance(e, subprocess.SubprocessError) else str(e)[:160].replace("\n", " ")
        return [issue(f"check:{name}", "warn", f"Перевірка «{name}» не відпрацювала: {type(e).__name__}", detail, "спостерігач не має мовчати про власний збій — виправити перевірку")]


def run_checks(ctx):
    """Дев'ять перевірок паралельно (мережа/PowerShell/git незалежні): загальний час = найповільніша, а не сума — хук SessionStart має бюджет 15 с."""
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=len(CHECKS)) as ex:
        futs = [ex.submit(_run_one, ctx, name, fn) for name, fn in CHECKS]
        issues = [i for f in futs for i in f.result()]
    return sorted(issues, key=lambda i: (SEV_ORDER[i["sev"]], i["id"]))


# ---------- стан, канал, звіт ----------

def load_state(path: Path = None) -> dict:
    try:
        d = json.loads((path or STATE_FILE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and isinstance(d.get("open"), dict) else {"open": {}}
    except (OSError, ValueError):
        return {"open": {}}


def save_state(state: dict, path: Path = None) -> None:
    p = path or STATE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


BLIND_PREFIX = {"vps": ("vps:",), "artifacts": ("art:",), "tasks": ("task:",), "local_journal": ("loc:",), "critical": ("crit:",), "seo_metrics": ("seo:",), "temp": ("temp:",), "local_disk": ("local:",)}
BLIND_IDS = {"vps:stale": ("vps:",), "vps:no_snapshot": ("vps:",)}   # знімок застарів/нема → стан VPS невідомий, «знято» писати не можна


def blind_prefixes(issues) -> tuple:
    """Префікси проблем, про які ЗАРАЗ нічого не відомо: перевірка впала (`check:<ім'я>`) або знімок VPS недоступний. Їхні відкриті проблеми НЕ «знято» (аудит #1068 B4)."""
    pref = []
    for i in issues:
        if i["id"].startswith("check:"):
            pref += BLIND_PREFIX.get(i["id"][6:], ())
        pref += BLIND_IDS.get(i["id"], ())
    return tuple(set(pref))


def diff_state(issues, state, now_iso, blind=()):
    """→ (нові, знято, новий_стан). Нова = id не був відкритий, або серйозність зросла. Відкриті проблеми з префіксом із `blind` лишаються відкритими."""
    old = state.get("open", {})
    new_open, new, resolved = {}, [], []
    for i in issues:
        prev = old.get(i["id"])
        if prev is None or SEV_ORDER[i["sev"]] < SEV_ORDER.get(prev.get("sev"), 9):
            new.append(i)
            new_open[i["id"]] = {"sev": i["sev"], "title": i["title"], "first": now_iso, "last": now_iso}
        else:
            new_open[i["id"]] = {**prev, "sev": i["sev"], "title": i["title"], "last": now_iso}
    for iid, prev in old.items():
        if iid not in new_open:
            if blind and iid.startswith(blind):
                new_open[iid] = prev     # перевірка сліпа — стан не знаємо, лишаємо як було
            elif prev.get("sev") != "info":
                resolved.append({"id": iid, "title": prev.get("title", iid)})
    return new, resolved, {"open": new_open, "last_run": now_iso}


def format_issue(i, full=False) -> str:
    own = " · 👤 потрібен власник" if i["owner"] else ""
    s = f"{SEV_ICON[i['sev']]} {i['title']}{own}"
    if full:
        if i["detail"]:
            s += f" — {i['detail']}"
        if i["hint"]:
            s += f"\n   ↳ {i['hint']}"
    return s


def channel_entry(new, resolved, now: datetime) -> str:
    lines = [f"## [Автомат → Код] Стан системи {now:%Y-%m-%d %H:%M}: нових {len([i for i in new if i['sev'] != 'info'])}, знято {len(resolved)}", ""]
    for i in new:
        if i["sev"] != "info":
            lines.append("- " + format_issue(i, full=True))
    for r in resolved:
        lines.append(f"- ✅ знято: {r['title']}")
    lines += ["", "Джерело: health_check.py (знімок VPS у приватній гілці ops-health, feed_meta, задачі PlutusToys_*, журнал алертів, критичний календар). Дія — Коду: за протоколом пробудження виправити або доповісти власнику.", "", ""]
    return "\n".join(lines)


def write_site_build_warnings(snap, path=None) -> bool:
    """Кладе попередження останніх збірок сайту зі знімка VPS у SEO_метрики/site_build_warnings.md (запит SEO 15.11.2026: Shopify-code і SEO бачать відсіви збірки — «gift: … лише N товарів» тощо — без ssh).
    Перезапис цілим файлом (tmp + os.replace). Знімок без ключа site_build_warnings (VPS ще на старому коді) → нічого не пише, False."""
    sw = (snap or {}).get("site_build_warnings")
    if not isinstance(sw, dict):
        return False
    p = Path(path or SEO_METRICS_DIR / "site_build_warnings.md")
    lines = [f"# Попередження збірки сайту (журнал site-rebuild за {sw.get('window_h', '?')} год)", "",
             f"Знімок VPS: {snap.get('generated_at', '?')} (оновлюється щогодини; автоматично, health_check.py). Часи — з журналу VPS (локальний час хоста).",
             f"Завершені збірки: {', '.join(sw.get('builds_finished') or []) or 'у журналі не знайдено'}", ""]
    warns = sw.get("warnings") or []
    if not warns:
        # «нуль» чесний лише коли журнал прочитано й у ньому є завершена збірка; інакше це НЕ ПЕРЕВІРЕНО (journalctl недоступний/порожній/секція знімка зламана) — не «немає» (аудит #1535)
        errs = [e for e in (snap.get("errors") or []) if "site_build_warnings" in str(e)]
        if not sw or sw.get("unchecked") or not sw.get("builds_finished"):
            lines.append("НЕ ПЕРЕВІРЕНО: у журналі site-rebuild немає жодної завершеної збірки за вікно (journalctl недоступний/журнал порожній/секція знімка збійна). Це НЕ означає, що попереджень немає." + (f" Збій знімка: {errs[0]}" if errs else ""))
        else:
            lines.append("Попереджень «[build] ⚠» у вікні немає.")
    for w in warns:
        lines.append(f"- {w.get('last_at', '?')} (×{w.get('count', 1)}) {w.get('text', '')}")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".md.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return True


def post_to_channel(text: str, path: Path = None) -> None:
    p = path or EXEC_CHANNEL
    b = p.read_bytes() if p.exists() else b""
    e = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
    m = re.search(rb"(?m)^## ", b)
    new = (b[:m.start()] + e + b[m.start():]) if m else (b + b"\r\n" + e)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_bytes(new)
    tmp.replace(p)


def save_last_brief(text: str, now: datetime, path: Path = None) -> None:
    """Кеш останнього звіту: хук SessionStart (бюджет 15 с) показує його без мережі; щогодини оновлює задача PlutusToys_HealthCheck."""
    p = path or LAST_BRIEF_FILE
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps({"at": now.isoformat(timespec="seconds"), "brief": text}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass


def load_last_brief(path: Path = None):
    try:
        d = json.loads((path or LAST_BRIEF_FILE).read_text(encoding="utf-8"))
        return d["at"], d["brief"]
    except (OSError, ValueError, KeyError, TypeError):
        return None, None


def brief(issues, now: datetime, limit=12) -> str:
    c = {s: sum(1 for i in issues if i["sev"] == s) for s in SEV_ORDER}
    own = sum(1 for i in issues if i["owner"] and i["sev"] != "info")
    head = f"🩺 Стан системи {now:%Y-%m-%d %H:%M}: 🔴 {c['crit']} · 🟠 {c['warn']} · ℹ️ {c['info']}" + (f" (потрібен власник: {own})" if own else "") + (" — усе чисто" if not issues else "")
    rows = [format_issue(i) for i in issues if i["sev"] != "info"][:limit]
    unchecked = [i["id"][6:] for i in issues if i["id"].startswith("check:") and i["sev"] == "info"]
    if unchecked:
        rows.append("ℹ️ не перевірено (швидкий режим): " + ", ".join(unchecked) + " — `python health_check.py --full`")
    return "\n".join([head] + rows)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--brief", action="store_true", help="стислий звіт у stdout")
    ap.add_argument("--full", action="store_true", help="повний звіт зі підказками «що робити»")
    ap.add_argument("--post", action="store_true", help="дописати НОВІ проблеми у EXECUTOR_CHANNEL.md і оновити стан")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    ctx = Ctx()
    issues = run_checks(ctx)
    try:
        write_site_build_warnings(getattr(ctx, "last_snapshot", None))
    except Exception as e:  # noqa: BLE001      # побічна доставка не має валити звіт стану
        print(f"⚠️ site_build_warnings.md не записано ({type(e).__name__})", file=sys.stderr)
    now_iso = ctx.now.isoformat(timespec="seconds")
    new, resolved, state = diff_state(issues, load_state(), now_iso, blind_prefixes(issues))
    if a.post:
        try:
            if any(i["sev"] != "info" for i in new) or resolved:
                post_to_channel(channel_entry(new, resolved, ctx.now))
            save_state(state)       # стан зберігаємо ЛИШЕ після вдалого запису в канал: інакше нова проблема «загубиться» без сліду
        except OSError as e:
            print(f"⚠️ запис у канал не вдався ({type(e).__name__}) — стан не оновлено, наступний запуск спробує знову", file=sys.stderr)
    save_last_brief(brief(issues, ctx.now), ctx.now)
    if a.json:
        print(json.dumps(issues, ensure_ascii=False, indent=1))
    elif a.full:
        print(brief(issues, ctx.now, limit=0))
        for i in issues:
            if i["sev"] != "info":
                print(format_issue(i, full=True))
    else:
        print(brief(issues, ctx.now))
    return 11 if any(i["sev"] == "crit" for i in issues) else 10 if any(i["sev"] == "warn" for i in issues) else 0      # див. SELF_OK_RC: не 1/2, щоб крах Python не маскувався під «знайдено проблеми»


if __name__ == "__main__":
    sys.exit(main())
