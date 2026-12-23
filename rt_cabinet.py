# -*- coding: utf-8 -*-
"""rt_cabinet.py — кабінет партнера RoyalToys (royaltoys.com.ua): замовлення вводяться ЛИШЕ там (API нема). Як і eva_cabinet_scraper: вхід робить ВЛАСНИК сам (пароль/2FA — тільки він), сесія зберігається у storage_state, далі — headless на VPS.

Режими (Playwright; паролі я не вводжу ніколи):
  python rt_cabinet.py --login      # раз, на ПК власника: відкриє вікно, власник логіниться, Enter → .local_secrets/rt_cabinet_state.json (зберігається, лише якщо вхід підтверджено; інакше питає)
  python rt_cabinet.py --explore    # ТІЛЬКИ ЧИТАННЯ: під збереженою сесією обходить навігаційні посилання кабінету (GET) і пише приватний звіт .local_secrets/reports/rt_cabinet_explore_<дата>.md (текст сторінок + поля форм) — щоб побудувати введення замовлення за реальною структурою
  python rt_cabinet.py --keepalive  # оновлює сесію (лише при підтвердженому вході)
  python rt_cabinet.py --vps-login  # НА VPS, headless: форма входу (телефон+пароль) заповнюється з RT_CABINET_PHONE / RT_CABINET_PASSWORD у /opt/plutustoys/.env — їх у файл вписує ВЛАСНИК сам (я пароль не бачу й не вводжу); зберігає сесію у RT_CABINET_STATE_FILE.
                                    # Якщо сайт показав капчу — зупиняється з кодом 3 (капчу НЕ обходимо), стан не змінюється. Пароль ніколи не друкується.
  python rt_cabinet.py --order order.json   # ОФОРМЛЕННЯ замовлення «по своїй ТТН» (20.10): кошик → /ua/onestep/ → доставка «По своей ТТН» → ПІБ/телефон/№ТТН/PDF маркування → ЗУПИНКА перед фінальною кнопкою (кнопка НЕ натискається). Результат — JSON у stdout.
  python rt_cabinet.py --order order.json --submit-reserve   # те саме + фінал «Резерв (Прошу не відправляти)» (20.10 підключено; лише з RT_ORDER_SUBMIT=1); «З балансу» НЕ підключено
  python rt_cabinet.py --order order.json --submit-balance   # (НЕ ПІДКЛЮЧЕНО — відмова) було: фінал «З балансу (Прошу відправити)»: ТІЛЬКИ з RT_ORDER_SUBMIT=1 у середовищі, достатнім балансом, суми кошика = очікуваній, без дубля за № ТТН (перший бойовий запуск — під наглядом власника)
Шлях стану: RT_CABINET_STATE_FILE (на VPS — /opt/plutustoys/.secrets/rt_cabinet_state.json). Режим введення замовлення (--order) — ПІСЛЯ вивчення кабінету, окремим PR з аудитом.

ЗАХИСТ --explore (аудит PR #871): (1) мережевий замок: усі запити, крім GET/HEAD, блокуються на рівні контексту (жоден POST/форма/JS-дія не пройде); (2) хост лише royaltoys.com.ua, лише https; (3) відкидаються посилки з небезпечними дієсловами (вихід/видалення/скасування/оплата/повтор/додавання/зміна статусу…), з query-ключами-діями, і `/<числовий id>/<ще сегмент>`; (4) після кожного goto перевіряється фінальний URL (редірект на вихід/вхід = зупинка); (5) стан сесії в explore НЕ пересохраняється;
(6) звіт пишеться у finally (збій однієї сторінки не втрачає решту), права 0600, лежить у .local_secrets/ (поза git). Звіт містить ПІБ/телефони клієнтів — не копіювати в git/канали/публічні місця без редагування."""
import argparse
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote, unquote_plus, urljoin, quote

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = Path(os.environ.get("RT_CABINET_STATE_FILE", str(BASE_DIR / ".local_secrets" / "rt_cabinet_state.json")))
REPORT_DIR = Path(os.environ.get("RT_EXPLORE_DIR", str(BASE_DIR / ".local_secrets" / "reports")))
HOST_OK = {"royaltoys.com.ua", "www.royaltoys.com.ua"}
AUTH_URL = "https://royaltoys.com.ua/ua/auth/"
EMAIL_AUTH_URL = "https://royaltoys.com.ua/ua/auth/email/"
HOME_URL = "https://royaltoys.com.ua/ua/"
NAV_TIMEOUT_MS = 60000
MAX_PAGES = 25
# дієслова/дії у шляху (укр/рос/лат, початок слова або сегмент): будь-який збіг → посилання НЕ відкриваємо
_STRONG_VERB_RE = re.compile(r"delete|remove|cancel|logout|logoff|signout|sign-out|sign_out|signoff|purge|wipe|erase|kill|quit|oplat|oformit|zakaz\w*at|clear|annul|скасув|видал|удал|отмен|выход|вихід|оплат", re.I)    # підрядок без межі слова (cancelorder, removeitem)
_VERB_RE = re.compile(
    r"(?:^|[/_\-.])(?:log(?:out|off)|sign(?:out|-out)|exit|del(?:ete)?|drop|remove|cancel|clear|annul|reset|revoke|unsubscribe|toggle|deactivate|"
    r"add|buy|checkout|create|new|edit|save|update|repeat|reorder|copy|pay|confirm|send|close|status|approve|submit|disable|activate|restore|archive|return|refund|accept|decline|reject|publish|unlink|subscribe|"
    r"выход|вихід|удал\w*|видал\w*|відміна|отмен\w*|скасув\w*|оплат\w*|повтор\w*|додат\w*|добавить)(?:$|[/_\-.?])", re.I)
_ACTION_KEYS = {"action", "do", "act", "op", "delete", "remove", "cancel", "token", "logout", "exit", "confirm", "pay", "status"}
_ID_SUB_RE = re.compile(r"/\d+/[^/]+")                       # /orders/12/<щось> — дія над конкретним об'єктом
_NAV_HINT_RE = re.compile(r"/(?:my|cabinet|kabinet|profile|account|orders?|zamovl\w*|dropship\w*|partner|balance|payments?|ttn|invoice)(?:/|$)", re.I)


def safe_link(href: str) -> bool:
    """Чиста функція: чи можна відкрити це посилання в режимі читання."""
    try:
        u = urlparse(href)
    except ValueError:
        return False
    if u.scheme != "https" or (u.hostname or "").lower() not in HOST_OK or u.port not in (None, 443):
        return False
    path = unquote(u.path or "/")
    if _STRONG_VERB_RE.search(path) or _VERB_RE.search(path) or _ID_SUB_RE.search(path) or not _NAV_HINT_RE.search(path):
        return False
    q = {k.lower() for k in parse_qs(u.query, keep_blank_values=True)}      # у query дозволено лише ?page=N: будь-яка інша змінна (logout, mode=…, go=…) → посилання небезпечне
    return not (q - {"page"})


def _norm(href: str) -> str:
    u = urlparse(href)
    page = parse_qs(u.query).get("page", [""])[0]
    return f"{u.scheme}://{u.hostname}{u.path}" + (f"?page={page}" if page.isdigit() else "")


def _write_private(path: Path, data) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.unlink()                      # O_CREAT не виставляє права на вже існуючий файл (.tmp від збою)
    except OSError:
        pass
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
    os.replace(tmp, path)


def _logged_in(page) -> bool:
    """Лише ПОЗИТИВНІ докази: не на сторінці входу і з'явилось посилання на вихід або на кабінет."""
    path = urlparse(page.url).path.lower()
    if "/auth" in path or "/login" in path:
        return False
    try:
        # state="attached": посилання на вихід у випадному меню профілю невидиме, але є в DOM
        page.wait_for_selector('a[href*="logout"], a[href*="exit"], a[href*="/my/"]', state="attached", timeout=10000)
    except Exception:  # noqa: BLE001
        return False
    if page.query_selector('a[href*="logout"], a[href*="exit"]'):
        return True
    return page.query_selector('input[type="password"]') is None      # «Мій кабінет» гостю веде на вхід, а на сторінці входу є поле пароля


def _save_state(ctx) -> None:
    import json
    _write_private(STATE_FILE, json.dumps(ctx.storage_state(), ensure_ascii=False))


