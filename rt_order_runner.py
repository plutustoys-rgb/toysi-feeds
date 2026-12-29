# -*- coding: utf-8 -*-
"""rt_order_runner.py — конвеєр замовлень САЙТУ з товарами RoyalToys (20.10.2026): оплачене замовлення → чек → ТТН нашим ключем НП → наліпка PDF 100×100 → оформлення в кабінеті RoyalToys («По своей ТТН») → трекінг НП до доставки/повернення.

СТАНИ (orders.rt_state): NULL → ttn_created → marking_ready → rt_ordered → shipped → delivered | returned. Кожен крок ідемпотентний, стан пишеться й комітиться ОДРАЗУ після кроку (повторний запуск продовжує з місця зупинки).
Запобіжники:
  • ЗА ЗАМОВЧУВАННЯМ — DRY-RUN: нічого не створюється (ні ТТН, ні замовлення в RoyalToys); звіт: що б зробили (маппінг позицій, залишки, вартість доставки НП, перевірка кошика/форми RoyalToys на тестовому PDF). Реальний режим: RT_RUNNER_APPLY=1 І NP_TTN_APPLY=1 І RT_ORDER_SUBMIT=1 І rt_cabinet.final_implemented(RT_ORDER_MODE) (за замовчуванням reserve = кнопка «Резерв»: нічого не відправляється й не списується, 2 дні; «З балансу» НЕ підключено).
  • Лише оплачені (prepaid+payment_confirmed) замовлення сайту ЗІ ВСІМА позиціями rt- (змішані ловить сервер; тут — стоп з причиною), з розпізнаним відділенням НП (np_city_ref+np_warehouse_number), фіскальним чеком ДО передачі постачальнику, залишком у supplier_rt.json ≥ кількості, габаритами.
  • ПІБ і телефон отримувача ПЕРЕДАЮТЬСЯ в RoyalToys (обов'язкові поля кабінету; власник 20.10: «ПІБ передавай»), перевіряються ДО створення ТТН.
PROM (22.11.2026, брама RT_PROM_ORDERS_AUTO=1, ЗА ЗАМОВЧУВАННЯМ ВИМКНЕНО): Prom-замовлення з rt-позиціями йдуть тим самим ланцюжком (get_rt_orders_pending(include_prom=True)). Fail-closed блокери ДО чека (prom_blocker): змішане, не Нова Пошта, накладений платіж/невідомий спосіб оплати (orders.payment_option_name), оплата не підтверджена, скасовано на Prom.
  Чек для Prom — лише в реальному режимі (apply_enabled). Після резерву: Prom «Прийнято» + ЕН нашої ТТН (order_status_tracker._maybe_push_ttn_to_prom — той самий виклик, що для Toysi-замовлень Prom), «delivered» — _maybe_push_delivered_to_prom.
Запуск: rt-order-runner.timer (VPS, кожні 15 хв; без rt-замовлень — миттєвий вихід). Збій → один самодіагностичний алерт на замовлення/стан/6 год."""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
MARKING_DIR = Path(os.environ.get("RT_MARKING_DIR", str(HERE / ".secrets" / "rt_marking")))
MAX_ORDERS_PER_RUN = 5


class RunnerError(Exception):
    pass


def load_supplier(path=None) -> dict:
    """items із приватного supplier_rt.json (cost, vendor_code, dims, stock). Нема/битий → RunnerError (fail-closed)."""
    from rt_supplier_export import OUT_FILE
    try:
        return (json.loads(Path(path or OUT_FILE).read_text(encoding="utf-8-sig")).get("items") or {})
    except (OSError, ValueError) as e:
        raise RunnerError(f"supplier_rt.json недоступний ({type(e).__name__})") from None


def map_items(order: dict, supplier: dict) -> list:
    """Позиції замовлення → [{toysi_code, qty, price, vendor_code, cost, dims_cm, weight_kg, name}]. Усі мають бути rt-, у файлі постачальника, з артикулом, оптом, габаритами й достатнім залишком (по СУМІ однакових рядків);
    ціна, яку сплатив клієнт, не нижча за опт (інакше збиток — ручне рішення); інакше RunnerError з причиною. Однакові rt- рядки зливаються в один (кабінет RoyalToys дублі артикулів не приймає)."""
    merged = {}
    for it in order.get("items") or []:
        code = str(it.get("toysi_code") or "").strip().lower()
        if not code.startswith("rt-"):
            raise RunnerError(f"змішане замовлення (позиція {code or '?'} не RoyalToys) — потрібен ручний розділ")
        src = supplier.get(code)
        if not src:
            raise RunnerError(f"{code}: нема в supplier_rt.json (знята з публікації/зник у постачальника)")
        try:
            qty = int(it.get("qty"))
        except (TypeError, ValueError):
            raise RunnerError(f"{code}: кількість некоректна") from None
        if qty < 1:
            raise RunnerError(f"{code}: кількість < 1")
        if not str(src.get("vendor_code") or "").strip() or not src.get("cost") or not src.get("dims_cm"):
            raise RunnerError(f"{code}: у даних постачальника нема артикулу/опту/габаритів")
        if code in merged:
            merged[code]["qty"] += qty
        else:
            merged[code] = {"toysi_code": code, "qty": qty, "price": it.get("price"), "name": it.get("name"), "vendor_code": str(src["vendor_code"]).strip(),
                            "cost": float(src["cost"]), "dims_cm": src["dims_cm"], "weight_kg": src.get("weight_kg")}
    out = list(merged.values())
    if not out:
        raise RunnerError("у замовленні нема позицій")
    for i in out:
        if int(supplier[i["toysi_code"]].get("stock") or 0) < i["qty"]:
            raise RunnerError(f"{i['toysi_code']}: залишок у постачальника {supplier[i['toysi_code']].get('stock')} < замовлено {i['qty']}")
        try:
            paid = float(i["price"])
        except (TypeError, ValueError):
            raise RunnerError(f"{i['toysi_code']}: ціна в замовленні некоректна") from None
        if paid < i["cost"]:
            raise RunnerError(f"{i['toysi_code']}: клієнт сплатив {paid} < поточний опт {i['cost']} — збиток, потрібне ручне рішення")
    return out


def _since() -> str:
    """RT_RUNNER_SINCE → ISO-рядок для порівняння з created_at; порожнє → ''; НЕРОЗІБРАНЕ (друкарська помилка) → 'INVALID' (fail-closed: ворота закриті)."""
    from datetime import datetime
    raw = (os.environ.get("RT_RUNNER_SINCE") or "").strip()
    if not raw:
        return ""
    try:
        return datetime.fromisoformat(raw).isoformat()
    except ValueError:
        return "INVALID"


STUCK = ("ttn_creating", "rt_ordering")          # claim взято, результат кроку невідомий — лише людина
ACTION_STATES = (None, "ttn_created", "marking_ready")
STALE_DAYS = 7                                    # посилка в rt_ordered/shipped без зміни стану довше — алерт


def _order_mode() -> str:
    """Режим фіналу в RoyalToys: reserve (за замовчуванням — «Резерв», нічого не відправляється й не списується, 2 дні) або balance («З балансу», НЕ підключено)."""
    return (os.environ.get("RT_ORDER_MODE") or "reserve").strip().lower()


def apply_enabled() -> tuple:
    """(True, '') лише коли ВСІ ворота відкриті, інакше (False, причина)."""
    import rt_cabinet
    if os.environ.get("RT_RUNNER_APPLY") != "1":
        return False, "RT_RUNNER_APPLY≠1 (dry-run)"
    if os.environ.get("NP_TTN_APPLY") != "1":
        return False, "NP_TTN_APPLY≠1: реальне створення ТТН не дозволено"
    if os.environ.get("RT_ORDER_SUBMIT") != "1":
        return False, "RT_ORDER_SUBMIT≠1: фінальне оформлення в RoyalToys не дозволено"
    if _since() in ("", "INVALID"):
        return False, "RT_RUNNER_SINCE не задано або не ISO-дата (напр. 2026-10-21): старіші за неї замовлення конвеєр не чіпає — їх власник виконав вручну"
    if not rt_cabinet.final_implemented(_order_mode()):
        return False, f"режим фіналу «{_order_mode()}» у кабінеті RoyalToys не підключено (є лише «reserve»; «З балансу» виконує автопідтвердження RT_AUTO_CONFIRM після резерву)"
    return True, ""


INFO_ALERT_KEYS = ("waiting", "wait", "since", "since_mid", "buyer_cancel_reacted", "buyer_cancel_try", "rt_remote_ordered")      # інформаційні (dry-run/ворота): маркер «⚪» — у Telegram НЕ йдуть (режим «лише замовлення»); решта (reserved, returned, stale, збої кроків) — «🟠» → власнику (виняток 20.10)


def _alert(oid: str, key: str, text: str, cooldown: int = 24 * 60 * 60) -> None:      # 24 год (аудит #926): «🟠» тепер іде власнику в Telegram — не більше одного повідомлення на замовлення+подію на добу
    try:
        from telegram_notify import send_throttled_alert
        mark = "⚪" if key in INFO_ALERT_KEYS else "🟠"
        send_throttled_alert(f"rt_order:{oid}:{key}", f"{mark} RoyalToys {oid}: {text}", cooldown_sec=cooldown)
    except Exception as e:  # noqa: BLE001
        print(f"[rt_runner] алерт не надіслано: {type(e).__name__}", file=sys.stderr)


def return_notice_text(rt_ref: str, ttn: str, return_ttn: str) -> str:
    """Текст для менеджера RoyalToys (лише факти: без ПІБ/телефонів)."""
    return (f"Добрий день! Замовлення {rt_ref} (наша ТТН {ttn}) не буде отримане покупцем і повертається. ТТН повернення: {return_ttn}. "
            "Прошу прийняти повернення на складі та повідомити, коли кошти зарахують на баланс.")


def notify_returns(conn, d, apply: bool) -> list:
    """Повернення rt-замовлень: щойно НП створила ТТН повернення, повідомляємо RoyalToys (менеджер 20.10: «ми мусимо повідомити їм № ТТН повернення») і власнику. Канал до RoyalToys — юзербот (TELEGRAM_USERBOT_RT_TARGET);
    нема цілі/збій → власник отримує 🟠-алерт із готовим текстом для пересилання. Один раз на замовлення (rt_return_notified_at). Повернення коштів клієнту — окремий алерт «returned» (як було)."""
    import orders_db
    out = []
    for o in orders_db.get_rt_returns_unnotified(conn):
        oid = o["internal_order_id"]
        try:
            info = d.tracking(o.get("toysi_ttn"))
            rttn = (info or {}).get("return_ttn")
            if not rttn:
                based = (info or {}).get("based_ttn")
                out.append({"order": oid, "return_notice": "ТТН повернення ще не видно в НП", "based_ttn": based, "based_type": (info or {}).get("based_type")})
                _alert(oid, "rt_return_wait", "посилка повертається, але ТТН повернення в НП ще не видно — перевірте автоповернення в кабінеті НП; RoyalToys повідомимо, щойно з'явиться"
                       + (f" (НП показує ЕН на підставі нашої: {based}, тип «{(info or {}).get('based_type')}» — якщо це і є повернення, скажіть Коду)" if based else ""), cooldown=24 * 60 * 60)
                continue
            text = return_notice_text(o["rt_order_ref"], o.get("toysi_ttn"), rttn)
            sent = False
            if apply:
                sent = bool(d.notify_rt_return(text))
            _alert(oid, "rt_return", (f"ТТН повернення {rttn}: повідомлення передано менеджеру RoyalToys автоматично" if sent
                                       else f"ТТН повернення {rttn}: ПЕРЕШЛІТЬ менеджеру RoyalToys (автоматично не вдалося/не налаштовано): «{text}»"), cooldown=24 * 60 * 60)
            if apply:
                try:
                    orders_db.mark_rt_return_notified(conn, oid)
                except Exception as e:  # noqa: BLE001
                    print(f"[rt_runner] {oid}: НЕ вдалося позначити повернення повідомленим ({type(e).__name__}) — можливий дубль повідомлення наступного циклу", file=sys.stderr)
            out.append({"order": oid, "return_ttn": rttn, "sent_to_rt": sent, "apply": apply})
        except Exception as e:  # noqa: BLE001
            out.append({"order": oid, "return_notice_error": type(e).__name__})
            print(f"[rt_runner] {oid}: повідомлення про повернення збій {type(e).__name__}", file=sys.stderr)
    return out


def auto_confirm_enabled() -> bool:
    """Автопідтвердження «З балансу» (рішення власника 20.10: «нам не треба резерв, кожне замовлення автоматом повинно йти на відправку»). Окрема брама в .env VPS; без неї — лише резерв + алерт власнику."""
    return os.environ.get("RT_AUTO_CONFIRM") == "1"


RT_WAIT_LABELS = ("Новий", "В обробці")      # статуси кабінету до «Очікує оплати»: менеджер RT ще не опрацював резерв
RT_WAIT_MAX_HOURS = 24                       # довше за добу від створення замовлення — це вже збій, а не очікування (виміряні випадки: 33 хв і ≈4 год)
RT_WAIT_ESCALATE_MIN = 90                    # 23.12.2026: «Новий»/«В обробці» довше за це від оформлення в RT → 🟠 rt_stuck_new (зазвичай товар віддаленого складу: резерв неможливий, менеджер сам не рухає). Виміряно (orders.db, 10 замовлень пн–пт вдень): 25–35 хв у 8 із 10; викиди ≈3,6–3,8 год.
RT_WAIT_ESCALATE_COOLDOWN = 12 * 60 * 60     # повтор алерту, поки замовлення не зрушило (за замовчуванням _alert мовчить 24 год — для покупця, що чекає товар, це забагато)


