"""Контроль зворотних посилок НП після відмови (13.12.2026, запит власника: «хтось контролює доведення
кожної посилки до адресата чи повернення до постачальника?»). Ми дропшип: товар фізично їде
постачальнику, ми його не торкаємось — тож контролюємо ДОКУМЕНТ: відмова → зворотна ТТН існує →
вона «отримана».

Прогалина, яку закриває модуль: order_status_tracker перестає опитувати замовлення, щойно воно стало
`returned` (get_active_toysi_orders виключає returned), тому після першого алерту про відмову НІЩО не
дивилось, чи НП створила зворотну ТТН і чи вона доїхала; номер зворотної ТТН у БД не зберігався
(np_return_ttn порожнє в усіх 8 відмов станом на 13.12).

Що робить (кожен цикл order-status-tracker, лише читання НП + запис у orders.db):
  1. кандидати: delivery_status='returned', є ТТН НП, зворотне ще не «отримано» (np_return_received_at пусте);
  2. TrackingDocument за ТТН відправлення → номер зворотної ТТН (LastCreatedOnTheBasisNumber, тип повернення)
     → зберігаємо в np_return_ttn (НЕ чіпаючи np_return_created_at — ту мітку ставить лише автоповернення);
  3. TrackingDocument за зворотною ТТН: статус 9 «отримано» → np_return_received_at (замовлення закрите);
  4. алерт (send_telegram_message; при TELEGRAM_ORDERS_ONLY=1 це лише журнал VPS → health_check.check_np_return_alerts піднімає до 🟠) РАЗ на тип проблеми (np_return_alert_kind): (а) зворотного документа нема понад
     NO_RETURN_DOC_ALERT_DAYS діб від першого бачення; (б) зворотна ТТН є, але не отримана понад
     RETURN_NOT_RECEIVED_ALERT_DAYS діб. Не вдалось надіслати → мітку не ставимо (повтор наступного циклу).
Невідомий стан (НП не віддала ТТН або віддала код 3 «Номер не знайдено»: ретенція ~3 міс, збій API) НЕ є проблемою: нічого не алертимо й не закриваємо.
"""
import sys
from datetime import datetime, timedelta

NO_RETURN_DOC_ALERT_DAYS = 2
RETURN_NOT_RECEIVED_ALERT_DAYS = 7
LOOKBACK_DAYS = 90
RECEIVED_CODES = ("9", "11")           # обидва — «Відправлення отримано…» (11 — з грошовим переказом)
UNKNOWN_CODES = ("3", "")              # 3 «Номер не знайдено» (НП віддає запис, а не порожню відповідь) — стан НЕВІДОМИЙ, не проблема


def _days(since_iso: str, now: datetime) -> float:
    return (now - datetime.fromisoformat(since_iso)).total_seconds() / 86400


