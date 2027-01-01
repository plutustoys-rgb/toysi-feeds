# -*- coding: utf-8 -*-
"""eva_refund_receipts.py — чек ПОВЕРНЕННЯ (RETURN) для EVA-передоплати, скасованої без зарахування грошей
(рішення головного бухгалтера 01.01.2027, варіант A: чек продажу лишається в момент розрахунку, ризик
скасування до списання компенсує RETURN).

ЧОМУ НЕ СИГНАЛ EVA: payment.status у EVA лишається «authorized» навіть у отриманих замовленнях, а наші ключі
LiqPay платежів EVA не бачать. Тому «грошей нема» визначається з виписок ФОП (номер замовлення в описі
зарахування LiqPay). ЗАМІР 01.01.2027: 92 зарахування EVA надходили через 0–3 доби від створення замовлення
(максимум 3) — звідси CREDIT_MAX_DAYS.

ДЕ ПРАЦЮЄ: ноутбук (виписки лежать тут). Стан замовлень, живий статус EVA і трекінг НП — ЧИТАЛЬНИМ запитом
на VPS через ssh (orders.db mode=ro, нічого не пише). Чек створює kodv_return_receipt.run (перевірка дубля,
замок на серіал, одна позиція й одна оплата).

RETURN створюється ЛИШЕ коли ВСЕ виконано (інакше — людині або чекаємо):
  1. чек продажу є, RETURN до нього в Checkbox ще нема;
  2. EVA: status 9 (скасовано покупцем) і payment.status = failed;
  3. посилка точно НЕ їде покупцю: або НП показує відмову/повернення (nova_poshta.is_refusal), або ТТН нема й
     замовлення нікому не передавалось. «У дорозі»/«на відділенні» — чекаємо (передоплачену посилку покупець
     забере й після скасування); ТТН видалена чи не знайдена, передане постачальнику без ТТН — людині;
  4. у виписках нема зарахування з номером замовлення й номер ніде в них не згаданий;
  5. денні виписки є за кожну добу від створення до max(створення+3, дата скасування)+1.

ГРОШІ НЕ РУХАЄ — лише фіскалізує. Без EVA_REFUND_AUTO=1 у .env — пробний режим: чек не створюється,
кандидати йдуть у звіт і реєстр відкритих кандидатів. Вмикання — лише зі слова власника (дано 01.01.2027).

ДАТА ЧЕКА — день, коли прогін уперше може підтвердити, що грошей не було (виписки покривають строк
зарахування), тобто може бути пізнішою за день скасування; заднім числом чек не видається.

ВИНЯТКИ (OWNER_NO_RETURN): рішення власника 01.01.2027 — чек повернення по них не видається.

ЗАПУСК: python eva_refund_receipts.py
"""
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta

import checkbox_client as cb
import checkbox_registry_sync as cs
import kandydaty_registry
import kodv_return_receipt as krr
import orders_admin
import privat_statement_kandydaty as ps

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

CREDIT_MAX_DAYS = 3        # виміряний максимум «створення → зарахування» (див. докстрінг)
DUP_WINDOW_DAYS = 88      # _fetch_window бачить 89 діб: старіший RETURN можна не помітити
_SUPPLIER_FIELDS = ("forwarded_to_toysi_at", "rt_state", "rt_order_ref", "kv_state", "kv_order_number")
MARKER = "@@EVAREF@@"
REPORT_NAME = "_eva_povernennya.md"
OPEN_VERDICTS = ("create", "human", "failed", "wait")
EVA_CANCELLED_BY_BUYER = 9
OWNER_NO_RETURN = frozenset({"eva_8-086939067", "eva_8-087390867"})      # чеки №333 і №349: власник 01.01.2027 — без RETURN
_DAILY_RE = re.compile(r"(\d{4}-\d{2}-\d{2})_privat_vypiska\.pdf$", re.I)