def _rt_waiting_label(status_block, order):
    """Підпис статусу, якщо це очікування менеджера RT («Новий»/«В обробці») і замовлення молодше RT_WAIT_MAX_HOURS; інакше None (старе поводження: проблема + алерт)."""
    from datetime import datetime, timedelta
    import rt_cabinet
    ref = str(order.get("rt_order_ref") or "")
    if not status_block or not re.fullmatch(r"RT\d{6,}", ref):
        return None
    try:
        lab = rt_cabinet.parse_order_statuses(status_block, [ref]).get(ref)
    except Exception:  # noqa: BLE001
        return None
    if lab not in RT_WAIT_LABELS:
        return None
    try:
        _age = datetime.now() - datetime.fromisoformat(str(order.get("created_at") or ""))
        if _age > timedelta(hours=RT_WAIT_MAX_HOURS) or _age < timedelta(minutes=-10):  # майбутня дата = битий запис → не чекаємо, а сигналізуємо як раніше
            return None
    except Exception:  # noqa: BLE001
        return None
    return lab


def _rt_wait_minutes(order, now=None):
    """Скільки хвилин замовлення вже чекає менеджера RT: від rt_updated_at (момент оформлення в RT; set_rt_cabinet_status його НЕ чіпає), інакше від created_at. None — часу не прочитати або він у майбутньому."""
    from datetime import datetime
    now = now or datetime.now()
    for k in ("rt_updated_at", "created_at"):
        try:
            m = (now - datetime.fromisoformat(str(order.get(k) or ""))).total_seconds() / 60.0
        except Exception:  # noqa: BLE001
            continue
        return m if m >= -10 else None
    return None


def _confirm_step(conn, d, oid: str, order: dict, rep: dict) -> bool:
    """Резерв → «З балансу». Ідемпотентно: confirm_from_balance діє лише коли статус «Очікує оплати», тож повтор після невідомого результату безпечний (статус уже пішов → already → позначаємо).
    Баланс малий → резерв лишається, 🟠-алерт «поповніть» (раз на 6 год), наступний цикл повторить. Скасовано в кабінеті → manual."""
    import orders_db
    if order.get("rt_confirmed_at"):
        return True
    if not re.fullmatch(r"RT\d{6,}", str(order.get("rt_order_ref") or "")):
        _alert(oid, "rt_ref_manual", f"замовлення RoyalToys без номера RT у базі («{order.get('rt_order_ref')}») — автопідтвердження неможливе, підтвердьте «З балансу» вручну в кабінеті (ТТН {order.get('toysi_ttn')})")
        rep["actions"].append("«З балансу»: нема номера RT — потрібна ручна звірка")
        return False
    res = d.rt_confirm(order.get("rt_order_ref"), order.get("rt_total"))
    if res.get("confirmed") or res.get("already"):
        orders_db.mark_rt_confirmed(conn, oid)
        try:
            orders_db.set_rt_state(conn, oid, None, rt_error=None)      # 12.11: застарілий rt_error («статус невідомий», «недостатньо балансу») після підтвердження не має висіти в панелі
            conn.commit()
        except Exception:  # noqa: BLE001
            pass
        rep["actions"].append("«З балансу»: підтверджено" if res.get("confirmed") else "«З балансу»: уже підтверджено раніше (статус пішов з «Очікує оплати»)")
        if res.get("confirmed"):
            _alert(oid, "confirmed", f"✅ замовлення RoyalToys {order.get('rt_order_ref')} підтверджено з балансу — передано на відправку (відсікання 14:00 пн–пт). Баланс до/після: {res.get('balance_before')}/{res.get('balance_after')}")
        return True
    if res.get("cancelled"):
        orders_db.set_rt_state(conn, oid, "manual", rt_error="замовлення RoyalToys скасоване/видалене в кабінеті")
        conn.commit()
        rep["cancelled"] = True
        _alert(oid, "rt_cancelled", f"замовлення RoyalToys {order.get('rt_order_ref')} скасоване/видалене в кабінеті — потрібне рішення (ТТН {order.get('toysi_ttn')}, повернення коштів клієнту?)")
        rep["actions"].append("замовлення RoyalToys скасоване в кабінеті — стан manual")
        return False
    if res.get("low_balance"):
        _alert(oid, "low_balance", f"недостатньо балансу RoyalToys для підтвердження {order.get('rt_order_ref')}: {'; '.join(res.get('problems') or [])}. Поповніть баланс — підтвердимо автоматично; резерв тримається 2 дні, потім скасується, ТТН НП живе обмежений час", cooldown=6 * 60 * 60)
        rep["actions"].append("«З балансу»: недостатньо коштів — чекаємо поповнення")
        try:      # 12.11: видно в панелі (Telegram вимкнено): «ЗУПИНЕНО … недостатньо балансу» — власник поповнює, наступний цикл підтверджує сам
            orders_db.set_rt_state(conn, oid, None, rt_error=("недостатньо балансу RoyalToys: " + "; ".join(res.get("problems") or []))[:300] + " — поповніть баланс, конвеєр підтвердить сам")
            conn.commit()
        except Exception:  # noqa: BLE001
            pass
        return False
    if res.get("unknown_status"):
        _wl = _rt_waiting_label(res.get("status_block"), order)
        if _wl:      # 03.12.2026: «Новий»/«В обробці» одразу після резерву — звичайне очікування менеджера RT (виміряно: 33 хв і ≈4 год до «Очікує оплати»); це НЕ збій: без алерту, без problems (юніт не падає), наступний цикл повторить
            rep["actions"].append(f"«З балансу»: чекаємо — кабінет RT ще не виставив «Очікує оплати» (статус: {_wl})")
            _wm = _rt_wait_minutes(order)
            if _wm is not None and _wm >= RT_WAIT_ESCALATE_MIN:      # 23.12.2026: покупець оплатив і чекає — не мовчимо до 24 год (одне замовлення 23.12: товар віддаленого складу, «Резерв» неможливий, у «Новий» висіло понад 3 год)
                rep["actions"].append(f"«З балансу»: {int(_wm)} хв у «{_wl}» — ескалація rt_stuck_new")
                _alert(oid, "rt_stuck_new", f"збій очікування: замовлення RoyalToys {order.get('rt_order_ref')} уже {int(_wm)} хв у статусі «{_wl}» — менеджер RT не перевів у «Очікує оплати» (ймовірно товар віддаленого складу: резерв неможливий). "
                                            "Покупець оплатив і чекає: напишіть менеджеру RT у Telegram «Royaltoys.com.ua Открытая линия» і домовтеся поставити на відправку; автопідтвердження продовжить само, щойно статус зміниться.",
                       cooldown=RT_WAIT_ESCALATE_COOLDOWN)
            return False
        _alert(oid, "rt_unknown_status", f"замовлення RoyalToys {order.get('rt_order_ref')}: статус у кабінеті невідомий для автопідтвердження — звірте й підтвердіть «З балансу» вручну (ТТН {order.get('toysi_ttn')}); автоматика повторить, але не підтвердить мовчки")
    rep["problems"].append(f"підтвердження «З балансу» не вдалось: {res.get('problems')}")
    return False


def _tracking_state(info: dict | None) -> tuple:
    """Статус НП → (rt_state, delivery_status). None (ТТН ще не відскановано) → без змін."""
    if not info:
        return None, None
    text = (info.get("status") or "").lower()
    code = str(info.get("status_code") or "")
    if info.get("delivered"):
        return "delivered", "delivered"
    if "відмов" in text or "повернен" in text:          # лише за текстом статусу (коди НП 104/111 — зміна адреси/невдала спроба, НЕ повернення)
        return "returned", "returned"
    if code in ("1", "2", "3"):
        return None, None                           # створена/очікує надходження — ще не відправлена
    return "shipped", "shipped"


def _stale(order: dict) -> bool:
    from datetime import datetime, timedelta
    try:
        return datetime.fromisoformat(order.get("rt_updated_at") or "") < datetime.now() - timedelta(days=STALE_DAYS)
    except ValueError:
        return False


def _recipient(order: dict) -> tuple:
    """(ПІБ, телефон) отримувача для форми RoyalToys. RoyalToys не пропускає замовлення без них (менеджер 20.10); власник 20.10: «ПІБ передавай» (раніше рішення було не передавати). Некоректні → RunnerError."""
    import re as _re
    name = " ".join(str(order.get("customer_name") or "").split())
    digits = _re.sub(r"\D", "", str(order.get("phone") or ""))
    if len(digits) == 10 and digits.startswith("0"):
        digits = "38" + digits
    if len(name.split()) < 2 or not _re.fullmatch(r"380\d{9}", digits):
        raise RunnerError("ПІБ (прізвище й ім'я) і телефон отримувача обов'язкові для RoyalToys, а в замовленні вони некоректні/неповні — уточніть у клієнта")
    return name, "+" + digits


def _recipient_fields(recipient) -> dict:
    if not recipient:
        return {}
    return {"recipient_name": recipient[0], "recipient_phone": recipient[1], "require_recipient": True}


def _verified_np_destination(order: dict, d) -> dict:
    """CityRef і номер відділення НП: якщо площадка дала точний Ref відділення (np_ref_id) — беремо city_ref/number з довідника НП
    (він ПЕРЕВАЖАЄ значення площадки: EVA city_id не завжди валідний CityRef для того самого відділення — живий інцидент 26.09, і
    11.11 eva_8-084262173 «City not found» у цьому раннері). Нема np_ref_id / довідник недоступний / відповідь неповна — лишаємо
    значення площадки (fail-open до попередньої поведінки, не гірше за раніше)."""
    ref = str(order.get("np_ref_id") or "").strip()
    if not ref or not hasattr(d, "np_warehouse_by_ref"):
        return order
    try:
        wh = d.np_warehouse_by_ref(ref)
    except Exception as e:  # noqa: BLE001
        print(f"[rt_runner] {order.get('internal_order_id')}: звірка відділення НП за Ref недоступна ({type(e).__name__}) — беремо дані площадки", file=sys.stderr)
        return order
    if wh and wh.get("city_ref") and wh.get("number"):
        return {**order, "np_city_ref": str(wh["city_ref"]), "np_warehouse_number": str(wh["number"])}
    return order


def order_for_ttn(order: dict, items: list) -> dict:
    return {**order, "items": items}


def eva_blocker(conn, d, order: dict):
    """Причина, за якої EVA-замовлення НЕ можна оформлювати через конвеєр RT, або None. Перевіряється ДО чека (інакше платнику видається реальний фіскальний чек на замовлення, яке не відправимо):
    mixed — у замовленні є не-rt позиції (Toysi-частину ніхто не форвардить, бо order_router пропускає замовлення з rt-позиціями), carrier — не Нова Пошта (ТТН НП була б на чуже відділення),
    cancelled — покупець скасував на EVA (передперевірка order_router)."""
    if order.get("platform") != "eva":
        return None
    items = order.get("items") or []
    if any(not str((it or {}).get("toysi_code") or "").strip().lower().startswith("rt-") for it in items):
        return "mixed"
    if (order.get("carrier") or "nova_poshta") != "nova_poshta":
        return "carrier"
    if hasattr(d, "eva_precheck") and not d.eva_precheck(conn, order):
        return "cancelled"
    return None


_EVA_BLOCK_TEXT = {
    "mixed": "EVA-замовлення зі ЗМІШАНИМ кошиком (rt- + інші позиції): Toysi-частину ніхто не форвардить, RT-частину конвеєр не оформлює, ЧЕК НЕ ВИДАНО — потрібне рішення (розділити/скасувати в EVA з причиною 2000–2004, повернення коштів веде EVA)",
    "carrier": "EVA-замовлення з перевізником НЕ Нова Пошта (Укрпошта/інше): конвеєр RT оформлює лише НП, ЧЕК НЕ ВИДАНО — потрібне рішення (скасувати в EVA з причиною чи обробити вручну)",
    "cancelled": "EVA: замовлення скасоване покупцем ДО оформлення — не оформлюємо (позначено eva_cancelled_before_forward)",
}


class WaitError(RunnerError):
    """Тимчасова відсутність даних (живий статус Prom невідомий/API недоступний): НЕ виконуємо й НЕ алертимо (лише лог) — повтор наступного циклу (аудит #2013 Б2)."""


_PROM_BLOCK_TEXT = {
    "gate": "Prom+RoyalToys: автоматика вимкнена (RT_PROM_ORDERS_AUTO вимкнено) — виконайте замовлення вручну (кабінет RoyalToys + ТТН)",
    "no_date": "Prom+RoyalToys: RT_PROM_ORDERS_AUTO увімкнено БЕЗ дати — вкажіть дату/час вмикання (формат YYYY-MM-DDTHH:MM — дата/час «зараз» за часом VPS, НЕ майбутня): без неї нові Prom-замовлення не обробляються",
    "before_since": "Prom+RoyalToys: замовлення створене ДО дати вмикання RT_PROM_ORDERS_AUTO — автоматично не обробляємо (виконується вручну)",
    "unpaid": "Prom+RoyalToys: оплату не підтвердив сам Prom (payment_data.status≠paid) — не оформлюємо",
    "not_rt": "Prom: у замовленні нема rt-позицій — конвеєр RT не оформлює",
    "cancelled": "Prom: замовлення скасоване покупцем ДО оформлення — не оформлюємо (позначено prom_cancelled_before_forward, зі черги знято)",
    "foreign_status": "Prom+RoyalToys: живий статус замовлення на Prom вже НЕ «pending/paid» (прийнято/відправлено/доставлено/інше — схоже, виконано вручну або змінено) — автоматично НЕ обробляємо, стан виставлено manual",
}
PROM_NEW_STATUSES = ("pending", "paid")      # живі статуси Prom, з яких можна СТАРТУВАТИ (решта — received/delivered/canceled/draft/custom-… — не нове)


