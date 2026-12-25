#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_health_check.py — health_check.py (десктоп) і vps_health.py (VPS): рішення власника 01.11.2026 «усі збої й контроль VPS — на Код».
ІНВАРІАНТИ: «VPS мовчить» (знімок >3 год) = crit і далі не вірить знімку; failed-сервіс/зупинений таймер/диск/відставання master видно;
алерти групуються (цифри згорнуті), відновлення «✅» і «🛒 Нове замовлення» не шумлять; кожна перевірка в try (збій перевірки = проблема, не тиша);
стан дедуплікує (нова/знята/ескалація), запис у канал угорі, CRLF, один раз; stderr git НЕ потрапляє у звіт (там може бути URL з токеном);
vps_health: парс часу systemd, відсів чужих юнітів, журнал алертів без «Нове замовлення» і старших за вікно, секрети редагуються."""
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["AUDIT_NO_TELEGRAM"] = "1"
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).parent))

import health_check as hc  # noqa: E402
import vps_health as vh  # noqa: E402

F = []


def chk(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        F.append(name)


NOW = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)


def iso(h_ago):
    return (NOW - timedelta(hours=h_ago)).isoformat()


def snap(**kw):
    s = {"generated_at": iso(0.5), "units": {"services": {"ok.service": {"active": "inactive", "result": "success"}}, "timers": {}, "failed": []}, "host_stats": {"disk_used_pct": 40.0}, "state_files": {}, "alerts": []}
    s.update(kw)
    return s


def eva_date(h_ago):
    """Дата в голові eva_feed.xml — локальний час хоста без зони, як віддає VPS."""
    return (NOW.astimezone() - timedelta(hours=h_ago)).strftime("%Y-%m-%d %H:%M")


def ctx(snapshot=None, err=None, **over):
    d = dict(now=NOW, vps_snapshot=lambda: (snapshot, err), master=lambda: ("", ""), feed_meta=lambda: {}, eva_date=lambda: eva_date(0.5), tasks=lambda: [], local_alerts=lambda: [],
             critical=lambda: {"generated_at": iso(0.2), "events": []},
             seo_metrics=lambda: {"newest_mtime": NOW.timestamp() - 3600, "latest_file_date": NOW.date().isoformat(), "files": 5})
    d.update(over)
    return hc.Ctx(**d)


def ids(issues):
    return {i["id"] for i in issues}


# --- VPS ---
r = hc.check_vps(ctx(None, "гілка ops-health ще не створена"))
chk("нема знімка → одна проблема warn vps:no_snapshot, не crit", ids(r) == {"vps:no_snapshot"} and r[0]["sev"] == "warn")
r = hc.check_vps(ctx(snap(generated_at=iso(5))))
chk("знімок 5 год → crit «VPS мовчить» + owner, і далі знімку не віримо", ids(r) == {"vps:stale"} and r[0]["sev"] == "crit" and r[0]["owner"])
r = hc.check_vps(ctx(snap(generated_at=iso(2.9))))
chk("знімок 2,9 год — ще свіжий", "vps:stale" not in ids(r))
r = hc.check_vps(ctx(snap(units={"services": {"order-pipeline.service": {"active": "failed", "result": "exit-code", "exit_status": "1"}}, "timers": {}, "failed": ["order-pipeline.service"]})))
chk("failed-юніт: одна проблема (без дубля з services)", [i["id"] for i in r].count("vps:unit_failed:order-pipeline.service") == 1 and r[0]["sev"] == "crit")
r = hc.check_vps(ctx(snap(units={"services": {"x.service": {"active": "inactive", "result": "exit-code", "exit_status": "2"}}, "timers": {}, "failed": []})))
chk("сервіс inactive з result=exit-code теж помічено (failed-список порожній)", "vps:unit_failed:x.service" in ids(r))
r = hc.check_vps(ctx(snap(units={"services": {"ok.service": {"active": "inactive", "result": "success"}, "run.service": {"active": "activating", "result": "success"}}, "timers": {}, "failed": []})))
chk("success і activating — не проблема", ids(r) == set())
r = hc.check_vps(ctx(snap(units={"services": {"ok.service": {"active": "inactive", "result": "success"}}, "timers": {"a.timer": {"enabled": "enabled", "active": "inactive"}, "b.timer": {"enabled": "disabled", "active": "inactive"}}, "failed": []})))
chk("увімкнений, але неактивний таймер — warn; вимкнений навмисно — ні", ids(r) == {"vps:timer_down:a.timer"})
r = hc.check_vps(ctx(snap(host_stats={"disk_used_pct": 96.5, "disk_free_gb": 1.2})))
chk("диск ≥95 % → crit", "vps:disk" in ids(r))
r = hc.check_vps(ctx(snap(host_stats={"disk_used_pct": 94.9})))
chk("диск 94,9 % — тихо", "vps:disk" not in ids(r))
r = hc.check_vps(ctx(snap(host_stats={"git_head": "a" * 40, "disk_used_pct": 10}), master=lambda: ("b" * 40, iso(2))))
chk("VPS на іншому sha, master старший за 45 хв → warn vps:code_behind", "vps:code_behind" in ids(r))
r = hc.check_vps(ctx(snap(host_stats={"git_head": "a" * 40, "disk_used_pct": 10}), master=lambda: ("b" * 40, iso(0.2))))
chk("master свіжіший за 45 хв — ще не відставання", "vps:code_behind" not in ids(r))
r = hc.check_vps(ctx(snap(host_stats={"git_head": "b" * 40, "disk_used_pct": 10}), master=lambda: ("b" * 40, iso(9))))
chk("sha збігається — тихо", "vps:code_behind" not in ids(r))
r = hc.check_vps(ctx(snap(state_files={"feed_pipeline_state.json": {"last_status": "failed", "reason": "gate"}})))
chk("feed_pipeline_state failed → crit; degraded → warn", r[0]["id"] == "vps:feed_pipeline:failed" and r[0]["sev"] == "crit"
    and hc.check_vps(ctx(snap(state_files={"feed_pipeline_state.json": {"last_status": "degraded"}})))[0]["sev"] == "warn")
al = [{"at": "2026-11-01T10:00:00", "source": "order_router.py", "category": "error", "text": "🚨 замовлення 123 не передано"},
      {"at": "2026-11-01T11:00:00", "source": "order_router.py", "category": "error", "text": "🚨 замовлення 456 не передано"},
      {"at": "2026-11-01T11:05:00", "source": "service_watchdog.py", "category": "error", "text": "✅ Watchdog: відновлено"},
      {"at": "2026-11-01T11:06:00", "source": "orders_watcher.py", "category": "money", "text": "🛒 Нове замовлення · prom №1 · 100 грн"},
      {"at": "2026-11-01T11:07:00", "source": "daily_report.py", "category": "money", "text": "💰 Дохід за добу 1000 грн"}]
r = hc.check_vps(ctx(snap(alerts=al)))
a = [i for i in r if ":alert:" in i["id"]]
chk("алерти: дві «не передано» з різними id → одна проблема (цифри згорнуті), 2×; ✅ і 🛒 пропущено; money → info", len(a) == 2
    and any(i["sev"] == "warn" and "2×" in i["detail"] for i in a) and any(i["sev"] == "info" for i in a))
chk("ключ алерта стабільний між запусками (ідемпотентність стану)", [i["id"] for i in hc.check_vps(ctx(snap(alerts=al)))] == [i["id"] for i in r])

# --- артефакти ---
meta = {k: {"generated_at": iso(1), "offers": 100} for k in hc.FEED_KEYS + ("eva_feed.xml",)}
chk("свіжі фіди — тихо", hc.check_artifacts(ctx(feed_meta=lambda: meta)) == [])
m2 = json.loads(json.dumps(meta)); m2["meta_feed.xml"]["generated_at"] = iso(13); m2["bing_feed.xml"]["offers"] = 0
r = hc.check_artifacts(ctx(feed_meta=lambda: m2, eva_date=lambda: eva_date(3.5)))
chk("meta >12 год, eva (за датою у файлі) >3 год — warn; 0 позицій — crit", ids(r) == {"art:feed_stale:meta_feed.xml", "art:feed_stale:eva_feed.xml", "art:feed_empty:bing_feed.xml"}
    and [i for i in r if i["id"] == "art:feed_empty:bing_feed.xml"][0]["sev"] == "crit")
m4 = json.loads(json.dumps(meta)); m4["eva_feed.xml"]["generated_at"] = iso(5)   # feed_meta для EVA оновлюється раз на 6 год — старий запис НЕ є ознакою збою (аудит #1068 B3)
chk("EVA: старий generated_at у feed_meta при свіжій даті у файлі — тихо", hc.check_artifacts(ctx(feed_meta=lambda: m4, eva_date=lambda: eva_date(1))) == [])
chk("EVA: дату в файлі не прочитано → warn, не тиша", ids(hc.check_artifacts(ctx(feed_meta=lambda: meta, eva_date=lambda: None))) == {"art:feed_stale:eva_feed.xml"})
m3 = dict(meta); del m3["google_merchant_feed.xml"]
chk("фід зник із feed_meta → warn", ids(hc.check_artifacts(ctx(feed_meta=lambda: m3))) == {"art:feed_missing:google_merchant_feed.xml"})

# --- ринкові ціни Епіцентру ---
from datetime import timedelta
nowc = ctx().now
chk("ринок Епіцентру: свіжий (3 доби) — тихо", hc.check_epicentr_market(ctx(epicentr_market_mtime=lambda: nowc - timedelta(days=3))) == [])
r = hc.check_epicentr_market(ctx(epicentr_market_mtime=lambda: nowc - timedelta(days=10)))
chk("ринок Епіцентру: 10 діб — warn", len(r) == 1 and r[0]["sev"] == "warn" and r[0]["id"] == "epicentr:market_stale")
r = hc.check_epicentr_market(ctx(epicentr_market_mtime=lambda: nowc - timedelta(days=19)))
chk("ринок Епіцентру: 19 діб — crit", len(r) == 1 and r[0]["sev"] == "crit")
r = hc.check_epicentr_market(ctx(epicentr_market_mtime=lambda: None))
chk("ринок Епіцентру: файла нема — warn, не тиша", ids(r) == {"epicentr:market_missing"})
chk("Епіцентр у FEED_KEYS (фід і update)", "epicentr_feed.xml" in hc.FEED_KEYS and "epicentr_feed_update.xml" in hc.FEED_KEYS)

# --- задачі ---
tasks = [{"n": "PlutusToys_A", "s": "Ready", "r": 0}, {"n": "PlutusToys_B", "s": "Running", "r": 267009}, {"n": "PlutusToys_C", "s": "Ready", "r": 1},
         {"n": "PlutusToys_EvaCabinetKeepalive", "s": "Ready", "r": 1}, {"n": "PlutusToys_D", "s": "Disabled", "r": 267011}, {"n": "PlutusToys_E", "s": "Ready", "r": 267011}]
r = hc.check_tasks(ctx(tasks=lambda: tasks))
chk("задачі: 0/running/ще не запускалась — тихо; помилка — warn; Disabled — info; Keepalive — owner", ids(r) == {"task:fail:PlutusToys_C", "task:fail:PlutusToys_EvaCabinetKeepalive", "task:disabled:PlutusToys_D"}
    and [i for i in r if i["id"].endswith("Keepalive")][0]["owner"] and not [i for i in r if i["id"].endswith("_C")][0]["owner"])

r = hc.check_tasks(ctx(tasks=lambda: [{"n": "PlutusToys_PanelAutostart", "s": "Running", "r": 2147946720}, {"n": "PlutusToys_Z", "s": "Ready", "r": 2147946721}]))
chk("0x800710E0 (IgnoreNew: повторний запуск пропущено, процес живий) — не збій; сусідній невідомий код — збій", ids(r) == {"task:fail:PlutusToys_Z"})

r = hc.check_tasks(ctx(tasks=lambda: [{"n": "PlutusToys_AgentWatch", "s": "Disabled", "r": 0}, {"n": "PlutusToys_Nova", "s": "Disabled", "r": 0}]))
chk("навмисно вимкнені (реєстр SYSTEM_MAP local_tasks_disabled) мовчать, інші вимкнені — info", ids(r) == {"task:disabled:PlutusToys_Nova"}
    and {"PlutusToys_AgentWatch", "PlutusToys_SellerWatchdog"} <= hc.intentionally_disabled() and "PlutusToys_BackupCoworkToVps" not in hc.intentionally_disabled())   # BackupCoworkToVps увімкнено власником 29.11.2026 (SYSTEM_MAP.md:164) — більше не в «навмисно вимкнених»

# --- критичний календар ---
crit = {"generated_at": iso(0.1), "events": [{"id": "x", "name": "NovaPay", "state": "critical", "detail": "прострочено", "renewal": "перелогінитись", "blocks": "зупиняє звірку"},
                                             {"id": "m", "name": "Веб", "state": "critical", "detail": "прострочено", "blocks": "лише ручний вхід"}, {"id": "y", "state": "ok"}]}
r = hc.check_critical(ctx(critical=lambda: crit))
chk("критичний календар: critical → warn+owner з hint; «лише ручний вхід» → info без owner; ok — ні", ids(r) == {"crit:x", "crit:m"} and [i for i in r if i["id"] == "crit:x"][0]["hint"] == "перелогінитись"
    and [i for i in r if i["id"] == "crit:m"][0]["sev"] == "info" and not [i for i in r if i["id"] == "crit:m"][0]["owner"])
crit["generated_at"] = iso(5)
chk("календар не оновлюється >3 год → crit:stale", "crit:stale" in ids(hc.check_critical(ctx(critical=lambda: crit))))

# --- збій самої перевірки ---
def boom():
    raise OSError("мережа лягла")
r = hc.run_checks(ctx(None, "x", feed_meta=boom))
chk("збій перевірки артефактів не ховається: проблема check:artifacts, решта працює", "check:artifacts" in ids(r) and "vps:no_snapshot" in ids(r))
chk("сортування: crit раніше за warn раніше за info", [hc.SEV_ORDER[i["sev"]] for i in r] == sorted(hc.SEV_ORDER[i["sev"]] for i in r))

# --- стан ---
i1, i2 = hc.issue("a", "warn", "A"), hc.issue("b", "info", "B")
new, res, st = hc.diff_state([i1, i2], {"open": {}}, "t1")
chk("перший запуск: усе нове, нічого знято", len(new) == 2 and res == [] and set(st["open"]) == {"a", "b"})
new, res, st2 = hc.diff_state([i1], st, "t2")
chk("наступний: нічого нового; info-проблема b зникла → у «знято» НЕ пишемо (шум, аудит N1), зі стану вилучено", new == [] and res == [] and "b" not in st2["open"] and st2["open"]["a"]["first"] == "t1" and st2["open"]["a"]["last"] == "t2")
_, res, _ = hc.diff_state([i2], st2, "t3")
chk("warn-проблема a зникла → знято", [x["id"] for x in res] == ["a"])
new, res, st3 = hc.diff_state([hc.issue("a", "crit", "A")], st2, "t3")
chk("ескалація warn→crit — знову нова", [x["id"] for x in new] == ["a"])
new, res, _ = hc.diff_state([hc.issue("a", "info", "A")], st3, "t4")
chk("пониження серйозності — не нова", new == [])

# --- канал ---
with tempfile.TemporaryDirectory() as td:
    ch = Path(td) / "EXECUTOR_CHANNEL.md"
    ch.write_bytes("# Канал\r\n\r\n## [Автомат → Код] старе\r\nтекст\r\n".encode("utf-8"))
    ent = hc.channel_entry([hc.issue("a", "warn", "Щось зламалось", "детал", "що робити", owner=True), hc.issue("i", "info", "інфо")], [{"id": "z", "title": "Знято Z"}], NOW)
    hc.post_to_channel(ent, ch)
    b = ch.read_bytes().decode("utf-8")
    chk("запис угорі перед першим «## », CRLF", b.index("Стан системи") < b.index("старе") and b.startswith("# Канал\r\n") and "\n" not in b.replace("\r\n", ""))
    chk("у записі: нових лише warn/crit (info не пишемо), знято, hint, позначка власника", "нових 1, знято 1" in b and "інфо" not in b and "↳ що робити" in b and "👤 потрібен власник" in b and "знято: Знято Z" in b)
    stp = Path(td) / "st.json"
    hc.save_state(st, stp)
    same = hc.load_state(stp)["open"].keys() == st["open"].keys()
    stp.write_text("{", encoding="utf-8")
    chk("стан зберігається/читається; битий файл → порожній стан", same and hc.load_state(stp) == {"open": {}})

# --- звіт ---
chk("brief: підрахунок і «усе чисто»", "усе чисто" in hc.brief([], NOW) and "🔴 1 · 🟠 0" in hc.brief([hc.issue("c", "crit", "К", owner=True)], NOW) and "потрібен власник: 1" in hc.brief([hc.issue("c", "crit", "К", owner=True)], NOW))

# --- безпека fetch ---
_orig = subprocess.run
def fake_run(cmd, **kw):
    return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="fatal: unable to access 'https://gho_SECRETTOKEN@github.com/x/y.git/'")
subprocess.run = fake_run
with tempfile.TemporaryDirectory() as td:
    (Path(td) / ".git").mkdir()
    d, err = hc.fetch_vps_snapshot(Path(td))
subprocess.run = _orig
chk("помилка fetch не несе stderr (URL з токеном) у звіт", d is None and "SECRETTOKEN" not in (err or "") and "128" in err)
subprocess.run = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="fatal: couldn't find remote ref ops-health")
with tempfile.TemporaryDirectory() as td:
    (Path(td) / ".git").mkdir()
    d, err = hc.fetch_vps_snapshot(Path(td))
subprocess.run = _orig
chk("відсутня гілка → зрозуміле «ще не створена»", d is None and "ще не створена" in err)

# --- vps_health ---
chk("systemd-час → UTC ISO; n/a → None", vh.parse_systemd_ts("Sun 2026-11-01 08:20:31 EET") is not None and vh.parse_systemd_ts("n/a") is None and vh.parse_systemd_ts("") is None)
blocks = vh.parse_show_blocks("Id=a.service\nActiveState=active\n\nId=b.service\nExecStart={ path=/opt/plutustoys/x }\n")
chk("парс блоків systemctl show", len(blocks) == 2 and blocks[1]["Id"] == "b.service")


def fake_systemctl(cmd, timeout=30):
    c = " ".join(cmd)
    if "list-units" in c:
        return "order-pipeline.service loaded inactive dead x\napt-daily.service loaded inactive dead y\n"
    if "--failed" in c:
        return "order-pipeline.service loaded failed failed x\n"
    if "order-pipeline.timer" in c:
        return "Id=order-pipeline.timer\nActiveState=active\nSubState=waiting\nUnitFileState=enabled\nNextElapseUSecRealtime=Sun 2026-11-01 13:09:00 EET\nLastTriggerUSec=Sun 2026-11-01 12:54:00 EET\n"
    if "order-pipeline.service" in c:
        return ("Id=order-pipeline.service\nActiveState=failed\nSubState=failed\nResult=exit-code\nExecMainStatus=1\nExecMainExitTimestamp=Sun 2026-11-01 12:55:00 EET\n"
                "ExecMainStartTimestamp=Sun 2026-11-01 12:54:00 EET\nType=oneshot\nExecStart={ path=/opt/plutustoys/venv/bin/python3 }\n\n"
                "Id=apt-daily.service\nActiveState=inactive\nResult=success\nExecStart={ path=/usr/lib/apt/apt.systemd.daily }\n")
    return ""


u = vh.collect_units(fake_systemctl)
chk("collect_units: лише юніти з /opt/plutustoys (apt-daily відсіяно), таймер і failed підтягнуто",
    list(u["services"]) == ["order-pipeline.service"] and u["services"]["order-pipeline.service"]["result"] == "exit-code"
    and u["timers"]["order-pipeline.timer"]["enabled"] == "enabled" and u["failed"] == ["order-pipeline.service"])
chk("збій systemctl (порожній вихід) → порожній знімок, без винятку", vh.collect_units(lambda c, timeout=30: "") == {"services": {}, "timers": {}, "failed": []})

with tempfile.TemporaryDirectory() as td:
    j = Path(td) / "telegram_alerts.md"
    n = datetime(2026, 11, 1, 12, 0)
    def blk(dt, src, text):
        return f"## {dt:%Y-%m-%d %H:%M:%S} — {src}\n\n{text}\n\n---\n\n"
    j.write_text(blk(n - timedelta(hours=2), "order_router.py", "🚨 збій передачі, Cookie: sessionid=ABCDEF123456") + blk(n - timedelta(hours=1), "orders_watcher.py", "🛒 Нове замовлення · prom №9 · 500 грн")
                 + blk(n - timedelta(hours=40), "old.py", "🚨 старий збій") + blk(n - timedelta(hours=1), "x.py", "інфо без ознак"), encoding="utf-8")
    al = vh.collect_alerts(n.replace(tzinfo=timezone.utc), path=j)
    chk("журнал VPS: лише error/warning/money за вікно, без «🛒 Нове замовлення», без старших; секрет відредаговано; текст ≤300",
        len(al) == 1 and al[0]["source"] == "order_router.py" and "ABCDEF123456" not in al[0]["text"] and len(al[0]["text"]) <= 300)

# --- протокол пробудження (recall.health_section) ---
import recall  # noqa: E402
hc.LAST_BRIEF_FILE = Path(tempfile.gettempdir()) / "health_check_test_no_such_last.json"   # тест не залежить від реального кешу звіту
chk("інша роль — порожньо; роль не визначена — лише нагадування (без запуску)", recall.health_section("seo") == "" and "ПЕРШЕ" in recall.health_section("") and "health_check.py" in recall.health_section(""))
_orh = recall._run_health
recall._run_health = lambda cmd, env, timeout: ("🩺 Стан системи X: 🔴 1\n🔴 щось", 0)
hs = recall.health_section("kod")
recall._run_health = lambda cmd, env, timeout: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 11))
hf = recall.health_section("kod")
recall._run_health = lambda cmd, env, timeout: ("", 1)
he = recall.health_section("kod")
recall._run_health = _orh
chk("kod: звіт у картці; таймаут і порожній вихід НЕ ховаються («не перевірено — запусти вручну»); довжина ≤ HEALTH_CAP",
    "🔴 щось" in hs and "ПЕРШЕ при пробудженні" in hs and len(hs) <= recall.HEALTH_CAP and "НЕ перевірено" in hf and "TimeoutExpired" in hf and "НЕ перевірено" in he)
chk("ядро правил містить пробудження, кожен пункт з нового рядка", "Пробудження Коду" in recall.CORE_RULES and recall.CORE_RULES.count("\n•") == 7)

# --- аудит #1068: B1 кеш/таймаут хука, B2 бюджет картки, B3 (вище), B4 сліпі перевірки, N2–N4, мутації ---
import health_check as _hcmod  # noqa: E402
with tempfile.TemporaryDirectory() as td:
    _hcmod.LAST_BRIEF_FILE = Path(td) / "last.json"
    now_l = datetime.now().astimezone()
    hc.save_last_brief("🩺 Стан X: 🔴 1\n🔴 кешований рядок", now_l - timedelta(minutes=10), _hcmod.LAST_BRIEF_FILE)
    recall._run_health = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("свіжий кеш: мережі/підпроцесу бути не повинно"))
    try:
        hs = recall.health_section("kod")
    finally:
        recall._run_health = _orh
    chk("свіжий кеш (<90 хв): хук бере його БЕЗ підпроцесу й мережі (B1), у межах HEALTH_CAP", "кешований рядок" in hs and len(hs) <= recall.HEALTH_CAP)
    hc.save_last_brief("🩺 Стан старий\n🔴 старий рядок", now_l - timedelta(minutes=300), _hcmod.LAST_BRIEF_FILE)
    tmo = []
    recall._run_health = lambda cmd, env, timeout: (tmo.append(timeout), env.get("HEALTH_FAST"), (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, timeout)))[2]
    try:
        hs = recall.health_section("kod")
    finally:
        recall._run_health = _orh
    chk("старий кеш + таймаут: жива перевірка з таймаутом хука (11 с < 15 с хука), збій видно + застарілий звіт позначено", tmo == [recall.HEALTH_HOOK_TIMEOUT] and recall.HEALTH_HOOK_TIMEOUT < 15
        and "НЕ перевірено" in hs and "ЗАСТАРІЛИЙ" in hs and "старий рядок" in hs)
    big = "🩺 Стан: 🔴 2\n" + "\n".join(f"🟠 проблема номер {k} з довгим описом, щоб заповнити бюджет картки" for k in range(12))
    hc.save_last_brief(big, now_l - timedelta(minutes=5), _hcmod.LAST_BRIEF_FILE)
    hs = recall.health_section("kod")
    chk("довгий звіт ріжеться ЦІЛИМИ рядками в HEALTH_CAP з лічильником «ще N»", len(hs) <= recall.HEALTH_CAP and "ще " in hs and "--full" in hs and not hs.endswith("з довг"))
    # B2: довгий звіт не витісняє стан PreCompact і картку каналів
    with tempfile.TemporaryDirectory() as td2:
        _rs, _rc = recall.ROLE_STATE_DIR, recall.restore_card
        recall.ROLE_STATE_DIR = Path(td2)
        (Path(td2) / "kod.md").write_text("# Стан\n" + "\n".join(f"рядок стану {k:03d} " + "ж" * 80 for k in range(6)) + "\nКІНЕЦЬ_СТАНУ", encoding="utf-8")
        recall.restore_card = lambda role, cap=1200, **kw: "КАРТКА_КАНАЛІВ " + "к" * 700
        os.environ["PLUTUS_ROLE"] = "kod"
        try:
            ctx_txt = recall.session_context({"cwd": "C:/Users/smach", "source": "compact"})
        finally:
            recall.ROLE_STATE_DIR, recall.restore_card = _rs, _rc
            os.environ.pop("PLUTUS_ROLE", None)
    chk("B2: звіт стану + PreCompact-стан + картка каналів + ядро правил — усе вціліло у cap 3000", "КІНЕЦЬ_СТАНУ" in ctx_txt and "КАРТКА_КАНАЛІВ" in ctx_txt and "проблема номер" in ctx_txt
        and "ЯДРО ПРАВИЛ" in ctx_txt and len(ctx_txt) <= 3000)
_hcmod.LAST_BRIEF_FILE = Path(tempfile.gettempdir()) / "health_check_test_nonexistent_last.json"

# B4: сліпа перевірка не «знімає» проблем
old_state = {"open": {"vps:unit_failed:x.service": {"sev": "crit", "title": "X failed", "first": "t0", "last": "t0"}, "art:feed_stale:meta_feed.xml": {"sev": "warn", "title": "meta", "first": "t0", "last": "t0"},
                      "task:fail:T": {"sev": "warn", "title": "T", "first": "t0", "last": "t0"}}}
stale_issue = hc.issue("vps:stale", "crit", "VPS мовчить")
new, res, st = hc.diff_state([stale_issue], old_state, "t1", hc.blind_prefixes([stale_issue]))
chk("B4: «VPS мовчить» → failed-юніт VPS НЕ знято; чужі префікси (art:, task:) знімаються як звичайно",
    "vps:unit_failed:x.service" in st["open"] and sorted(x["id"] for x in res) == ["art:feed_stale:meta_feed.xml", "task:fail:T"])
broken = hc.issue("check:artifacts", "warn", "Перевірка artifacts не відпрацювала")
new, res, st = hc.diff_state([broken], old_state, "t1", hc.blind_prefixes([broken]))
chk("B4: збій перевірки artifacts → art:* лишається відкритою, не «знято»; vps/task знімаються", "art:feed_stale:meta_feed.xml" in st["open"] and "art:feed_stale:meta_feed.xml" not in [x["id"] for x in res])
new, res, st = hc.diff_state([stale_issue], st, "t2", hc.blind_prefixes([stale_issue]))
chk("B4: після відновлення знімка (без проблем) — тепер справді знято", sorted(x["id"] for x in hc.diff_state([], old_state, "t3", ())[1]) == sorted(old_state["open"]))
r = hc.check_vps(ctx(snap(generated_at=iso(5), units={"services": {}, "timers": {}, "failed": ["x.service"]})))
chk("мутація: після vps:stale знімку далі не віримо (failed-юніт зі старого знімка не з'являється)", ids(r) == {"vps:stale"})

# N3: вік коміту master — на момент знімка
r = hc.check_vps(ctx(snap(generated_at=iso(2), host_stats={"git_head": "a" * 40, "disk_used_pct": 10}), master=lambda: ("b" * 40, iso(1.9))))
chk("N3: коміт з'явився вже ПІСЛЯ знімка — не «відставання»", "vps:code_behind" not in ids(r))
r = hc.check_vps(ctx(snap(generated_at=iso(2), host_stats={"git_head": "a" * 40, "disk_used_pct": 10}), master=lambda: ("b" * 40, iso(2.9))))
chk("N3: на момент знімка коміту було 54 хв, VPS не на ньому → warn", "vps:code_behind" in ids(r))

# N4: файлу каналу нема
with tempfile.TemporaryDirectory() as td:
    chp = Path(td) / "NEW_CHANNEL.md"
    hc.post_to_channel("## [Автомат → Код] перший\nтекст\n", chp)
    chk("N4: файлу каналу нема → створюється, запис на місці", chp.exists() and "перший" in chp.read_text(encoding="utf-8"))

# N2: редакція нових форм секретів
import telegram_notify as tn  # noqa: E402
bad = ["https://api.telegram.org/bot123456789:AAHabcdefghijklmnopqrstuvwxyz0123456/sendMessage", "https://ghp_abcdefghijklmnopqrstuvwxyz0123456789@github.com/x",
       "ключ sk-ant-api03-abcdefghijklmnop", "{'Api-Key': 'SECRETVALUE123'}", "private_key=ABCSECRETDEF"]
red = [tn._redact(t) for t in bad]
chk("N2: токен бота в URL, ghp_, sk-ant-, Api-Key, private_key прибрано; звичайний текст не чіпаємо", not any(w in " ".join(red) for w in ("AAHabc", "ghp_abc", "sk-ant-api03-abc", "SECRETVALUE", "ABCSECRETDEF"))
    and tn._redact("замовлення 12345, сума 500 грн, key не задано") == "замовлення 12345, сума 500 грн, key не задано")
r = hc.group_alerts([{"at": "2026-11-01T10:00:00", "source": "x.py", "category": "error", "text": "🚨 збій https://ghp_abcdefghijklmnopqrstuvwxyz0123456789@github.com/x"}], "vps", NOW)
chk("N2: перший рядок алерта в заголовку проблеми проходить редакцію", "ghp_abc" not in r[0]["title"])

# N6/N7 vps_health: секції в try; вікно журналу — локальний час
_oh = vh.collect_host
vh.collect_host = lambda app_dir=vh.APP_DIR: (_ for _ in ()).throw(IndexError("x"))
try:
    snap_ = vh.collect(NOW, run=lambda c, timeout=30: "", app_dir="/nonexistent")
finally:
    vh.collect_host = _oh
chk("N6: збій однієї секції знімка → errors[], решта секцій є, знімок не втрачено", snap_["errors"] and snap_["errors"][0].startswith("host_stats") and snap_["units"] == {"services": {}, "timers": {}, "failed": []} and "alerts" in snap_)
chk("_age_h: наївний ISO = локальний час (мутація UTC-трактування)", abs(hc._age_h(datetime.now().replace(microsecond=0).isoformat(), datetime.now().astimezone())) < 0.01)

# --- аудит #1068 раунд 2: B5 онуки/pipe, B6 швидкий режим, B7 помилки знімка, N1–N2 ---
import time  # noqa: E402
with tempfile.TemporaryDirectory() as td:
    stub = Path(td) / "stub.py"
    stub.write_text("import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(40)'])\nprint('частковий вивід', flush=True)\ntime.sleep(40)\n", encoding="utf-8")
    t0 = time.time()
    try:
        recall._run_health([sys.executable, str(stub)], dict(os.environ), 3)
        raised = False
    except subprocess.TimeoutExpired:
        raised = True
    el = time.time() - t0
    chk("B5: онук тримає pipe, але _run_health вкладається в таймаут (гілку процесів убито), не чекає 40 с", raised and el < 12)
    ok_stub = Path(td) / "ok.py"
    ok_stub.write_text("print('🩺 нормальний вивід')", encoding="utf-8")
    out_, rc_ = recall._run_health([sys.executable, str(ok_stub)], {**os.environ, "PYTHONIOENCODING": "utf-8"}, 20)
    chk("B5: нормальний процес: stdout через тимчасовий файл читається, код 0", "нормальний вивід" in out_ and rc_ == 0)

_fast = hc.FAST
hc.FAST = True
try:
    rr = hc._run_one(ctx(), "tasks", lambda c: (_ for _ in ()).throw(subprocess.TimeoutExpired("powershell", 8)))
finally:
    hc.FAST = _fast
chk("B6: у швидкому режимі таймаут перевірки = info «не перевірено», НЕ warn-проблема (не потрапляє в канал/кеш як збій)", len(rr) == 1 and rr[0]["sev"] == "info" and rr[0]["id"] == "check:tasks")
chk("B6: у повному режимі той самий збій — warn", hc._run_one(ctx(), "tasks", lambda c: (_ for _ in ()).throw(subprocess.TimeoutExpired("p", 1)))[0]["sev"] == "warn")
chk("B6: brief показує «не перевірено» навіть для info-check (кеш не бреше «усе чисто»)", "не перевірено" in hc.brief(rr, NOW) and "усе чисто" not in hc.brief(rr, NOW))
new_, res_, st_ = hc.diff_state(rr, {"open": {"task:fail:A": {"sev": "warn", "title": "A"}}}, "t", hc.blind_prefixes(rr))
chk("B6: «не перевірено» не знімає відкритих task:*", "task:fail:A" in st_["open"] and res_ == [])

r = hc.check_vps(ctx(snap(errors=["units: OSError: x"])))
chk("B7: помилки збирання знімка → warn vps:snapshot_errors", "vps:snapshot_errors" in ids(r))
r = hc.check_vps(ctx(snap(units={"services": {}, "timers": {}, "failed": []})))
chk("B7: знімок без жодного сервісу проєкту → warn vps:no_units (порожнє ≠ «усе гаразд»)", "vps:no_units" in ids(r))
r = hc.check_vps(ctx(snap(units={"services": {"a.service": {"active": "inactive", "result": "success"}}, "timers": {}, "failed": []})))
chk("B7: нормальний знімок із сервісами — без цих двох проблем", not ({"vps:snapshot_errors", "vps:no_units"} & ids(r)))

def eva_boom():
    raise OSError("мережа")
r = hc.check_artifacts(ctx(feed_meta=lambda: meta, eva_date=eva_boom))
chk("N2: збій читання дати EVA → лише art:eva_unreadable, решта art:* на місці (тут — порожньо, бо фіди свіжі)", ids(r) == {"art:eva_unreadable"})
m5 = json.loads(json.dumps(meta)); m5["meta_feed.xml"]["generated_at"] = iso(13)
chk("N2: збій EVA не губить застарілий meta", ids(hc.check_artifacts(ctx(feed_meta=lambda: m5, eva_date=eva_boom))) == {"art:feed_stale:meta_feed.xml", "art:eva_unreadable"})
chk("N1: slug/артикул `-sk-` не калічиться; справжні ключі sk-ant-/sk-proj- — так",
    tn._redact("https://plutustoys.com.ua/p1234567-sk-konstruktor-lego-friends-sklad") == "https://plutustoys.com.ua/p1234567-sk-konstruktor-lego-friends-sklad"
    and "sk-ant-api03-abcdefghijklmnop" not in tn._redact("ключ sk-ant-api03-abcdefghijklmnop") and "sk-proj-abcdefghijklmnop12" not in tn._redact("sk-proj-abcdefghijklmnop12"))

# --- аудит #1070: сесія EVA на VPS + ескалація warn критичного календаря ---
def sess(days):
    return {"present": True, "sessionid_expires": int(NOW.timestamp() + days * 86400)}


r = hc.check_vps(ctx(snap(eva_session=sess(10))))
chk("сесія EVA на VPS: 10 діб → без проблем", "vps:eva_session" not in ids(r))
r = hc.check_vps(ctx(snap(eva_session=sess(2))))
chk("сесія EVA на VPS: 2 доби → warn vps:eva_session + потрібен власник + команди входу в підказці", "vps:eva_session" in ids(r) and r[0]["owner"] and "eva_session_to_vps" in [i for i in r if i["id"] == "vps:eva_session"][0]["hint"])
r = hc.check_vps(ctx(snap(eva_session=sess(-1))))
chk("сесія EVA на VPS: протухла → warn", "vps:eva_session" in ids(r))
chk("сесія EVA на VPS: файла нема → warn", "vps:eva_session" in ids(hc.check_vps(ctx(snap(eva_session={"present": False, "sessionid_expires": None})))))
chk("старий знімок без ключа eva_session (до цього PR) → без проблеми (немає даних ≠ збій)", "vps:eva_session" not in ids(hc.check_vps(ctx(snap()))))
crit_w = {"generated_at": iso(0.2), "events": [{"id": "eva_session", "name": "EVA", "state": "warn", "detail": "сесія спливає 2026-11-03 · 1 дн", "blocks": "EVA: імпорт", "renewal": "вхід", "escalate": True},
                                                 {"id": "other", "name": "O", "state": "warn", "detail": "d", "blocks": "x", "renewal": "", "escalate": False}]}
r = hc.check_critical(ctx(critical=lambda: crit_w))
chk("warn-подія з escalate → issue Коду (owner), без escalate → ні (нового шуму від решти календаря нема)", ids(r) == {"crit:eva_session"} and r[0]["owner"] and r[0]["sev"] == "warn")
with tempfile.TemporaryDirectory() as td:
    sf = Path(td) / "st.json"
    sf.write_text(json.dumps({"cookies": [{"name": "csrftoken", "expires": 1}, {"name": "sessionid", "expires": 1794847948.5}]}), encoding="utf-8")
    os.environ["EVA_CABINET_STATE_FILE"] = str(sf)
    try:
        c1 = vh.collect_eva_session(td)
        sf.write_text("{ не json", encoding="utf-8")
        c2 = vh.collect_eva_session(td)
        sf.write_text(json.dumps({"cookies": [{"name": "sessionid", "value": "СЕКРЕТ", "expires": -1}]}), encoding="utf-8")
        c3 = vh.collect_eva_session(td)
        os.environ["EVA_CABINET_STATE_FILE"] = str(Path(td) / "нема.json")
        c4 = vh.collect_eva_session(td)
    finally:
        os.environ.pop("EVA_CABINET_STATE_FILE", None)
chk("vps_health.collect_eva_session: лише дата sessionid (int), значень кук у знімку нема", c1 == {"present": True, "sessionid_expires": 1794847948} and "СЕКРЕТ" not in json.dumps(c3))
chk("vps_health.collect_eva_session: зіпсований/відсутній файл → present False; сесійна кука -1 → present True, дата None",
    c2 == {"present": False, "sessionid_expires": None} and c4 == {"present": False, "sessionid_expires": None} and c3 == {"present": True, "sessionid_expires": None})

# --- 04.11: власні коди виходу HealthCheck (10 = знайшла warn, 11 = знайшла crit) — не збій задачі; а 1/2 (крах/помилка запуску Python) і інші задачі — збій (аудит #1105) ---
r = hc.check_tasks(ctx(tasks=lambda: [{"n": "PlutusToys_HealthCheck", "s": "Ready", "r": 10}, {"n": "PlutusToys_HealthCheck", "s": "Ready", "r": 11}]))
chk("HealthCheck з кодом виходу 10/11 (знайдено проблеми) — НЕ «помилка задачі»", ids(r) == set())
r = hc.check_tasks(ctx(tasks=lambda: [{"n": "PlutusToys_HealthCheck", "s": "Ready", "r": 1}, {"n": "PlutusToys_HealthCheck", "s": "Ready", "r": 2}, {"n": "PlutusToys_Other", "s": "Ready", "r": 10}]))
chk("крах HealthCheck (необроблений виняток = код 1, помилка запуску = 2) лишається помилкою; код 10 в ІНШОЇ задачі — теж помилка", ids(r) == {"task:fail:PlutusToys_HealthCheck", "task:fail:PlutusToys_Other"})
import inspect as _insp  # noqa: E402
_src = _insp.getsource(hc.main)
chk("main() повертає 11/10/0 (а не 2/1/0)", "return 11 if" in _src and " else 10 if" in _src and "return 2 if" not in _src)
import service_watchdog as _sw  # noqa: E402
chk("watchdog: pdfplumber (лише локальні скрипти ПК) не дрейф залежностей; решта пакетів лишаються під контролем", "pdfplumber" in _sw.LOCAL_ONLY_PACKAGES and "playwright" not in _sw.LOCAL_ONLY_PACKAGES and "requests" not in _sw.LOCAL_ONLY_PACKAGES)

# ---- 15.11.2026 (запит SEO): свіжість доставки файлів у SEO_метрики ----
def seo(mt_ago_h, file_date=None, n=5):
    return dict(seo_metrics=lambda: {"newest_mtime": NOW.timestamp() - mt_ago_h * 3600, "latest_file_date": file_date or NOW.date().isoformat(), "files": n})


chk("SEO_метрики: свіжа доставка (1 год) → без проблем", ids(hc.check_seo_metrics(ctx(**seo(1)))) == set())
chk("SEO_метрики: ОДИН пропущений нічний запуск (розрив 12 год) НЕ дає хибної тривоги (поріг 13 год)", ids(hc.check_seo_metrics(ctx(**seo(12.0)))) == set())
chk("SEO_метрики: 14 год без доставки (два запуски поспіль пропущено) → seo:delivery_stale", ids(hc.check_seo_metrics(ctx(**seo(14)))) == {"seo:delivery_stale"})
chk("SEO_метрики: поріг = 2 інтервали доставки (6 год) + 1 год запасу, не вигаданий", hc.SEO_METRICS_MAX_AGE_H == 2 * 6 + 1)
chk("SEO_метрики: доставка свіжа, але найновіший VPS-звіт від позавчора (2 доби) → seo:vps_reports_stale", ids(hc.check_seo_metrics(ctx(**seo(1, file_date="2026-10-30")))) == {"seo:vps_reports_stale"})
chk("SEO_метрики: звіт від вчора — норма (щоденний о 06:30; доставка 08:30)", ids(hc.check_seo_metrics(ctx(**seo(1, file_date="2026-10-31")))) == set())
chk("SEO_метрики: при простроченій доставці повідомляється ОДНА проблема (не дві)", len(hc.check_seo_metrics(ctx(**seo(20, file_date="2026-10-20")))) == 1)
chk("SEO_метрики: теки/файлів нема (None) → seo:no_files", ids(hc.check_seo_metrics(ctx(seo_metrics=lambda: None))) == {"seo:no_files"} and ids(hc.check_seo_metrics(ctx(seo_metrics=lambda: {"newest_mtime": None, "latest_file_date": None, "files": 0}))) == {"seo:no_files"})
chk("seo_metrics зареєстровано в CHECKS", "seo_metrics" in [n for n, _f in hc.CHECKS])
# реальне читання тек: лише файли доставки (не copy_fix_* від інших ролей); три найновіші теки
import tempfile as _tf  # noqa: E402
import os as _os  # noqa: E402
_root = Path(_tf.mkdtemp())
for dname, files in (("2026-11-13", ["gsc_daily_2026-11-12.csv"]), ("2026-11-14", ["gsc_daily_2026-11-13.csv", "gmc_status_2026-11-13.csv"]), ("2026-11-15", ["gsc_daily_2026-11-14.csv", "copy_fix_FX164_2026-11-15.json", "ЗАПИТИ_по_картках_2026-11-15.json"])):
    (_root / dname).mkdir()
    for f in files:
        (_root / dname / f).write_text("x", encoding="utf-8")
(_root / "random_file.csv").write_text("x", encoding="utf-8")
st = hc.read_seo_metrics_state(_root)
chk("read_seo_metrics_state: файли доставки враховано (4), чужі (copy_fix_*, ЗАПИТИ_*, файли поза датованими теками) — ні; latest_file_date = 2026-11-14", st and st["files"] == 4 and st["latest_file_date"] == "2026-11-14")
chk("read_seo_metrics_state: нема теки → None без винятку", hc.read_seo_metrics_state(_root / "nope") is None)

# --- попередження збірки сайту: VPS-журнал → знімок → SEO_метрики/site_build_warnings.md (запит SEO 15.11.2026) ---
_JR = ("2026-11-15T16:22:05+0200 vps python3[10]: [build] ⚠ gift: podarunok-do-100-hrn — лише 7 товарів за правилом (< 12)\n"
       "2026-11-15T16:22:06+0200 vps python3[10]: [build] ⚠ porady: щось\n"
       "2026-11-15T16:22:09+0200 vps python3[10]: звичайний рядок без попередження\n"
       "2026-11-15T16:22:30+0200 vps systemd[1]: Finished PlutusToys site rebuild — регенерація.\n"
       "2026-11-15T14:22:05+0200 vps python3[9]: [build] ⚠ gift: podarunok-do-100-hrn — лише 7 товарів за правилом (< 12)\n"
       "2026-11-15T14:22:07+0200 vps python3[9]: [build] ⚠ token ghp_abcdefghijklmnopqrstuvwxyz0123456789ABCD leaked\n")
_seen = {}
bw = vh.collect_build_warnings(lambda c, timeout=30: (_seen.setdefault("cmd", c), _JR)[1])
chk("collect_build_warnings: команда читає journalctl -u site-rebuild.service", _seen["cmd"][0] == "journalctl" and "site-rebuild.service" in _seen["cmd"])
_texts = [w["text"] for w in bw["warnings"]]
chk("збираються лише рядки «[build] ⚠», звичайні — ні (3 унікальні тексти)", len(bw["warnings"]) == 3 and not any("звичайний" in t for t in _texts))
_g = next(w for w in bw["warnings"] if w["text"].startswith("⚠ gift: podarunok-do-100-hrn"))
chk("однакові тексти згорнуто: count=2, last_at = найновіший (16:22)", _g["count"] == 2 and _g["last_at"].startswith("2026-11-15T16:22") and "лише 7 товарів" in _g["text"])
chk("найновіші першими", bw["warnings"][0]["last_at"] >= bw["warnings"][-1]["last_at"])
chk("секрет у тексті попередження редаговано (ghp_… немає)", not any("ghp_abcdefghijklmnopqrstuvwxyz" in t for t in _texts))
chk("завершена збірка знайдена (builds_finished)", bw["builds_finished"] == ["2026-11-15T16:22:30+0200"])
chk("порожній журнал/збій journalctl → warnings=[] без винятку", vh.collect_build_warnings(lambda c, timeout=30: "")["warnings"] == [])
import tempfile as _tf2  # noqa: E402
_td2 = Path(_tf2.mkdtemp())
_snap = {"generated_at": "2026-11-15T14:31:37+00:00", "site_build_warnings": bw}
_pp = _td2 / "SEO_метрики" / "site_build_warnings.md"
chk("write_site_build_warnings: файл записано, є «лише 7 товарів» і час знімка", hc.write_site_build_warnings(_snap, _pp) and "лише 7 товарів" in _pp.read_text(encoding="utf-8") and "2026-11-15T14:31:37" in _pp.read_text(encoding="utf-8"))
chk("знімок без ключа site_build_warnings (VPS на старому коді) → False, файл не чіпаємо", hc.write_site_build_warnings({"generated_at": "x"}, _td2 / "nope.md") is False and not (_td2 / "nope.md").exists())
chk("None-знімок → False без винятку", hc.write_site_build_warnings(None, _td2 / "n2.md") is False)
_pp.with_suffix(".md.tmp").exists() and F.append("tmp-файл лишився після запису")
chk("порожні попередження → у файлі явний рядок «немає» (а не порожній файл)", hc.write_site_build_warnings({"generated_at": "x", "site_build_warnings": {"window_h": 8, "builds_finished": ["t"], "warnings": [], "unchecked": False}}, _td2 / "e.md") and "у вікні немає" in (_td2 / "e.md").read_text(encoding="utf-8"))
_unc = vh.collect_build_warnings(lambda c, timeout=30: "")
chk("порожній журнал → unchecked=True", _unc["unchecked"] is True and vh.collect_build_warnings(lambda c, timeout=30: _JR)["unchecked"] is False)
hc.write_site_build_warnings({"generated_at": "x", "site_build_warnings": _unc}, _td2 / "u.md")
_ut = (_td2 / "u.md").read_text(encoding="utf-8")
chk("аудит #1535: порожній/недоступний журнал → «НЕ ПЕРЕВІРЕНО», а не «немає»", "НЕ ПЕРЕВІРЕНО" in _ut and "Попереджень «[build] ⚠» у вікні немає" not in _ut)
hc.write_site_build_warnings({"generated_at": "x", "errors": ["site_build_warnings: RuntimeError: boom"], "site_build_warnings": {}}, _td2 / "u2.md")
_ut2 = (_td2 / "u2.md").read_text(encoding="utf-8")
chk("секція знімка збійна ({}) → «НЕ ПЕРЕВІРЕНО» і текст збою у файлі", "НЕ ПЕРЕВІРЕНО" in _ut2 and "RuntimeError" in _ut2)
chk("є попередження, але «Finished» не знайдено (інша формулювання systemd) → попередження ВСЕ ОДНО виведено", (hc.write_site_build_warnings({"generated_at": "x", "site_build_warnings": {"window_h": 8, "builds_finished": [], "warnings": [{"last_at": "t", "count": 1, "text": "⚠ gift: x"}], "unchecked": False}}, _td2 / "u3.md") and "gift: x" in (_td2 / "u3.md").read_text(encoding="utf-8")))
chk("«немає» лише коли журнал прочитано і є завершена збірка", "Попереджень «[build] ⚠» у вікні немає" in (hc.write_site_build_warnings({"generated_at": "x", "site_build_warnings": {"window_h": 8, "builds_finished": ["t"], "warnings": [], "unchecked": False}}, _td2 / "u4.md") and (_td2 / "u4.md").read_text(encoding="utf-8")))
hc.write_site_build_warnings({"generated_at": "x", "site_build_warnings": {"window_h": 8, "builds_finished": [], "warnings": [], "unchecked": False}}, _td2 / "u5.md")
_u5 = (_td2 / "u5.md").read_text(encoding="utf-8")
chk("журнал є, але «Finished» не знайдено і попереджень нема → «НЕ ПЕРЕВІРЕНО» (не «немає»)", "НЕ ПЕРЕВІРЕНО" in _u5 and "у вікні немає" not in _u5)
_c = hc.Ctx(vps_snapshot=lambda: (_snap, None))
hc.check_vps(_c)
chk("check_vps зберігає знімок у ctx.last_snapshot (без другого git fetch)", getattr(_c, "last_snapshot", None) is _snap)

print("\nFAIL:" if F else "\nOK: усі перевірки пройдені", *F, sep="\n")
sys.exit(1 if F else 0)