def run(conn, notify, now: datetime = None, tracking=None) -> dict:
    """notify(text)->bool. tracking(list_of_ttn)->{ttn: info} (за замовчуванням nova_poshta.get_tracking_batch)."""
    if tracking is None:
        import nova_poshta
        tracking = nova_poshta.get_tracking_batch
    now = now or datetime.now()
    cutoff = (now - timedelta(days=LOOKBACK_DAYS)).isoformat(timespec="seconds")
    stat = {"candidates": 0, "doc_saved": 0, "received": 0, "alerts": 0, "unknown": 0}
    rows = conn.execute(
        """SELECT internal_order_id, platform, toysi_ttn, np_return_ttn, np_return_first_seen_at, np_return_alert_kind
           FROM orders
           WHERE (delivery_status = 'returned'
                  OR (delivery_status = 'cancelled' AND np_return_created_at IS NOT NULL))     -- 24.12.2026: скасоване покупцем з автоповерненням НП (EVA 8-087390867) теж доводимо до «отримано»
             AND toysi_ttn IS NOT NULL AND toysi_ttn != ''
             AND np_return_received_at IS NULL
             AND COALESCE(carrier, 'nova_poshta') = 'nova_poshta'
             AND created_at >= ?""", (cutoff,)).fetchall()
    rows = [dict(r) for r in rows]
    stat["candidates"] = len(rows)
    if not rows:
        return stat
    try:
        orig = tracking([r["toysi_ttn"] for r in rows])
    except Exception as e:  # noqa: BLE001 — збій НП не ламає цикл трекера
        print(f"[np_returns_watch] НП недоступна: {type(e).__name__}", file=sys.stderr)
        return stat
    ret_of = {}
    for r in rows:
        x = orig.get(str(r["toysi_ttn"]))
        if not x or str(x.get("status_code") or "") in UNKNOWN_CODES:
            stat["unknown"] += 1
            continue
        if not r["np_return_first_seen_at"]:
            r["np_return_first_seen_at"] = now.isoformat(timespec="seconds")
            conn.execute("UPDATE orders SET np_return_first_seen_at = ? WHERE internal_order_id = ?", (r["np_return_first_seen_at"], r["internal_order_id"]))
        stored = str(r["np_return_ttn"] or "")
        stored_ttn = stored if stored.isdigit() else ""        # автоповернення зберігає НОМЕР ЗАЯВКИ (напр. «104-…», з дефісом) — це не ТТН і за ним трекінг порожній (24.12.2026)
        rt = x.get("return_ttn") or stored_ttn
        if x.get("return_ttn") and not stored_ttn:      # справжню ТТН-цифри мовчки не перезаписуємо; номер заявки (не цифри) замінюємо на ТТН
            conn.execute("UPDATE orders SET np_return_ttn = ? WHERE internal_order_id = ?", (x["return_ttn"], r["internal_order_id"]))
            stat["doc_saved"] += 1
        ret_of[r["internal_order_id"]] = rt
    conn.commit()          # не тримаємо write-lock БД під час мережевих викликів (НП, Telegram)
    rets = sorted({t for t in ret_of.values() if t})
    rinfo = {}
    if rets:
        try:
            rinfo = tracking(rets)
        except Exception as e:  # noqa: BLE001
            print(f"[np_returns_watch] НП недоступна (зворотні): {type(e).__name__}", file=sys.stderr)
    for r in rows:
        iid = r["internal_order_id"]
        if iid not in ret_of:
            continue
        rt = ret_of[iid]
        age = _days(r["np_return_first_seen_at"], now)
        if rt:
            ri = rinfo.get(str(rt))
            if ri is None or str(ri.get("status_code") or "") in UNKNOWN_CODES:
                stat["unknown"] += 1
                continue
            if str(ri.get("status_code")) in RECEIVED_CODES:
                conn.execute("UPDATE orders SET np_return_received_at = ? WHERE internal_order_id = ?", (now.isoformat(timespec="seconds"), iid))
                stat["received"] += 1
                continue
            if age >= RETURN_NOT_RECEIVED_ALERT_DAYS and r["np_return_alert_kind"] != "return_not_received":
                text = (f"⚠️ Повернення НП не доїхало: {iid} ({r['platform']}), відмова за ТТН {r['toysi_ttn']}, зворотна ТТН {rt} "
                        f"досі «{(ri.get('status') or '?')[:60]}» вже {int(age)} діб. Дропшип: товар має дійти до постачальника — перевірте посилку.")
                conn.commit()          # без відкритої write-транзакції під час Telegram/HTTP
                if notify(text):
                    conn.execute("UPDATE orders SET np_return_alert_kind = 'return_not_received' WHERE internal_order_id = ?", (iid,))
                    stat["alerts"] += 1
                    conn.commit()
        elif not r["np_return_ttn"] and age >= NO_RETURN_DOC_ALERT_DAYS and r["np_return_alert_kind"] != "no_return_doc":     # 24.12.2026: непорожній нецифровий np_return_ttn = номер заявки автоповернення (повернення СТВОРЕНО, ТТН НП ще виписує) — це не «відмова без документа» (аудит #2993)
            text = (f"⚠️ Відмова без зворотного документа: {iid} ({r['platform']}), ТТН {r['toysi_ttn']} — {int(age)} діб після відмови "
                    f"зворотної ТТН НП нема. Створіть повернення на постачальника (або перевірте заявку в кабінеті НП).")
            conn.commit()
            if notify(text):
                conn.execute("UPDATE orders SET np_return_alert_kind = 'no_return_doc' WHERE internal_order_id = ?", (iid,))
                stat["alerts"] += 1
                conn.commit()
    conn.commit()
    return stat