def prom_blocker(conn, d, order: dict):
    """Причина, за якої Prom-замовлення НЕ можна оформлювати через конвеєр RT, або None (22.11.2026). Перевіряється ДО чека і ДО будь-якої дії; FAIL-CLOSED. Застосовується лише до СТАРТУ (rt_state порожній).
    gate — брама вимкнена; no_date — брама без дати (аудит #2013 Б1); before_since — створене до дати вмикання; wait — живий статус Prom невідомий (Б2: не виконуємо, без алерту); cancelled — скасовано покупцем; foreign_status — на Prom уже не pending/paid (виконано вручну тощо);
    далі за вмістом (orders_db.classify_rt_prom_order): mixed / carrier / cod / unknown_payment (дозвільний список, Б4) / unpaid. Живий статус перевіряється ДО вердикту за вмістом, щоб скасовані/виконані заблоковані замовлення виходили з черги, а не алертили довічно (Б7)."""
    if order.get("platform") != "prom":
        return None
    import orders_db
    since = orders_db.rt_prom_auto_since()
    if since is None:
        return "gate"
    if since == "INVALID":
        return "no_date"
    if str(order.get("created_at") or "") < since:
        return "before_since"
    st = d.prom_live_status(order) if hasattr(d, "prom_live_status") else "pending"
    if st is None:
        return "wait"
    if st == "canceled":
        return "cancelled"
    if st not in PROM_NEW_STATUSES:
        return "foreign_status"
    verdict, _why = orders_db.classify_rt_prom_order(order)
    if verdict != "ok":
        return verdict
    return None


def platform_blocker(conn, d, order: dict):
    """prom_blocker для Prom, eva_blocker для решти (сайт/EVA — як було)."""
    if order.get("platform") == "prom":
        return prom_blocker(conn, d, order)
    return eva_blocker(conn, d, order)


def blocker_text(order: dict, why: str) -> str:
    if order.get("platform") == "prom":
        import orders_db
        if why in ("mixed", "carrier", "cod", "unknown_payment"):
            return "Prom+RoyalToys, автоматично НЕ обробляється, чек НЕ видано: " + orders_db.classify_rt_prom_order(order)[1] + " — потрібне рішення (виконати вручну або скасувати з причиною на Prom; повернення коштів веде Prom). Конвеєр підхопить замовлення сам після виправлення причини"
        return _PROM_BLOCK_TEXT.get(why, f"Prom: заблоковано ({why})")
    return _EVA_BLOCK_TEXT[why]


PROM_WAIT_ALERT_HOURS = 3


def _prom_wait_mark(conn, oid: str, order: dict) -> None:
    """Живий статус Prom невідомий для оплаченого замовлення: перший раз пам'ятаємо момент у rt_error («prom_wait:<ISO> …»), далі, коли очікування триває ≥ PROM_WAIT_ALERT_HOURS, — 🟠 алерт раз на добу (без ПІІ). Позначка зникає, щойно крок рушить (rt_error=None) або з'явиться інша причина."""
    import orders_db
    from datetime import datetime, timedelta
    err = str(order.get("rt_error") or "")
    now = datetime.now()
    try:
        if err.startswith("prom_wait:"):
            t0 = datetime.fromisoformat(err[len("prom_wait:"):len("prom_wait:") + 19])
            if now - t0 >= timedelta(hours=PROM_WAIT_ALERT_HOURS):
                _alert(oid, "prom_status_unknown", f"живий статус замовлення на Prom невідомий уже понад {PROM_WAIT_ALERT_HOURS} год (з {t0.isoformat(timespec='minutes')}): оплачене замовлення RoyalToys НЕ оформлюється — перевірте PROM_API_KEY/доступність Prom API; конвеєр повторює щоциклу")
            return
        orders_db.set_rt_state(conn, oid, None, rt_error="prom_wait:" + now.isoformat(timespec="seconds") + " статус Prom невідомий — чекаємо")
        conn.commit()
    except Exception as e:  # noqa: BLE001
        print(f"[rt_runner] {oid}: позначку очікування статусу Prom не записано ({type(e).__name__})", file=sys.stderr)


def cancel_react_enabled() -> bool:
    """Автореакція на скасування покупцем ПІСЛЯ оформлення (рішення власника 18.12.2026). Вимкнути: RT_CANCEL_REACT=0."""
    return os.environ.get("RT_CANCEL_REACT", "1") != "0"


NP_STATUS_NOT_HANDED = "1"      # НП: «Відправник самостійно створив накладну, але ще не надав до відправки»
NP_STATUS_DELETED = "2"         # НП: «Видалено»
CANCEL_REACT_NOTE = "buyer_cancelled_after_rt_order: ТТН видалено, скасування в RoyalToys — менеджер"


def _react_applies(order: dict) -> bool:
    """Чи візьме react_buyer_cancelled це замовлення (тоді воно саме шле алерт — звичайний «потрібне рішення» не дублюємо)."""
    return bool(order.get("rt_state") == "rt_ordered" and order.get("toysi_ttn") and order.get("rt_ttn_ref") and cancel_react_enabled())


CANCEL_REACT_ALERT_AFTER = 3      # 🟠 лише коли автореакція НЕ вдалась 3 цикли поспіль (власник 18.12.2026: «алерт — якщо провалили кілька спроб, вдалося — просто звіт»)
_TRY_RE = re.compile(r"^cancel_react_try:(\d+):")


def _cancel_react_failed(conn, order: dict, rep: dict, key: str, text: str) -> bool:
    """Неуспішна спроба автореакції: рахуємо цикли в rt_error («cancel_react_try:N:key»). Перші CANCEL_REACT_ALERT_AFTER-1 спроби — тихий ⚪-запис у журнал,
    з N-ї — справжній 🟠 алерт (key). Завжди повертає False (стан лишається rt_ordered — наступний цикл спробує знову)."""
    import orders_db
    oid = order["internal_order_id"]
    m = _TRY_RE.match(str(order.get("rt_error") or ""))
    n = (int(m.group(1)) if m else 0) + 1
    try:
        orders_db.set_rt_state(conn, oid, rt_error=f"cancel_react_try:{n}:{key}")
        conn.commit()
    except Exception as e:  # noqa: BLE001
        print(f"[rt_runner] {oid}: лічильник спроб автореакції не записано ({type(e).__name__}) — алертимо одразу (fail-loud)", file=sys.stderr)
        n = CANCEL_REACT_ALERT_AFTER      # лічильник не можна вести (БД locked/readonly) → тиха ескалація неможлива, сигналізуємо одразу (аудит #2879)
    if n >= CANCEL_REACT_ALERT_AFTER:
        _alert(oid, key, f"{text} (спроб автореакції: {n} — сама не впоралась)")
    else:
        _alert(oid, "buyer_cancel_try", f"{text} (спроба {n} із {CANCEL_REACT_ALERT_AFTER}, повторю наступного циклу)")
    return False


