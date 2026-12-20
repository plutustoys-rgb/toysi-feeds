#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ga4_mp_purchase.py - серверний GA4 purchase (Measurement Protocol) для передплачених замовлень сайту, які БРАУЗЕР не відзвітував (20.12.2026, SEO + власник «робіть»).

Навіщо: purchase з thanks.html залежить від повернення покупця на сайт. 13.12 і 18.12 оплачені замовлення дали у GA4 0 покупок. Тут сервер сам повідомляє GA4 про оплату.

Без подвійного обліку (жодного припущення про дедуплікацію на боці Google):
  - thanks.html отримав paid:true -> site_order_api ставить ga_browser_paid_at -> цей модуль для такого замовлення МОВЧИТЬ (purchase шле браузер);
  - сервер шле лише коли браузер не отримав paid:true. Щоб не випередити покупця, що саме повертається, діє пауза GRACE_MIN від ПЕРШОГО спостереження підтвердженої оплати конвеєром (ga_seen_confirmed_at).
  - transaction_id = довгий номер замовлення (той самий, що app.js шле з браузера); один раз на замовлення (ga_mp_sent_at), спроб не більше MAX_TRIES.

Що шлемо: client_id (+ session_id) з cookie _ga, збережені при оформленні в attribution (ga_cid/ga_sid), transaction_id, value (= site_charged_total через paid_purchase_payload, тобто реально списане), currency UAH,
items (item_id=toysi_code, item_name, price, quantity). Жодного ПІБ/телефону/email/адреси. Немає ga_cid (нема cookie _ga: відмова від аналітики/блокувальник) - не шлемо.
Не шлемо: тестове (sandbox_test), скасоване, утримане (hold), COD, змішаний кошик (дочірні замовлення; їхній purchase іде з браузера по батьківському номеру).

Секрет: GA4_MP_API_SECRET лише в .env на VPS (створює власник: GA4 -> Admin -> Data streams -> Measurement Protocol API secrets). Немає секрету - модуль нічого не робить. GA4_MP_MEASUREMENT_ID за замовчуванням G-WXC4TYX0VF.
Секрет і URL з ним у журнал/вивід НЕ друкуються.

