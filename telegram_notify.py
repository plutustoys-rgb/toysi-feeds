import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import requests
from dotenv import load_dotenv

import telegram_triage

load_dotenv()

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID    = os.environ.get("TELEGRAM_CHAT_ID", "")
REQUEST_TIMEOUT     = 15

# ВИПРАВЛЕНО (2026-07-16, задача власниці — прогалина звітності, задача
# #32 мала це закрити для ВСІХ автоматизацій, але торкнулась лише
# конкретних скриптів): усі 10+ скриптів проєкту (service_watchdog.py,
# order_router.py, daily_report.py, prom_catalog_auditor.py,
# prom_competitor_pricer.py, prom_catalog_sync.py, prom_chat_bot.py,
# deadline_reminder.py, telegram_outbox_processor.py,
# generate_rozetka_feed.py) шлють алерти ЛИШЕ в Telegram — жоден рядок
# не дублювався у спільну Windows-папку, тож усе, що не потрапило явним
# файлом-звітом, було видно лише в телефоні власниці, не в терміналі/
# спільній папці, де вона фактично працює з Code Desktop.
#
# Централізовано ТУТ, а не в кожному з 10 скриптів окремо — САМЕ ЦЯ
# функція є єдиною точкою, через яку проходить кожне повідомлення,
# незалежно від того, який скрипт його викликав. Будь-який майбутній
# скрипт, що викличе send_telegram_message(), автоматично отримує це
# дублювання безкоштовно, без окремого патчу.
#
# Пишемо у append-only telegram_alerts.md В /opt/plutustoys/reports/
# (той самий каталог, що вже читає shared-folder-report-sync
# scheduled task) — НЕЗАЛЕЖНО від того, чи сам виклик до Telegram API
# вдався: мережевий збій Telegram не повинен означати "звіту в
# спільній папці теж не буде", інакше саме в момент, коли найважливіше
# щось побачити (Telegram недоступний), запис і туди пропаде.
ALERTS_LOG_FILE = Path(__file__).parent / "reports" / "telegram_alerts.md"


def _log_alert_to_shared_folder(text: str, note: str = "") -> None:
    """Best-effort — збій запису у файл НІКОЛИ не повинен зламати виклик,
    що надсилає реальний Telegram-алерт (той самий принцип, що й
    continue-on-error для допоміжних кроків в update-feeds.yml)."""
    try:
        ALERTS_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        source = os.path.basename(sys.argv[0]) if sys.argv else "?"
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(ALERTS_LOG_FILE, "a", encoding="utf-8") as f:
            if note:
                text = f"{text}\n\n{note}"  # позначка ПІСЛЯ тексту: telegram_digest класифікує за першим рядком (аудит #643 M1)
            f.write(f"## {timestamp} — {source}\n\n{text}\n\n---\n\n")
    except OSError as e:
        print(f"[telegram] Не вдалося дописати у {ALERTS_LOG_FILE}: {e}", file=sys.stderr)


# РЕДАКЦІЯ СЕКРЕТІВ (12.10.2026: у Telegram потрапив сирий заголовок cookie кабінету Prom — текст виключення Playwright «Call log» несе заголовки запиту).
# Єдина точка: кожне повідомлення проходить _redact ДО журналу й ДО відправки. Не покладаємось на те, що джерело саме не вставить секрет у {e}.
_SECRET_HEADER_RE = re.compile(r"(?im)^([ \t]*(?:-[ \t]*)?(?:set-)?(?:cookie|authorization|proxy-authorization|x-api-key|x-auth-token)[ \t]*:)[^\n]*")
_SECRET_JSON_RE = re.compile(r"(?i)(\"(?:(?:access_|refresh_|csrf_)?token|password|secret|api_?key|authorization|cookie)\"[ \t]*:[ \t]*)\"[^\"\n]*\"")
_SECRET_KV_RE = re.compile(r"(?i)\b((?:evo)?auth|access[_-]?token|refresh[_-]?token|api[_-]?key|apikey|secret|password|passwd|csrf[_-]?token|session[_-]?id|sessionid|sid|token)=([^\s;&\"']+)")
_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{12,}")
# Форми, яких не ловили вище (аудит #1068 N2): токен Telegram-бота в URL `/bot123:AAH…/`, GitHub-токени `ghp_/gho_/github_pat_`, ключі `sk-…`,
# заголовки/поля `Api-Key: …`, `private_key=…`. Знімок VPS і канал «Автомат → Код» дають цим текстам нові виходи — закриваємо в єдиній точці.
_TG_BOT_RE = re.compile(r"/bot\d{6,}:[A-Za-z0-9_-]{20,}")
_PREFIXED_TOKEN_RE = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-(?:ant|proj|live|test)-[A-Za-z0-9_-]{16,})")
_APIKEY_FIELD_RE = re.compile(r"(?i)([\"']?(?:x-)?(?:api[-_]?key|private[-_]?key)[\"']?\s*[:=]\s*)[\"']?[^\s\"',;}]+")