def login() -> int:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)
        try:
            ctx = browser.new_context()
            page = ctx.new_page()
            page.goto(AUTH_URL, timeout=NAV_TIMEOUT_MS)
            print("[RtCabinet] Увійдіть у кабінет партнера RoyalToys у вікні, що відкрилось, потім натисніть Enter тут.")
            try:
                input()
            except EOFError:
                print("[RtCabinet] Немає інтерактивного вводу — --login треба запускати вручну в терміналі.", file=sys.stderr)
                return 1
            page.goto(HOME_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            if not _logged_in(page):
                print("[RtCabinet] Не бачу ознак входу (посилання на вихід/кабінет).")
                try:
                    ans = input("Зберегти сесію все одно? (y/N): ").strip().lower()
                except EOFError:
                    ans = "n"
                if ans != "y":
                    print("[RtCabinet] Не збережено (існуючий стан не змінено).")
                    return 1
            _save_state(ctx)
        finally:
            browser.close()
    print(f"[RtCabinet] Сесію збережено: {STATE_FILE}")
    return 0


def leaks_secret(secret: str, url: str, post_data=None) -> bool:
    """Чиста функція замка: чи містить запит секрет там, де його не має бути. Перевіряємо query і fragment URL (звідти пароль береться GET-формою) у сирому й декодованому вигляді (браузерне кодування відрізняється від Python quote: `~`→%7E, `*` не кодується), а також тіло запиту — але тіло лише для запитів НА СТОРОННІ хости (на royaltoys.com.ua пароль у тілі POST — легітимний). Порожній секрет → False."""
    if not secret:
        return False
    u = urlparse(url)
    for part in (u.query, u.fragment):
        for form in (part, unquote(part), unquote_plus(part)):
            if secret in form:
                return True
    if post_data:
        raw = post_data if isinstance(post_data, (bytes, bytearray)) else str(post_data).encode("utf-8", "replace")
        txt = raw.decode("utf-8", "replace")
        if secret.encode("utf-8") in raw or secret in txt or secret in unquote_plus(txt):
            return True
    return False


def vps_login() -> int:
    """Вхід без вікна. Власник вписує у .env на VPS RT_CABINET_EMAIL (або RT_CABINET_PHONE) і RT_CABINET_PASSWORD. Капча → код 3, нічого не зберігаємо. ОДНА спроба за запуск. Облікові дані ніколи не потрапляють у вивід, звіт чи стан (storage_state містить лише куки сесії)."""
    try:
        from dotenv import load_dotenv
        load_dotenv(BASE_DIR / ".env")             # явний шлях: python-dotenv без аргументів шукає від каталогу файлу вгору й міг би взяти чужий .env
    except ImportError:
        pass
    email = (os.environ.get("RT_CABINET_EMAIL") or "").strip()
    phone = (os.environ.get("RT_CABINET_PHONE") or "").strip()
    password = os.environ.get("RT_CABINET_PASSWORD") or ""
    kind, login_id, url = ("email", email, AUTH_URL) if email else ("phone", phone, AUTH_URL)      # email-форма завантажується віджетом сайту зі сторінки /ua/auth/ (кнопка «Вхід за допомогою EMAIL»)
    if not login_id or not password:
        print("[RtCabinet] нема RT_CABINET_EMAIL (або RT_CABINET_PHONE) і RT_CABINET_PASSWORD у середовищі (.env на VPS) — їх вписує власник.", file=sys.stderr)
        return 1
    from playwright.sync_api import sync_playwright
    rc = 1
    stage = "launch"                                   # статична мітка кроку (без даних): показує, ДЕ саме стався збій
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(service_workers="block")
            blocked = {"hit": False}

            def _guard(r):
                try:
                    req = r.request
                    u = urlparse(req.url)
                    body = req.post_data_buffer if (u.hostname or "").lower() not in HOST_OK else None      # bytes: бінарне тіло не ламає обробник (post_data робить строгий decode)
                    if leaks_secret(password, req.url, body):
                        blocked["hit"] = True
                        return r.abort()                                           # пароль у query/фрагменті URL (GET-форма) або у даних запиту на сторонній хост — не відправляємо
                    return r.continue_()
                except Exception:  # noqa: BLE001
                    blocked["hit"] = True                                          # fail-closed: збій перевірки = запит не пропускаємо, і він завжди завершується
                    try:
                        return r.abort()
                    except Exception:  # noqa: BLE001
                        return None
            ctx.route("**/*", _guard)
            page = ctx.new_page()
            stage = "goto-login"
            page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            if (urlparse(page.url).hostname or "").lower() not in HOST_OK:
                print("[RtCabinet] сторінка входу переадресована поза royaltoys.com.ua — зупинка, дані не введено.", file=sys.stderr)
                return 1
            if kind == "email":
                # Сторінка /ua/auth/email/ напряму НЕ підходить: без ініціалізованого віджета форма — звичайна GET-форма (виміряно 19.10 на VPS: Enter/click відправляють email і пароль у URL; замок це блокує).
                # Через віджет форма відправляється AJAX POST на /ua/auth/login/email/ (пароль у тілі запиту). Посилання віджета відкриваємо JS-кліком (його перекриває fancybox-слайд).
                stage = "open-email-form"
                page.locator("a.auth-form--email-log").first.evaluate("e => e.click()")
                page.wait_for_selector("form:has(input[name='email']):has(input[name='password'])", state="attached", timeout=15000)
            stage = "find-form"
            if kind == "email":
                forms = page.locator("form:has(input[name='email']):has(input[name='password'])")
            else:
                forms = page.locator("form:has(input[name='password']):has(input[name='type'][value='auth'])")
            if forms.count() != 1:
                print(f"[RtCabinet] очікувалась рівно 1 форма входу, знайдено {forms.count()} — зупинка, дані не введено.", file=sys.stderr)
                return 1
            form = forms.first
            method = form.get_attribute("method")
            action = urlparse(urljoin(page.url, form.get_attribute("action") or ""))
            # явний method має бути POST; форма БЕЗ method/action (email-вхід Webasyst відправляє її JS-ом) допускається лише під мережевим замком вище (пароль у URL і сторонні хости блокуються)
            if (method is not None and method.lower() != "post") or action.scheme != "https" or (action.hostname or "").lower() not in HOST_OK or (kind == "phone" and (method or "get").lower() != "post"):
                print("[RtCabinet] форма входу не POST на royaltoys.com.ua по https — зупинка, дані не введено.", file=sys.stderr)
                return 1
            if _captcha_visible(page):
                print("[RtCabinet] капча вже видима до відправлення — вхід не робимо (капчу не обходимо).", file=sys.stderr)
                return 3
            stage = "fill"
            form.locator("input[name='email']" if kind == "email" else "input[name='phone']").fill(login_id, timeout=15000)
            form.locator("input[name='password']").fill(password, timeout=15000)
            stage = "submit-enter"
            # Відправка клавішею Enter у полі пароля (ОДНА спроба, без повторів): форма email-входу лежить у fancybox-слайді, який перекриває кнопку «Увійти» (elementFromPoint = fancybox-slide, виміряно 19.10 на VPS),
            # тому click() не проходить перевірку «елемент приймає події» (TimeoutError на кроці click). Enter ініціює неявну відправку форми (клік по submit-кнопці) без залежності від покриття.
            form.locator("input[name='password']").press("Enter", timeout=15000, no_wait_after=True)
            stage = "after-click"
            page.wait_for_timeout(4000)
            if blocked["hit"]:
                print("[RtCabinet] мережевий замок заблокував запит із паролем (форма відправляє його в URL або на сторонній хост) — вхід не відбувся, стан не збережено.", file=sys.stderr)
                return 1
            stage = "wait-load"
            try:
                page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:  # noqa: BLE001
                pass                                    # сторінка після JS-відправки могла не перезавантажуватись — це не помилка
            if _captcha_visible(page):
                print("[RtCabinet] сайт показав капчу — вхід зупинено (капчу не обходимо). Зачекайте або увійдіть вручну.", file=sys.stderr)
                return 3
            stage = "goto-home"
            page.goto(HOME_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            stage = "check-login"
            if not _logged_in(page):
                print("[RtCabinet] вхід не підтверджено (невірні дані або інша форма) — стан не збережено. Повторно поспіль не запускати.", file=sys.stderr)
                return 1
            _save_state(ctx)
            rc = 0
        except Exception as e:  # noqa: BLE001
            print(f"[RtCabinet] vps-login збій на кроці «{stage}»: {type(e).__name__}", file=sys.stderr)       # лише статична мітка кроку й назва класу; текст винятку не друкуємо (журнал викликів Playwright міг би містити введене)
        finally:
            browser.close()
    if rc == 0:
        print(f"[RtCabinet] Сесію збережено: {STATE_FILE}")
    return rc


LOGIN_MARKER = STATE_FILE.parent / "rt_login_attempt.json"       # час останньої спроби автовходу (без жодних даних входу): не довбемо сайт і не провокуємо блокування акаунта
LOGIN_WAIT_FAIL_S = 3600          # після невдалого входу (дані/форма) — наступна спроба не раніше, ніж через годину
LOGIN_WAIT_CAPTCHA_S = 3 * 3600   # після капчі — через 3 години (капчу не обходимо; вона зникає сама або власник заходить вручну)


def _session_ok() -> bool:
    """Чи діє збережена сесія кабінету (read-only: головна сторінка, лише позитивні ознаки входу)."""
    if not STATE_FILE.exists():
        return False
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(storage_state=str(STATE_FILE), service_workers="block")
            ctx.route("**/*", lambda r: r.continue_() if r.request.method in ("GET", "HEAD") else r.abort())
            page = ctx.new_page()
            page.goto(HOME_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            return _logged_in(page)
        finally:
            browser.close()


def ensure_session(check=None, login=None, marker=None, now=None) -> None:
    """Автовхід (власник 20.10: «логінитися без мене»). Сесія діє — нічого не робимо. Не діє — ОДНА спроба vps_login() (логін/пароль з .env на VPS), з тротлінгом через маркер-файл:
    після невдачі 1 год, після капчі 3 год. Капчу не обходимо. Не вдалось — OrderError (до кліку: runner відкотить крок, спробує знову через цикл). Без даних входу/без права запису маркера — теж OrderError."""
    check = check or _session_ok
    login = login or vps_login
    marker = marker or LOGIN_MARKER
    now = now or time.time
    try:
        if check():
            return
    except Exception:  # noqa: BLE001
        raise OrderError("сесію кабінету RoyalToys перевірити не вдалося (мережа/браузер) — автовхід не пробуємо, повтор наступного циклу")
    try:
        last = json.loads(Path(marker).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        last = None
    if isinstance(last, dict) and isinstance(last.get("ts"), (int, float)) and now() - last["ts"] < last.get("wait", LOGIN_WAIT_FAIL_S):
        left = int((last["ts"] + last.get("wait", LOGIN_WAIT_FAIL_S) - now()) / 60) + 1
        raise OrderError(f"сесія кабінету RoyalToys не діє; автовхід уже пробували ({last.get('why', 'невдача')}), наступна спроба через ~{left} хв")
    def _write(d):
        tmp = Path(str(marker) + ".tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        os.replace(tmp, marker)                          # атомарно (аудит #923 N4)
    try:
        Path(marker).parent.mkdir(parents=True, exist_ok=True)
        _write({"ts": now(), "wait": LOGIN_WAIT_FAIL_S, "why": "вхід розпочато (процес міг бути перерваний)", "rc": None})      # маркер ДО входу (аудит #923 N1): якщо процес уб'ють/запис не вдасться — повторів без тротлінгу не буде
    except Exception:  # noqa: BLE001
        raise OrderError("автовхід: не вдалося записати маркер спроби — зупинка (без тротлінгу повторні входи небезпечні)")
    try:
        rc = login()
    except Exception:  # noqa: BLE001
        raise OrderError("автовхід: збій під час входу — наступна спроба через 60 хв або зайдіть вручну (--vps-login)")
    wait = 0 if rc == 0 else (LOGIN_WAIT_CAPTCHA_S if rc == 3 else LOGIN_WAIT_FAIL_S)
    why = {0: "успіх", 3: "капча"}.get(rc, "вхід не підтверджено / нема даних / форма змінилась")
    try:
        _write({"ts": now(), "wait": wait, "why": why, "rc": rc})
    except Exception:  # noqa: BLE001
        pass                                             # маркер «розпочато» уже стоїть (1 год) — безпечний напрям
    if rc != 0:
        raise OrderError(f"сесія кабінету RoyalToys не діє, автовхід не вдався ({why}); наступна спроба через {wait // 60} хв — або зайдіть вручну (--vps-login)")


def _captcha_visible(page) -> bool:
    """fail-closed: будь-який збій перевірки (напр. «Execution context was destroyed» під час навігації) = вважаємо, що капча є."""
    js = ("() => { const vis = e => !!e && !e.classList.contains('d-none') && e.offsetParent !== null; "
          "return vis(document.querySelector('.auth-form--captcha')) || vis(document.querySelector('.g-recaptcha')) || vis(document.querySelector(\"iframe[src*='recaptcha']\")); }")
    try:
        return bool(page.evaluate(js))
    except Exception:  # noqa: BLE001
        return True


def keepalive() -> int:
    from playwright.sync_api import sync_playwright
    if not STATE_FILE.exists():
        print(f"[RtCabinet] нема сесії ({STATE_FILE}); запусти раз --login", file=sys.stderr)
        return 1
    ok = False
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(storage_state=str(STATE_FILE))
            page = ctx.new_page()
            page.goto(HOME_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            ok = _logged_in(page)
            if ok:
                _save_state(ctx)
        except Exception as e:  # noqa: BLE001
            print(f"[RtCabinet] keepalive збій: {type(e).__name__}", file=sys.stderr)
        finally:
            browser.close()
    print("[RtCabinet] keepalive:", "сесію оновлено" if ok else "сесія протухла/збій — потрібен --login")
    return 0 if ok else 1


# ───────────────────────── оформлення замовлення «по своїй ТТН» ─────────────────────────
ONESTEP_URL = "https://royaltoys.com.ua/ua/onestep/"
CART_URL = "https://royaltoys.com.ua/ua/cart/"
SEARCH_URL = "https://royaltoys.com.ua/ua/search/?query="
SHIPPING_OWN_TTN = "10"                       # shipping_id «По своей ТТН» (виміряно 19.10)
PAYMENT_PREPAID = "Предоплата на карту"       # варіант оплати для клієнта (накладений вимкнено рішенням власника)
MAX_PDF_BYTES = 2 * 1024 * 1024
# allow-list POST: лише СПОСТЕРЕЖЕНІ під час розвідки 19-20.10 (cart/add, cart/delete, onestep/shipping, data/shipping/<id>/warehouse|findstreets, orderaddon; cart/save — для кількості, перевірено в Shop-Script). Нових — лише за фактичним логом.
_ONESTEP_OK_RE = re.compile(r"^(?:/ua)?/(?:onestep/shipping|data/shipping/\d+/(?:warehouse|findstreets)|cart/(?:add|delete|save)|orderaddon)$")


# ФІНАЛ оформлення (20.10, probe кабінету: кнопки type=button .glavs.no «Резерв (Прошу не відправляти)» і .glavs.otp «З балансу (Прошу відправити замовлення)», hidden confirmation=1; менеджер: резерв = «очікує оплату»,
# нічого не відправляється до підтвердження, тримається 2 дні). Реалізовано РЕЗЕРВ (безпечний: ні гроші, ні відправка); «З балансу» НЕ підключено (баланс 0, спершу перший резерв під наглядом власника).
FINAL_MODES = ("reserve",)


def final_implemented(mode: str) -> bool:
    return mode in FINAL_MODES


class OrderError(Exception):
    pass


def validate_order(o: dict, need_ttn: bool = True) -> dict:
    """Чиста перевірка вхідного замовлення (ніякої мережі). Повертає нормалізовану копію або кидає OrderError."""
    if not isinstance(o, dict):
        raise OrderError("order.json: очікується об'єкт")
    items = o.get("items")
    if not isinstance(items, list) or not items:
        raise OrderError("нема позицій")
    norm = []
    for it in items:
        vc = str((it or {}).get("vendor_code") or "").strip()
        try:
            qty = int((it or {}).get("qty"))
        except (TypeError, ValueError):
            raise OrderError("кількість позиції некоректна") from None
        if not re.fullmatch(r"[0-9A-Za-zА-Яа-яІіЇїЄє._/()\- ]{2,40}", vc) or qty < 1 or qty > 100:
            raise OrderError(f"позиція некоректна: {vc!r} × {qty}")
        try:
            cost = float((it or {}).get("cost"))
        except (TypeError, ValueError):
            raise OrderError(f"{vc}: потрібна оптова cost (число)") from None
        if not math.isfinite(cost) or cost <= 0:
            raise OrderError(f"{vc}: cost має бути скінченним числом > 0")
        norm.append({"vendor_code": vc, "qty": qty, "cost": cost})
    if len({n["vendor_code"] for n in norm}) != len(norm):
        raise OrderError("дублі артикулів у позиціях: об'єднайте їх у одну позицію з сумарною кількістю")
    # ПІБ/телефон отримувача: необов'язкові ЛИШЕ без require_recipient (exploration); RoyalToys у реальному замовленні їх вимагає (менеджер 20.10), тож runner передає їх завжди й ставить require_recipient=True (власник 20.10: «ПІБ передавай»).
    name = " ".join(str(o.get("recipient_name") or "").split())
    if name and len(name.split()) < 2:
        raise OrderError("ПІБ отримувача: потрібні щонайменше прізвище й ім'я (або не вказувати)")
    raw_phone = str(o.get("recipient_phone") or "")
    phone = ""
    if raw_phone.strip():
        digits = re.sub(r"\D", "", raw_phone)
        if len(digits) == 10 and digits.startswith("0"):
            digits = "38" + digits
        if not re.fullmatch(r"380\d{9}", digits):
            raise OrderError("телефон отримувача не розпізнано (або не вказувати)")
        phone = "+" + digits
    if o.get("require_recipient") and not (name and phone):
        raise OrderError("ПІБ і телефон отримувача обов'язкові: RoyalToys без них замовлення не пропускає (менеджер 20.10; власник 20.10: «ПІБ передавай»)")
    if not need_ttn:      # оформлення по ТТН RT (віддалений склад): нашої ТТН і PDF нема — ТТН створює RoyalToys
        return {"items": norm, "recipient_name": name, "recipient_phone": phone, "comment": str(o.get("comment") or "")[:300]}
    ttn = re.sub(r"\s", "", str(o.get("ttn_number") or ""))
    if not re.fullmatch(r"\d{14}", ttn):
        raise OrderError("номер ТТН НП має бути 14 цифр")
    pdf = Path(str(o.get("marking_pdf") or ""))
    if not pdf.is_file() or pdf.stat().st_size > MAX_PDF_BYTES or pdf.stat().st_size < 100 or not pdf.read_bytes()[:5].startswith(b"%PDF"):
        raise OrderError("marking_pdf: потрібен існуючий PDF (до 2 МБ)")
    return {"items": norm, "recipient_name": name, "recipient_phone": phone, "ttn_number": ttn, "marking_pdf": str(pdf), "comment": str(o.get("comment") or "")[:300]}


# ───────────── оформлення по ТТН RT (віддалений склад «Одеса», 23.12.2026) ─────────────
SHIPPING_NP = "15"                    # shipping_id «Нова пошта» (ТТН створює RoyalToys; виміряно 23.12.2026: 15=Нова пошта, 6=УкрПошта, 10=По своей ТТН, 2=Самовивіз)


def match_city_option(options, name: str, area: str = ""):
    """Місто зі списку кабінету RT (select shipping_15[1]; значення = текст): «Калита» або «Абазівка (Полтавський р-н, Полтавська обл)». РІВНО ОДИН варіант або None (нема/неоднозначно/область не збігається → зупинка, не гадаємо; аудит #2970 Б1).
    Кандидати: текст = name або починається з «name (». Є область НП → обираємо ЛИШЕ варіант з областю в дужках (єдиний кандидат з іншою областю — НЕ беремо). Простий «name» без дужок береться, лише якщо він єдиний кандидат (інакше невідомо, яка це область)."""
    nm = " ".join(str(name or "").split()).lower()
    if not nm:
        return None
    norm = lambda o: " ".join(str(o).split()).lower()
    cands = [o for o in options if norm(o) == nm or norm(o).startswith(nm + " (")]
    ar = " ".join(str(area or "").split()).lower().replace(" область", "").replace(" обл.", "").replace(" обл", "")
    bracketed = [o for o in cands if norm(o) != nm]
    if ar and bracketed:
        hit = [o for o in bracketed if ar in norm(o)]
        return hit[0] if len(hit) == 1 else None
    if len(cands) == 1:
        return cands[0] if (norm(cands[0]) == nm or not ar) else None
    return None


def match_warehouse_option(options, number: str, np_description: str = ""):
    """Відділення/поштомат НП у списку кабінету RT: «Відділення №1: вул. Миру, 40», «Поштомат "Нова пошта" №1234: …». РІВНО ОДИН варіант з номером (після «№») = number.
    Якщо відомий опис НП (np_description): тип має збігатись («Поштомат…» ↔ «Поштомат…», решта ↔ «Відділення…»), а найдовше слово адреси після «:» (≥4 літер) має бути в тексті варіанта (аудит #2970 Б1)."""
    n = str(number or "").strip().lstrip("0") or "0"
    hits = [o for o in options if (m := re.search(r"№\s*(\d+)", str(o))) and (m.group(1).lstrip("0") or "0") == n]
    if len(hits) != 1:
        return None
    o = str(hits[0]).lower()
    d = " ".join(str(np_description or "").split()).lower()
    if d:
        if d.startswith("поштомат") != o.startswith("поштомат"):
            return None
        tail = d.split(":", 1)[1] if ":" in d else ""
        words = sorted((w for w in re.findall(r"[а-яіїєґa-z']{4,}", tail) if w not in ("вулиця", "провулок", "проспект", "площа", "бульвар")), key=len, reverse=True)
        if words and words[0] not in o:
            return None
    return hits[0]


def _balance(txt: str):
    """«Доступно
0.00» (без «грн») → число або None."""
    m = re.search(r"Доступно\s*([\d][\d\s ]*(?:[.,]\d+)?)", txt or "")
    return float(re.sub(r"[\s ]", "", m.group(1)).replace(",", ".")) if m else None


def _money(txt: str):
    m = re.search(r"(\d[\d\s\u00a0]*(?:[.,]\d+)?)\s*грн", txt or "")
    return float(re.sub(r"[\s\u00a0]", "", m.group(1)).replace(",", ".")) if m else None


def total_after_label(text: str, label: str = "Всього"):
    """Сума РІВНО після мітки (аудит PR #2290): «Всього: 238,28 грн.» → 238.28; сума з розділювачем тисяч «1 238,28» (пробіл/nbsp) ок.
    НЕ беремо «перше число з грн у наступних 40 символах»: «Всього: Знижка 10 грн Разом 310 грн» → None, «Всього: 1.238,28 грн» → None (зупинка замість хибного 238.28)."""
    if not text or label not in text:
        return None
    m = re.match(r"^[\s:]*(\d{1,3}(?:[\s ]\d{3})*|\d+)(?:[.,](\d{1,2}))?\s*грн", text.split(label, 1)[1])
    if not m:
        return None
    return float(re.sub(r"[\s ]", "", m.group(1)) + ("." + m.group(2) if m.group(2) else ""))


def checkout_total_verdict(expected: float, cart_total: float, total_on_checkout, tol: float = 0.5) -> str:
    """Сума на формі оформлення проти очікуваної й проти кошика: 'ok' | 'above_expected' (дорожче за очікувану) | 'cart_mismatch' (≠ суми кошика) | 'unread' (None)."""
    if total_on_checkout is None:
        return "unread"
    if total_on_checkout > expected + tol:
        return "above_expected"
    if abs(total_on_checkout - cart_total) > tol:
        return "cart_mismatch"
    return "ok"


def order_sum_from_block(block: str):
    """Сума замовлення з блоку списку «Мої замовлення» RoyalToys. Формати: «Сума замовлення 149,22 грн» і (з 02.12.2026, eva_8-085834599) «Сума замовлення: 238,28 грн.» — двокрапка допустима.
    Число РІВНО після мітки, інакше None → «сума не збігається» і підтвердження НЕ натискається."""
    m = re.search(r"Сума замовлення\s*:?\s*(\d[\d\s\u00a0]*(?:[.,]\d+)?\s*грн)", block or "")
    return _money(m.group(1)) if m else None


def cart_total_verdict(expected: float, cart_total: float, tol: float = 0.5) -> str:
    """Звірка суми кошика RoyalToys з очікуваною за оптом (supplier_rt.cost × кількість). 'ok' — в межах tol; 'above' — кошик ДОРОЖЧИЙ (зупинка: ціна постачальника зросла);
    'below' — кошик ДЕШЕВШИЙ (оформлення йде далі: платимо менше; позиції й кількості звіряються окремо); 'invalid' — сума ≤ 0 або не прочитана (зупинка)."""
    if cart_total is None or cart_total <= 0 or expected <= 0:
        return "invalid"          # нульова/відсутня сума — не «дешевше», а збій читання кошика: зупинка
    if abs(expected - cart_total) <= tol:
        return "ok"
    return "above" if cart_total > expected else "below"


def confirm_new_reserve(after_text: str, refs_before: set, total, qty=None):
    """Підтвердження створеного резерву за списком замовлень: РІВНО ОДИН новий номер RT (його не було до кліку), чия «Сума замовлення» збігається з сумою оформлення. Інакше (None, "")."""
    flat = re.sub(r"\s+", " ", after_text or "")
    new_refs = [r for r in dict.fromkeys(re.findall(r"RT\d{6,}", flat)) if r not in refs_before]
    if len(new_refs) != 1 or total is None:
        return None, ""
    i0 = flat.find(new_refs[0])
    nxt = re.search(r"RT\d{6,}", flat[i0 + len(new_refs[0]):])
    block = flat[i0:i0 + len(new_refs[0]) + (nxt.start() if nxt else 400)][:500]
    m = re.search(r"Сума замовлення\s*(\d[\d\s ]*(?:[.,]\d+)?\s*грн)", block)
    if m and abs((_money(m.group(1)) or -1) - total) < 0.005:
        if qty is not None:                               # додаткова ознака (аудит #921): кількість штук у блоці = сума qty наших позицій
            mq = re.search(r"Кількість\s*(\d+)\s*шт", block)
            if not mq or int(mq.group(1)) != qty:
                return None, ""
        return new_refs[0], block
    return None, ""


def cart_row_vendor_code(txt: str, wanted) -> str:
    """Артикул рядка кошика: серед ОЧІКУВАНИХ артикулів (можуть містити пробіл: «MK 6039») шукаємо той, що стоїть після «Арт.:» (найдовший збіг — «MK 6039», а не «MK»). Нема збігу → перше слово після «Арт.» (щоб розбіжність було видно в повідомленні)."""
    t = re.sub(r"\s+", " ", txt or "")        # \s у str-regex охоплює й nbsp (U+00A0)/вузькі пробіли: у кошику артикул мав nbsp, а очікуваний — звичайний пробіл (22.11.2026 eva_8-084959229: «у кошику {'M': 1}»)
    hits = [vc for vc in wanted if re.search(r"Арт\.?\s*:?\s*" + r"\s+".join(re.escape(p) for p in re.split(r"\s+", str(vc).strip())) + r"(?![0-9A-Za-zА-Яа-яІіЇїЄє])", t)]
    if hits:
        return max(hits, key=len)
    m = re.search(r"Арт\.?\s*:?\s*([^\s\n]+)", t)
    return m.group(1) if m else ""


def row_has_vendor_code(txt: str, vc: str) -> bool:
    """Рядок ВАРІАНТУ на сторінці товару (label.product__skus-label: «Червоний Арт.: M 0003(Red) 106 грн. …») належить саме артикулу vc (nbsp-стійко, без префіксних збігів за lookahead)."""
    return cart_row_vendor_code(txt, [vc]) == vc


REMOTE_WH_RE = re.compile(r"Наличие на складах\s*:\s*[^\n]{0,40}Віддалений склад|Відправка з Одеси", re.I)


def is_remote_warehouse(page_text: str) -> bool:
    """Картка товару в кабінеті RoyalToys позначає віддалений склад (Одеса) рядком «Наличие на складах: Віддалений склад: N» і «Відправка з Одеси протягом 1-3 робочих днів …» (виміряно 23.12.2026 на M 5853E-5; склади Києва — «Пожарського»/«Алматинська»).
    Такі товари RT відправляє ЛИШЕ по власній ТТН (вт/ср/чт/сб, окремим замовленням); замовлення «По своей ТТН» RT скасовує (випадок 23.12.2026)."""
    return bool(REMOTE_WH_RE.search(page_text or ""))


def _squash(t: str) -> str:
    """Текст без пробілів/переносів/nbsp — для звірки 14-значного № ТТН незалежно від групування в кабінеті."""
    return re.sub(r"\s", "", t or "")


def lock_decision(method: str, host_ok: bool, path: str, armed: bool) -> str:
    """Рішення мережевого локу для запиту: continue | final_pass (озброєний фінал, ОДИН пропуск) | final_blocked | abort. Чиста функція (тестується без браузера)."""
    if method in ("GET", "HEAD"):
        return "continue"
    if host_ok and _ONESTEP_OK_RE.search(path):
        return "continue"
    if host_ok and path.endswith("/onestep"):
        return "final_pass" if armed else "final_blocked"
    return "abort"


def _mask_pii(text, order: dict) -> str:
    """Діагностичний текст зі сторінки: цифри/телефони → '#', слова ПІБ отримувача (>2 симв.) і останні 4 цифри телефону → '#'."""
    t = re.sub(r"[+\d][\d\s()\-]{5,}\d", "#", re.sub(r"\s+", " ", str(text or "")))
    toks = [w for w in re.split(r"\s+", order.get("recipient_name") or "") if len(w) > 2] + ([order["recipient_phone"][-4:]] if order.get("recipient_phone") else [])
    for w in toks:
        t = re.sub(re.escape(w), "#", t, flags=re.I)
    return t


def phone_still_ok(loc, phone: str) -> bool:
    """Чи в полі телефону RT зараз лежить саме цей номер (≥10 цифр, кінець = останні 9 цифр номера). Використовується і після вводу, і ПЕРЕД кліком «Резерв»
    (аудит #2107: між вводом і кліком форма змінюється — change, PDF, перемикач; якщо значення стирає подія/перерендер RT, а не маска, перевірка одразу після вводу цього не бачить)."""
    want = re.sub(r"\D", "", phone or "")
    got = re.sub(r"\D", "", loc.input_value() or "")
    return len(want) >= 10 and len(got) >= 10 and got.endswith(want[-9:])


def enter_phone(loc, phone: str, wait=None) -> None:
    """Вводить телефон отримувача в поле RoyalToys і ПЕРЕВІРЯЄ, що значення справді лишилось у полі.
    28.11 (eva_8-085489509): .fill() давав порожнє поле (на сторінці RT — маска/скидання значення), а власний обробник RT мовчки блокує сабміт без телефону
    (`telefon-polucha` порожній → червоний border, k=1, жодного запиту). Тому: спершу fill; якщо цифри не збігаються — друкуємо клавішами у трьох форматах
    (+380…, 0XXXXXXXXX, 380…) і після кожного читаємо значення назад. Не вдалось — OrderError ДО кліку (крок відкотиться), у повідомленні лише
    атрибути поля (placeholder/maxlength/назви mask-атрибутів), без значень. loc — Playwright Locator (або двійник у тесті)."""
    want = re.sub(r"\D", "", phone or "")
    if len(want) < 10:
        raise OrderError("телефон отримувача для форми RoyalToys порожній/некоректний")

    def ok() -> bool:
        return phone_still_ok(loc, phone)

    def pause(ms):
        if wait:
            wait(ms)

    def step(name, fn):
        """Кожен крок вводу в обгортці: збій/таймаут → OrderError з НАЗВОЮ кроку й станом поля (видиме/активне/редаговане), без значень (28.11: «збій TimeoutError» без кроку)."""
        try:
            return fn()
        except OrderError:
            raise
        except Exception as e:  # noqa: BLE001
            st = None
            try:
                st = {"vis": bool(loc.is_visible()), "enabled": bool(loc.is_enabled()), "editable": bool(loc.is_editable())}
                st["geom"] = loc.evaluate("e => { const r = e.getBoundingClientRect(); const t = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return {len: String(e.value || '').length, y: Math.round(r.top), h: Math.round(r.height), vh: window.innerHeight, cov: (t && t !== e) ? (t.tagName.toLowerCase() + (t.id ? '#' + t.id : '') + String(t.className || '').split(' ').filter(Boolean).slice(0, 3).map(c => '.' + c).join('')) : 'self'}; }")
            except Exception:  # noqa: BLE001
                pass        # st лишається тим, що вдалось зібрати (None або без geom)
            raise OrderError(f"телефон отримувача: крок «{name}» не вдався ({type(e).__name__}); стан поля: {json.dumps(st)}")

    step("fill", lambda: loc.fill(phone, timeout=8000))
    pause(200)
    if ok():
        return
    for variant in ("+" + want, want[-10:], want):
        n = len(variant)
        step("focus", lambda: loc.evaluate("e => e.focus()"))        # без pointer-actionability: click() тут давав TimeoutError (28.11), хоча поле vis/enabled/editable
        step("clear", lambda: loc.fill("", timeout=8000))
        step("type%d" % n, lambda: loc.press_sequentially(variant, delay=70, timeout=15000))
        step("change/blur", lambda: loc.evaluate("e => { e.dispatchEvent(new Event('change', {bubbles: true})); e.blur(); }"))
        pause(300)
        if ok():
            return
    try:
        attrs = loc.evaluate("e => ({ph: String(e.placeholder || '').slice(0, 30), ml: e.maxLength, attrs: Array.from(e.attributes).map(a => a.name).filter(n => /mask|pattern|format|type/i.test(n)).join(',')})")
    except Exception:  # noqa: BLE001
        attrs = None
    raise OrderError("телефон отримувача не вдалося ввести у форму RoyalToys (поле його не тримає): " + json.dumps(attrs, ensure_ascii=False)[:200])


def order_flow(order: dict, submit: bool = False, mode: str = "reserve") -> dict:
    """Оформлення в кабінеті RoyalToys. Без submit — зупиняємось перед фіналом. Повертає словник зі станом. Кошик лишається ЧИСТИМ (finally)."""
    from playwright.sync_api import sync_playwright
    order = validate_order(order)
    if submit and os.environ.get("RT_ORDER_SUBMIT") != "1":
        raise OrderError("фінал вимагає RT_ORDER_SUBMIT=1 (свідоме рішення власника)")
    if submit and not final_implemented(mode):
        raise OrderError(f"режим фіналу «{mode}» не підключено (є: {', '.join(FINAL_MODES)})")
    if submit:
        ensure_session()          # автовхід ДО будь-яких дій у кабінеті; збій = OrderError ДО кліку (runner відкотить крок)
    if not STATE_FILE.exists():
        raise OrderError(f"нема сесії {STATE_FILE.name}: --vps-login")
    # З submit=True ДО кліку «Резерв» (прапор скидається в False лише перед самим кліком) будь-яка помилка — кошик не порожній, пошук, форма, PDF — означає «точно НЕ відправлено»: runner має відкотити
    # крок у marking_ready й повторити (інакше замовлення назавжди застрягає в rt_ordering до ручного скидання БД — 28.11 eva_8-085489509: «кошик не порожній» залишив claim).
    res = {"ready": False, "submitted": False, "not_submitted_certain": bool(submit), "problems": []}
    blocked = {"final": False}
    up_dir = None        # temp-каталог копії PDF під коротким іменем: прибирається в зовнішньому finally (після фіналу/будь-якого виходу — форма може тримати File до відправки)
    aborted = []         # ДІАГНОСТИКА: шляхи (без query/тіла) POST-запитів, які лок заблокував — щоб побачити, куди насправді йде клік по «Резерв»
    seen_req = []        # ДІАГНОСТИКА: усі запити (метод+шлях) у вікні кліку «Резерв» — навіть GET/XHR, не лише заблоковані POST
    dialogs = []         # ДІАГНОСТИКА: діалоги confirm/alert, що з'явились у вікні кліку (текст маскується)
    armed = {"on": False, "passed": 0}        # фінальний POST /onestep дозволяється ЛИШЕ після всіх перевірок, безпосередньо перед кліком по «Резерв»
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(storage_state=str(STATE_FILE), service_workers="block")

            def _lock(r):
                req = r.request
                u = urlparse(req.url)
                _entry = f"{req.method} {u.path}"
                if armed["on"] and len(seen_req) < 25 and _entry not in seen_req and not re.search(r"\.(png|jpe?g|gif|svg|webp|css|woff2?|ico)$", u.path):
                    seen_req.append(_entry)
                d = lock_decision(req.method, (u.hostname or "").lower() in HOST_OK, u.path.rstrip("/"), armed["on"])
                if d == "continue":
                    return r.continue_()
                if d == "final_pass":
                    armed["on"] = False                          # ОДНОРАЗОВО: після першого пропущеного фінального POST лок знову закритий
                    armed["passed"] += 1
                    return r.continue_()
                if req.method not in ("GET", "HEAD") and len(aborted) < 12 and _entry not in aborted:
                    aborted.append(_entry)
                if d == "final_blocked":
                    blocked["final"] = True                      # фінальний POST поза озброєним вікном блокується ЗАВЖДИ
                return r.abort()
            ctx.route("**/*", _lock)
            page = ctx.new_page()
            def _on_dialog(d):
                try:
                    if armed["on"] and len(dialogs) < 3:
                        dialogs.append(d.type + ": " + _mask_pii(d.message, order)[:90])
                finally:
                    d.accept()
            page.on("dialog", _on_dialog)
            page.goto(CART_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            if not _logged_in(page):
                raise OrderError("сесія не прийнята — --vps-login")
            res["balance"] = _balance(page.inner_text("body"))

            def cart_empty() -> bool:
                """Позитивна ознака порожнього кошика: залогінені, нема рядків кількості і є напис про порожній кошик."""
                return _logged_in(page) and page.locator("input[name^='quantity[']").count() == 0 and bool(re.search(r"порожн|пусто", page.inner_text("body"), re.I))

            def clear_cart():
                for _ in range(30):
                    page.goto(CART_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                    page.wait_for_timeout(1500)
                    if cart_empty():
                        return
                    rm = page.locator(".cart-item__remove")
                    if rm.count() == 0:
                        raise OrderError("кошик не порожній, але елемента видалення нема (сесія/верстка) — очистіть вручну")
                    rm.first.evaluate("e => e.click()")
                    page.wait_for_timeout(1800)
                raise OrderError("кошик не вдалося очистити")
            if page.locator("input[name^='quantity[']").count() > 0:
                raise OrderError("кошик у кабінеті RoyalToys не порожній (чужі позиції) — очистіть вручну; автоматично не чіпаю")
            try:
                # 1) позиції в кошик (за артикулом: пошук → картка з точним «Арт.: …»)
                for it in order["items"]:
                    page.goto(SEARCH_URL + quote(it["vendor_code"]), wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                    page.wait_for_timeout(1800)
                    links = page.eval_on_selector_all("a[href*='/product/']", "els => [...new Set(els.map(e => e.getAttribute('href')))].slice(0,8)")
                    found = False
                    for href in links:
                        page.goto("https://royaltoys.com.ua" + href, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                        page.wait_for_timeout(1200)
                        _body = page.inner_text("body")
                        if re.search(r"Арт\.?\s*:?\s*" + re.escape(it["vendor_code"]) + r"(?!\w)", _body):
                            if is_remote_warehouse(_body):
                                res.setdefault("remote_items", []).append(it["vendor_code"])      # 23.12.2026: віддалений склад — РЕЗЕРВ/«По своей ТТН» неможливі, лише ТТН RT
                            variant_rows = page.locator("label.product__skus-label")
                            if variant_rows.count() > 0:
                                # сторінка з ВАРІАНТАМИ (колір/розмір): кожен має свій рядок «Арт.: …» і СВОЮ кнопку «В кошик»; клікаємо кнопку саме в рядку з потрібним артикулом
                                # (22.11.2026 eva_8-084959229: «M 0003(Red)» клало Green — клікалась ПЕРША кнопка на сторінці; звірка кошика це зловила й нічого не замовила)
                                match = [k for k in range(variant_rows.count()) if row_has_vendor_code(variant_rows.nth(k).inner_text(), it["vendor_code"])]
                                if len(match) != 1:
                                    continue          # нема/неоднозначно серед варіантів цієї сторінки → наступне посилання; у кінці «товар за артикулом не знайдено» (нічого не додано)
                                btn = variant_rows.nth(match[0]).locator("button.js-add-single-sku, button.add-to-cart, button[class*=add]").first
                            else:
                                btn = page.locator("button.add-to-cart, button[class*=add], .js-add-to-cart").first
                            if btn.count() == 0:
                                raise OrderError(f"{it['vendor_code']}: кнопки «в кошик» нема (товар недоступний?)")
                            btn.evaluate("e => e.click()")
                            page.wait_for_timeout(2200)
                            found = True
                            break
                    if not found:
                        raise OrderError(f"{it['vendor_code']}: товар за артикулом не знайдено")
                # 2) кількості + звірка кошика
                page.goto(CART_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                page.wait_for_timeout(1800)
                rows = page.eval_on_selector_all("input[name^='quantity[']", "els => els.map(e => [e.name, e.value, (e.closest('[class*=cart-item]') || e.closest('tr') || e.parentElement.parentElement).innerText])")
                want = {it["vendor_code"]: it["qty"] for it in order["items"]}
                for name, val, txt in rows:
                    vc = cart_row_vendor_code(txt, want)
                    if vc in want and int(val or 0) != want[vc]:
                        page.locator("input[name='%s']" % name).first.fill(str(want[vc]))
                        page.locator("input[name='%s']" % name).first.press("Tab")
                        page.wait_for_timeout(2200)
                page.goto(CART_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                page.wait_for_timeout(1800)
                got = {}
                for name, val, txt in page.eval_on_selector_all("input[name^='quantity[']", "els => els.map(e => [e.name, e.value, (e.closest('[class*=cart-item]') || e.closest('tr') || e.parentElement.parentElement).innerText])"):
                    got[cart_row_vendor_code(txt, want) or name] = int(val or 0)
                if got != want:
                    dbg_rows = [re.sub(r"\s+", " ", str(t))[:140] for _, _, t in rows]      # діагностика (без f-string-вкладених лапок: python на VPS може бути <3.12)
                    raise OrderError(f"кошик не збігається з замовленням: у кошику {got}, потрібно {want}; рядки кошика (діагностика): {dbg_rows}")
                cart_text = page.inner_text("body")
                res["cart_total"] = total_after_label(cart_text)
                expected = sum(it["cost"] * it["qty"] for it in order["items"])
                if res["cart_total"] is None:
                    raise OrderError("не вдалося прочитати суму кошика — зупинка")
                verdict = cart_total_verdict(expected, res["cart_total"])
                if verdict == "invalid":
                    raise OrderError(f"сума кошика {res['cart_total']} некоректна (очікувана {expected:.2f}) — зупинка")
                if verdict == "above":
                    # діагностика (01.12.2026, замовлення eva_8-085834599): фрагмент тексту після «Всього» — що саме прочитав _money
                    _after = re.sub(r"\s+", " ", cart_text.split("Всього", 1)[-1])[:160] if "Всього" in cart_text else ""
                    raise OrderError(f"сума кошика {res['cart_total']} ДОРОЖЧА за очікувану за оптом {expected:.2f} — зупинка (ціна на сайті постачальника зросла?); текст після «Всього»: {_after!r}")
                if verdict == "below":
                    # 02.12.2026: eva_8-085834599 (2 × rt-60657): кошик RoyalToys 238.28 = реальний підсумок («Всього: 238,28 грн.», підтверджено діагностикою), експорт давав 310.00. Дешевше за очікуване — не загроза грошам
                    # (позиції й кількості вже звірено вище: got == want); фіксуємо різницю для звіту, оформлення йде далі.
                    res["cart_below_expected"] = round(expected - res["cart_total"], 2)
                res["min_order_note"] = [l.strip() for l in cart_text.splitlines() if "Мінімальн" in l][:2]
                if submit and res.get("remote_items"):
                    raise OrderError(f"товар віддаленого складу RoyalToys (Одеса): {', '.join(res['remote_items'])} — оформлення «По своей ТТН» неможливе (RT скасовує; Одеса лише по ТТН RT) — зупинка до будь-якого кліку")
                # 3) оформлення «по своїй ТТН»
                page.goto(ONESTEP_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                page.wait_for_timeout(3500)
                page.locator("input[name='shipping_id'][value='%s']" % SHIPPING_OWN_TTN).first.evaluate("e => e.click()")
                page.wait_for_timeout(3000)

                def setf(name, val):
                    page.locator("[name='%s']" % name).first.fill(val, timeout=8000)
                pre = "customer_%s[address.shipping]" % SHIPPING_OWN_TTN
                if order["recipient_name"]:
                    setf(pre + "[fio-poluchately]", order["recipient_name"])
                if order["recipient_phone"]:
                    enter_phone(page.locator("[name='%s[telefon-polucha]']" % pre).first, order["recipient_phone"], page.wait_for_timeout)
                setf(pre + "[nomer-ttn]", order["ttn_number"])
                sel = page.locator("[name='%s[variant-oplaty]']" % pre).first
                sel.evaluate("(e, v) => { const o = [...e.options].find(x => x.value === v); if (!o) throw new Error('no option'); e.value = v; e.dispatchEvent(new Event('change', {bubbles:true})); }", PAYMENT_PREPAID)
                if order["comment"]:
                    page.locator("textarea[name='comment']").first.evaluate("(e, v) => { e.value = v; e.dispatchEvent(new Event('input', {bubbles:true})); e.dispatchEvent(new Event('change', {bubbles:true})); }", order["comment"])
                # Файл вантажимо під КОРОТКОЮ безпечною назвою «<№ТТН>.pdf» (живий прогін 20.10: довге ім'я «site_PT-…193ef9.pdf» форма RoyalToys показала скороченим, і звірка «ім'я є у формі» хибно сказала «PDF не з'явився»).
                # Підтвердження завантаження — ДВІ ознаки: HTTP 200 на POST /orderaddon (дозволений локом) І ім'я/початок № ТТН у тексті форми.
                up_dir = tempfile.mkdtemp(prefix="rt_up_")
                up_pdf = Path(up_dir) / (order["ttn_number"] + ".pdf")
                shutil.copyfile(order["marking_pdf"], up_pdf)
                upload_ok = False
                upload_status = None
                try:
                    with page.expect_response(lambda r: "orderaddon" in r.url and r.request.method == "POST", timeout=20000) as _up:
                        page.locator("input[type=file][name='addon[]']").first.set_input_files(str(up_pdf), timeout=15000)
                    upload_status = _up.value.status
                    upload_ok = upload_status == 200
                except Exception as _e:  # noqa: BLE001
                    upload_ok = False
                    upload_status = type(_e).__name__            # діагностика: HTTP-код відповіді /orderaddon або тип винятку (таймаут — відповіді нема)
                page.wait_for_timeout(3500)
                form_text = re.sub(r"\s+", " ", page.eval_on_selector("form.checkout-form", "f => f.innerText"))
                res["pdf_uploaded"] = bool(upload_ok and (up_pdf.name in form_text or order["ttn_number"][:8] in form_text))
                res["upload_status"] = upload_status
                if not res["pdf_uploaded"]:
                    res["problems"].append(f"PDF маркування не з'явився в формі після завантаження (orderaddon: {upload_status})")
                res["total_on_checkout"] = _money(form_text.split("Всього", 1)[-1][:40]) if "Всього" in form_text else None   # формат форми оформлення не підтверджено так, як кошика — лишаємо перевірений legacy-парсер (rt_total співпадав з очікуваною в усіх минулих замовленнях), а хибне читання ловить звірка нижче з кошиком (суворий парсер) і з очікуваною
                _cv = checkout_total_verdict(expected, res["cart_total"], res["total_on_checkout"])
                if _cv in ("above_expected", "cart_mismatch"):
                    raise OrderError(f"сума на оформленні {res['total_on_checkout']} {'дорожча за очікувану' if _cv == 'above_expected' else '≠ суми кошика'} (очікувана {expected:.2f}, кошик {res['cart_total']}) — зупинка до озброєння")
                res["checkout_warnings"] = [w for w in page.eval_on_selector_all("[class*=error], [class*=warning], .alert", "els => els.filter(e => e.offsetParent !== null).map(e => e.textContent.trim().slice(0,160))") if w][:5]
                res["balance"] = _balance(form_text) if _balance(form_text) is not None else res.get("balance")
                # ДІАГНОСТИКА (20.10, перегляд результату — одразу після першого dry-run на VPS: з цього пишу фінальні кнопки «Резерв»/«З балансу»): які саме кнопки/поля є у формі оформлення. Лише читання DOM, без значень полів ПІБ/телефону.
                try:
                    res["final_buttons"] = page.eval_on_selector_all("form.checkout-form button, form.checkout-form input[type=submit], form.checkout-form input[name=confirmation]",
                                                                    "els => els.map(e => ({tag: e.tagName, type: e.type || '', name: e.name || '', value: (e.name === 'confirmation' ? String(e.value || '') : '').slice(0, 60), text: (e.innerText || '').trim().slice(0, 80), cls: String(e.className || '').slice(0, 60), form_action: ((e.form && e.form.getAttribute('action')) || '').split('?')[0]}))")
                except Exception:  # noqa: BLE001
                    res["final_buttons"] = None      # None = збій читання (≠ «форма без кнопок» = [])
                if not res["problems"] and not res["checkout_warnings"]:
                    res["ready"] = True
                if submit:
                    res["not_submitted_certain"] = True      # усі наступні raise — ДО натискання; фінальна реалізація МУСИТЬ виставити False безпосередньо ПЕРЕД кліком (runner відкочує крок лише за True)
                    if not res["ready"]:
                        raise OrderError(f"фінал не виконано: {res['problems'] or res['checkout_warnings']}")
                    if res["total_on_checkout"] is None:
                        raise OrderError("не вдалося прочитати суму на оформленні — зупинка")
                    if mode == "balance" and (res["balance"] is None or res["balance"] < res["total_on_checkout"]):
                        raise OrderError(f"недостатньо балансу (доступно {res['balance']}, сума {res['total_on_checkout']})")   # для «Резерв» баланс НЕ потрібен (замовлення просто чекає оплати)
                    def orders_text():
                        """Список замовлень у ОКРЕМІЙ вкладці (форма оформлення в основній не губиться)."""
                        p2 = ctx.new_page()
                        try:
                            p2.goto("https://royaltoys.com.ua/ua/my/orders/", wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                            p2.wait_for_timeout(1500)
                            return p2.inner_text("body")
                        finally:
                            p2.close()
                    before_text = orders_text()
                    if _squash(order["ttn_number"]) in _squash(before_text):
                        raise OrderError("замовлення з цим № ТТН уже є в кабінеті — повторно не створюємо")
                    refs_before = set(re.findall(r"RT\d{6,}", before_text))      # номери RT ДО кліку: новий резерв = номер, якого тут не було
                    # РЕЗЕРВ. Усі перевірки нижче — ДО озброєння: помилка тут = «точно не відправлено» (чистий відкат кроку)
                    if blocked["final"]:
                        raise OrderError("під час заповнення форми сторінка вже пробувала відправити фінальний POST — зупинка (форма поводиться несподівано)")
                    btn = page.locator("form.checkout-form button.glavs.no")
                    if btn.count() != 1:
                        raise OrderError(f"кнопка «Резерв» не знайдена або неоднозначна ({btn.count()}) — верстка змінилась, зупинка")
                    btn_text = (btn.first.inner_text() or "")
                    if "Резерв" not in btn_text or "балансу" in btn_text:
                        raise OrderError("кнопка за селектором .glavs.no — не «Резерв» (верстка змінилась) — зупинка")
                    # КРОК 1 (живий лог 20.10 17:25): «Резерв»/«З балансу» — лише ПЕРЕМИКАЧ режиму (type=button, клас .active; запиту не шле — seen_req порожній). Справжня відправка форми — окрема кнопка #checkout-btn. Перемикач тиснемо при ЗАКРИТОМУ лоці (armed=False): це ще не відправка.
                    if not btn.first.evaluate("e => e.classList.contains('active')"):        # якщо перемикач уже активний — не тиснемо (можливий toggle)
                        btn.first.evaluate("e => e.click()")
                        page.wait_for_timeout(800)
                    if blocked["final"]:
                        raise OrderError("клік перемикача «Резерв» спробував відправити фінальний POST — зупинка (форма поводиться несподівано)")
                    mode_state = page.evaluate("() => ({no: !!document.querySelector('form.checkout-form button.glavs.no.active'), otp: !!document.querySelector('form.checkout-form button.glavs.otp.active'), n: document.querySelectorAll('button.glavs.active').length})")
                    if not mode_state["no"] or mode_state["otp"] or mode_state["n"] != 1:
                        raise OrderError(f"перемикач «Резерв» не став активним (резерв={mode_state['no']}, з балансу={mode_state['otp']}, активних на сторінці={mode_state['n']}) — зупинка")
                    # КРОК 2: кнопка відправки форми. Перевірки — ДО озброєння.
                    sub = page.locator("form.checkout-form #checkout-btn")
                    if sub.count() != 1:
                        raise OrderError(f"кнопка відправки #checkout-btn не знайдена або неоднозначна ({sub.count()}) — верстка змінилась, зупинка")
                    sub_text = re.sub(r"\s+", " ", sub.first.inner_text() or "").strip()
                    res["submit_button_text"] = sub_text[:60]
                    res["submit_button_type"] = sub.first.get_attribute("type")
                    if not sub.first.is_visible() or not sub.first.is_enabled() or "балансу" in sub_text:
                        raise OrderError(f"кнопка відправки недоступна або має несподіваний текст («{sub_text[:40]}») — зупинка")
                    if order["recipient_phone"] and not phone_still_ok(page.locator("[name='%s[telefon-polucha]']" % pre).first, order["recipient_phone"]):
                        raise OrderError("телефон отримувача зник із форми до кліку (подія/перерендер RoyalToys після введення) — зупинка до озброєння, крок відкотиться")
                    # З цього рядка результат може бути невідомим: помилки лишають rt_ordering (автоповтору немає)
                    res["not_submitted_certain"] = False
                    armed["on"] = True
                    try:
                        sub.first.evaluate("e => e.click()")
                        page.wait_for_timeout(6000)
                    finally:
                        armed["on"] = False                      # лок відкритий лише на мить кліку (і при винятку теж)
                    after = orders_text()
                    # ПІДТВЕРДЖЕННЯ (живий прогін 20.10 17:27: резерв RT000773594 створено, але список замовлень НЕ показує ТТН → «не знайдено» було хибним). Дві ознаки: (а) ТТН у списку (як раніше) АБО
                    # (б) фінальний POST пропущено (passed>0) І з'явився РІВНО ОДИН новий номер RT, чия сума збігається з сумою оформлення. Кілька нових RT / збіг суми не підтверджено → «невідомо», ручна звірка.
                    new_ref, new_block = None, ""
                    if armed["passed"] > 0:
                        new_ref, new_block = confirm_new_reserve(after, refs_before, res.get("total_on_checkout"), sum(it["qty"] for it in order["items"]))
                    if new_ref is None and _squash(order["ttn_number"]) not in _squash(after):
                        if armed["passed"] == 0:
                            res["problems"].append("заблоковані POST після кліку: " + (", ".join(aborted) or "жодного"))
                            try:
                                _errs = page.eval_on_selector_all("[class*=error], [class*=warning], .alert", "els => els.filter(e => e.offsetParent !== null).map(e => e.textContent.trim()).filter(Boolean).slice(0, 3)")
                            except Exception:  # noqa: BLE001
                                _errs = []
                            _errs = [re.sub(r"[+\d][\d\s()\-]{5,}\d", "#", re.sub(r"\s+", " ", x))[:70] for x in _errs]     # цифри/телефони маскуємо: ПІБ/телефон не мають потрапити в rt_error/алерт
                            res["problems"].append("видимі повідомлення форми після кліку: " + (" | ".join(_errs) or "нема"))
                            res["problems"].append("усі запити у вікні кліку: " + (", ".join(seen_req) or "жодного") + "; діалоги: " + (" | ".join(dialogs) or "нема"))
                            try:    # ДІАГНОСТИКА 28.11 (eva_8-085489509: клік без жодного запиту): HTML5-валідація форми мовчки блокує сабміт — лише ІМЕНА/типи/повідомлення полів, значень (ПІБ/телефон) не читаємо
                                _val = page.evaluate("""() => { const f = document.querySelector('form.checkout-form'); if (!f) return null;
                                    return {valid: f.checkValidity(), novalidate: f.noValidate, action_set: !!f.getAttribute('action'),
                                            invalid: Array.from(f.elements).filter(e => e.willValidate && !e.validity.valid).slice(0, 8).map(e => ({n: String(e.name || e.id || '').slice(0, 60), t: e.type, req: e.required, vis: e.offsetParent !== null, m: String(e.validationMessage || '').slice(0, 60)})),
                                            hidden_required_empty: Array.from(f.querySelectorAll('[required]')).filter(e => e.offsetParent === null && !e.value).slice(0, 5).map(e => String(e.name || e.id || '').slice(0, 60))}; }""")
                                res["problems"].append("валідація форми після кліку: " + json.dumps(_val, ensure_ascii=False)[:900])
                            except Exception:  # noqa: BLE001
                                res["problems"].append("валідація форми після кліку: не прочитано")
                            try:    # ДІАГНОСТИКА 28.11 (валідація чиста: valid=true, novalidate=true, action нема → сабміт робить JS сторінки): які jQuery-обробники click/submit висять на #checkout-btn/формі (код САЙТУ RT, не значення полів)
                                _hnd = page.evaluate("""() => { const out = {}; try { const J = window.jQuery; if (!J) return {nojq: true};
                                    const ev = J._data(document, 'events') || {}; const btn = document.querySelector('#checkout-btn');
                                    out.chain = []; for (let e = btn, n = 0; e && n < 7; e = e.parentElement, n++) out.chain.push(e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + String(e.className || '').split(' ').filter(Boolean).slice(0, 3).map(c => '.' + c).join(''));
                                    out.step_confirmation = !!(btn && btn.closest('.step-confirmation'));
                                    const matched = [], other = []; let fullcode = '';
                                    for (const k of ['click', 'submit']) for (const h of (ev[k] || [])) { if (!h.selector) continue; let m = false; try { m = J(btn).is(h.selector); } catch (e) { m = false; }
                                        const code = String(h.handler).replace(/\\s+/g, ' ');
                                        if (m) { if (!fullcode) fullcode = code; matched.push(k + ' ' + h.selector.slice(-60) + ' => ' + code.slice(0, 1400)); }
                                        else if (/checkout|confirm|step/.test(h.selector)) other.push(k + ' ' + h.selector.slice(-80) + ' => ' + code.slice(0, 300)); }
                                    out.matched = matched.slice(0, 1).map(x => x.slice(0, 160)); out.other = other.slice(0, 2).map(x => x.slice(0, 200));
                                    out.submit_sel = (ev.submit || []).map(h => h.selector || '-').slice(0, 8);
                                    out.code_len = fullcode.length; out.tail2 = fullcode.slice(6200, 12500);
                                    out.fields10 = Array.from(document.querySelectorAll('.shipping-10 input, .shipping-10 select, .shipping-10 textarea')).slice(0, 24).map(e => { const w = e.closest('[class*=wa-field-address-]'); const c = w ? Array.from(w.classList).find(x => x.indexOf('wa-field-address-') === 0) : ''; return (c || e.name || '?').replace('wa-field-address-', '').slice(0, 30) + ':' + (e.value ? 'filled' + (e.name && e.name.indexOf('nomer-ttn') >= 0 ? '(len' + String(e.value).length + ')' : '') : 'EMPTY'); });
                                    const rs = document.querySelector('.shipping-10 select.shipping-rates'); out.rates10 = rs ? String(rs.value).slice(0, 20) : null;
                                    const of = document.querySelector('#orderaddon-files'); out.files_html_len = of ? of.innerHTML.replace(/s+/g, '').length : null;
                                    out.shipping_blocks = Array.from(document.querySelectorAll('div, li, section')).filter(e => Array.from(e.classList).some(c => /^shipping-[0-9]+$/.test(c))).slice(0, 8).map(e => Array.from(e.classList).filter(c => /^shipping-[0-9]+$/.test(c) || c === 'sel').join('.'));
                                    out.fields15 = Array.from(document.querySelectorAll('.shipping-15 input, .shipping-15 select, .shipping-15 textarea')).slice(0, 20).map(e => { const w = e.closest('[class*=wa-field-address-]'); const c = w ? Array.from(w.classList).find(x => x.indexOf('wa-field-address-') === 0) : ''; return (c || e.name || '?').replace('wa-field-address-', '').slice(0, 30) + ':' + (e.value ? 'filled' : 'EMPTY'); });
                                    const f = document.querySelector('form.checkout-form'); const fe = (f && J._data(f, 'events')) || {};
                                    out.form = Object.keys(fe).slice(0, 8).map(k => k + ':' + fe[k].map(h => h.selector || '-').join(','));
                                } catch (e) { out.err = String(e).slice(0, 120); } return out; }""")
                                _hs = re.sub(r"[+\d][\d\s()\-]{5,}\d", "#", json.dumps(_hnd, ensure_ascii=False))     # цифрові послідовності маскуємо (телефони/ТТН не мають потрапити в журнал)
                                for _t in [t for t in re.split(r"\s+", order["recipient_name"]) if len(t) > 2]:
                                    _hs = _hs.replace(_t, "#")
                                res["problems"].append("обробники кнопки після кліку: " + _hs[:11000])
                            except Exception:  # noqa: BLE001
                                res["problems"].append("обробники кнопки після кліку: не прочитано")
                            try:
                                _toks = [t for t in re.split(r"\s+", order["recipient_name"]) if len(t) > 2] + ([order["recipient_phone"][-4:]] if order["recipient_phone"] else [])
                                _dom = page.evaluate("""(toks) => {
                                    const vis = e => e.offsetParent !== null;
                                    let mask = t => { t = String(t || '').replace(/\\s+/g, ' ').replace(/[+\\d][\\d\\s()\\-]{5,}\\d/g, '#'); toks.forEach(k => { if (k) t = t.split(k).join('#').split(k.toLowerCase()).join('#'); }); return t; };
                                    const modals = Array.from(document.querySelectorAll('.modal, .popup, [role=dialog], .fancybox-container, .mfp-content, .swal2-popup, .remodal, .jconfirm')).filter(vis).map(e => mask(e.innerText).slice(0, 100));
                                    const btns = Array.from(document.querySelectorAll('form.checkout-form button.glavs, #checkout-btn')).map(e => ({cls: String(e.className).slice(0, 40), dis: !!e.disabled, vis: vis(e), onclick: !!e.getAttribute('onclick'), data: Object.keys(e.dataset || {}).join(',')}));
                                    const chk = Array.from(document.querySelectorAll('form.checkout-form input[type=checkbox]')).map(e => ({n: e.name, c: e.checked, r: e.required}));
                                    let ev = '';
                                    try { const b = document.querySelector('form.checkout-form #checkout-btn'); const d = window.jQuery && jQuery._data(b, 'events'); ev = d ? Object.keys(d).join(',') : 'нема own-handlers'; } catch (x) { ev = 'err'; }
                                    const inl = Array.from(document.scripts).filter(s => !s.src && /glavs/.test(s.textContent)).map(s => { const t = s.textContent; const i = t.indexOf('glavs'); return mask(t.slice(Math.max(0, i - 100), i + 300)); });
                                    return {modals: modals.slice(0, 3), btns, chk, ev, inl: inl.slice(0, 2)};
                                }""", _toks)
                                res["problems"].append("DOM після кліку: " + json.dumps(_dom, ensure_ascii=False)[:1800])
                            except Exception:  # noqa: BLE001
                                res["problems"].append("DOM після кліку: не прочитано")
                            # дві ознаки разом: лок не пропустив жодного фінального POST І ТТН у списку немає → резерву не створено, чистий відкат (якщо обхідний шлях усе ж створив резерв і ТТН видно — це успіх нижче)
                            res["not_submitted_certain"] = True
                            raise OrderError("клік відправки форми (#checkout-btn) не дав фінального POST (лок не пропустив жодного), ТТН у списку немає — резерву не створено")
                        raise OrderError("після кліку «Резерв» замовлення з цим № ТТН у списку не знайдено — результат невідомий, звірте кабінет вручну")
                    if new_ref is not None:
                        res["rt_order_ref"] = new_ref
                        res["reserve_status_seen"] = bool(re.search(r"резерв|очіку\w*\s+оплат|очікує|Новий", new_block, re.I))
                        res["confirmed_by"] = "new_rt_number_and_sum"
                    else:
                        # номер замовлення RoyalToys (RT…) найближчий ПЕРЕД ТТН у тексті списку; ТТН показана групами/нема RT — позначаємо за ТТН
                        pos = after.find(order["ttn_number"])
                        window = after[max(0, pos - 400):pos] if pos >= 0 else ""      # лише ПЕРЕД ТТН: номер сусіднього (наступного) рядка не береться
                        refs = re.findall(r"RT\d{6,}", window)
                        res["rt_order_ref"] = refs[-1] if refs else "ttn-" + order["ttn_number"]
                        res["reserve_status_seen"] = bool(re.search(r"резерв|очіку\w*\s+оплат|очікує", window, re.I))
                        res["confirmed_by"] = "ttn_in_list"
                    res["submitted"] = True
                    res["mode"] = "reserve"
            finally:
                if up_dir:
                    shutil.rmtree(up_dir, ignore_errors=True)
                try:
                    clear_cart()                                     # кошик завжди чистий (не лишаємо чернетку)
                except Exception:  # noqa: BLE001
                    res["problems"].append("кошик не очищено")
        except OrderError as e:
            res["problems"].append(str(e))
        except Exception as e:  # noqa: BLE001
            res["problems"].append(f"збій {type(e).__name__}")        # без тексту винятку: журнал Playwright міг би містити введені значення
        finally:
            browser.close()
    res["final_post_blocked"] = blocked["final"]          # інформаційно: спроба фінального POST (мала б бути 0, бо код фінал не натискає)
    res["ready"] = bool(res["ready"] and not res["problems"] and not blocked["final"])
    return res


def order_flow_rt_ttn(order: dict, submit: bool = False) -> dict:
    """Оформлення товару ВІДДАЛЕНОГО складу (Одеса) в кабінеті RoyalToys: перевізник «Нова пошта» (ТТН створює RT), оплата «З балансу» (23.12.2026: Одеса приймається лише по ТТН RT, «По своей ТТН» RT скасовує).
    order: items[{vendor_code,qty,cost}], recipient_name, recipient_phone, np_city_name, np_area, np_wh_number. Без submit — доходимо до форми й нічого не відправляємо. Кошик лишається чистим (finally).
    ТТН НП тут НЕ створюється нами — номер потім видає RT (читається з кабінету окремим кроком)."""
    from playwright.sync_api import sync_playwright
    city_name = " ".join(str(order.get("np_city_name") or "").split())
    area = " ".join(str(order.get("np_area") or "").split())
    wh_number = str(order.get("np_wh_number") or "").strip()
    wh_desc = str(order.get("np_wh_description") or "")
    order = validate_order({**order, "require_recipient": True}, need_ttn=False)
    if not city_name or not re.fullmatch(r"\d{1,6}", wh_number):
        raise OrderError("потрібні np_city_name і np_wh_number (назва міста НП і номер відділення)")
    if submit and os.environ.get("RT_ORDER_SUBMIT") != "1":
        raise OrderError("фінал вимагає RT_ORDER_SUBMIT=1 (свідоме рішення власника)")
    if submit:
        ensure_session()
    if not STATE_FILE.exists():
        raise OrderError(f"нема сесії {STATE_FILE.name}: --vps-login")
    res = {"ready": False, "submitted": False, "not_submitted_certain": bool(submit), "problems": [], "mode": "rt_ttn_balance", "remote_items": []}
    blocked = {"final": False}
    armed = {"on": False, "passed": 0}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(storage_state=str(STATE_FILE), service_workers="block")

            def _lock(r):
                req = r.request
                u = urlparse(req.url)
                d = lock_decision(req.method, (u.hostname or "").lower() in HOST_OK, u.path.rstrip("/"), armed["on"])
                if d == "continue":
                    return r.continue_()
                if d == "final_pass":
                    armed["on"] = False
                    armed["passed"] += 1
                    return r.continue_()
                if d == "final_blocked":
                    blocked["final"] = True
                return r.abort()
            ctx.route("**/*", _lock)
            page = ctx.new_page()
            page.on("dialog", lambda d: d.accept())
            page.goto(CART_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            if not _logged_in(page):
                raise OrderError("сесія не прийнята — --vps-login")
            res["balance"] = _balance(page.inner_text("body"))

            def cart_empty() -> bool:
                return _logged_in(page) and page.locator("input[name^='quantity[']").count() == 0 and bool(re.search(r"порожн|пусто", page.inner_text("body"), re.I))

            def clear_cart():
                for _ in range(30):
                    page.goto(CART_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                    page.wait_for_timeout(1500)
                    if cart_empty():
                        return
                    rm = page.locator(".cart-item__remove")
                    if rm.count() == 0:
                        raise OrderError("кошик не порожній, але елемента видалення нема (сесія/верстка) — очистіть вручну")
                    rm.first.evaluate("e => e.click()")
                    page.wait_for_timeout(1800)
                raise OrderError("кошик не вдалося очистити")
            if page.locator("input[name^='quantity[']").count() > 0:
                raise OrderError("кошик у кабінеті RoyalToys не порожній (чужі позиції) — очистіть вручну; автоматично не чіпаю")
            try:
                # 1) позиції в кошик (як у order_flow) + ознака віддаленого складу кожної
                for it in order["items"]:
                    page.goto(SEARCH_URL + quote(it["vendor_code"]), wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                    page.wait_for_timeout(1800)
                    links = page.eval_on_selector_all("a[href*='/product/']", "els => [...new Set(els.map(e => e.getAttribute('href')))].slice(0,8)")
                    found = False
                    for href in links:
                        page.goto("https://royaltoys.com.ua" + href, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                        page.wait_for_timeout(1200)
                        _body = page.inner_text("body")
                        if re.search(r"Арт\.?\s*:?\s*" + re.escape(it["vendor_code"]) + r"(?!\w)", _body):
                            variant_rows = page.locator("label.product__skus-label")
                            if variant_rows.count() > 0:
                                match = [k for k in range(variant_rows.count()) if row_has_vendor_code(variant_rows.nth(k).inner_text(), it["vendor_code"])]
                                if len(match) != 1:
                                    continue
                                btn = variant_rows.nth(match[0]).locator("button.js-add-single-sku, button.add-to-cart, button[class*=add]").first
                            else:
                                btn = page.locator("button.add-to-cart, button[class*=add], .js-add-to-cart").first
                            if btn.count() == 0:
                                raise OrderError(f"{it['vendor_code']}: кнопки «в кошик» нема (товар недоступний?)")
                            if is_remote_warehouse(_body):
                                res["remote_items"].append(it["vendor_code"])
                            btn.evaluate("e => e.click()")
                            page.wait_for_timeout(2200)
                            found = True
                            break
                    if not found:
                        raise OrderError(f"{it['vendor_code']}: товар за артикулом не знайдено")
                if sorted(res["remote_items"]) != sorted(it["vendor_code"] for it in order["items"]):
                    raise OrderError(f"режим «по ТТН RT» лише для товарів віддаленого складу, а тут не всі такі (віддалені: {res['remote_items']}) — змішане замовлення розділити вручну")
                # 2) кількості + звірка кошика й суми
                page.goto(CART_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                page.wait_for_timeout(1800)
                rows = page.eval_on_selector_all("input[name^='quantity[']", "els => els.map(e => [e.name, e.value, (e.closest('[class*=cart-item]') || e.closest('tr') || e.parentElement.parentElement).innerText])")
                want = {it["vendor_code"]: it["qty"] for it in order["items"]}
                for name, val, txt in rows:
                    vc = cart_row_vendor_code(txt, want)
                    if vc in want and int(val or 0) != want[vc]:
                        page.locator("input[name='%s']" % name).first.fill(str(want[vc]))
                        page.locator("input[name='%s']" % name).first.press("Tab")
                        page.wait_for_timeout(2200)
                page.goto(CART_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                page.wait_for_timeout(1800)
                got = {}
                for name, val, txt in page.eval_on_selector_all("input[name^='quantity[']", "els => els.map(e => [e.name, e.value, (e.closest('[class*=cart-item]') || e.closest('tr') || e.parentElement.parentElement).innerText])"):
                    got[cart_row_vendor_code(txt, want) or name] = int(val or 0)
                if got != want:
                    raise OrderError(f"кошик не збігається з замовленням: у кошику {got}, потрібно {want}")
                cart_text = page.inner_text("body")
                res["cart_total"] = total_after_label(cart_text)
                expected = sum(it["cost"] * it["qty"] for it in order["items"])
                if res["cart_total"] is None:
                    raise OrderError("не вдалося прочитати суму кошика — зупинка")
                verdict = cart_total_verdict(expected, res["cart_total"])
                if verdict in ("invalid", "above"):
                    raise OrderError(f"сума кошика {res['cart_total']} {'некоректна' if verdict == 'invalid' else 'ДОРОЖЧА за очікувану'} (очікувана за оптом {expected:.2f}) — зупинка")
                # 3) оформлення «Нова пошта» (ТТН створює RT)
                page.goto(ONESTEP_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                page.wait_for_timeout(3500)
                page.locator("input[name='shipping_id'][value='%s']" % SHIPPING_NP).first.evaluate("e => e.click()")
                page.wait_for_timeout(3000)
                city_sel = "select[name='shipping_%s[1]']" % SHIPPING_NP
                wh_sel = "select[name='np2_wh_select%s']" % SHIPPING_NP
                set_js = "(a) => { const s = document.querySelector(a[0]); if (!s) throw new Error('no select'); if (![...s.options].some(o => o.value === a[1])) throw new Error('no option'); s.value = a[1]; if (window.jQuery) { window.jQuery(s).trigger('change'); } else { s.dispatchEvent(new Event('change', {bubbles: true})); } }"
                city_opts = page.eval_on_selector(city_sel, "s => [...s.options].map(o => o.value)")
                city_val = match_city_option(city_opts, city_name, area)
                if not city_val:
                    raise OrderError(f"місто «{city_name}» ({area}) у списку кабінету RT не знайдено однозначно — зупинка (оформити вручну)")
                page.evaluate(set_js, [city_sel, city_val])
                wh_before = page.eval_on_selector(wh_sel, "s => [...s.options].map(o => o.value)")
                wh_opts = []
                for _ in range(15):                      # відділення підвантажуються після вибору міста; чекаємо НОВИЙ список (не лишки попереднього міста)
                    page.wait_for_timeout(1000)
                    wh_opts = page.eval_on_selector(wh_sel, "s => [...s.options].map(o => o.value)")
                    if len(wh_opts) > 1 and (len(wh_before) <= 1 or wh_opts != wh_before):
                        break
                else:
                    raise OrderError("список відділень після вибору міста не оновився — зупинка")
                wh_val = match_warehouse_option(wh_opts, wh_number, wh_desc)
                if not wh_val:
                    raise OrderError(f"відділення №{wh_number} у місті «{city_name}» у списку кабінету RT не знайдено однозначно (варіантів {len(wh_opts)}) — зупинка")
                page.evaluate(set_js, [wh_sel, wh_val])
                page.wait_for_timeout(1500)
                chosen = page.evaluate("(a) => [document.querySelector(a[0]).value, document.querySelector(a[1]).value]", [city_sel, wh_sel])
                if chosen != [city_val, wh_val]:
                    raise OrderError("місто/відділення у формі не збереглось після вибору — зупинка")
                res["np_choice"] = {"city": city_val, "warehouse": wh_val[:60]}
                pre = "customer_%s[address.shipping]" % SHIPPING_NP

                def setf(name, val):
                    page.locator("[name='%s']" % name).first.fill(val, timeout=8000)
                setf(pre + "[fio-poluchately]", order["recipient_name"])
                enter_phone(page.locator("[name='%s[telefon-polucha]']" % pre).first, order["recipient_phone"], page.wait_for_timeout)
                sel = page.locator("[name='%s[variant-oplaty]']" % pre).first
                sel.evaluate("(e, v) => { const o = [...e.options].find(x => x.value === v); if (!o) throw new Error('no option'); e.value = v; e.dispatchEvent(new Event('change', {bubbles:true})); }", PAYMENT_PREPAID)
                if order["comment"]:
                    page.locator("textarea[name='comment']").first.evaluate("(e, v) => { e.value = v; e.dispatchEvent(new Event('input', {bubbles:true})); e.dispatchEvent(new Event('change', {bubbles:true})); }", order["comment"])
                page.wait_for_timeout(1500)
                form_text = re.sub(r"\s+", " ", page.eval_on_selector("form.checkout-form", "f => f.innerText"))
                res["total_on_checkout"] = _money(form_text.split("Всього", 1)[-1][:40]) if "Всього" in form_text else None
                _cv = checkout_total_verdict(expected, res["cart_total"], res["total_on_checkout"])
                if _cv in ("above_expected", "cart_mismatch"):
                    raise OrderError(f"сума на оформленні {res['total_on_checkout']} не збігається (очікувана {expected:.2f}, кошик {res['cart_total']}) — зупинка")
                res["checkout_warnings"] = [w for w in page.eval_on_selector_all("[class*=error], [class*=warning], .alert", "els => els.filter(e => e.offsetParent !== null).map(e => e.textContent.trim().slice(0,160))") if w][:5]
                res["balance"] = _balance(form_text) if _balance(form_text) is not None else res.get("balance")
                if not res["problems"] and not res["checkout_warnings"] and res["total_on_checkout"] is not None:
                    res["ready"] = True
                if submit:
                    res["not_submitted_certain"] = True
                    if not res["ready"]:
                        raise OrderError(f"фінал не виконано: {res['problems'] or res['checkout_warnings'] or 'сума на оформленні не прочитана'}")
                    if res["balance"] is None or res["balance"] < res["total_on_checkout"]:
                        raise OrderError(f"недостатньо балансу (доступно {res['balance']}, сума {res['total_on_checkout']}) — поповніть баланс RT")

                    def orders_text():
                        p2 = ctx.new_page()
                        try:
                            p2.goto("https://royaltoys.com.ua/ua/my/orders/", wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                            p2.wait_for_timeout(1500)
                            return p2.inner_text("body")
                        finally:
                            p2.close()
                    before_text = orders_text()
                    refs_before = set(re.findall(r"RT\d{6,}", before_text))
                    if blocked["final"]:
                        raise OrderError("під час заповнення форми сторінка вже пробувала відправити фінальний POST — зупинка")
                    btn = page.locator("form.checkout-form button.glavs.otp")
                    if btn.count() != 1 or "балансу" not in (btn.first.inner_text() or ""):
                        raise OrderError(f"кнопка «З балансу» не знайдена або неоднозначна ({btn.count()}) — верстка змінилась, зупинка")
                    if not btn.first.evaluate("e => e.classList.contains('active')"):
                        btn.first.evaluate("e => e.click()")
                        page.wait_for_timeout(800)
                    if blocked["final"]:
                        raise OrderError("клік «З балансу» спробував відправити фінальний POST — зупинка")
                    st = page.evaluate("() => ({otp: !!document.querySelector('form.checkout-form button.glavs.otp.active'), no: !!document.querySelector('form.checkout-form button.glavs.no.active'), n: document.querySelectorAll('button.glavs.active').length})")
                    if not st["otp"] or st["no"] or st["n"] != 1:
                        raise OrderError(f"перемикач «З балансу» не став єдиним активним ({st}) — зупинка")
                    sub = page.locator("form.checkout-form #checkout-btn")
                    if sub.count() != 1 or not sub.first.is_visible() or not sub.first.is_enabled():
                        raise OrderError("кнопка відправки #checkout-btn не знайдена/недоступна — зупинка")
                    if not phone_still_ok(page.locator("[name='%s[telefon-polucha]']" % pre).first, order["recipient_phone"]):
                        raise OrderError("телефон отримувача зник із форми до кліку — зупинка до озброєння")
                    _now_sel = page.evaluate("(a) => [document.querySelector(a[0]).value, document.querySelector(a[1]).value]", [city_sel, wh_sel])
                    if _now_sel != [city_val, wh_val]:
                        raise OrderError("місто/відділення змінились у формі перед відправкою (перерендер) — зупинка до озброєння")
                    res["not_submitted_certain"] = False
                    armed["on"] = True
                    try:
                        sub.first.evaluate("e => e.click()")
                        page.wait_for_timeout(6000)
                    finally:
                        armed["on"] = False
                    after = orders_text()
                    new_ref, new_block = (None, "")
                    if armed["passed"] > 0:
                        new_ref, new_block = confirm_new_reserve(after, refs_before, res.get("total_on_checkout"), sum(it["qty"] for it in order["items"]))
                    if new_ref is None:
                        if armed["passed"] == 0:
                            res["not_submitted_certain"] = True      # лок не пропустив жодного фінального POST — замовлення точно нема
                            raise OrderError("клік відправки не дав фінального POST (лок не пропустив) — замовлення не створено")
                        raise OrderError("після кліку нове замовлення RT однозначно не підтверджено — результат невідомий, звірте кабінет вручну")
                    res["rt_order_ref"] = new_ref
                    res["submitted"] = True
                    res["confirmed_by"] = "new_rt_number_and_sum"
                    # ОПЛАТА «З балансу» підтверджується падінням «Доступно» на суму замовлення (не лише появою номера: замовлення могло лишитись «Очікує оплати»; аудит #2970 Б3)
                    _after_bal = _balance(after)
                    res["balance_after"] = _after_bal
                    res["paid_verified"] = bool(_after_bal is not None and res.get("balance") is not None and res["balance"] - _after_bal >= res["total_on_checkout"] - 0.5)
            finally:
                try:
                    clear_cart()
                except Exception:  # noqa: BLE001
                    res["problems"].append("кошик не очищено")
        except OrderError as e:
            res["problems"].append(str(e))
        except Exception as e:  # noqa: BLE001
            res["problems"].append(f"збій {type(e).__name__}")
        finally:
            browser.close()
    res["final_post_blocked"] = blocked["final"]
    res["ready"] = bool(res["ready"] and not res["problems"] and not blocked["final"])
    return res


def balance_lock_decision(method: str, host_ok: bool, path: str, query: str, armed: bool, num: str) -> str:
    """Замок підтвердження «З балансу». continue | final_pass | abort. POST/інші методи — abort. Усі GET на /1sbuttons — abort, КРІМ одного: озброєний, рівно dop1=fromBalance&dop2=<номер нашого замовлення> (ніколи cancelOrder чи чуже замовлення).
    GET на посилання з logout/exit/delete/remove/clear/cancel — abort."""
    if method not in ("GET", "HEAD"):
        return "abort"
    p = path.rstrip("/").lower()
    if "1sbuttons" in p:                              # будь-який шлях із 1sbuttons (/x, .php, //, /ua/) — abort, КРІМ єдиного дозволеного нижче (аудит #925 N4)
        qs = parse_qs(query, keep_blank_values=True)   # порожні/дубльовані параметри не ховаються (N3)
        if armed and host_ok and path == "/1sbuttons/" and qs == {"dop1": ["fromBalance"], "dop2": [num]}:
            return "final_pass"
        return "abort"
    if re.search(r"logout|exit|delete|remove|clear|cancel", (path + "?" + query).lower()):
        return "abort"
    return "continue"


# Словник статусів кабінету RoyalToys — ЖИВИЙ, з фільтра «Статус замовлення» (20.10): Новий, В обробці, Очікує оплати, Кошти заблоковані, Передано на комплектацію (з 2-ох складів / Алматинська / Пожарського), Очікує відправки (Віддалений склад),
# Зібраний, Відвантажено, Виконано, Продано, Повернення, Відмінено, Видалено, Надіслано. «Відмініти замовлення» — текст КНОПКИ, не статус (тому шукаємо «Відмінено», а не корінь).
RT_STATUS_PENDING = "Очікує оплати"
RT_STATUS_CANCELLED_RE = re.compile(r"Відмінено|Видалено|Скасовано")
RT_STATUS_CONFIRMED_RE = re.compile(r"Кошти заблоковані|Передано на комплектацію|Очікує відправки|Зібраний|Відвантажено|Виконано|Продано|Надіслано")


def classify_rt_status(block: str) -> str:
    """pending | confirmed | cancelled | unknown — за текстом блоку замовлення у списку. Невідомий статус (Новий, В обробці, Повернення, нове слово) НЕ вважається підтвердженим (аудит #929 N1)."""
    b = block or ""
    if RT_STATUS_PENDING in b:
        return "pending"
    if RT_STATUS_CANCELLED_RE.search(b):
        return "cancelled"
    if RT_STATUS_CONFIRMED_RE.search(b):
        return "confirmed"
    return "unknown"


# Підписи статусів зі словника кабінету (див. вище) — РІВНО в такому вигляді зберігаємо; усе інше → None (нічого не вигадуємо).
RT_STATUS_LABELS = ("Новий", "В обробці", "Очікує оплати", "Кошти заблоковані", "Передано на комплектацію (з 2-ох складів)",
                    "Передано на комплектацію (Алматинська)", "Передано на комплектацію (Пожарського)", "Очікує відправки (Віддалений склад)",
                    "Зібраний", "Відвантажено", "Виконано", "Продано", "Повернення", "Відмінено", "Видалено", "Надіслано")
_RT_DANGER_RE = re.compile(r"logout|logoff|signout|sign-out|sign_out|exit|delete|remove|clear|cancel|otmen|1sbuttons|dop1|frombalance|checkout|onestep", re.I)


def readonly_lock_decision(method: str, host_ok: bool, path: str, query: str) -> str:
    """Мережевий лок ЧИТАННЯ списку замовлень: лише GET/HEAD; на хості кабінету — жодних дій (вихід, видалення, скасування, «З балансу», оформлення). continue | abort. Чиста функція."""
    if method not in ("GET", "HEAD"):
        return "abort"
    raw = (path or "") + "?" + (query or "")
    dec = unquote(unquote(raw))                      # %63ancel / подвійне кодування не обходять словник
    if _RT_DANGER_RE.search(raw) or _RT_DANGER_RE.search(dec) or _STRONG_VERB_RE.search(dec):
        return "abort"                               # незалежно від хоста: нам потрібен лише текст списку, картинки/шрифти з «підозрілими» назвами не критичні
    return "continue"


def parse_order_statuses(text: str, refs) -> dict:
    """{RT000773594: підпис статусу | None} зі змісту сторінки «Мої замовлення». Блок замовлення — від його номера до наступного номера; статус — підпис зі словника, що стоїть у блоці РАНІШЕ за інші (при однаковій позиції — довший). Не знайдено / не зі словника → None."""
    t = re.sub(r"\s+", " ", text or "")
    out = {}
    for ref in refs:
        m = re.fullmatch(r"RT0*(\d{3,})", ref or "")
        if not m:
            out[ref] = None
            continue
        mm = re.search(r"RT0*%s\b" % m.group(1), t)
        if not mm:
            out[ref] = None
            continue
        end = mm.end() + 400
        for nm in re.finditer(r"RT0*(\d{3,})\b", t[mm.end():]):
            if nm.group(1) != m.group(1):                       # повтор ТОГО Ж номера в картці не обриває блок
                end = mm.end() + nm.start()
                break
        block = t[mm.start():end]
        for stop in ("Кіл-сть замовлень", "Фільтр замовлень"):      # футер/шапка списку містять словник статусів — не частина блоку
            j = block.find(stop)
            if j >= 0:
                block = block[:j]
        best = None
        for lab in RT_STATUS_LABELS:
            i = block.find(lab)
            if i >= 0 and (best is None or (i, -len(lab)) < (best[0], -len(best[1]))):
                best = (i, lab)
        out[ref] = best[1] if best else None
    return out


def parse_order_ttns(text: str, refs) -> dict:
    """{RT…: 14-значна ТТН НП | None} зі списку «Мої замовлення»: блок замовлення (як у parse_order_statuses); ТТН = РІВНО ОДНЕ 14-значне число в блоці (кілька різних/жодного → None).
    УВАГА (23.12.2026): формат показу ТТН RT у кабінеті ще не підтверджено живим зразком — читач консервативний і не гадає."""
    t = re.sub(r"\s+", " ", text or "")
    out = {}
    for ref in refs:
        m = re.fullmatch(r"RT0*(\d{3,})", ref or "")
        mm = re.search(r"RT0*%s\b" % m.group(1), t) if m else None
        if not mm:
            out[ref] = None
            continue
        end = mm.end() + 600
        for nm in re.finditer(r"RT0*(\d{3,})\b", t[mm.end():]):
            if nm.group(1) != m.group(1):
                end = mm.end() + nm.start()
                break
        block = t[mm.start():end]
        for stop in ("Кіл-сть замовлень", "Фільтр замовлень"):
            j = block.find(stop)
            if j >= 0:
                block = block[:j]
        nums = sorted(set(re.findall(r"(?<!\d)(?:20|59)\d{12}(?!\d)(?!\s*грн)", block)))      # ТТН НП починаються з 20/59; «Сума 10000000000000 грн»/штрихкоди не підходять (аудит #2970)
        out[ref] = nums[0] if len(nums) == 1 else None
    return out


def read_order_statuses(refs, parser=None) -> dict:
    """Статуси замовлень RoyalToys зі списку кабінету (ЛИШЕ ЧИТАННЯ: одна явна адреса /ua/my/orders/, мережевий лок readonly_lock_decision). Перша сторінка списку (найновіші) — нові замовлення завжди там. {ref: підпис|None}. Виняток OrderError — сесія не прийнята."""
    from playwright.sync_api import sync_playwright
    refs = [r for r in (refs or []) if r]
    if not refs:
        return {}
    if not Path(STATE_FILE).exists():
        raise OrderError("файл сесії кабінету RoyalToys відсутній")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(storage_state=str(STATE_FILE), service_workers="block")

            def _lock(r):
                try:
                    req = r.request
                    u = urlparse(req.url)
                    if readonly_lock_decision(req.method, (u.hostname or "").lower() in HOST_OK, u.path, u.query) == "continue":
                        return r.continue_()
                except Exception:  # noqa: BLE001
                    pass
                return r.abort()                     # будь-який збій рішення = блок (як _guard у vps_login)
            ctx.route("**/*", _lock)
            page = ctx.new_page()
            page.goto("https://royaltoys.com.ua/ua/my/orders/", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(2000)
            if not _logged_in(page):
                raise OrderError("сесія не діє — автовхід лише в операціях із замовленнями (поллер статусів сам не логіниться)")
            return (parser or parse_order_statuses)(page.inner_text("body"), refs)
        finally:
            browser.close()


def balance_confirm_verdict(passed: int, status_changed: bool, bal0, bal1, total) -> tuple:
    """Вердикт після кліку «З балансу»: (confirmed, пояснення). Підтверджено = клік пропущено рівно раз І статус пішов з «Очікує оплати» (не в скасований). Баланс — лише інформація: живий прогін 20.10 показав, що фактичний залишок
    НЕ змінюється одразу після підтвердження (кошти спишуться, імовірно, при відвантаженні), тому вимога «баланс зменшився» давала хибне «не підтверджено» (статус уже був «Передано на комплектацію»)."""
    paid = bal0 is not None and bal1 is not None and total is not None and abs((bal0 - bal1) - total) < 0.011
    if passed == 1 and status_changed:
        return True, "баланс зменшився на суму" if paid else "баланс одразу не змінився (списання — імовірно при відвантаженні): звірте після відправки"
    return False, f"після кліку підтвердження не бачу (клік пропущено: {passed}, статус змінився: {status_changed}) — звірте кабінет вручну"


def confirm_from_balance(rt_ref: str, expected_total, apply: bool = False) -> dict:
    """Підтвердження вже створеного РЕЗЕРВУ кнопкою «З балансу (На відправку)» (власник 20.10: «переводь, баланс поповнений»). Списує суму замовлення з балансу RoyalToys і віддає замовлення на відправку (менеджер: відсікання 14:00 пн–пт).
    Без apply — лише перевірки (нічого не натискається). Перевірки: RT-номер у списку один, статус «Очікує оплати», «Сума замовлення» = expected_total, Доступно >= суми, посилання fromBalance для ЦЬОГО номера рівно одне. Клік — це один GET /1sbuttons/?dop1=fromBalance&dop2=<номер>, дозволений замком лише в озброєному вікні.
    Результат: після кліку статус має змінитися з «Очікує оплати» (не «Відмінено»), баланс — зменшитись на суму; інакше confirmed=False з поясненням (стан невідомий → звірка вручну)."""
    from playwright.sync_api import sync_playwright
    res = {"ready": False, "confirmed": False, "clicked": False, "problems": []}
    m = re.fullmatch(r"RT0*(\d{3,})", rt_ref or "")
    if not m:
        raise OrderError("rt_ref має бути у форматі RT000773594")
    num = m.group(1)
    if expected_total is not None and not (0 < float(expected_total) < 1e6):
        raise OrderError("expected_total має бути в межах 0…1e6 (або None — тоді збіг суми не перевіряється: лише для замовлень без збереженої суми)")
    if apply and os.environ.get("RT_ORDER_SUBMIT") != "1":
        raise OrderError("підтвердження з балансу вимагає RT_ORDER_SUBMIT=1 (свідоме рішення власника)")
    ensure_session()
    armed = {"on": False, "passed": 0}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(storage_state=str(STATE_FILE), service_workers="block")

            def _lock(r):
                req = r.request
                u = urlparse(req.url)
                d = balance_lock_decision(req.method, (u.hostname or "").lower() in HOST_OK, u.path, u.query, armed["on"], num)
                if d == "continue":
                    return r.continue_()
                if d == "final_pass":
                    armed["on"] = False
                    armed["passed"] += 1
                    return r.continue_()
                return r.abort()
            ctx.route("**/*", _lock)
            page = ctx.new_page()

            def read_list():
                page.goto("https://royaltoys.com.ua/ua/my/orders/", wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                page.wait_for_timeout(2000)
                text = re.sub(r"\s+", " ", page.inner_text("body"))
                refs = re.findall(r"RT0*%s\b" % num, text)
                mm = re.search(r"RT0*%s\b" % num, text)
                i0 = mm.start() if mm else -1
                block = ""
                if i0 >= 0:
                    nxt = re.search(r"RT\d{6,}", text[i0 + 8:])
                    block = text[i0:i0 + 8 + (nxt.start() if nxt else 500)][:600]
                return text, block, len(set(refs))

            text, block, n_refs = read_list()
            if not _logged_in(page):
                raise OrderError("сесія не прийнята")
            bal0 = _balance(text)
            total = order_sum_from_block(block)
            res.update({"balance_before": bal0, "total": total, "status_block": re.sub(r"\s+", " ", block)[:120] if block else ""})
            if n_refs != 1 or not block:
                res["problems"].append(f"замовлення {rt_ref} у списку: знайдено {n_refs} (потрібне рівно одне)")
            elif classify_rt_status(block) != "pending":
                kind = classify_rt_status(block)
                if kind == "cancelled":
                    res["cancelled"] = True
                    res["problems"].append("замовлення скасоване/видалене в кабінеті — підтверджувати нічого")
                elif kind == "confirmed":
                    res["already"] = True          # статус вже «підтверджений» (комплектація/відправка…) — повторно не тиснемо
                    res["problems"].append("статус замовлення вже не «Очікує оплати» (підтверджене) — нічого не робимо")
                else:
                    res["unknown_status"] = True   # Новий / В обробці / Повернення / нове слово — не підтверджуємо мовчки
                    res["problems"].append("статус замовлення невідомий для автопідтвердження — потрібна ручна звірка")
            elif total is None or (expected_total is not None and abs(total - float(expected_total)) > 0.005):
                res["problems"].append(f"сума в кабінеті ({total}) не збігається з очікуваною ({expected_total}); блок замовлення: {re.sub(chr(92) + 's+', chr(32), block)[:260]!r}")
            elif bal0 is None:
                res["problems"].append("баланс у шапці кабінету не прочитано — підтвердження не робимо")
            elif bal0 + 0.005 < total:
                res["low_balance"] = True
                res["problems"].append(f"недостатньо балансу: доступно {bal0}, потрібно {total}")
            links = page.locator('a[href*="dop1=fromBalance"][href*="dop2=%s"]' % num)
            if not res["problems"] and links.count() != 1:
                res["problems"].append(f"посилання «З балансу» для цього замовлення: {links.count()} (потрібне рівно одне)")
            if res["problems"]:
                return res
            href = urljoin(page.url, links.first.get_attribute("href") or "")
            if urlparse(href).path.rstrip("/") != "/1sbuttons" or parse_qs(urlparse(href).query) != {"dop1": ["fromBalance"], "dop2": [num]}:
                res["problems"].append("посилання «З балансу» має несподіваний вигляд — зупинка")
                return res
            res["ready"] = True
            if not apply:
                return res
            armed["on"] = True
            try:
                res["clicked"] = True
                try:
                    page.goto(href, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                except Exception:  # noqa: BLE001
                    pass                                                 # редірект/перервана навігація — результат визначаємо за списком нижче
                page.wait_for_timeout(2500)
            finally:
                armed["on"] = False
            try:
                text2, block2, n2 = read_list()
            except Exception as _e:  # noqa: BLE001
                res["problems"].append(f"клік виконано, але прочитати результат не вдалося ({type(_e).__name__}) — результат НЕВІДОМИЙ, звірте кабінет (статус замовлення і баланс) вручну")
                return res
            bal1 = _balance(text2)
            res["balance_after"] = bal1
            res["status_after"] = re.sub(r"\s+", " ", block2)[:120] if block2 else ""
            status_changed = bool(block2) and classify_rt_status(block2) in ("confirmed", "unknown")        # пішов з «Очікує оплати» і не скасований
            res["confirmed"], res["note"] = balance_confirm_verdict(armed["passed"], status_changed, bal0, bal1, total)
            if not res["confirmed"]:
                res["problems"].append(res["note"])
        finally:
            browser.close()
    return res


def explore() -> int:
    from playwright.sync_api import sync_playwright
    if not STATE_FILE.exists():
        print(f"[RtCabinet] нема сесії ({STATE_FILE}); запусти раз --login", file=sys.stderr)
        return 1
    out = REPORT_DIR / f"rt_cabinet_explore_{datetime.now():%Y-%m-%d}.md"
    lines = [f"# Кабінет RoyalToys — розвідка {datetime.now():%Y-%m-%d %H:%M} (лише читання; містить персональні дані — не копіювати назовні)", ""]
    seen, queue, pages, rc = set(), [], 0, 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(storage_state=str(STATE_FILE), service_workers="block")

            def _lock(r):
                req = r.request
                if req.method not in ("GET", "HEAD"):
                    return r.abort()                                        # лише читання: жодного POST/PUT/DELETE
                if req.is_navigation_request() and req.url.rstrip("/") != HOME_URL.rstrip("/") and not safe_link(req.url) and urlparse(req.url).path.rstrip("/") != "/ua/auth":
                    return r.abort()                                        # навіть редірект/GET-навігація на небезпечну адресу не виконується
                return r.continue_()
            ctx.route("**/*", _lock)
            page = ctx.new_page()
            page.goto(HOME_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            if not _logged_in(page):
                print("[RtCabinet] сесія не прийнята — потрібен --login", file=sys.stderr)
                return 1
            links = page.eval_on_selector_all("a[href]", "els => els.map(a => [a.textContent.trim().slice(0,60), a.href])")
            lines += ["## Усі посилання головної (для огляду; відкриваються лише безпечні)", ""] + [f"- {t} → {h}  {'✔' if safe_link(h) else '✖'}" for t, h in dict.fromkeys(map(tuple, links)) if "royaltoys" in h][:150] + [""]
            for _t, h in links:
                if safe_link(h) and _norm(h) not in queue:
                    queue.append(_norm(h))
            while queue and pages < MAX_PAGES:
                url = queue.pop(0)
                if url in seen:
                    continue
                seen.add(url)
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                    page.wait_for_timeout(1500)
                    final = page.url
                    if not safe_link(final) and urlparse(final).path.rstrip("/") != "/ua/auth":
                        lines += [f"## {url}", f"Редірект на небезпечний/сторонній URL ({final[:100]}) — пропущено", ""]
                        continue
                    if "/auth" in final:
                        lines += [f"## {url}", "Сесія втрачена (редірект на вхід) — зупинка", ""]
                        rc = 1
                        break
                    text = re.sub(r"\n{3,}", "\n\n", (page.inner_text("body") or "").strip())[:6000]
                    forms = page.eval_on_selector_all("form", "fs => fs.map(f => ({action: f.action, method: f.method, fields: [...f.querySelectorAll('input,select,textarea,button')].map(e => [e.tagName, e.type||'', e.name||'', (e.placeholder||e.textContent||'').trim().slice(0,40)])}))")
                    sub = page.eval_on_selector_all("a[href]", "els => els.map(a => a.href)")
                    for h in sub:
                        n = _norm(h) if safe_link(h) else None
                        if n and n not in seen and n not in queue:
                            queue.append(n)
                    pages += 1
                    lines += [f"## {page.title()} — {final}", "", "```", text, "```", ""]
                    for f in forms:
                        lines += [f"Форма {f['method']} {f['action']}:", ""] + [f"- {x}" for x in f["fields"][:60]] + [""]
                except Exception as e:  # noqa: BLE001
                    lines += [f"## {url}", f"Помилка: {type(e).__name__}", ""]
        finally:
            browser.close()
            _write_private(out, "\n".join(lines))                  # звіт пишемо завжди (навіть після збою)
    print(f"[RtCabinet] розвідка записана: {out} ({pages} сторінок)")
    if pages == 0:
        print("[RtCabinet] 0 сторінок: посилання кабінету не знайдено (меню рендериться JS або інша структура) — див. перелік посилань у звіті.", file=sys.stderr)
        return 1
    return rc


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--login", action="store_true")
    g.add_argument("--explore", action="store_true")
    g.add_argument("--keepalive", action="store_true")
    g.add_argument("--vps-login", action="store_true")
    g.add_argument("--order", metavar="order.json")
    g.add_argument("--confirm-balance", metavar="RT000000")        # «З балансу» для вже створеного резерву (потрібні --total і для реального кліку --yes + RT_ORDER_SUBMIT=1)
    ap.add_argument("--total", type=float)
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--submit-reserve", action="store_true")      # фінал «Резерв (Прошу не відправляти)»: лише з RT_ORDER_SUBMIT=1 (під наглядом власника)
    ap.add_argument("--submit-balance", action="store_true")      # «З балансу» — НЕ підключено
    a = ap.parse_args()
    if (a.submit_balance or a.submit_reserve) and not a.order:
        ap.error("--submit-* працює лише разом з --order")
    if a.confirm_balance:
        import json
        try:
            out = confirm_from_balance(a.confirm_balance, a.total, apply=a.yes)
        except (OrderError, OSError, ValueError) as e:
            out = {"ready": False, "confirmed": False, "problems": [str(e)]}
        print(json.dumps(out, ensure_ascii=False))
        sys.exit(0 if (out.get("confirmed") or (out.get("ready") and not a.yes)) else 1)
    if a.order:
        import json
        try:
            out = order_flow(json.loads(Path(a.order).read_text(encoding="utf-8")), submit=a.submit_balance or a.submit_reserve, mode="balance" if a.submit_balance else "reserve")
        except (OrderError, OSError, ValueError) as e:
            out = {"ready": False, "submitted": False, "problems": [str(e)]}
        print(json.dumps(out, ensure_ascii=False))
        sys.exit(0 if out.get("ready") or out.get("submitted") else 1)
    sys.exit(login() if a.login else explore() if a.explore else vps_login() if a.vps_login else keepalive())