def react_buyer_cancelled(conn, d, order: dict, rep: dict, label: str) -> bool:
    """Покупець скасував замовлення ПІСЛЯ того, як ми оформили RoyalToys + створили ТТН (інцидент EVA 17.12.2026: ТТН і оплата з балансу RT пройшли, а покупець
    скасував пізніше — посилка могла піти покупцю, який відмовиться, і повернення оплатили б ми). Єдина безпечна автодія: ВИДАЛИТИ НЕпередану в НП ТТН
    (живий статус НП == «створена, не передана»), щоб посилку скасованого замовлення НП не прийняла; далі rt_state→manual (раннер більше не чіпає), ⚪-звіт (жур    готовим текстом менеджеру RoyalToys (скасувати замовлення й повернути суму на баланс; прохання менеджеру RoyalToys скасувати й повернути суму з 24.12.2026 шлемо автоматично раз — переможець claim_rt_state).
    Якщо посилка вже в НП (будь-який інший статус), статус невідомий чи видалення не вдалось — НІЧОГО не видаляємо: перші 2 цикли тихий ⚪, 🟠 алерт з 3-го невдалого циклу поспіль (_cancel_react_failed).
 «потрібне рішення».
    Повертає True, якщо ТТН вилучена з обігу (видалена зараз або вже була видалена)."""
    import orders_db
    oid = order["internal_order_id"]
    ttn, ref, rt_ref = order.get("toysi_ttn"), order.get("rt_ttn_ref"), order.get("rt_order_ref") or "(номер не відомий)"
    if not _react_applies(order):
        return False
    try:
        st = d.tracking(ttn)
    except Exception as e:  # noqa: BLE001
        print(f"[rt_runner] {oid}: статус ТТН у НП не прочитано ({type(e).__name__}) — автовидалення відкладено", file=sys.stderr)
        return _cancel_react_failed(conn, order, rep, "buyer_cancel_np_unknown", f"покупець скасував замовлення на {label} ПІСЛЯ оформлення (RT {rt_ref}, ТТН {ttn}), але статус ТТН у НП не прочитано — автовидалення відкладено, повторю наступного циклу; якщо НП недоступна довго — видаліть ТТН у кабінеті НП і скасуйте замовлення в RoyalToys")
    code = str((st or {}).get("status_code") or "")
    sum_txt = f"{order.get('rt_total'):g} грн" if isinstance(order.get("rt_total"), (int, float)) else "суму замовлення"
    if code not in (NP_STATUS_NOT_HANDED, NP_STATUS_DELETED):
        rep["actions"].append(f"{label}: скасоване покупцем, але ТТН уже в НП (код {code or '?'}) — автовидалення не виконано")
        return _cancel_react_failed(conn, order, rep, "buyer_cancel_np_moving", f"покупець скасував замовлення на {label} ПІСЛЯ оформлення (RT {rt_ref}, ТТН {ttn}), але посилка вже в НП (статус «{(st or {}).get('status') or 'невідомий'}») — ТТН НЕ видаляю; потрібне рішення: зупинити/повернути посилку, скасувати замовлення в RoyalToys, повернути {sum_txt}")
    if code == NP_STATUS_NOT_HANDED:
        try:
            ok = d.delete_ttn(ref)
        except Exception as e:  # noqa: BLE001
            ok, _e = False, f"{type(e).__name__}: {str(e)[:200]}"
            print(f"[rt_runner] {oid}: видалення ТТН {ttn} у НП не вдалось: {_e}", file=sys.stderr)
        if not ok:
            rep["actions"].append(f"{label}: скасоване покупцем, автовидалення ТТН не вдалось — повтор")
            return _cancel_react_failed(conn, order, rep, "buyer_cancel_delete_failed", f"покупець скасував замовлення на {label} ПІСЛЯ оформлення (RT {rt_ref}, ТТН {ttn}), автовидалення ТТН НЕ вдалось — видаліть ТТН у кабінеті НП і скасуйте замовлення в RoyalToys; повторю наступного циклу")
        rep["actions"].append(f"{label}: скасоване покупцем — ТТН {ttn} видалено в НП")
    msg_sent = None
    if orders_db.claim_rt_state(conn, oid, "rt_ordered", "manual"):
        orders_db.set_rt_state(conn, oid, rt_error=CANCEL_REACT_NOTE)
        conn.commit()
        # 24.12.2026 (слово власника: усе автоматично): раніше текст менеджеру RoyalToys лише лежав в алерті «після показу власнику» — прохання скасувати RT-замовлення й повернути суму
        # лишалось ручним. Тепер його шле переможець claim (раз): лише № замовлення RT, ТТН і сума, без ПІБ/телефонів (як у eva_mixed_cancel_react).
        try:
            import eva_mixed_cancel_react as _mc
            msg_sent = bool(d.notify_rt_return(_mc.cancel_text(rt_ref, ttn, order.get("rt_total"), bool(order.get("rt_confirmed_at")))))
        except Exception as e:  # noqa: BLE001
            msg_sent = False
            print(f"[rt_runner] {oid}: прохання менеджеру RoyalToys не надіслано: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
        if not msg_sent:
            _alert(oid, "buyer_cancel_msg_failed", f"ТТН {ttn} видалена, але автоматичне прохання менеджеру RoyalToys скасувати {rt_ref} НЕ надіслано (юзербот недоступний?) — потрібне ручне повідомлення")
    _alert(oid, "buyer_cancel_reacted", f"покупець скасував замовлення на {label} ПІСЛЯ оформлення — ТТН {ttn} видалена в НП, посилка не піде. Замовлення RoyalToys {rt_ref} ({sum_txt}) треба скасувати у менеджера і повернути суму на баланс. Текст менеджеру: «Добрий день! Замовлення {rt_ref} (ТТН {ttn}) скасував покупець. Будь ласка, скасуйте замовлення, не відправляйте посилку і поверніть {sum_txt} на наш баланс. Підтвердьте, будь ласка.» (звіт; прохання менеджеру RoyalToys скасувати й повернути суму надсилається автоматично, дій від власника не потрібно)")
    return True


def _prom_live(d, oid: str, order: dict, rep: dict) -> str:
    """Живий статус Prom безпосередньо ПЕРЕД незворотною дією (аудит #2013 Б2): 'ok' — можна; 'unknown' — статус невідомий/API недоступний → НЕ виконуємо (лише лог, повтор наступного циклу); 'canceled' — покупець скасував →
    стоп + 🟠 алерт «потрібне ручне скасування ТТН/резерву» (автоскасування ТТН/резерву НЕ робимо)."""
    st = d.prom_live_status(order) if hasattr(d, "prom_live_status") else "pending"
    if st is None:
        print(f"[rt_runner] {oid}: живий статус Prom невідомий — «З балансу»/ЕН цього циклу не виконуємо", file=sys.stderr)
        rep["actions"].append("Prom: живий статус невідомий — крок відкладено на наступний цикл")
        return "unknown"
    if st == "canceled":
        if not _react_applies(order):
            _alert(oid, "prom_cancelled", f"покупець скасував замовлення на Prom (RT {order.get('rt_order_ref')}, ТТН {order.get('toysi_ttn')}) — потрібне РУЧНЕ скасування ТТН НП і резерву/замовлення RoyalToys (автоскасування не робимо); «З балансу» і ЕН у Prom зупинено; кошти покупцю повертає Prom")
        rep["actions"].append("Prom: замовлення скасоване покупцем — «З балансу»/ЕН зупинено, потрібне ручне скасування ТТН/резерву")
        return "canceled"
    return "ok"


def _receipt_step(conn, d, order: dict, apply: bool) -> bool:
    """Чек передоплати для «позалімітних»/без SINCE замовлень. Сайт/EVA — як було. Prom (аудит #2013 Б6): чек видається ЛИШЕ в process_order ПІСЛЯ усіх офлайн-валідацій (залишок, ПІБ/телефон, відділення, кабінет RT) і лише в реальному режимі — тут Prom чек НЕ видаємо. True — «можна рухатись далі»."""
    if order.get("platform") == "prom":
        return True
    return d.ensure_receipt(conn, order)


RT_REMOTE_SHIP_DAYS = (1, 2, 3, 5)           # вт, ср, чт, сб (пн=0): графік відправки складу «Одеса» (довідка RT, 23.12.2026)
RT_REMOTE_TTN_ASK_AT = (18, 15)               # менеджер RT 23.12: «продублюйте запит про ТТН після 18:00»
RT_REMOTE_TTN_ASK_EVERY = 20 * 60 * 60        # не частіше раз на ~добу
_TTN_ASK_MARK = "remote_ttn_ask:"


def remote_auto_enabled(oid=None) -> bool:
    """Автооформлення віддаленого складу по ТТН RT (оплата «З балансу») вмикає ЛИШЕ власник: RT_REMOTE_AUTO=1 І RT_AUTO_CONFIRM=1 (та сама брама автооплати з балансу) у .env VPS, після живого dry-run форми.
    RT_REMOTE_AUTO_ONLY=<id,id> звужує до перелічених замовлень (перший бойовий запуск під наглядом). Без прапорів — стоп + алерт (ручне)."""
    if os.environ.get("RT_REMOTE_AUTO") != "1" or not auto_confirm_enabled():
        return False
    only = [x.strip() for x in os.environ.get("RT_REMOTE_AUTO_ONLY", "").split(",") if x.strip()]
    return not only or (oid in only)


RT_REMOTE_TTN_ASK_MAX = 3                     # скільки разів просимо ТТН автоматично; далі лише алерт (не спамимо менеджера)
RT_REMOTE_TTN_ASK_UNTIL_HOUR = 22             # запит у чат — лише 18:15–22:00


def remote_ttn_ask_due(created_at, now=None) -> bool:
    """Час питати ТТН у RT: найближчий день відправки (вт/ср/чт/сб) від дня оформлення, о 18:15 і пізніше, але не раніше ніж через 30 хв після оформлення; не пізніше 22:00 того дня (інакше — наступного дня відправки/вечора)."""
    from datetime import datetime, timedelta
    now = now or datetime.now()
    try:
        c = datetime.fromisoformat(str(created_at))
    except (TypeError, ValueError):
        return False
    if now.hour >= RT_REMOTE_TTN_ASK_UNTIL_HOUR or now.hour < 9:
        return False
    day = c.date()
    while day.weekday() not in RT_REMOTE_SHIP_DAYS:
        day += timedelta(days=1)
    due = max(datetime(day.year, day.month, day.day, RT_REMOTE_TTN_ASK_AT[0], RT_REMOTE_TTN_ASK_AT[1]), c + timedelta(minutes=30))
    return now >= due and now.hour >= RT_REMOTE_TTN_ASK_AT[0]


def remote_ttn_ask_text(rt_ref: str) -> str:
    return (f"Доброго дня! Підкажіть, будь ласка, номер ТТН Нової пошти по замовленню {rt_ref} (відправка з Одеси). "
            "Якщо ТТН ще не створено — напишіть, коли очікувати. Дякуємо!")


def _ask_state(order: dict) -> tuple:
    """(кількість запитів, час останнього | None) з мітки в rt_error: «remote_ttn_ask:<ISO>#<n>»."""
    from datetime import datetime
    m = re.search(_TTN_ASK_MARK + r"(\S+?)(?:#(\d+))?(?:\s|$)", str(order.get("rt_error") or ""))
    if not m:
        return 0, None
    try:
        return int(m.group(2) or 1), datetime.fromisoformat(m.group(1))
    except ValueError:
        return 0, None


def _ask_throttled(order: dict, now=None) -> bool:
    """True, якщо запит дозволено: ліміт RT_REMOTE_TTN_ASK_MAX не вичерпано і від попереднього минуло ≥ RT_REMOTE_TTN_ASK_EVERY."""
    from datetime import datetime
    now = now or datetime.now()
    n, last = _ask_state(order)
    if n >= RT_REMOTE_TTN_ASK_MAX:
        return False
    return last is None or (now - last).total_seconds() >= RT_REMOTE_TTN_ASK_EVERY


def _remote_ttn_step(conn, d, oid: str, order: dict, rep: dict, apply: bool):
    """Замовлення віддаленого складу оформлене по ТТН RT (оплачене), нашої ТТН нема. Читаємо ТТН з кабінету; є й існує в НП → записуємо toysi_ttn (далі штатний код передасть її в EVA/Prom); нема →
    після 18:15 дня відправки автоматично питаємо менеджера RT у чаті (до RT_REMOTE_TTN_ASK_MAX разів, раз на ~добу), після ліміту — 🟠-алерт. Повертає оновлене замовлення або None."""
    import orders_db
    from datetime import datetime
    ref = str(order.get("rt_order_ref") or "")
    try:
        ttn = (d.rt_read_ttns([ref]) or {}).get(ref)
    except Exception as e:  # noqa: BLE001
        rep["actions"].append(f"віддалений склад: кабінет RT недоступний ({type(e).__name__}) — повтор наступного циклу")
        return None
    if ttn and re.fullmatch(r"\d{14}", str(ttn)):
        try:
            _known = d.tracking(str(ttn))
        except Exception as e:  # noqa: BLE001
            rep["actions"].append(f"віддалений склад: ТТН {ttn} прочитано, НП недоступна ({type(e).__name__}) — перевіримо наступного циклу")
            return None
        if _known and str(_known.get("status_code", "")) not in ("2", "3"):      # НП віддає dict і для неіснуючого номера: 3 = «не знайдено», 2 = «видалено» (аудит #2970 р.1)
            if apply:
                orders_db.set_rt_state(conn, oid, "rt_ordered", toysi_ttn=str(ttn), rt_error=None)
                conn.commit()
            rep["actions"].append(f"віддалений склад: ТТН RT {ttn} прочитано з кабінету й підтверджено в НП")
            return {**order, "toysi_ttn": str(ttn), "rt_error": None}
        rep["actions"].append(f"віддалений склад: число {ttn} у кабінеті не підтверджено в НП (не ТТН?) — ігноруємо")
    else:
        rep["actions"].append("віддалений склад: ТТН RT у кабінеті ще нема")
    n, _last = _ask_state(order)
    if apply and n >= RT_REMOTE_TTN_ASK_MAX:
        _alert(oid, "rt_remote_ttn_missing", f"збій: ТТН по замовленню RoyalToys {ref} (віддалений склад) досі нема після {n} автозапитів у чат RT — напишіть менеджеру вручну (покупець чекає)", cooldown=12 * 60 * 60)
    elif apply and remote_ttn_ask_due(order.get("created_at")) and _ask_throttled(order):
        sent = False
        try:
            sent = bool(d.rt_chat_ask(remote_ttn_ask_text(ref)))
        except Exception as e:  # noqa: BLE001
            print(f"[rt_runner] {oid}: запит ТТН у чат RT не надіслано ({type(e).__name__})", file=sys.stderr)
        orders_db.set_rt_state(conn, oid, None, rt_error=_TTN_ASK_MARK + datetime.now().isoformat(timespec="seconds") + f"#{n + 1}" + ("" if sent else " (чат RT недоступний)"))
        conn.commit()
        rep["actions"].append(f"віддалений склад: запит ТТН №{n + 1} " + ("надіслано менеджеру RT у чат" if sent else "НЕ надіслано (чат RT не налаштований/недоступний)"))
        if not sent:
            _alert(oid, "rt_remote_ttn_ask_failed", f"збій: не вдалося автоматично запитати ТТН у RT по {ref} (чат RT недоступний або TELEGRAM_USERBOT_RT_TARGET не задано) — напишіть менеджеру вручну", cooldown=12 * 60 * 60)
    return None


def _remote_auto_order(conn, d, oid: str, order: dict, items: list, recipient, rep: dict) -> bool:
    """Автооформлення віддаленого складу по ТТН RT. True — оформлено (стан rt_ordered, «З балансу» зроблено одразу); False — лишаємо ручний стоп (текст причини в rep['problems_remote'])."""
    import orders_db
    wh = order.get("np_warehouse_number")
    city = None
    try:
        city = d.np_city_by_ref(order.get("np_city_ref"))
    except Exception as e:  # noqa: BLE001
        rep["remote_reason"] = f"місто НП за CityRef не отримано ({type(e).__name__})"
        return False
    if not city or not wh:
        rep["remote_reason"] = "нема назви міста НП або номера відділення"
        return False
    if order.get("platform") == "prom":
        if not d.ensure_receipt(conn, order):
            rep["remote_reason"] = "фіскальний чек (Prom) не видано"
            return False
        rep["receipt_issued"] = True
    wh_desc = ""
    if hasattr(d, "np_warehouse_by_ref") and order.get("np_ref_id"):
        try:
            wh_desc = str((d.np_warehouse_by_ref(order.get("np_ref_id")) or {}).get("description") or "")
        except Exception:  # noqa: BLE001
            wh_desc = ""
    if not wh_desc:
        rep["remote_reason"] = "опис відділення НП не отримано (нема np_ref_id) — без звірки типу/вулиці автооформлення заборонено"
        return False
    if not orders_db.claim_rt_state(conn, oid, None, "rt_ordering"):
        rep["remote_reason"] = "замовлення вже взяте іншим запуском (claim)"
        return False
    res = d.rt_remote_order(items, recipient, city, str(wh), wh_desc)
    if not (res.get("submitted") and res.get("rt_order_ref")):
        if res.get("not_submitted_certain") is True and not res.get("submitted"):
            rep["remote_reason"] = f"автооформлення не виконано: {res.get('problems')}"      # однозначно НЕ відправлено: claim зняти не можна (повернення у None немає) → manual з причиною (гілка нижче)
            orders_db.set_rt_state(conn, oid, "manual", rt_error=("віддалений склад: " + rep["remote_reason"])[:300])
            conn.commit()
            return False
        raise RunnerError(f"оформлення віддаленого складу в RoyalToys не підтверджено: {res.get('problems')}")
    _tot = res.get("total_on_checkout")
    orders_db.set_rt_state(conn, oid, "rt_ordered", rt_order_ref=str(res["rt_order_ref"]), rt_error=None, **({"rt_total": float(_tot)} if isinstance(_tot, (int, float)) else {}))
    if res.get("paid_verified") is True:
        orders_db.mark_rt_confirmed(conn, oid)         # «З балансу» зроблено в самому оформленні: «Доступно» впало на суму замовлення
        conn.commit()
        rep["actions"].append(f"віддалений склад: замовлення RoyalToys {res['rt_order_ref']} оформлено по ТТН RT («З балансу», баланс списано); ТТН RT чекаємо з кабінету")
    else:
        # замовлення створено, але списання з балансу НЕ підтверджено (аудит #2970 Б3): не вважаємо оплаченим; штатний _confirm_step (автооплата «Очікує оплати») доведе, якщо статус такий; алерт обов'язковий
        orders_db.set_rt_state(conn, oid, None, rt_error="оплата «З балансу» не підтверджена (баланс не впав на суму) — звірте статус у кабінеті RT")
        conn.commit()
        rep["actions"].append(f"віддалений склад: замовлення RoyalToys {res['rt_order_ref']} створено, але списання з балансу не підтверджено")
        _alert(oid, "rt_remote_unpaid", f"збій: замовлення RoyalToys {res['rt_order_ref']} (віддалений склад) створено, але баланс не впав на суму — звірте статус/баланс у кабінеті RT і за потреби натисніть «З балансу»", cooldown=6 * 60 * 60)
    if order.get("platform") == "eva" and hasattr(d, "eva_accept"):
        try:
            d.eva_accept(order)
        except Exception as e:  # noqa: BLE001
            print(f"[rt_runner] {oid}: EVA 11 не виставлено ({type(e).__name__})", file=sys.stderr)
    if order.get("platform") == "prom" and hasattr(d, "prom_accept"):
        try:
            d.prom_accept(order)
        except Exception as e:  # noqa: BLE001
            print(f"[rt_runner] {oid}: Prom «Прийнято» не виставлено ({type(e).__name__})", file=sys.stderr)
    if res.get("paid_verified") is True:
        _alert(oid, "rt_remote_ordered", f"замовлення RoyalToys {res['rt_order_ref']} (віддалений склад) оформлено автоматично по ТТН RT; ТТН RT чекаємо з кабінету, запит у чат RT піде автоматично", cooldown=12 * 60 * 60)
    return True


def remote_warehouse_text(order: dict, remote_items, receipt_issued: bool = False) -> str:
    """Текст алерту «віддалений склад RT». Prom: фіскальний чек видається ПІСЛЯ цього кроку — не стверджуємо, що чек є (аудит #2969 B2)."""
    _chk = "чек НЕ видано (Prom: видайте вручну)" if order.get("platform") == "prom" and not receipt_issued else "чек уже видано"
    return (f"збій: товар віддаленого складу RoyalToys (Одеса): {', '.join(sorted(set(remote_items)))} — автоматично не оформлюю (RT приймає Одесу лише по СВОЇЙ ТТН, відправка вт/ср/чт/сб). "
            f"Потрібне ручне оформлення в кабінеті RT (Нова пошта → «З балансу»), далі ТТН RT внести в замовлення платформи; {_chk}, ТТН НП не створено")


def process_order(conn, order: dict, supplier: dict, apply: bool, deps=None) -> dict:
    """Один крок(и) для замовлення. Повертає звіт-словник. deps — підміна зовнішніх викликів у тестах."""
    import orders_db
    d = deps or _Deps()
    oid = order["internal_order_id"]
    rep = {"order": oid, "state": order.get("rt_state"), "apply": apply, "actions": [], "problems": []}
    state = order.get("rt_state")
    _blocker_alerted = False          # Prom-блокер уже надіслав свій алерт — другого («конвеєр зупинено») не шлемо
    try:
        if state in STUCK:
            raise RunnerError(f"крок «{state}» розпочато, але результат невідомий (збій/таймаут) — конвеєр сам НЕ повторює. Звірте ТТН у кабінеті НП / замовлення в кабінеті RoyalToys і виставте стан вручну "
                              "(ttn_created / marking_ready / rt_ordered / manual)")
        if state in ("rt_ordered", "shipped"):
            if apply and order.get("platform") == "eva":
                _cancelled = hasattr(d, "eva_cancelled_live") and d.eva_cancelled_live(order)
                if _cancelled:
                    _react_done = state == "rt_ordered" and react_buyer_cancelled(conn, d, order, rep, "EVA")
                    if not _react_done and not _react_applies(order):
                        _alert(oid, "eva_cancelled", f"покупець скасував замовлення на EVA ПІСЛЯ нашого оформлення (RT {order.get('rt_order_ref')}, ТТН {order.get('toysi_ttn')}) — потрібне рішення: зупинити/повернути посилку, відмова від резерву/відвантаження в RoyalToys; кошти покупцю повертає EVA (не LiqPay)")
                    rep["actions"].append("EVA: замовлення скасоване покупцем — «З балансу»/ретрай ТТН пропущено")
                    return rep                  # скасоване покупцем: НЕ підтверджуємо «З балансу» (гроші на скасоване не йдуть)
                elif order.get("toysi_ttn") and not order.get("eva_ttn_pushed_at") and hasattr(d, "eva_accept_and_push_ttn") and (not auto_confirm_enabled() or order.get("rt_confirmed_at")):
                    try:
                        d.eva_accept_and_push_ttn(conn, order, order.get("toysi_ttn"))      # ретрай: ТТН ще не передано в EVA; 12 — лише ПІСЛЯ підтвердження «З балансу» (посилка реально йде), якщо автопідтвердження ввімкнено
                    except Exception as e:  # noqa: BLE001
                        print(f"[rt_runner] {oid}: ТТН у EVA не передано ({type(e).__name__}) — повтор", file=sys.stderr)
            _prom_hold = False
            if apply and order.get("platform") == "prom":
                _need = (not order.get("prom_ttn_pushed_at") and (not auto_confirm_enabled() or order.get("rt_confirmed_at"))) or (state == "rt_ordered" and auto_confirm_enabled() and not order.get("rt_confirmed_at"))
                if state == "rt_ordered" or _need:      # скасування — щоциклу в rt_ordered (log-only при невідомому статусі); перед «З балансу»/ЕН (shipped теж) — СУВОРО (Б2): невідомо → крок не виконуємо
                    _lv = _prom_live(d, oid, order, rep)
                    if _lv == "canceled":
                        if state == "rt_ordered":
                            react_buyer_cancelled(conn, d, order, rep, "Prom")
                        return rep              # скасоване покупцем: НЕ підтверджуємо «З балансу», ЕН не передаємо; алерт «ручне скасування ТТН/резерву» вже надіслано
                    _prom_hold = (_lv == "unknown") and _need
                if not _prom_hold and order.get("toysi_ttn") and not order.get("prom_ttn_pushed_at") and hasattr(d, "prom_accept_and_push_ttn") and (not auto_confirm_enabled() or order.get("rt_confirmed_at")):
                    try:
                        d.prom_accept_and_push_ttn(conn, order, order.get("toysi_ttn"), False)      # ретрай: ЕН ще не передано в Prom (лише declaration; «Прийнято» виставлено при оформленні)
                    except Exception as e:  # noqa: BLE001
                        print(f"[rt_runner] {oid}: ЕН у Prom не передано ({type(e).__name__}) — повтор", file=sys.stderr)
            if state == "rt_ordered" and apply and auto_confirm_enabled() and not order.get("rt_confirmed_at") and not _prom_hold:
                _done = _confirm_step(conn, d, oid, order, rep)
                if _done and order.get("platform") == "prom" and not order.get("prom_ttn_pushed_at") and hasattr(d, "prom_accept_and_push_ttn") and _prom_live(d, oid, order, rep) == "ok":
                    try:
                        d.prom_accept_and_push_ttn(conn, order, order.get("toysi_ttn"), False)      # підтвердили саме зараз — повторна перевірка живого статусу, далі одразу ЕН у Prom
                    except Exception as e:  # noqa: BLE001
                        print(f"[rt_runner] {oid}: ЕН у Prom не передано ({type(e).__name__}) — повтор", file=sys.stderr)
                if _done and order.get("platform") == "eva" and not order.get("eva_ttn_pushed_at") and hasattr(d, "eva_accept_and_push_ttn"):
                    try:
                        d.eva_accept_and_push_ttn(conn, order, order.get("toysi_ttn"))      # підтвердили саме зараз — одразу 12 з ТТН
                    except Exception as e:  # noqa: BLE001
                        print(f"[rt_runner] {oid}: ТТН у EVA не передано ({type(e).__name__}) — повтор", file=sys.stderr)
                if rep.get("cancelled"):
                    return rep                      # стан уже manual (+алерт): трекінг НП не має його перезаписати
                if rep["problems"]:
                    try:
                        orders_db.set_rt_state(conn, oid, None, rt_error="; ".join(rep["problems"])[:500])
                        conn.commit()
                    except Exception:  # noqa: BLE001
                        pass
                    _alert(oid, "confirm_fail", "; ".join(rep["problems"])[:400] + " — повторимо наступного циклу")
            if not order.get("toysi_ttn") and order.get("rt_order_ref") and order.get("rt_confirmed_at"):
                _remote_ttn_step(conn, d, oid, order, rep, apply)      # віддалений склад по ТТН RT: нашої ТТН нема — читаємо з кабінету / питаємо RT у чаті (скасування покупцем перевірено вище)
                return rep                  # ТТН записана — передача в EVA/Prom штатним кодом наступного циклу
            if not order.get("toysi_ttn"):
                rep["actions"].append("нашої ТТН нема, замовлення RT ще не підтверджено оплатою — чекаємо")
                return rep
            try:
                _info = d.tracking(order.get("toysi_ttn"))
            except Exception as e:  # noqa: BLE001
                # НП тимчасово недоступна (таймаут/мережа) — НЕ алерт і не «збій кроку»: повтор через 15 хв; тривала відсутність змін ловиться алертом «stale» (21.10: одиничний таймаут слав власнику хибне «конвеєр зупинено»)
                print(f"[rt_runner] {oid}: трекінг НП недоступний ({type(e).__name__}) — повтор наступного циклу", file=sys.stderr)
                rep["actions"].append("трекінг НП недоступний — повтор наступного циклу")
                return rep
            new_state, ds = _tracking_state(_info)
            if new_state and new_state != state:
                if apply:
                    orders_db.set_rt_state(conn, oid, new_state, delivery_status=ds)
                    conn.commit()
                    if new_state == "returned":
                        _alert(oid, "returned", "посилка повертається/відмова одержувача — потрібне рішення: повернення коштів клієнту ("
                               + ("через Prom — Пром-оплата" if order.get("platform") == "prom" else "LiqPay") + ") і розбір із RoyalToys (повернення на нас чи на склад — див. відповідь менеджера)")
                    if new_state == "delivered" and order.get("platform") == "prom" and hasattr(d, "prom_delivered_push"):
                        try:
                            d.prom_delivered_push(conn, order)      # «delivered» у Prom тим самим механізмом, що й для Toysi-замовлень (order_status_tracker._maybe_push_delivered_to_prom); збій → ретрай у _run_pipeline
                        except Exception as e:  # noqa: BLE001
                            print(f"[rt_runner] {oid}: «delivered» у Prom не передано ({type(e).__name__}) — ретрай наступного циклу", file=sys.stderr)
                rep["actions"].append(f"трекінг НП: {state} → {new_state}")
            elif _stale(order):
                _alert(oid, "stale", f"стан «{state}» без змін понад {STALE_DAYS} днів (ТТН {order.get('toysi_ttn')}) — звірте статус посилки в НП (видалена/зберігання/відмова)")
                rep["actions"].append(f"стан без змін понад {STALE_DAYS} днів — алерт")
            return rep
        if state is None:
            _why = platform_blocker(conn, d, order)
            if _why:
                _is_prom = order.get("platform") == "prom"
                if _is_prom and _why == "wait":
                    if apply:
                        _prom_wait_mark(conn, oid, order)
                    raise WaitError("Prom: живий статус замовлення невідомий (API недоступний/не знайдено) — не виконуємо, повтор наступного циклу")
                if _is_prom and _why in ("before_since", "gate"):
                    raise WaitError(blocker_text(order, _why))          # поза чергою за задумом (старе/брама закрита): без алерту
                if _is_prom and apply and _why == "cancelled" and hasattr(d, "prom_mark_cancelled"):
                    d.prom_mark_cancelled(conn, order)                  # status=prom_cancelled_before_forward → виходить із черги (Б7)
                    conn.commit()
                if _is_prom and apply and _why == "foreign_status":
                    orders_db.set_rt_state(conn, oid, "manual", rt_error=_PROM_BLOCK_TEXT["foreign_status"][:300])      # виконано/змінено поза конвеєром — термінальний manual (Б1/Б7)
                    conn.commit()
                if _why != "cancelled" or _is_prom:
                    _alert(oid, ("prom_" if _is_prom else "eva_") + _why, blocker_text(order, _why))
                    _blocker_alerted = _is_prom
                raise RunnerError(blocker_text(order, _why))
        if state is None:
            # фіскальний чек — ПЕРШИМ кроком, як у роутері (бухгалтер 12.10: не пізніше передачі товару), НЕ залежить ні від воріт, ні від залишку/відділення/ціни
            if order.get("platform") != "prom" and not d.ensure_receipt(conn, order):      # Prom: чек ПІСЛЯ усіх офлайн-валідацій (нижче, перед claim) — аудит #2013 Б6
                raise RunnerError("фіскальний чек не видано — передачу постачальнику не починаємо")
        items = map_items(order, supplier)
        rep["items"] = [(i["toysi_code"], i["qty"], i["vendor_code"]) for i in items]
        if order.get("platform") == "prom":      # Б5: customer_name Prom = «Ім'я Прізвище», а НП/RoyalToys чекають «Прізвище Ім'я По батькові» — беремо recipient_fio (лише в RT-шляху; customer_name в БД не чіпаємо)
            _fio = " ".join(str(order.get("recipient_fio") or "").split())
            if len(_fio.split()) < 2:
                raise RunnerError("Prom: нема ПІБ отримувача у порядку «Прізвище Ім'я» (orders.recipient_fio) — ТТН не створюємо, щоб не переплутати прізвище й ім'я")
            order = {**order, "customer_name": _fio}
        recipient = _recipient(order)          # ПІБ і телефон ОБОВ'ЯЗКОВІ для RoyalToys — перевіряємо ДО ТТН (інакше ТТН-сирота)
        order = _verified_np_destination(order, d)      # 11.11: city_id площадки (EVA) не завжди валідний NP CityRef → «City not found»; Ref відділення — авторитетне джерело (як order_router.py:337–361)
        if not (order.get("np_city_ref") and order.get("np_warehouse_number")):
            raise RunnerError("відділення НП не визначено (нема np_city_ref/np_warehouse_number) — уточніть у клієнта")
        ok, why = apply_enabled() if apply else (False, "dry-run")
        if not ok:
            price = d.ttn_dry_run(order_for_ttn(order, items))
            rep["actions"].append(f"ТТН (розрахунок): доставка {price.get('cost')} грн (місця за форматом товарів: однотипні — одне, різні — окремі)")
            if os.environ.get("RT_DRYRUN_CABINET") == "1":     # кабінет RoyalToys міняє спільний кошик акаунта — у таймерному dry-run НЕ чіпаємо (власник може оформлювати вручну)
                rt = d.rt_dry_run(items, recipient)
                rep["actions"].append(f"кабінет RoyalToys (форма, без відправки): ready={rt.get('ready')}, кошик={rt.get('cart_total')}, мін.замовлення={rt.get('min_order_note')}" + (f", кошик ДЕШЕВШИЙ за очікуване за оптом на {rt.get('cart_below_expected')} грн" if rt.get('cart_below_expected') else ""))
                if not rt.get("ready"):
                    rep["problems"].append(f"кабінет RoyalToys: {rt.get('problems')}")
                if rt.get("remote_items"):
                    rep["actions"].append(f"віддалений склад RT (Одеса): {', '.join(sorted(set(rt['remote_items'])))} — у реальному режимі буде стоп (manual + алерт)")
            if apply:
                raise RunnerError(f"реальний режим недоступний: {why}")
            if state is None:
                _alert(oid, "waiting", f"оплачене замовлення RoyalToys ({', '.join(i['vendor_code'] + '×' + str(i['qty']) for i in items)}) чекає ручної обробки — конвеєр у dry-run", cooldown=24 * 60 * 60)
            return rep
        if state is None:
            # усе, що можна перевірити БЕЗ незворотних дій, — ДО створення ТТН (ТТН-сирота не повинна виникати через ціну/форму/кошик)
            d.ttn_dry_run(order_for_ttn(order, items))
            if hasattr(d, "ensure_cabinet_session"):
                try:
                    d.ensure_cabinet_session()          # автовхід ДО перевірки кабінету (аудит #923 B1): нове замовлення з мертвою сесією інакше висіло б у state=None
                except Exception as e:  # noqa: BLE001
                    raise RunnerError(f"кабінет RoyalToys недоступний: {e}")
            rt = d.rt_dry_run(items, recipient)
            if rt.get("remote_items"):
                # 23.12.2026: товар складу «Одеса» RT відправляє ЛИШЕ по власній ТТН; наша ТТН + «Резерв» → RT скасовує замовлення, покупець чекає даремно. ТТН НЕ створюємо (ТТН-сироти нема),
                # стан manual (щоб не повторювати кожні 15 хв), негайний алерт з діями: оформлення вручну в кабінеті RT (Нова пошта → З балансу), потім ТТН RT → платформа.
                if apply and remote_auto_enabled(oid):
                    if _remote_auto_order(conn, d, oid, order, items, recipient, rep):
                        return rep
                _form = ""
                if apply and not remote_auto_enabled(oid) and hasattr(d, "rt_remote_dry_run"):
                    try:      # живий dry-run форми «Нова пошта → З балансу» (без відправки): доказ перед тим, як власник увімкне RT_REMOTE_AUTO
                        _city = d.np_city_by_ref(order.get("np_city_ref"))
                        _fd = str((d.np_warehouse_by_ref(order.get("np_ref_id")) or {}).get("description") or "") if (hasattr(d, "np_warehouse_by_ref") and order.get("np_ref_id")) else ""
                        _fr = d.rt_remote_dry_run(items, recipient, _city, str(order.get("np_warehouse_number") or ""), _fd) if _city else {"ready": False, "problems": ["нема міста НП"]}
                        _form = f" [перевірка форми по ТТН RT без відправки: ready={_fr.get('ready')}, вибір={_fr.get('np_choice')}, problems={str(_fr.get('problems'))[:160]}]"
                    except Exception as e:  # noqa: BLE001
                        _form = f" [перевірка форми по ТТН RT: збій {type(e).__name__}]"
                _rtxt = remote_warehouse_text(order, rt["remote_items"], bool(rep.get("receipt_issued"))) + (f" (автооформлення не вдалось: {rep['remote_reason']})" if rep.get("remote_reason") else "") + _form
                if apply:
                    orders_db.set_rt_state(conn, oid, "manual", rt_error=_rtxt[:300])
                    conn.commit()
                    _alert(oid, "rt_remote_warehouse", _rtxt, cooldown=12 * 60 * 60)
                    if order.get("platform") == "eva" and hasattr(d, "eva_accept"):
                        try:
                            d.eva_accept(order)         # EVA авто-скасовує непідтверджені за 24 год: 11 виставляємо одразу, як після звичайного резерву; далі ТТН RT вносимо вручну
                        except Exception as e:  # noqa: BLE001
                            print(f"[rt_runner] {oid}: EVA 11 не виставлено ({type(e).__name__})", file=sys.stderr)
                rep["actions"].append("віддалений склад RT: ТТН не створено, стан manual + алерт rt_remote_warehouse")
                return rep
            if not rt.get("ready"):
                raise RunnerError(f"кабінет RoyalToys не готовий до оформлення: {rt.get('problems')}")
            if order.get("platform") == "prom" and not d.ensure_receipt(conn, order):      # Prom (Б6): чек лише коли ВСЕ локальне/кабінетне перевірено і ТТН буде створено одразу; у dry-run/закритих воротах сюди не доходимо
                raise RunnerError("фіскальний чек не видано — передачу постачальнику не починаємо")
            if not orders_db.claim_rt_state(conn, oid, None, "ttn_creating"):
                raise RunnerError("замовлення вже взяте іншим запуском (claim) — пропускаю")
            try:
                res = d.create_ttn(order_for_ttn(order, items))
            except Exception as _te:  # noqa: BLE001
                if getattr(_te, "not_created_certain", False):      # np_ttn: збій ДО save або явна відмова НП (success:false) → ТТН точно нема → повертаємо claim, наступний цикл повторить сам (без ручного скидання)
                    try:
                        orders_db.release_rt_claim(conn, oid, "ttn_creating")
                    except Exception as _re:  # noqa: BLE001
                        print(f"[rt_runner] {oid}: не вдалося повернути claim ttn_creating ({type(_re).__name__}) — лишається STUCK", file=sys.stderr)
                raise       # причина йде в rt_error + алерт, як і раніше; невідомий результат (таймаут save тощо) → claim лишається (ручна звірка)
            print(f"[rt_runner] {oid}: ТТН НП створено {res['number']} (ref {res['ref']}) — далі запис у БД", flush=True)    # номер у журналі ДО запису в БД
            orders_db.set_rt_state(conn, oid, "ttn_created", rt_ttn_ref=res["ref"], toysi_ttn=res["number"], rt_error=None)
            conn.commit()
            state = "ttn_created"
            rep["actions"].append(f"ТТН створено {res['number']}")
            order = {**order, "toysi_ttn": res["number"], "rt_ttn_ref": res["ref"]}
        if state == "ttn_created":
            path = MARKING_DIR / f"{oid}.pdf"
            d.save_marking(order["rt_ttn_ref"], path)
            orders_db.set_rt_state(conn, oid, "marking_ready", rt_marking_path=str(path), rt_error=None)
            conn.commit()
            state = "marking_ready"
            rep["actions"].append("наліпка PDF збережена")
            order = {**order, "rt_marking_path": str(path)}
        if state == "marking_ready":
            if not orders_db.claim_rt_state(conn, oid, "marking_ready", "rt_ordering"):
                raise RunnerError("замовлення вже взяте іншим запуском (claim) — пропускаю")
            res = d.rt_order(items, order["toysi_ttn"], order["rt_marking_path"], recipient)
            if not (res.get("submitted") and res.get("rt_order_ref")):
                if res.get("not_submitted_certain") is True and not res.get("submitted"):
                    orders_db.claim_rt_state(conn, oid, "rt_ordering", "marking_ready")     # однозначно НЕ відправлено → повертаємо крок
                raise RunnerError(f"оформлення в RoyalToys не підтверджено: {res.get('problems')}")
            _tot = res.get("total_on_checkout")
            orders_db.set_rt_state(conn, oid, "rt_ordered", rt_order_ref=str(res["rt_order_ref"]), rt_error=None, **({"rt_total": float(_tot)} if isinstance(_tot, (int, float)) else {}))
            conn.commit()
            rep["actions"].append(f"замовлення RoyalToys {res['rt_order_ref']}")
            _confirmed = False
            _prom_ok = order.get("platform") != "prom" or _prom_live(d, oid, {**order, "rt_order_ref": str(res["rt_order_ref"])}, rep) == "ok"      # Б2: живий статус Prom безпосередньо перед «З балансу» і ЕН (невідомо/скасовано → не виконуємо; наступний цикл повторить)
            if auto_confirm_enabled() and _prom_ok:
                try:
                    _confirmed = _confirm_step(conn, d, oid, {**order, "rt_order_ref": str(res["rt_order_ref"]), "rt_total": float(_tot) if isinstance(_tot, (int, float)) else None, "rt_confirmed_at": None}, rep)
                except Exception as e:  # noqa: BLE001
                    rep["problems"].append(f"підтвердження «З балансу» збій {type(e).__name__} (резерву створено; повторимо наступного циклу)")
            if order.get("platform") == "eva" and hasattr(d, "eva_accept_and_push_ttn") and (_confirmed or not auto_confirm_enabled()):
                try:
                    if d.eva_accept_and_push_ttn(conn, order, order["toysi_ttn"]):
                        rep["actions"].append("ТТН передано в EVA (11→12)")
                    else:
                        rep["actions"].append("ТТН у EVA не передано — повтор наступного циклу")
                except Exception as e:  # noqa: BLE001
                    rep["actions"].append(f"ТТН у EVA не передано ({type(e).__name__}) — повтор наступного циклу")
            elif order.get("platform") == "eva" and hasattr(d, "eva_accept"):
                try:
                    d.eva_accept(order)         # 12 чекає підтвердження «З балансу», але 11 виставляємо одразу (EVA авто-скасовує непідтверджені за 24 год)
                except Exception as e:  # noqa: BLE001
                    print(f"[rt_runner] {oid}: EVA 11 не виставлено ({type(e).__name__})", file=sys.stderr)
            if order.get("platform") == "prom" and _prom_ok and hasattr(d, "prom_accept_and_push_ttn") and (_confirmed or not auto_confirm_enabled()):
                try:
                    if d.prom_accept_and_push_ttn(conn, order, order["toysi_ttn"]):
                        rep["actions"].append("ТТН передано в Prom («Прийнято» + ЕН)")
                    else:
                        rep["actions"].append("ЕН у Prom не передано — повтор наступного циклу")
                except Exception as e:  # noqa: BLE001
                    rep["actions"].append(f"ЕН у Prom не передано ({type(e).__name__}) — повтор наступного циклу")
            elif order.get("platform") == "prom" and _prom_ok and hasattr(d, "prom_accept"):
                try:
                    d.prom_accept(order)         # ЕН чекає підтвердження «З балансу», але «Прийнято» виставляємо одразу (як Toysi-потік у момент форварду)
                except Exception as e:  # noqa: BLE001
                    print(f"[rt_runner] {oid}: Prom «Прийнято» не виставлено ({type(e).__name__})", file=sys.stderr)
            if not auto_confirm_enabled() and _order_mode() == "reserve":      # окремий блок для ОБОХ платформ (аудит #938 B2): при автопідтвердженні «reserved» хибний
                _alert(oid, "reserved", ("" if res.get("reserve_status_seen", True) else "⚠️ статус «резерв» біля ТТН у списку НЕ підтверджено — звірте кабінет. ") + f"замовлення RoyalToys {res['rt_order_ref']} стоїть у РЕЗЕРВІ (ТТН {order['toysi_ttn']}): нічого не відправлено й не списано. Щоб відправили — поповніть баланс і натисніть «З балансу» в кабінеті "
                                       "(або напишіть менеджеру в чат) до 14:00 пн–пт; резерв тримається 2 дні, на третій скасується. ТТН НП живе обмежений час — не тягніть.", cooldown=24 * 60 * 60)
    except WaitError as e:
        rep["actions"].append(str(e))
        print(f"[rt_runner] {oid}: {e}", file=sys.stderr)
        return rep
    except RunnerError as e:
        rep["problems"].append(str(e))
    except Exception as e:  # noqa: BLE001
        rep["problems"].append(f"збій {type(e).__name__}: {str(e)[:200]}")
    if rep["problems"] and (apply or state in STUCK):
        try:
            orders_db.set_rt_state(conn, oid, None, rt_error="; ".join(rep["problems"])[:500])    # стан НЕ скидається (None = без зміни)
            conn.commit()
        except Exception as e:  # noqa: BLE001
            print(f"[rt_runner] {oid}: не вдалося записати rt_error ({type(e).__name__})", file=sys.stderr)
        if not _blocker_alerted:
            _alert(oid, str(state), "; ".join(rep["problems"])[:400] + " — конвеєр зупинено на цьому замовленні")
    elif rep["problems"]:
        _alert(oid, "wait", "; ".join(rep["problems"])[:400] + " — замовлення RoyalToys чекає (конвеєр у dry-run: оформлюйте вручну або відкрийте ворота)")
    return rep


class _Deps:
    """Справжні зовнішні виклики (мережа/кабінет/НП). У тестах підміняються."""

    def tracking(self, ttn):
        import nova_poshta
        return nova_poshta.get_tracking_status(ttn) if ttn else None

    def np_warehouse_by_ref(self, ref):
        import nova_poshta
        return nova_poshta.warehouse_by_ref(ref)

    def ttn_dry_run(self, ttn_order):
        import np_ttn
        r = np_ttn.create_ttn(np_ttn.with_supplier_dims(ttn_order), apply=False)
        return r.get("price") or {}

    def rt_dry_run(self, items, recipient=None):
        import rt_cabinet
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "marking_dryrun.pdf"
            pdf.write_bytes(b"%PDF-1.4\n%" + b"x" * 400 + b"\n%%EOF\n")
            order = {"items": [{"vendor_code": i["vendor_code"], "qty": i["qty"], "cost": i["cost"]} for i in items], "ttn_number": "00000000000000", "marking_pdf": str(pdf), **_recipient_fields(recipient)}
            return rt_cabinet.order_flow(order, submit=False)

    def np_city_by_ref(self, city_ref):
        import nova_poshta
        return nova_poshta.city_by_ref(city_ref)

    def rt_remote_order(self, items, recipient, city, wh_number, wh_desc=""):
        import rt_cabinet
        order = {"items": [{"vendor_code": i["vendor_code"], "qty": i["qty"], "cost": i["cost"]} for i in items], **_recipient_fields(recipient),
                 "np_city_name": city["name"], "np_area": city.get("area") or "", "np_wh_number": wh_number, "np_wh_description": wh_desc}
        try:
            return rt_cabinet.order_flow_rt_ttn(order, submit=True)
        except rt_cabinet.OrderError as e:      # кидається лише ДО браузера (валідація/ворота/сесія) — точно не відправлено
            return {"submitted": False, "not_submitted_certain": True, "problems": [str(e)]}

    def rt_remote_dry_run(self, items, recipient, city, wh_number, wh_desc=""):
        import rt_cabinet
        order = {"items": [{"vendor_code": i["vendor_code"], "qty": i["qty"], "cost": i["cost"]} for i in items], **_recipient_fields(recipient),
                 "np_city_name": city["name"], "np_area": city.get("area") or "", "np_wh_number": wh_number, "np_wh_description": wh_desc}
        return rt_cabinet.order_flow_rt_ttn(order, submit=False)

    def rt_read_ttns(self, refs):
        import rt_cabinet
        return rt_cabinet.read_order_statuses(refs, parser=rt_cabinet.parse_order_ttns)

    def rt_chat_ask(self, text):
        import telegram_userbot_client
        return telegram_userbot_client.send_rt_notice(text)

    def rt_confirm(self, rt_ref, total):
        import rt_cabinet
        try:
            return rt_cabinet.confirm_from_balance(rt_ref, total, apply=True)
        except rt_cabinet.OrderError as e:
            return {"ready": False, "confirmed": False, "problems": [str(e)]}

    def cabinet_statuses(self, refs):
        import rt_cabinet
        return rt_cabinet.read_order_statuses(refs)

    def notify_rt_return(self, text):
        try:
            import telegram_userbot_client as ub
            return bool(ub.send_rt_notice(text))
        except Exception as e:  # noqa: BLE001
            print(f"[rt_runner] повідомлення RoyalToys через юзербот не надіслано: {type(e).__name__}: {str(e)[:120]}", file=sys.stderr)
            return False

    def ensure_cabinet_session(self):
        import rt_cabinet
        rt_cabinet.ensure_session()

    def ensure_receipt(self, conn, order):
        """Чек передоплати: сайт і EVA — один безпечний шлях (order_router._ensure_site_prepaid_receipt: свіжий стан БД, атомарний claim, невідомий результат Checkbox → другого чека автоматично НЕ буде)."""
        from order_router import _ensure_site_prepaid_receipt
        return _ensure_site_prepaid_receipt(conn, order, include_eva=True, include_prom=True)      # include_prom діє лише для platform=prom (22.11.2026); сайт/EVA — як було

    def eva_precheck(self, conn, order):
        """True = можна оформлювати. EVA-замовлення, скасоване покупцем ДО нашої дії, не оформлюємо (як у order_router для Toysi-потоку; позначає status eva_cancelled_before_forward + Telegram)."""
        from order_router import _check_eva_not_cancelled
        return bool(_check_eva_not_cancelled(conn, order))

    def eva_accept(self, order):
        """1 → 11 «Підтверджене продавцем» (best-effort; якщо вже 11 — помилка ігнорується викликачем)."""
        import eva_orders_client
        eva_orders_client.update_order_status(order["order_id"], status=eva_orders_client.EVA_STATUS_CONFIRMED_BY_SELLER)

    def eva_accept_and_push_ttn(self, conn, order, ttn):
        """EVA-потік: 1 → 11 «Підтверджене продавцем» → 12 з tracking_number (наша ТТН). 11 — best-effort (якщо вже 11 — помилка ігнорується), 12 і прапорець eva_ttn_pushed_at — як у трекера (ідемпотентно)."""
        import eva_orders_client
        import order_status_tracker as ost
        if order.get("eva_ttn_pushed_at"):
            return True
        try:
            eva_orders_client.update_order_status(order["order_id"], status=eva_orders_client.EVA_STATUS_CONFIRMED_BY_SELLER)
        except Exception as e:  # noqa: BLE001
            print(f"[rt_runner] {order['internal_order_id']}: EVA 11 не виставлено ({type(e).__name__}) — пробуємо 12 одразу", file=sys.stderr)
        ost._maybe_push_ttn_to_eva(conn, order, ttn)
        row = conn.execute("SELECT eva_ttn_pushed_at FROM orders WHERE internal_order_id = ?", (order["internal_order_id"],)).fetchone()
        return bool(row and row[0])

    def prom_live_status(self, order):
        """Живий статус замовлення на Prom (orders_watcher.check_prom_order_status, GET /orders/list з вікном від доби до створення — те саме, що order_router перед форвардом). None = невідомо (нема ключа/мережа/не знайдено): викликач НЕ виконує дію (fail-closed, Б2)."""
        from order_router import _prom_date_from
        from orders_watcher import check_prom_order_status
        try:
            return check_prom_order_status(order["order_id"], date_from=_prom_date_from(order))
        except Exception:  # noqa: BLE001
            return None

    def prom_mark_cancelled(self, conn, order):
        """Покупець скасував ДО оформлення: status=prom_cancelled_before_forward (той самий маркер, що ставить order_router) — замовлення виходить із черги RT."""
        import orders_db
        orders_db.update_delivery_status(conn, order["internal_order_id"], status="prom_cancelled_before_forward")

    def prom_accept(self, order):
        """Prom: «Прийнято» (status=received) — той самий виклик, що order_router._update_marketplace_status для Toysi-замовлень (orders_watcher.update_prom_order_status)."""
        from orders_watcher import update_prom_order_status
        update_prom_order_status(order["order_id"])

    def prom_accept_and_push_ttn(self, conn, order, ttn, accept=True):
        """Prom-потік: «Прийнято» (received, best-effort, лише accept=True) → ЕН нашої ТТН у Prom через order_status_tracker._maybe_push_ttn_to_prom (POST /delivery/save_declaration_id; ідемпотентно за prom_ttn_pushed_at; Prom сам відповідає «ЕН уже додано» як успіх).
        Це той самий код, що передає ЕН для Toysi-замовлень Prom — нового API-виклику нема. True — ЕН у Prom (прапорець prom_ttn_pushed_at стоїть)."""
        import order_status_tracker as ost
        if order.get("prom_ttn_pushed_at"):
            return True
        if accept:
            try:
                self.prom_accept(order)
            except Exception as e:  # noqa: BLE001
                print(f"[rt_runner] {order['internal_order_id']}: Prom «Прийнято» не виставлено ({type(e).__name__}) — пробуємо ЕН одразу", file=sys.stderr)
        ost._maybe_push_ttn_to_prom(conn, order, ttn)
        conn.commit()
        row = conn.execute("SELECT prom_ttn_pushed_at FROM orders WHERE internal_order_id = ?", (order["internal_order_id"],)).fetchone()
        return bool(row and row[0])

    def prom_delivered_push(self, conn, order):
        """Prom «delivered» — order_status_tracker._maybe_push_delivered_to_prom (перевіряє НП ще раз, POST /orders/set_status; ідемпотентно за prom_delivered_pushed_at; збій лише логується)."""
        import order_status_tracker as ost
        ost._maybe_push_delivered_to_prom(conn, order, order.get("toysi_ttn"))
        conn.commit()

    def eva_cancelled_live(self, order):
        """True, якщо замовлення на сторінці EVA вже скасоване (9/10). Помилка/невідомо → False (не вигадуємо)."""
        import eva_orders_client
        try:
            live = eva_orders_client.get_order(order["order_id"])
        except Exception:  # noqa: BLE001
            return False
        try:
            return int((live or {}).get("status")) in (9, 10)
        except (TypeError, ValueError):
            return False

    def create_ttn(self, ttn_order):
        import np_ttn
        return np_ttn.create_ttn(np_ttn.with_supplier_dims(ttn_order), apply=True)

    def delete_ttn(self, ref):
        import np_ttn
        return np_ttn.delete_ttn(ref, apply=True)       # ворота NP_TTN_APPLY=1 всередині; False = брама закрита

    def save_marking(self, ref, path):
        import np_ttn
        data = np_ttn.fetch_marking_pdf(ref)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)

    def rt_order(self, items, ttn, pdf_path, recipient=None):
        import rt_cabinet
        order = {"items": [{"vendor_code": i["vendor_code"], "qty": i["qty"], "cost": i["cost"]} for i in items], "ttn_number": ttn, "marking_pdf": pdf_path, **_recipient_fields(recipient)}
        try:
            return rt_cabinet.order_flow(order, submit=True, mode=_order_mode())
        except rt_cabinet.OrderError as e:
            # OrderError, що ВИЙШЛА з order_flow, означає відмову ДО кліку (валідація, ворота, сесія/автовхід): усі збої після кліку order_flow повертає всередині res. Раніше такий виняток лишав замовлення в rt_ordering назавжди.
            return {"submitted": False, "not_submitted_certain": True, "problems": [str(e)]}