Запуск: з order_pipeline (кожен цикл); `python ga4_mp_purchase.py --validate` - одноразова перевірка формату подій через debug-ендпоїнт Google (нічого не записує в GA4)."""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

MP_URL = "https://www.google-analytics.com/mp/collect"
MP_DEBUG_URL = "https://www.google-analytics.com/debug/mp/collect"
DEFAULT_MEASUREMENT_ID = "G-WXC4TYX0VF"
GRACE_MIN = 10          # пауза від першого спостереження підтвердженої оплати до відправки (щоб не випередити браузер, що повертається)
LOOKBACK_DAYS = 3       # старші замовлення не чіпаємо (GA4 приймає події не старші за ~72 год)
MAX_TRIES = 5
HTTP_TIMEOUT_S = 15
_CID_RE = re.compile(r"[0-9]{6,12}\.[0-9]{6,12}")
_SID_RE = re.compile(r"[0-9]{9,11}")


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except Exception:  # noqa: BLE001
        pass


def config() -> tuple:
    """(api_secret, measurement_id). Порожній секрет = вимкнено."""
    _load_env()
    return os.environ.get("GA4_MP_API_SECRET", "").strip(), (os.environ.get("GA4_MP_MEASUREMENT_ID", "").strip() or DEFAULT_MEASUREMENT_ID)


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def build_body(transaction_id: str, payload: dict, cid: str, sid: str = None) -> dict:
    """Тіло MP-запиту. payload = результат site_order_api.paid_purchase_payload (paid=True)."""
    params = {
        "transaction_id": transaction_id,
        "currency": payload.get("currency") or "UAH",
        "value": float(payload["value"]),
        "items": [{"item_id": str(i["id"]), "item_name": str(i.get("name") or ""), "price": float(i["price"]), "quantity": int(i.get("qty") or 1)} for i in payload["items"]],
        "engagement_time_msec": 1,      # без нього частина подій MP не потрапляє в звіти реального часу
    }
    if sid:
        params["session_id"] = str(sid)
    return {"client_id": cid, "events": [{"name": "purchase", "params": params}]}


def post(body: dict, secret: str, measurement_id: str, debug: bool = False, opener=None) -> tuple:
    """POST у GA4. Повертає (http_status, тіло_відповіді_str). URL із секретом нікуди не друкується."""
    url = f"{MP_DEBUG_URL if debug else MP_URL}?measurement_id={urllib.parse.quote(measurement_id)}&api_secret={urllib.parse.quote(secret)}"
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    with (opener or urllib.request.urlopen)(req, timeout=HTTP_TIMEOUT_S) as r:
        return r.status, r.read().decode("utf-8", errors="replace")


def _ga_ids(attribution_json) -> tuple:
    """(cid, sid) з attribution JSON замовлення; невалідне -> None."""
    try:
        a = json.loads(attribution_json) if attribution_json else {}
    except (TypeError, ValueError):
        return None, None
    if not isinstance(a, dict):
        return None, None
    cid, sid = str(a.get("ga_cid") or ""), str(a.get("ga_sid") or "")
    return (cid if _CID_RE.fullmatch(cid) else None), (sid if _SID_RE.fullmatch(sid) else None)


def sweep(conn, now: datetime = None, sender=None) -> dict:
    """Один прохід. Нічого не кидає назовні. sender(body, secret, mid) -> (status, text) - підміна для тестів. Повертає лічильники."""
    stat = {"seen": 0, "sent": 0, "failed": 0, "waiting": 0, "skipped": 0}
    secret, mid = config()
    if not secret:
        return stat
    now = now or _now()
    send = sender or (lambda body, s, m: post(body, s, m))
    import site_order_api
    from orders_db import get_order
    since = (now - timedelta(days=LOOKBACK_DAYS)).isoformat()
    rows = conn.execute(
        """SELECT internal_order_id, attribution, ga_seen_confirmed_at FROM orders
           WHERE platform = 'site' AND payment_method = 'prepaid' AND payment_confirmed = 1 AND site_group_id IS NULL
             AND ga_mp_sent_at IS NULL AND ga_browser_paid_at IS NULL AND COALESCE(ga_mp_tries, 0) < ? AND created_at >= ?
             AND attribution LIKE '%"ga_cid"%'""",
        (MAX_TRIES, since)).fetchall()
    for r in rows:
        iid = r["internal_order_id"]
        try:
            cid, sid = _ga_ids(r["attribution"])
            if not cid:
                stat["skipped"] += 1
                continue
            if not r["ga_seen_confirmed_at"]:
                conn.execute("UPDATE orders SET ga_seen_confirmed_at = ? WHERE internal_order_id = ? AND ga_seen_confirmed_at IS NULL", (now.isoformat(), iid))
                conn.commit()
                stat["waiting"] += 1
                continue
            if now - datetime.fromisoformat(r["ga_seen_confirmed_at"]) < timedelta(minutes=GRACE_MIN):
                stat["waiting"] += 1
                continue
            order = get_order(conn, iid)
            payload = site_order_api.paid_purchase_payload(order)
            if not payload.get("paid"):
                stat["skipped"] += 1
                continue
            fresh = conn.execute("SELECT ga_browser_paid_at, ga_mp_sent_at FROM orders WHERE internal_order_id = ?", (iid,)).fetchone()
            if fresh and (fresh["ga_browser_paid_at"] or fresh["ga_mp_sent_at"]):
                stat["skipped"] += 1
                continue
            # спроба рахується ДО відправки: збій посеред шляху не дасть нескінченних повторів
            conn.execute("UPDATE orders SET ga_mp_tries = COALESCE(ga_mp_tries, 0) + 1 WHERE internal_order_id = ?", (iid,))
            conn.commit()
            status, _text = send(build_body(iid[len("site_"):], payload, cid, sid), secret, mid)
            if 200 <= int(status) < 300:
                conn.execute("UPDATE orders SET ga_mp_sent_at = ? WHERE internal_order_id = ? AND ga_mp_sent_at IS NULL", (now.isoformat(), iid))
                conn.commit()
                stat["sent"] += 1
                print(f"[ga4_mp] purchase відправлено: {iid[len('site_'):]}")
            else:
                stat["failed"] += 1
                print(f"[ga4_mp] {iid[len('site_'):]}: HTTP {status}", file=sys.stderr)
        except urllib.error.HTTPError as e:
            stat["failed"] += 1
            print(f"[ga4_mp] {iid[len('site_'):]}: HTTP {e.code}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            stat["failed"] += 1
            print(f"[ga4_mp] {iid[len('site_'):]}: {type(e).__name__}", file=sys.stderr)
    return stat


def run_once() -> dict:
    """Точка входу для order_pipeline. Нічого не кидає назовні."""
    try:
        from orders_db import get_connection, init_db
        init_db()
        with get_connection() as conn:
            return sweep(conn)
    except Exception as e:  # noqa: BLE001
        print(f"[ga4_mp] збій проходу: {type(e).__name__}", file=sys.stderr)
        return {}


def validate() -> int:
    """Одноразова перевірка формату події через debug-ендпоїнт (нічого не записує в GA4). Друкує validationMessages; секрет не друкує."""
    secret, mid = config()
    if not secret:
        print("GA4_MP_API_SECRET не задано в .env - перевіряти нічим.")
        return 2
    payload = {"paid": True, "currency": "UAH", "value": 100.0, "items": [{"id": "000000", "name": "validation", "price": 100.0, "qty": 1}]}
    body = build_body("PT-00000000-000000-aaaaaa", payload, "1000000000.1000000000", "1700000000")
    try:
        status, text = post(body, secret, mid, debug=True)
    except Exception as e:  # noqa: BLE001
        print(f"HTTP-збій: {type(e).__name__}")
        return 1
    try:
        msgs = json.loads(text).get("validationMessages", [])
    except ValueError:
        msgs = [text[:300]]
    print(f"HTTP {status}; validationMessages: {json.dumps(msgs, ensure_ascii=False)}")
    return 0 if status == 200 and not msgs else 1


if __name__ == "__main__":
    if "--validate" in sys.argv:
        sys.exit(validate())
    run_once()