# Лише ASCII: кирилиця через stdin ssh ламається. Читає orders.db у mode=ro, EVA та НП — лише GET.
REMOTE_SCRIPT = r'''
import json, sqlite3, time
import eva_orders_client, nova_poshta
c = sqlite3.connect("file:orders.db?mode=ro", uri=True)
c.row_factory = sqlite3.Row
rows = c.execute("select internal_order_id, order_id, items, created_at, cancelled_at, delivered_at, delivery_status, forwarded_to_toysi_at, toysi_ttn, checkbox_receipt_id, "
                 "rt_state, rt_order_ref, kv_state, kv_order_number "
                 "from orders where platform = 'eva' and payment_method = 'prepaid' and coalesce(checkbox_receipt_id, '') != '' and coalesce(refund_receipt_id, '') = '' "
                 "and coalesce(delivery_status, '') != 'delivered' order by created_at").fetchall()
out, errors = [], 0
for r in rows:
    d = dict(r)
    try:
        live = eva_orders_client.get_order(d["order_id"]) or {}
    except Exception:
        errors += 1
        continue
    time.sleep(0.2)
    d["eva_status"] = live.get("status")
    if d["eva_status"] != 9:
        continue
    d["eva_payment"] = str((live.get("payment") or {}).get("status") or "")
    ttn = str(d.get("toysi_ttn") or "").strip()
    d["np_delivered"] = None
    d["np_refusal"] = False
    d["np_code"] = ""
    if ttn:
        try:
            t = nova_poshta.get_tracking_status(ttn)
            if t:
                d["np_delivered"] = bool(t["delivered"])
                d["np_refusal"] = bool(nova_poshta.is_refusal(t))
                d["np_code"] = str(t.get("status_code") or "")
        except Exception:
            errors += 1
    out.append(d)
print("@@EVAREF@@" + json.dumps({"orders": out, "errors": errors}))
'''


def _log(msg: str) -> None:
    print(f"[EvaRefund] {msg}", flush=True)


def _notify(msg: str) -> None:
    if os.environ.get("AUDIT_NO_TELEGRAM") == "1":
        return
    try:
        from telegram_notify import send_telegram_message
        send_telegram_message(msg)
    except Exception as e:  # noqa: BLE001
        print(f"[EvaRefund] алерт не надіслано: {type(e).__name__}", file=sys.stderr)


def enabled() -> bool:
    return os.environ.get("EVA_REFUND_AUTO", "").strip() == "1"


def fetch_orders(runner=None) -> dict:
    """Читальний запит на VPS. Повертає {"orders": [...], "errors": N}; кидає RuntimeError, якщо читання не вдалось."""
    cmd = ["ssh", "-i", orders_admin.SSH_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15",
           orders_admin.SSH_HOST, "cd /opt/plutustoys && venv/bin/python3 -"]
    r = (runner or subprocess.run)(cmd, input=REMOTE_SCRIPT.encode("ascii"), capture_output=True, timeout=600, **orders_admin._NOWIN)
    if r.returncode != 0:
        raise RuntimeError(f"ssh код {r.returncode}: {(r.stderr or b'').decode('utf-8', 'replace').strip()[-200:]}")
    for line in (r.stdout or b"").decode("utf-8", "replace").splitlines():
        if line.startswith(MARKER):
            return json.loads(line[len(MARKER):])
    raise RuntimeError("відповідь VPS без даних")