def _settlement_step(deps) -> None:
    """Взаєморозрахунки RoyalToys (15.12.2026): не частіше за раз на 3 год читає таблицю нарахувань кабінету (ЛИШЕ ЧИТАННЯ) і дописує зміни в rt_settlement.jsonl
    (його публікує publish_kodv_ledger_private.sh бухгалтеру). Best-effort: збій НЕ валить цикл (rt_settlement.run_if_due не кидає виняток). У тестах із підміною deps — пропуск
    (мережі нема), якщо deps не має settlement_step. Вимкнути: RT_SETTLEMENT=0."""
    if os.environ.get("RT_SETTLEMENT") == "0":
        return
    try:
        if deps is not None:
            if hasattr(deps, "settlement_step"):
                deps.settlement_step()
            return
        import rt_settlement
        rt_settlement.run_if_due(alert=_alert)
    except Exception as e:  # noqa: BLE001
        print(f"[rt_runner] взаєморозрахунки RT: збій {type(e).__name__}", file=sys.stderr)


def run(apply: bool | None = None, deps=None, db_path=None) -> list:
    """Цикл раннера: замовлення в роботі (_run_pipeline) + повідомлення RoyalToys про повернення. notify_returns — ПОЗА ранніми виходами конвеєра (аудит #927): returned виключено з «замовлень у роботі», тож інакше ніколи не викликався б."""
    import orders_db
    if apply is None:
        apply = os.environ.get("RT_RUNNER_APPLY") == "1"
    reports = _run_pipeline(apply, deps, db_path)
    _settlement_step(deps)
    if os.environ.get("RT_RETURN_NOTICE") == "1":        # власник 20.10: «повернення поки не треба» — повідомлення про ТТН повернення вимкнено, брама в .env VPS (RT_RETURN_NOTICE=1 вмикає)
        try:
            with orders_db.get_connection(db_path) if db_path else orders_db.get_connection() as conn:
                for r in notify_returns(conn, deps or _Deps(), apply):
                    reports.append(r)
                    print("[rt_runner]", json.dumps(r, ensure_ascii=False, default=str))
        except Exception as e:  # noqa: BLE001
            print(f"[rt_runner] повідомлення про повернення: збій {type(e).__name__}", file=sys.stderr)
    return reports