def _redact(text: str) -> str:
    """Прибирає секрети з тексту повідомлення: рядки заголовків Cookie/Authorization (значення однорядкове; наступні рядки call log НЕ чіпаємо), JSON-пари "token": "…", пари ім'я=значення для токенів/ключів/паролів,
    Bearer/Basic. Решту тексту не чіпає."""
    if not text:
        return text
    out = _SECRET_HEADER_RE.sub(lambda m: f"{m.group(1)} [прибрано]", text)
    out = _SECRET_JSON_RE.sub(lambda m: f'{m.group(1)}"[прибрано]"', out)
    out = _SECRET_KV_RE.sub(lambda m: f"{m.group(1)}=[прибрано]", out)
    out = _BEARER_RE.sub(lambda m: f"{m.group(1)} [прибрано]", out)
    out = _TG_BOT_RE.sub("/bot[прибрано]", out)
    out = _PREFIXED_TOKEN_RE.sub("[прибрано]", out)
    return _APIKEY_FIELD_RE.sub(lambda m: f"{m.group(1)}[прибрано]", out)


def notify_new_order(platform: str, order_id, total, items_count: int, payment: str = "", test: bool = False, note: str = "") -> None:
    """Єдине повідомлення, яке йде власнику в Telegram (режим «лише замовлення», telegram_triage): надходження нового замовлення. БЕЗ персональних даних
    (ім'я, телефон, адреса не включаємо). Ніколи не кидає виняток: збій сповіщення не повинен зламати прийом замовлення."""
    try:
        pay = {"cod": "накладений платіж", "prepaid": "передоплата"}.get(payment or "", payment or "")
        try:
            amount = f"{float(total):.0f} грн"
        except (TypeError, ValueError):
            amount = "сума невідома"
        send_telegram_message(f"🛒 Нове замовлення · {platform} №{order_id} · {amount} · {items_count} поз." + (f" · {pay}" if pay else "")
                              + (" · ТЕСТ LiqPay (пісочниця): у Toysi НЕ передається, чек НЕ видається" if test else "") + (f" · {note}" if note else ""))
    except Exception as e:  # noqa: BLE001
        print(f"[telegram] сповіщення про нове замовлення не надіслано: {type(e).__name__}", file=sys.stderr)


def send_telegram_message(text: str, log_text: str | None = None) -> bool:
    """Надсилає повідомлення власнику через PlutusToysBot. Повертає True при успіху.

    Дублює КОЖЕН виклик (незалежно від успіху самого надсилання) у
    reports/telegram_alerts.md — див. коментар над ALERTS_LOG_FILE вище.

    Сито (telegram_triage.py): інформаційні повідомлення НЕ йдуть у Telegram (лишаються в журналі з позначкою), повторювані збої — раз на добу.
    Для заглушених повертає True — «доставку не вимагали» (виклики з ретраєм не зациклюються)."""
    text = _redact(text)   # секрети не потрапляють ні в Telegram, ні в журнал
    _jt = _redact(log_text) if log_text is not None else text      # що саме писати в журнал (одноразові посилання з токеном у журнал НЕ кладемо)
    if telegram_triage.orders_only_enabled() and not (telegram_triage.is_order_arrival(text) or telegram_triage.is_owner_critical(text) or telegram_triage.is_rt_chain_alert(text) or telegram_triage.is_epicentr_alert(text) or telegram_triage.is_site_order_status(text) or telegram_triage.is_review_link(text)):
        _log_alert_to_shared_folder(_jt, note="[не надіслано в Telegram: режим «лише замовлення»]")
        return True        # «доставку не вимагали» (як і для заглушених ситом): виклики з ретраєм не зациклюються
    source = os.path.basename(sys.argv[0]) if sys.argv else "?"
    rule_id, action = telegram_triage.classify(source, text)
    if action == "throttle" and _triage_in_cooldown(rule_id):
        action = "mute"
    if action == "mute":
        _log_alert_to_shared_folder(_jt, note=f"[не надіслано в Telegram: правило {rule_id}]")
        return True
    _log_alert_to_shared_folder(_jt)

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print(
            "[telegram] TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID не задані в .env — повідомлення не надіслано",
            file=sys.stderr,
        )
        return False

    try:
        response = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": text},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        print(f"[telegram] Помилка з'єднання: {e}", file=sys.stderr)
        return False

    try:
        data = response.json()
    except ValueError:
        print(f"[telegram] Невалідна відповідь (не JSON): {response.text[:300]}", file=sys.stderr)
        return False

    if not data.get("ok"):
        print(f"[telegram] Telegram API відхилив повідомлення: {data}", file=sys.stderr)
        return False

    if action == "throttle":
        _triage_mark_sent(rule_id)  # вікно тиші стартує лише від РЕАЛЬНО доставленого
    return True