def _day(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def load_statements(since: date, files=None, extract=None, text=None) -> dict:
    """Виписки, починаючи з дати `since`: дні денних виписок, зарахування LiqPay за номерами замовлень і суцільний
    текст. Будь-який непрочитаний файл → виняток (відсутність зарахування у неповному наборі нічого не доводить)."""
    files = ps._all_statements() if files is None else files
    extract = extract or (lambda f: ps.parse_transactions(ps.extract_table(f)))
    text = text or _pdf_text
    days, credits, texts = set(), {}, []
    for f in files:
        m = _DAILY_RE.search(str(f))
        if not m or date.fromisoformat(m.group(1)) < since:
            continue
        for t in extract(f):
            soid = ps._soid(t.get("purpose"))
            if soid and float(t.get("amount") or 0) > 0:
                credits.setdefault(soid, []).append((t.get("date"), t.get("amount")))
        texts.append(text(f))
        days.add(date.fromisoformat(m.group(1)))
    return {"days": days, "credits": credits, "text": "\n".join(texts)}


def _pdf_text(path: str) -> str:
    import io
    from pathlib import Path
    import pdfplumber
    raw = Path(path).read_bytes()
    with pdfplumber.open(io.BytesIO(raw[raw.find(b"%PDF-"):])) as pdf:       # CAdES-обгортка перед %PDF- (див. privat_statement_kandydaty)
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


def money_seen(order_id: str, st: dict) -> bool:
    """Зарахування з номером замовлення АБО будь-яка згадка його цифр у виписках (розкладка PDF рве «8-» і номер)."""
    if order_id in st["credits"]:
        return True
    digits = order_id.split("-")[-1]
    return bool(re.search(rf"(?<!\d){digits}(?!\d)", st["text"]))


def covered(order: dict, days: set) -> bool:
    created = _day(order.get("created_at"))
    if not created:
        return False
    until = max(created + timedelta(days=CREDIT_MAX_DAYS), _day(order.get("cancelled_at")) or created) + timedelta(days=1)
    return all(created + timedelta(days=i) in days for i in range(1, (until - created).days + 1))


def decide(order: dict, st: dict, today: date | None = None) -> tuple:
    """Чиста функція: ('create'|'human'|'wait'|'received', пояснення) для замовлення без RETURN."""
    if str(order.get("delivery_status") or "") == "delivered" or order.get("delivered_at") or order.get("np_delivered") is True:
        return "received", "покупець отримав посилку — гроші могли прийти не через виписку ФОП, чек повернення не створюється"
    if order.get("eva_status") != EVA_CANCELLED_BY_BUYER:
        return "wait", "EVA не показує «скасовано покупцем»"
    if order.get("eva_payment") != "failed":
        return "human", f"оплата в EVA «{order.get('eva_payment')}», а не failed"
    if money_seen(str(order.get("order_id")), st):
        return "human", "гроші зарахувались (номер є у виписці) — спершу повернути кошти покупцю"
    created = _day(order.get("created_at"))
    if not created or ((today or date.today()) - created).days > DUP_WINDOW_DAYS:
        return "human", "чек продажу старший за вікно перевірки дубля: RETURN уже МІГ бути виданий — спершу перевір у Checkbox"
    if str(order.get("toysi_ttn") or "").strip():
        if order.get("np_delivered") is None:
            return "wait", "трекінг НП не відповів"
        if not order.get("np_refusal"):
            code = str(order.get("np_code") or "")
            if code in ("2", "3"):
                return "human", "ТТН видалена або не знайдена в НП — чи не поїхала посилка під іншою, невідомо"
            return "wait", f"посилка ще не повертається (статус НП {code or '?'}) — покупець може її забрати"
    elif any(str(order.get(k) or "").strip() for k in _SUPPLIER_FIELDS):
        return "human", "передане постачальнику без ТТН у базі — чи поїхала посилка, невідомо"
    if not covered(order, st["days"]):
        return "wait", "виписки ще не покривають строк зарахування"
    return "create", "скасовано, грошей у виписках нема, посилку не отримано"


def _items_total(items_json) -> float:
    try:
        return round(sum(float(i.get("price") or 0) * float(i.get("qty") or 1) for i in json.loads(items_json or "[]")), 2)
    except (ValueError, TypeError, AttributeError):
        return 0.0


def process(orders: list, st: dict, *, token: str, receipts: list, get_receipt=None, run=None, live: bool = False) -> list:
    """Повертає [{"id", "sum", "date", "verdict", "reason"}]; verdict: done|created|create|human|wait|received|failed|excluded."""
    get_receipt = get_receipt or krr._get_receipt
    run = run or krr.run
    out = []
    for o in orders:
        res = {"id": o["internal_order_id"], "sum": _items_total(o.get("items")), "date": str(o.get("created_at") or "")[:10]}
        if o["internal_order_id"] in OWNER_NO_RETURN:
            out.append({**res, "verdict": "excluded", "reason": "рішення власника 01.01.2027: чек повернення не видається"})
            continue
        try:
            sell = get_receipt(token, o["checkbox_receipt_id"])
            dup = krr.find_duplicate(sell.get("id"), receipts)
            if dup:
                res.update(verdict="done", reason=f"чек повернення вже є (серіал {dup.get('serial')})")
            else:
                verdict, reason = decide(o, st)
                total = (sell.get("total_sum") or 0) / 100
                if verdict == "create" and abs(total - res["sum"]) > 0.005:
                    verdict, reason = "human", f"сума чека {total:.2f} ≠ сума позицій {res['sum']:.2f}"
                if verdict == "create" and len(sell.get("goods") or []) != 1:
                    verdict, reason = "human", f"у чеку позицій: {len(sell.get('goods') or [])} — чек повернення на багатопозиційний оформити вручну"
                if verdict == "create":
                    code = run(sell.get("serial"), not live, sell.get("fiscal_code"), total)
                    if code == 0:
                        verdict = "created" if live else "create"
                    elif code == 2:
                        verdict, reason = "human", "перевірки чека повернення відмовили (див. лог задачі) — оформити вручну"
                    else:
                        verdict, reason = "failed", "помилка Checkbox: якщо запит уже пішов, перевір касу (замок на серіал лишився)"
                res.update(verdict=verdict, reason=reason)
        except Exception as e:  # noqa: BLE001 — одне замовлення не валить решту
            res.update(verdict="failed", reason=f"{type(e).__name__}: {str(e)[:150]}")
        out.append(res)
    return out


def write_report(results: list, live: bool, path=None):
    path = path or ps.DOCS_DIR / REPORT_NAME
    lines = [f"# EVA: скасовані передоплати з чеком продажу, {datetime.now():%Y-%m-%d %H:%M}", "",
             f"Режим: {'чеки повернення створюються автоматично' if live else 'пробний (EVA_REFUND_AUTO вимкнено) — чеки НЕ створюються'}.", "",
             "| Замовлення | Сума | Дата | Стан | Чому |", "|---|---|---|---|---|"]
    lines += [f"| {r['id']} | {r['sum']:.2f} | {r['date']} | {r['verdict']} | {r['reason']} |" for r in results]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main() -> int:
    try:
        data = fetch_orders()
        orders = data["orders"]
        live = enabled()
        results = []
        if orders:
            since = min(d for d in (_day(o.get("created_at")) for o in orders) if d)
            st = load_statements(since)
            token = cb._authenticate_cashier()
            headers = {"X-License-Key": cb.CHECKBOX_API_KEY, "Authorization": f"Bearer {token}"}
            now = datetime.now(krr.KYIV)
            receipts = cs._fetch_window(headers, now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=89), now) or []
            results = process(orders, st, token=token, receipts=receipts, live=live)
        open_items = [{"key": r["id"], "summary": f"EVA чек повернення: {r['reason']}", "sum": r["sum"], "date": r["date"]}
                      for r in results if r["verdict"] in OPEN_VERDICTS]
        # «wait» теж відкритий кандидат: інакше вічне чекання (дірка у виписках, НП мовчить) ніхто не побачить
        kandydaty_registry.sync_open_candidates("eva_refund", open_items, resolve=not data.get("errors"))
        kandydaty_registry.write_open_report()
        path = write_report(results, live)
    except Exception as e:  # noqa: BLE001
        _log(f"помилка: {type(e).__name__}: {e}")
        _notify(f"🚨 eva_refund_receipts: {type(e).__name__}: {str(e)[:200]}")
        return 1
    failed = [r for r in results if r["verdict"] == "failed"]
    if failed:
        _notify(f"🚨 eva_refund_receipts: {len(failed)} замовлень не опрацьовано — {failed[0]['id']}: {failed[0]['reason']}")
    if data.get("errors"):
        _log(f"⚠️ не прочитано з EVA/НП: {data['errors']} — список неповний, реєстр цим прогоном нічого не закривав")
    _log(f"ГОТОВО: {len(results)} скасованих без RETURN у БД, режим {'живий' if live else 'пробний'} → {path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
