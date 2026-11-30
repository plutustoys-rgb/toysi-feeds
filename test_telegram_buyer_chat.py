#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_telegram_buyer_chat.py — запобіжники telegram_buyer_chat.py (номер, id замовлення, файл тексту, BOM, ліміти, дедуп, --sha, журнал, dry-run) без мережі й сесії.
`python test_telegram_buyer_chat.py` → exit 0/1."""
import contextlib
import hashlib
import io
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
NL = chr(10)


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


def quiet(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        r = fn(*a, **k)
    return r, buf.getvalue()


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
chk("арабо-індійські цифри заборонено", raises(tb.normalize_phone, "+380" + "\u0669\u0668\u0662\u0663\u0665\u0660\u0667\u0660\u0669"))
chk("повношироки цифри заборонено", raises(tb.normalize_phone, "0\uff19\uff18\uff12\uff13\uff15\uff10\uff17\uff10\uff19"))

# --- заборонені адресати
chk("службовий номер сайту заборонено", raises(tb.check_phone_allowed, "+380730150815"))
chk("менеджер Toysi заборонено", raises(tb.check_phone_allowed, "+380504287634"))
chk("власний номер акаунта заборонено (по me.phone)", raises(tb.check_phone_allowed, PH, "380123456789"))
chk("звичайний покупець дозволено", not raises(tb.check_phone_allowed, PH, "380730150815"))
chk("порожній власний номер = fail-closed", raises(tb.check_phone_allowed, PH, "") and raises(tb.check_phone_allowed, PH, "  "))
chk("власний номер невідомий (None, dry-run) — не блокує", not raises(tb.check_phone_allowed, PH))

# --- id замовлення
chk("order prom_443698513", tb.validate_order_id("prom_443698513") == "prom_443698513")
chk("order rozetka_913410285", tb.validate_order_id("rozetka_913410285") == "rozetka_913410285")
chk("order без префікса площадки заборонено", raises(tb.validate_order_id, "abc"))
chk("order порожній заборонено", raises(tb.validate_order_id, ""))
chk("order з пробілами/мусором заборонено", raises(tb.validate_order_id, "prom_1 ;rm -rf"))

# --- маска і хеш номера
chk("маска ховає все, крім 4 цифр", tb.mask_phone(PH) == "…6789" and "12345" not in tb.mask_phone(PH))
chk("phone_hash: різні номери з однаковими 4 кінцівками мають різні хеші", tb.phone_hash("+380123456789") != tb.phone_hash("+380999996789"))
chk("phone_hash не містить номера", "380123456789" not in tb.phone_hash(PH))

# --- файл тексту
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
chk("UNC-шлях відхиляється ДО resolve (NTLM)", raises(tb.read_text_file, chr(92) * 2 + "evil-host" + chr(92) + "share" + chr(92) + "x.txt") and raises(tb.read_text_file, "//evil-host/share/x.txt"))

# --- ліміти тексту й доби
chk("порожній текст заборонено", raises(tb.check_send_allowed, "   ", 0))
chk("надто довгий текст заборонено", raises(tb.check_send_allowed, "x" * (tb.MAX_TEXT_LEN + 1), 0))
chk("текст на межі дозволено", not raises(tb.check_send_allowed, "x" * tb.MAX_TEXT_LEN, 0))
chk("ліміт: MAX-1 дозволено", not raises(tb.check_send_allowed, "ok", tb.MAX_SENDS_PER_DAY - 1))
chk("ліміт: MAX заборонено", raises(tb.check_send_allowed, "ok", tb.MAX_SENDS_PER_DAY))

# --- журнал: ліміт рахує СПРОБИ, дедуп по (хеш номера, sha)
log = Path(os.environ["TG_BUYER_LOG_FILE"])
chk("порожній журнал = 0", tb.count_today("send_attempt", log, "2026-11-30") == 0)
PHH = tb.phone_hash(PH)
rows = [
    {"ts": "2026-11-30T10:00:00", "action": "send_attempt", "phone": "…6789", "phone_h": PHH, "sha": "aaa"},
    {"ts": "2026-11-30T10:00:01", "action": "send", "ok": True, "phone": "…6789", "phone_h": PHH, "sha": "aaa"},
    {"ts": "2026-11-30T11:00:00", "action": "send_attempt", "phone": "…1111", "phone_h": tb.phone_hash("+380000001111"), "sha": "bbb"},
    {"ts": "2026-11-30T12:00:00", "action": "read"},
    {"ts": "2026-11-29T23:59:00", "action": "send_attempt", "phone": "…2222", "phone_h": tb.phone_hash("+380000002222"), "sha": "ccc"},
]
log.write_text(NL.join(json.dumps(r) for r in rows) + NL + "не json" + NL + "[1,2]" + NL, encoding="utf-8")
chk("рахуються всі спроби за дату (биті/не-dict рядки ігноруються)", tb.count_today("send_attempt", log, "2026-11-30") == 2)
chk("читання рахуються окремо", tb.count_today("read", log, "2026-11-30") == 1)
chk("дедуп: той самий текст тому самому номеру вже надсилався", tb.already_sent(PH, "aaa", log))
chk("дедуп: інший текст — не повтор", not tb.already_sent(PH, "zzz", log))
chk("дедуп: спроба без підтвердженого результату теж вимагає --again", tb.already_sent("+380000001111", "bbb", log))
chk("дедуп: інший покупець з тими ж 4 кінцівками — не хибний збіг", not tb.already_sent("+380999991111", "bbb", log))
chk("журнал не містить повного номера", "380123456789" not in log.read_text(encoding="utf-8"))

# --- sanitize вхідного тексту
s = tb.sanitize_incoming("рядок1" + NL + chr(27) + "[31mчервоне" + chr(0) + "\u202eбуд\u202c" + "x" * 900)
chk("керівні/bidi-символи й ANSI прибрано", chr(27) not in s and chr(0) not in s and "\u202e" not in s)
chk("переноси → «/», довжина обмежена", " / " in s and len(s) <= tb.READ_TEXT_CUT)
chk("порожній текст → [не текст]", tb.sanitize_incoming("") == "[не текст]")
inv = tb.sanitize_incoming("a\u200bb\u2060c\ufeffd\u00ade\u2028f\x85g\x9bh\U000e0041\U000e007fi")
chk("невидимі символи (ZWSP/WJ/BOM/SHY/LS/C1/tag U+E00xx) прибрано", inv == "abcdefghi")

# --- dry-run без --yes: нічого не шле й не пише в журнал
sha_ok = hashlib.sha256("Добрий день!".encode("utf-8")).hexdigest()[:16]
before = log.read_text(encoding="utf-8")
rc, out = quiet(tb.cmd_send, PH, "prom_443698513", "ok.txt", False)
chk("send без --yes = показ, код 0", rc == 0)
chk("показ підказує --sha для відправки", "--yes --sha " + sha_ok in out)
chk("send без --yes не пише в журнал", log.read_text(encoding="utf-8") == before)
chk("dry-run відхиляє заборонений номер", raises(tb.cmd_send, "+380730150815", "prom_443698513", "ok.txt", False))
chk("dry-run відхиляє файл поза текою", raises(tb.cmd_send, PH, "prom_443698513", str(Path(_td) / "outside.txt"), False))
# повтор того самого тексту без --again заборонено
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps({"ts": "2026-11-30T09:00:00", "action": "send", "ok": True, "phone": tb.mask_phone(PH), "phone_h": PHH, "sha": sha_ok}) + NL)
chk("повтор того самого тексту без --again заборонено", raises(tb.cmd_send, PH, "prom_443698513", "ok.txt", False))
chk("з --again дозволено (dry-run)", quiet(tb.cmd_send, PH, "prom_443698513", "ok.txt", False, True)[0] == 0)

# --- --yes прив'язаний до показаного тексту (--sha); без ключів/сесії → зрозуміла помилка
sha_bom = hashlib.sha256("З BOM".encode("utf-8")).hexdigest()[:16]
chk("--yes без --sha заборонено", raises(tb.cmd_send, PH, "prom_443698513", "bom.txt", True))
chk("--yes з неправильним --sha заборонено", raises(tb.cmd_send, PH, "prom_443698513", "bom.txt", True, False, "deadbeefdeadbeef"))
chk("--yes з правильним --sha, але без ключів/сесії = BuyerChatError", raises(tb.cmd_send, PH, "prom_443698513", "bom.txt", True, False, sha_bom))
chk("read без ключів/сесії = BuyerChatError", raises(tb.cmd_read, PH, "prom_443698513", 5))
_src = Path(tb.__file__).read_text(encoding="utf-8")
chk("send_message з parse_mode=None (без Markdown)", "send_message(u, text, link_preview=False, parse_mode=None)" in _src)
os.environ["TELEGRAM_USERBOT_API_ID"] = "не-число"
os.environ["TELEGRAM_USERBOT_API_HASH"] = "h"
try:
    tb._client()
    bad = False
except tb.BuyerChatError as e:
    bad = "не-число" not in str(e)           # значення з .env НЕ потрапляє в повідомлення
chk("некоректний API_ID → BuyerChatError без значення в тексті", bad)
os.environ["TELEGRAM_USERBOT_API_ID"] = "\u00b2"          # «²».isdigit() == True, але не ASCII
try:
    tb._client()
    bad = False
except tb.BuyerChatError as e:
    bad = "\u00b2" not in str(e)
chk("API_ID з не-ASCII «цифрою» відхиляється ДО int()", bad)
os.environ.pop("TELEGRAM_USERBOT_API_ID")
os.environ.pop("TELEGRAM_USERBOT_API_HASH")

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
    chk(f"обов'язковий аргумент відсутній ({argv[0]} без {'--order' if '--order' not in argv else '--file' if argv[0] == 'send' else '--order'}) → код 2", ok)

print(NL + ("ВСІ ТЕСТИ ПРОЙДЕНО" if not F else "ПРОВАЛЕНО: " + str(len(F))))
sys.exit(1 if F else 0)