RT_PAID_STATUS_RE = re.compile(r"^(?:Очікує відправки|Передано на комплектацію)", re.I)      # статуси кабінету RT ПІСЛЯ оплати (RT_STATUS_LABELS у rt_cabinet.py)


def refresh_cabinet_statuses(conn, d, orders: list) -> int:
    """Читає статус замовлень RoyalToys з кабінету (read-only, ОДНЕ завантаження списку на цикл) для замовлень у стані rt_ordered і зберігає в БД: з нього бот пише клієнту «зібране, очікує передачі перевізнику». Збій читання (сесія/мережа) — не алерт і не зупинка: клієнт просто бачить попередній текст. «Відмінено/Видалено» у кабінеті (стан rt_ordered) — 🟠 алерт (раніше ми цього не бачили: трекінг НП мовчить, поки посилки нема). Повертає кількість змінених статусів."""
    import re as _re
    import orders_db
    import rt_cabinet
    active = [o for o in orders if o.get("rt_state") == "rt_ordered" and _re.fullmatch(r"RT\d{6,}", str(o.get("rt_order_ref") or ""))]
    if not active or not hasattr(d, "cabinet_statuses"):
        return 0
    try:
        got = d.cabinet_statuses([o["rt_order_ref"] for o in active])
    except Exception as e:  # noqa: BLE001
        print(f"[rt_runner] статус з кабінету RT не прочитано ({type(e).__name__}) — повтор наступного циклу", file=sys.stderr)
        return 0
    changed = 0
    for o in active:
        st = (got or {}).get(o["rt_order_ref"])
        if st is None:
            print(f"[rt_runner] {o['internal_order_id']}: {o['rt_order_ref']} не знайдено/невідомий статус у першій сторінці списку кабінету — лишаємо попереднє значення", file=sys.stderr)
            continue                                   # не знайдено/невідомий підпис — лишаємо попереднє значення, не стираємо
        if orders_db.set_rt_cabinet_status(conn, o["internal_order_id"], st):
            changed += 1
        if not o.get("toysi_ttn") and not o.get("rt_confirmed_at") and RT_PAID_STATUS_RE.match(st or ""):
            # віддалений склад (по ТТН RT): статус «Очікує відправки…/Передано на комплектацію…» = RT прийняв оплату з балансу (живий кабінет 23.12.2026: після «З балансу» «Новий» → «Очікує відправки (Віддалений склад)»);
            # «Доступно» одразу після оформлення може не мінятись, тому paid_verified бував False — доводимо оплату за статусом
            orders_db.mark_rt_confirmed(conn, o["internal_order_id"])
            if str(o.get("rt_error") or "").startswith("оплата «З балансу» не підтверджена"):
                orders_db.set_rt_state(conn, o["internal_order_id"], None, rt_error=None)
        if rt_cabinet.RT_STATUS_CANCELLED_RE.search(st):
            _alert(o["internal_order_id"], "rt_cancelled_live", f"замовлення RoyalToys {o.get('rt_order_ref')} має в кабінеті статус «{st}» (ТТН {o.get('toysi_ttn')}) — потрібне рішення: клієнт, повернення коштів, ТТН")
    conn.commit()
    return changed


