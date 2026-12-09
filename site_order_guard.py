# -*- coding: utf-8 -*-
"""site_order_guard.py — захист замовлень сайту від ботів і шахраїв (рішення власника 09.12.2026).

ПРИВІД (журнал Apache + orders.db на VPS, read-only, 09.12.2026): з IP 176.111.37.5 (curl/8.14.1) ~335 запитів — пошук .env/.git/backup, path traversal на /api/order/paid і
/api/np/city — і 3 фейкові замовлення («Ivan Test», «Test Buyer»). Накладене PT-710016 само пішло в Toysi (замовлення 100463165): COD форвардиться автоматично, ліміт 5/хв це не ловить.

ТРИ ШАРИ (чисті функції, тестуються без мережі: test_site_order_guard.py):
 1. блок IP (BLOCKED_IPS_DEFAULT + env SITE_BLOCKED_IPS) — для всіх /api/*;
 2. «замовлення лише з нашої сторінки у браузері»: Origin або Referer — наш сайт, User-Agent не скриптовий. Виміряно (access_log 15.11–09.12): усі 15 законних POST /api/order мали Referer = наш сайт і браузерний UA;
    усі 27 скриптових (curl) — Referer «-». Підробити заголовки може будь-хто, тому цього мало → шар 3;
 3. утримання підозрілого замовлення (status 'held_review'): тестові імена/пошта/телефони. Замовлення ЗБЕРІГАЄТЬСЯ, але order_router його не передає (orders_db.get_orders_ready_to_forward виключає 'held_review'),
    у Telegram іде сповіщення, у панелі власника — червоний рядок із кнопками «Скасувати» / «Це справжнє — відпустити».
Режим шару 2: SITE_ORDER_GUARD=enforce (за замовчуванням) | log (лише рахує й пише в лог — для відкату без деплою коду)."""
import os
import re

BLOCKED_IPS_DEFAULT = ("176.111.37.5",)          # curl-зондування 08–09.12.2026 (журнал Apache): .env/.git/traversal + 3 фейкові замовлення
ALLOWED_HOSTS_DEFAULT = ("plutustoys.com.ua", "www.plutustoys.com.ua")
HOLD_STATUS = "held_review"                       # без «error/failed/cancel» у назві: orders_admin._stage_base реагує на ці підрядки

# Скриптові клієнти. Браузери (в т.ч. вбудовані Instagram/Facebook/Telegram) завжди кажуть «Mozilla/…»; жодного з цих слів у законних UA нема (виміряно на 15 законних замовленнях).
_SCRIPT_UA = re.compile(r"^(curl|wget|python|go-http|java|libwww|okhttp|axios|node-fetch|postman|insomnia|httpie|aiohttp|httpx|scrapy|powershell)|\bbot\b|(?:google|bing|yandex|semrush|ahrefs|telegram)bot|spider|crawl", re.I)

_TEST_NAME_TOKENS = {"test", "tester", "testing", "pentest", "тест", "тестовий", "тестова", "тестовый", "тестер", "asdf", "qwe", "qwerty", "fake", "xxx", "aaa", "admin", "hacker"}
_TEST_EMAIL_DOMAINS = {"example.com", "example.org", "example.net", "test.com", "mailinator.com", "b.co"}
_TEST_EMAIL_LOCAL = {"test", "tester", "asdf", "qwerty", "fake", "admin"}


def _blocked_ips() -> set:
    extra = {x.strip() for x in (os.environ.get("SITE_BLOCKED_IPS") or "").split(",") if x.strip()}
    return set(BLOCKED_IPS_DEFAULT) | extra


def is_blocked_ip(ip: str) -> bool:
    return bool(ip) and ip in _blocked_ips()


def guard_mode() -> str:
    return "log" if (os.environ.get("SITE_ORDER_GUARD") or "").strip().lower() == "log" else "enforce"


def _allowed_hosts() -> set:
    extra = {x.strip().lower() for x in (os.environ.get("SITE_ALLOWED_HOSTS") or "").split(",") if x.strip()}
    return set(ALLOWED_HOSTS_DEFAULT) | extra


def _host_of(url: str) -> str:
    m = re.match(r"^https?://([^/:?#]+)", (url or "").strip(), re.I)
    return m.group(1).lower() if m else ""


def request_block_reason(headers) -> str:
    """→ '' (пропустити) або причина відмови. headers — будь-що з .get(name) (http.server Message, dict).
    Origin АБО Referer мають бути з нашого хоста; UA — непорожній і не скриптовий."""
    ua = (headers.get("User-Agent") or "").strip()
    if not ua:
        return "порожній User-Agent"
    if _SCRIPT_UA.search(ua):
        return "скриптовий User-Agent: " + ua[:40]
    hosts = _allowed_hosts()
    if _host_of(headers.get("Origin") or "") in hosts or _host_of(headers.get("Referer") or "") in hosts:
        return ""
    return "Origin/Referer не з нашого сайту"


def _digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def _phone_is_dummy(phone) -> bool:
    d = _digits(phone)
    d = d[-9:] if len(d) >= 9 else d
    if len(d) < 7:
        return False
    if re.search(r"(\d)\1{4,}", d):                                   # 5+ однакових поспіль
        return True
    for i in range(len(d) - 5):                                       # зростаюча/спадна послідовність із 6+ цифр
        w = d[i:i + 6]
        steps = {int(w[j + 1]) - int(w[j]) for j in range(5)}
        if steps == {1} or steps == {-1}:
            return True
    return False


def suspicious_order_reason(order: dict) -> str:
    """→ '' або причина утримання. Лише явні ознаки тестового/фейкового замовлення; справжній покупець з правдоподібними даними сюди не потрапляє (перевірено на історії orders.db)."""
    name = str(order.get("customer_name") or "")
    toks = [t for t in re.split(r"[^A-Za-zА-Яа-яІіЇїЄєҐґ'ʼ]+", name.casefold()) if t]
    if any(t in _TEST_NAME_TOKENS for t in toks):
        return "тестове імʼя: " + name[:40]
    if toks and all(len(t) == 1 for t in toks):
        return "імʼя з одиночних літер: " + name[:40]
    if re.search(r"\d", name):
        return "цифри в імені: " + name[:40]
    email = str(order.get("email") or "").strip().casefold()
    if "@" in email:
        local, _, dom = email.rpartition("@")
        if dom in _TEST_EMAIL_DOMAINS or local in _TEST_EMAIL_LOCAL:
            return "тестова пошта: " + email[:40]
    if _phone_is_dummy(order.get("phone")):
        return "фейковий телефон: " + str(order.get("phone"))[:20]
    return ""
