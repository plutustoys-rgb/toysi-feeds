#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_telegram_buyer_chat.py — запобіжники telegram_buyer_chat.py (номер, id замовлення, файл тексту, BOM, ліміти, дедуп, журнал, dry-run) без мережі й сесії.
`python test_telegram_buyer_chat.py` → exit 0/1."""
import json
import os
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
_td = tempfile.mkdtemp()
TXT_DIR = Path(_td) / "texts"
TXT_DIR.mkdir()
os.environ["TG_BUYER_LOG_FILE"] = os.path.join(_td, "log.jsonl")
os.environ["TG_BUYER_TEXT_DIR"] = str(TXT_DIR)
os.environ["TELEGRAM_USERBOT_SESSION_FILE"] = os.path.join(_td, "nosession.txt")
os.environ.pop("TELEGRAM_USERBOT_API_ID", None)
os.environ.pop("TELEGRAM_USERBOT_API_HASH", None)
import telegram_buyer_chat as tb  # noqa: E402

F = []
PH = "+380123456789"          # синтетичний номер


def chk(n, c):
    print(("OK   " if c else "FAIL ") + n)
    if not c:
        F.append(n)


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except tb.BuyerChatError:
        return True
    return False


# --- номер
chk("+380 формат", tb.normalize_phone(PH) == PH)
chk("0XXXXXXXXX → +380", tb.normalize_phone("012 345-67-89") == PH)
chk("380XXXXXXXXX → +380", tb.normalize_phone("380123456789") == PH)
chk("дужки/пробіли", tb.normalize_phone("+380 (12) 345 67 89") == PH)
chk("@username заборонено", raises(tb.normalize_phone, "@plutustoys"))
chk("чужий код країни заборонено", raises(tb.normalize_phone, "+48123456789"))
chk("коротший заборонено", raises(tb.normalize_phone, "+38012345678"))
chk("довший заборонено", raises(tb.normalize_phone, "+3801234567890"))
chk("порожній заборонено", raises(tb.normalize_phone, ""))
chk("груповий id заборонено", raises(tb.normalize_phone, "-1001234567890"))
chk("арабо-індійські цифри заборонено (аудит #2)", raises(tb.normalize_phone, "+380" + "\u0669\u0668\u0662\u0663\u0665\u0660\u0667\u0660\u0669"))
chk("повношироки цифри заборонено (аудит #2)", raises(tb.normalize_phone, "0\uff19\uff18\uff12\uff13\uff15\uff10\uff17\uff10\uff19"))

# --- заборонені адресати
chk("службовий номер сайту заборонено", raises(tb.check_phone_allowed, "+380730150815"))
chk("менеджер Toysi заборонено", raises(tb.check_phone_allowed, "+380504287634"))
chk("власний номер акаунта заборонено (по me.phone)", raises(tb.check_phone_allowed, PH, "380123456789"))
chk("звичайний покупець дозволено", not raises(tb.check_phone_allowed, PH, "380730150815"))

# --- id замовлення
chk("order prom_443698513", tb.validate_order_id("prom_443698513") == "prom_443698513")
chk("order rozetka_913410285", tb.validate_order_id("rozetka_913410285") == "rozetka_913410285")
chk("order без префікса площадки заборонено (аудит #3)", raises(tb.validate_order_id, "abc"))
chk("order порожній заборонено", raises(tb.validate_order_id, ""))
chk("order з пробілами/мусором заборонено", raises(tb.validate_order_id, "prom_1 ;rm -rf"))

# --- маска
chk("маска ховає все, крім 4 цифр", tb.mask_phone(PH) == "…6789" and "12345" not in tb.mask_phone(PH))

# --- файл тексту (аудит #1, #6)
(TXT_DIR / "ok.txt").write_text("Добрий день!", encoding="utf-8")
(TXT_DIR / "bom.txt").write_bytes(b"\xef\xbb\xbf" + "З BOM".encode("utf-8"))
(Path(_td) / "outside.txt").write_text("поза текою", encoding="utf-8")
(TXT_DIR / "script.py").write_text("x", encoding="utf-8")
chk("текст із теки читається (відносний шлях)", tb.read_text_file("ok.txt") == "Добрий день!")
chk("текст із теки читається (абсолютний шлях)", tb.read_text_file(str(TXT_DIR / "ok.txt")) == "Добрий день!")
chk("BOM прибирається", tb.read_text_file("bom.txt") == "З BOM")
chk("файл поза текою заборонено", raises(tb.read_text_file, str(Path(_td) / "outside.txt")))
chk("шлях з .. назовні заборонено", raises(tb.read_text_file, "../outside.txt"))
chk("не .txt заборонено", raises(tb.read_text_file, "script.py"))
chk("сесія/.env як файл тексту заборонено", raises(tb.read_text_file, r"C:\Users\smach\rozetka_agent\.local_secrets\telegram_userbot_session.txt") and raises(tb.read_text_file, r"C:\Users\smach\rozetka_agent\.env"))
chk("неіснуючий файл = помилка", raises(tb.read_text_file, "nope.txt"))

# --- ліміти тексту й доби
chk("порожній текст заборонено", raises(tb.check_send_allowed, "   ", 0))
chk("надто довгий текст заборонено", raises(tb.check_send_allowed, "x" * (tb.MAX_TEXT_LEN + 1), 0))
chk("текст на межі дозволено", not raises(tb.check_send_allowed, "x" * tb.MAX_TEXT_LEN, 0))
chk("ліміт: MAX-1 дозволено", not raises(tb.check_send_allowed, "ok", tb.MAX_SENDS_PER_DAY - 1))
chk("ліміт: MAX заборонено", raises(tb.check_send_allowed, "ok", tb.MAX_SENDS_PER_DAY))

# --- журнал: ліміт рахує СПРОБИ (аудит #5), дедуп по (номер, sha)
log = Path(os.environ["TG_BUYER_LOG_FILE"])
chk("порожній журнал = 0", tb.count_today("send_attempt", log, "2026-11-30") == 0)
rows = [
    {"ts": "2026-11-30T10:00:00", "action": "send_attempt", "phone": "…6789", "sha": "aaa"},
    {"ts": "2026-11-30T10:00:01", "action": "send", "ok": True, "phone": "…6789", "sha": "aaa"},
    {"ts": "2026-11-30T11:00:00", "action": "send_attempt", "phone": "…1111", "sha": "bbb"},     # невдала спроба (номера нема в Telegram) — теж рахується
    {"ts": "2026-11-30T12:00:00", "action": "read"},
    {"ts": "2026-11-29T23:59:00", "action": "send_attempt", "phone": "…2222", "sha": "ccc"},       # вчора — не рахується
]
log.write_text("\n".join(json.dumps(r) for r in rows) + "\nне json\n[1,2]\n", encoding="utf-8")
chk("рахуються всі спроби за дату (биті/нe-dict рядки ігноруються)", tb.count_today("send_attempt", log, "2026-11-30") == 2)
chk("читання рахуються окремо", tb.count_today("read", log, "2026-11-30") == 1)
chk("дедуп: той самий текст тому самому номеру вже надсилався", tb.already_sent(PH, "aaa", log))
chk("дедуп: інший текст — не вважається повтором", not tb.already_sent(PH, "zzz", log))
chk("дедуп: невдала спроба не вважається надісланим", not tb.already_sent("+380000001111", "bbb", log))

# --- sanitize вхідного тексту (аудит #8)
s = tb.sanitize_incoming("рядок1\n\x1b[31mчервоне\x00\u202eбуд\u202c" + "x" * 900)
chk("керівні/bidi-символи й ANSI прибрано", "\x1b" not in s and "\x00" not in s and "\u202e" not in s)
chk("переноси → «/», довжина обмежена", " / " in s and len(s) <= tb.READ_TEXT_CUT)
chk("порожній текст → [не текст]", tb.sanitize_incoming("") == "[не текст]")

# --- dry-run без --yes: нічого не шле й не пише в журнал
before = log.read_text(encoding="utf-8")
rc = tb.cmd_send(PH, "prom_443698513", "ok.txt", False)
chk("send без --yes = показ, код 0", rc == 0)
chk("send без --yes не пише в журнал", log.read_text(encoding="utf-8") == before)
chk("dry-run теж відхиляє заборонений номер", raises(tb.cmd_send, "+380730150815", "prom_443698513", "ok.txt", False))
chk("dry-run теж відхиляє файл поза текою", raises(tb.cmd_send, PH, "prom_443698513", str(Path(_td) / "outside.txt"), False))
# повтор того самого тексту без --again заборонено (sha реального тексту)
import hashlib  # noqa: E402
sha_ok = hashlib.sha256("Добрий день!".encode("utf-8")).hexdigest()[:16]
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps({"ts": "2026-11-30T09:00:00", "action": "send", "ok": True, "phone": tb.mask_phone(PH), "sha": sha_ok}) + "\n")
chk("повтор того самого тексту без --again заборонено", raises(tb.cmd_send, PH, "prom_443698513", "ok.txt", False))
chk("з --again дозволено (dry-run)", tb.cmd_send(PH, "prom_443698513", "ok.txt", False, True) == 0)
# без сесії/ключів → зрозуміла помилка (а не крах); ключі в тесті прибрано з env
chk("send --yes без ключів/сесії = BuyerChatError", raises(tb.cmd_send, PH, "prom_443698513", "bom.txt", True))
chk("read без ключів/сесії = BuyerChatError", raises(tb.cmd_read, PH, "prom_443698513", 5))
os.environ["TELEGRAM_USERBOT_API_ID"] = "не-число"
os.environ["TELEGRAM_USERBOT_API_HASH"] = "h"
try:
    tb._client()
    bad = False
except tb.BuyerChatError as e:
    bad = "не-число" not in str(e)           # значення з .env НЕ потрапляє в повідомлення (аудит #7)
chk("некоректний API_ID → BuyerChatError без значення в тексті", bad)
os.environ.pop("TELEGRAM_USERBOT_API_ID"); os.environ.pop("TELEGRAM_USERBOT_API_HASH")

# --- аргументи командного рядка: --order/--file обов'язкові (argparse)
for argv in (["send", "--phone", PH, "--file", "ok.txt"], ["send", "--phone", PH, "--order", "prom_443698513"], ["read", "--phone", PH]):
    old = sys.argv
    sys.argv = ["telegram_buyer_chat.py"] + argv
    try:
        try:
            tb.main()
            ok = False
        except SystemExit as e:
            ok = e.code == 2
    finally:
        sys.argv = old
    chk(f"обов'язковий аргумент: {' '.join(argv[:1] + argv[3:4])} без пропущеного → код 2", ok)

print(f"\n{'ВСІ ТЕСТИ ПРОЙДЕНО' if not F else 'ПРОВАЛЕНО: ' + str(len(F))}")
sys.exit(1 if F else 0)