PROM_DELIVERED_RETRY_DAYS = 3


def _prom_delivered_retry(conn, d) -> int:
    """Prom (22.11.2026): доставлене rt-замовлення виходить із черги конвеєра, тож якщо «delivered» у Prom не передалось у момент переходу — допередаємо тут (останні PROM_DELIVERED_RETRY_DAYS днів; ідемпотентно за prom_delivered_pushed_at). Повертає кількість спроб."""
    import orders_db
    from datetime import datetime, timedelta
    if not hasattr(d, "prom_delivered_push"):
        return 0
    since = (datetime.now() - timedelta(days=PROM_DELIVERED_RETRY_DAYS)).isoformat(timespec="seconds")
    n = 0
    for o in orders_db.get_rt_prom_delivered_unpushed(conn, since):
        try:
            d.prom_delivered_push(conn, o)
            n += 1
        except Exception as e:  # noqa: BLE001
            print(f"[rt_runner] {o.get('internal_order_id')}: «delivered» у Prom не передано ({type(e).__name__}) — ретрай наступного циклу", file=sys.stderr)
    return n


def _run_pipeline(apply: bool, deps=None, db_path=None, mixed_deps=None) -> list:
    import orders_db
    import eva_mixed_auto
    since = _since()
    reports = []
    with orders_db.get_connection(db_path) if db_path else orders_db.get_connection() as conn:
        # 15.12.2026: змішані EVA-замовлення (Toysi+rt) — автоматично через eva_mixed_auto (брама EVA_MIXED_AUTO=<дата>, лише в реальному режимі).
        # Робиться ДО будь-яких записів цього запуску (кроки відкривають власні з'єднання). Брама закрита → усе як раніше (eva_blocker «mixed» + алерт).
        _mixed_auto = bool(apply and eva_mixed_auto.gate_active())
        _mixed_handled = set()
        if _mixed_auto:
            import eva_mixed_split
            try:
                _mr = eva_mixed_auto.run_all(conn, mixed_deps or eva_mixed_split.LiveDeps(), db_path=db_path, alert=_alert)
                for _rep in _mr:
                    print("[rt_runner]", json.dumps(_rep, ensure_ascii=False, default=str))
                reports += _mr
                _mixed_handled = {_x.get("order") for _x in _mr}
            except Exception as e:  # noqa: BLE001 — збій автоматики не має гасити решту конвеєра RT
                print(f"[rt_runner] eva_mixed_auto збій: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)
                reports.append({"order": "eva_mixed_auto", "problems": [f"збій {type(e).__name__}"], "actions": []})
        elif apply and eva_mixed_auto.gate_since() == "INVALID":
            _alert("eva_mixed_gate", "mixed_gate_invalid", f"{eva_mixed_auto.GATE_ENV} задано некоректно (потрібна ISO-дата без часової зони, напр. 2026-12-15T08:00) — автоматика змішаних EVA-замовлень вимкнена")
        if apply and cancel_react_enabled():      # 24.12.2026: покупець скасував ЗМІШАНЕ EVA-замовлення після оформлення RT-частини → видалити непередану ТТН + попросити менеджера RT скасувати/повернути суму (eva_mixed_cancel_react)
            try:
                import eva_mixed_cancel_react
                for _rep in eva_mixed_cancel_react.run_all(conn, deps or _Deps(), alert=_alert):
                    print("[rt_runner] mixed_cancel", json.dumps(_rep, ensure_ascii=False, default=str))
            except Exception as e:  # noqa: BLE001 — збій реакції не має гасити решту конвеєра
                print(f"[rt_runner] eva_mixed_cancel_react збій: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)
        prom_on = orders_db.rt_prom_auto_enabled()          # брама RT_PROM_ORDERS_AUTO (за замовчуванням ВИМКНЕНО → Prom у конвеєр не потрапляє, виклики нижче бітово як раніше)
        pending = orders_db.get_rt_orders_pending(conn, include_prom=True) if prom_on else orders_db.get_rt_orders_pending(conn)
        _cod = orders_db.get_rt_cod_orders(conn, include_prom=True) if prom_on else orders_db.get_rt_cod_orders(conn)
        # PROM (аудит #2013 Б1/Б3): СТАРТ нових Prom-замовлень лише з дійсною датою вмикання (RT_PROM_ORDERS_AUTO=<ISO>) і лише створених НЕ раніше неї; Prom-рядки в польоті (rt_state NOT NULL) беремо ЗАВЖДИ — завершення кроків/трекінг/ЕН/delivered
        prom_since = orders_db.rt_prom_auto_since() if prom_on else None
        _prom_ok_start = lambda o: o.get("platform") != "prom" or bool(o.get("rt_state")) or (prom_since not in (None, "INVALID") and str(o.get("created_at") or "") >= prom_since)
        _prom_held = [o for o in pending if o.get("platform") == "prom" and not o.get("rt_state")]
        pending = [o for o in pending if _prom_ok_start(o)]
        if _mixed_auto:      # змішані EVA, які оркестратор ЦЬОГО запуску реально обробив (handled), звичайний шлях не бере (нема дубля «mixed»-блокера).
            pending = [o for o in pending if not (o.get("rt_state") is None and o["internal_order_id"] in _mixed_handled)]      # Решта (не eligible, понад ліміт слотів…) лишається в старому шляху: блокер «mixed» + алерт — тихого дропу нема (аудит #2806 Б1/Б2)
        _cod = [o for o in _cod if _prom_ok_start(o)]
        if prom_since not in (None, "INVALID"):
            from datetime import datetime, timedelta
            if datetime.fromisoformat(prom_since) > datetime.now() + timedelta(minutes=1):
                _alert("prom_gate", "prom_future", f"RT_PROM_ORDERS_AUTO={prom_since} у МАЙБУТНЬОМУ (зараз {datetime.now().isoformat(timespec='minutes')}, час VPS) — нові Prom-замовлення поки не обробляються (і до цього моменту сповіщення кажуть «виконати ВРУЧНУ»). Ставте дату «зараз» у часовому поясі VPS")
        if prom_since == "INVALID" and _prom_held:
            _alert("prom_gate", "prom_no_date", "RT_PROM_ORDERS_AUTO увімкнено БЕЗ дати — Prom-замовлення НЕ обробляються. Вкажіть дату/час вмикання у форматі ISO (формат YYYY-MM-DDTHH:MM — дата/час «зараз» за часом VPS, НЕ майбутня): обробляться лише створені не раніше неї (старі виконані вручну)")
        for _o in _cod:            # товари RoyalToys + накладений платіж: конвеєр їх не бере (лише передоплата) — не мовчимо
            _alert(_o["internal_order_id"], "rt_cod", f"замовлення з товарами RoyalToys і НАКЛАДЕНИМ платежем ({_o.get('platform')}) — конвеєр RT їх не оформлює (лише передоплата, рішення власника 19.10): потрібне ручне рішення (скасувати/узгодити з покупцем)")
        if since == "INVALID":
            print("[rt_runner] RT_RUNNER_SINCE не розібрано як ISO-дата — реальний режим закритий", file=sys.stderr)
        if since and since != "INVALID":
            pending = [o for o in pending if str(o.get("created_at") or "") >= since or o.get("rt_state")]      # старіші без стану — виконані вручну
        elif apply:
            print("[rt_runner] apply без дійсного RT_RUNNER_SINCE: нові кроки не беремо (трекінг посилок у дорозі триває)", file=sys.stderr)
            midway = [o for o in pending if o.get("rt_state") in ("ttn_created", "marking_ready")]
            for o in midway:                   # ланцюг посередині, а SINCE зник/зіпсований — не мовчимо
                _alert(o["internal_order_id"], "since_mid", f"RT_RUNNER_SINCE не задано або не ISO-дата — замовлення зупинено на стані {o.get('rt_state')} (ТТН {o.get('toysi_ttn')})", cooldown=24 * 60 * 60)
            dropped = [o for o in pending if o.get("rt_state") is None and o.get("platform") != "prom"]      # Prom має власну дату (RT_PROM_ORDERS_AUTO) і чека поза process_order не отримує
            pending = [o for o in pending if o.get("rt_state") in ("rt_ordered", "shipped") or o.get("rt_state") in STUCK]
            dd = deps or _Deps()
            for o in dropped:                  # нові замовлення без дійсного SINCE: чек (бухгалтер) і сигнал ВСЕ ОДНО — вони не повинні мовчки зависнути
                try:
                    ok_r = False if platform_blocker(conn, dd, o) else _receipt_step(conn, dd, o, apply)
                except Exception as e:  # noqa: BLE001
                    ok_r = False
                    print(f"[rt_runner] {o['internal_order_id']}: чек збій {type(e).__name__}", file=sys.stderr)
                _alert(o["internal_order_id"], "since", "RT_RUNNER_SINCE не задано або не ISO-дата — оплачене замовлення RoyalToys не обробляється" + ("" if ok_r else " (чек НЕ видано!)"), cooldown=24 * 60 * 60)
        if apply:
            _prom_delivered_retry(conn, deps or _Deps())      # Prom-рядки з rt_state існують лише якщо конвеєр їх уже брав (Б3: брама гейтить лише СТАРТ), тож без брами запит порожній
        if not pending:
            print("[rt_runner] немає замовлень RoyalToys у роботі")
            return reports
        try:
            supplier = load_supplier()
        except RunnerError as e:
            print(f"[rt_runner] {e}", file=sys.stderr)
            return reports + [{"problems": [str(e)]}]
        # відстеження посилок і «застряглі» — без ліміту (дешево); нові кроки — не більше MAX_ORDERS_PER_RUN, найдавніше пробовані першими (збої не заступають нові замовлення)
        light = [o for o in pending if o.get("rt_state") not in ACTION_STATES]
        action_all = sorted([o for o in pending if o.get("rt_state") in ACTION_STATES], key=lambda o: (o.get("rt_updated_at") or "", o.get("created_at") or ""))
        action, rest = action_all[:MAX_ORDERS_PER_RUN], action_all[MAX_ORDERS_PER_RUN:]
        d = deps or _Deps()
        if apply:
            refresh_cabinet_statuses(conn, d, pending)
        for order in rest:                       # поза лімітом кроків — але чек (бухгалтер) і сигнал «чекає» отримують ВСІ нові замовлення
            if order.get("rt_state") is None:
                try:
                    ok_r = False if platform_blocker(conn, d, order) else _receipt_step(conn, d, order, apply)
                except Exception as e:  # noqa: BLE001
                    ok_r = False
                    print(f"[rt_runner] {order['internal_order_id']}: чек збій {type(e).__name__}", file=sys.stderr)
                if not apply:
                    _alert(order["internal_order_id"], "waiting", "оплачене замовлення RoyalToys чекає ручної обробки" + ("" if ok_r else " (чек НЕ видано!)") + " — конвеєр у dry-run", cooldown=24 * 60 * 60)
        for order in light + action:
            rep = process_order(conn, order, supplier, apply, d)
            reports.append(rep)
            print("[rt_runner]", json.dumps(rep, ensure_ascii=False, default=str))
    return reports


if __name__ == "__main__":
    try:
        from dotenv import load_dotenv
        load_dotenv(HERE / ".env")      # ворота RT_RUNNER_APPLY/NP_TTN_APPLY/RT_ORDER_SUBMIT та ключі НП — з .env (явний шлях)
    except ImportError:
        pass
    from orders_db import init_db
    init_db()
    out = run()
    # dry-run: «проблеми» — очікування ручної обробки (алерт уже надіслано), юніт не має падати кожні 15 хв; у реальному режимі код 1 = збій
    sys.exit(0 if (os.environ.get("RT_RUNNER_APPLY") != "1" or all(not r.get("problems") for r in out)) else 1)