# Стан тротлінгу повторюваних алертів: {dedup_key: last_epoch}. Поряд з
# telegram_alerts.md у reports/ (той самий каталог, уже писабельний на VPS).
ALERT_THROTTLE_FILE = Path(__file__).parent / "reports" / ".alert_throttle.json"


def send_throttled_alert(dedup_key: str, text: str, cooldown_sec: int = 3 * 60 * 60) -> bool:
    """Як send_telegram_message, але не частіше ніж раз на cooldown_sec для одного
    dedup_key. Для повторюваних збоїв, які перевіряються щоцикл (напр. протух токен —
    order-pipeline біжить кожні ~15 хв): БЕЗ тротлінгу це 96 однакових алертів/добу
    (власник замутить), а зовсім без алерту — тиха втрата (інцидент 904194938,
    2026-08-25: живе замовлення висіло годинами невидимим). Тротлінг тримає баланс:
    гучно попереджає, але не спамить.

    Стан — reports/.alert_throttle.json. Помилка читання/запису стану НЕ блокує сам
    алерт (best-effort: краще зайвий алерт, ніж пропущений). Повертає True, якщо
    повідомлення реально надіслано цього разу (поза вікном тиші)."""
    now = time.time()
    state = {}
    try:
        with open(ALERT_THROTTLE_FILE, encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            state = loaded
    except (OSError, ValueError):
        state = {}

    last = state.get(dedup_key)
    if isinstance(last, (int, float)) and (now - last) < cooldown_sec:
        return False  # у вікні тиші для цього ключа — не шлемо повторно

    sent = send_telegram_message(text)
    state[dedup_key] = now
    try:
        ALERT_THROTTLE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(ALERT_THROTTLE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except OSError as e:
        print(f"[telegram] не вдалося зберегти стан тротлінгу {ALERT_THROTTLE_FILE}: {e}", file=sys.stderr)
    return sent


def _triage_in_cooldown(rule_id: str) -> bool:
    """True, якщо для правила сита (THROTTLE) уже надсилали менше ніж COOLDOWN тому. Помилка читання стану → НЕ в вікні (краще зайве, ніж пропущене)."""
    try:
        with open(ALERT_THROTTLE_FILE, encoding="utf-8") as f:
            last = (json.load(f) or {}).get("triage:" + rule_id)
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(last, (int, float)) and (time.time() - last) < telegram_triage.COOLDOWN_SEC


def _triage_mark_sent(rule_id: str) -> None:
    state = {}
    try:
        with open(ALERT_THROTTLE_FILE, encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            state = loaded
    except (OSError, ValueError):
        state = {}
    now = time.time()
    state["triage:" + rule_id] = now
    for k in [k for k, v in state.items()
              if k.startswith("triage:") and isinstance(v, (int, float)) and now - v > 7 * 24 * 3600]:
        del state[k]  # ключі за id замовлень не мають накопичуватись вічно (аудит #643 F5)
    try:
        ALERT_THROTTLE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(ALERT_THROTTLE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except OSError as e:
        print(f"[telegram] не вдалося зберегти стан сита {ALERT_THROTTLE_FILE}: {e}", file=sys.stderr)
