# -*- coding: utf-8 -*-
"""eva_mixed_split.py — РУЧНЕ напівавтоматичне розділення ОДНОГО оплаченого змішаного замовлення EVA (Toysi-позиції + rt-позиції RoyalToys): варіант D власника.

ЧОМУ ОКРЕМИЙ СКРИПТ. Конвеєр не вміє такий кошик: order_router пропускає замовлення з rt- (get_orders_ready_to_forward: items NOT LIKE rt-), rt_order_runner.map_items/eva_blocker віддає «змішане»
(→ problems → юніт падає кожні 15 хв), а один рядок orders не може вести дві посилки: ТТН живе в ОДНІЙ колонці toysi_ttn (її і RT-раннер, і трекер Toysi перезаписують), UNIQUE(order_id, platform)
не дає другого рядка з тим самим id EVA. Цей скрипт НЕ чіпає pipeline-код: лише викликає наявні функції (чек, build_toysi_order/submit_order, np_ttn, rt_cabinet) і веде стан RT-частини в окремому
файлі-журналі (.secrets/eva_split/<internal_id>.json), а не в БД.

ЗАПУСК (власник/Код на VPS, ПО КРОКАХ; без --apply — DRY-RUN: нічого не пишеться й не відправляється):
    python eva_mixed_split.py --order 8-086580537 plan [--expect-total 3282] [--live]
    python eva_mixed_split.py --order 8-086580537 park [--apply]                       # 1) зупинити падіння rt-order-runner (rt_state='manual')
    python eva_mixed_split.py --order 8-086580537 receipt --expect-total 3282 [--apply] # 2) ОДИН чек на всю оплату (усі позиції) — ДО передачі товару
    python eva_mixed_split.py --order 8-086580537 toysi --eva-ttn-from toysi|rt [--apply]   # 3) у Toysi — ЛИШЕ Toysi-позиції
    python eva_mixed_split.py --order 8-086580537 rt-ttn [--apply]                      # 4) ТТН НП + наліпка для RT-частини (лише rt-позиції)
    python eva_mixed_split.py --order 8-086580537 rt-order [--apply] [--cabinet-check]  # 5) резерв у кабінеті RoyalToys
    python eva_mixed_split.py --order 8-086580537 rt-confirm [--apply]                    # 5б) «З балансу» (лише коли в кабінеті «Очікує оплати»; ворота RT_ORDER_SUBMIT=1 і RT_AUTO_CONFIRM=1)
    python eva_mixed_split.py --order 8-086580537 eva-ttn [--eva-ttn-from auto|toysi|rt] [--apply]  # 6) ОДНА ТТН в EVA (статус 12; консервативно вважаємо НЕЗВОРОТНИМ)
    python eva_mixed_split.py --order 8-086580537 confirm [--apply]                      # окремо: EVA 1→11 (лише якщо живий статус 1)
ВИБІР ТТН ДЛЯ EVA (рішення власника): --eva-ttn-from auto (за замовчуванням) = ТТН тієї посилки, чия ВАРТІСТЬ БІЛЬША (сума price×qty позицій частини з items замовлення — ті самі ціни, що йдуть у чек);
при рівності суми — зупинка, треба явно toysi|rt. Ручні toysi|rt лишаються.
Живий статус EVA (GET замовлення, лише читання) перевіряється перед чеком/ТТН/замовленням RoyalToys/передачею ТТН: у --apply — FAIL-CLOSED (статус не прочитано, 9/10 або чужий → відмова);
у dry-run статус лише показується. ПРО НЕЗВОРОТНІСТЬ 12: за таблицею переходів у першоджерелах (article_nalashtuvannia-api.txt:270-287) з 12 дозволені лише 9/10 — живою перевіркою на EVA НЕ підтверджено, тому консервативно
вважаємо передачу ТТН незворотною (скрипт відмовляє на повтор).
DRY-RUN гарантований (нічого не пишеться й не відправляється) для всіх кроків, КРІМ rt-order --cabinet-check (той чіпає спільний кошик акаунта RoyalToys навіть без --apply; кошик потім чиститься).
Для ТТН Toysi (--eva-ttn-from toysi або auto→toysi) утримання не ставиться: ТТН Toysi в EVA передасть сам order_status_tracker — як у звичайному потоці. Утримання (eva_ttn_pushed_at) — лише при виборі rt.
БЛОКУВАННЯ: кожен --apply-крок, що робить платну/незворотну дію (confirm, receipt, toysi, rt-ttn, rt-reseat, rt-order, rt-confirm, eva-ttn), бере ексклюзивний lock-файл <журнал>/<internal_id>.lock (O_CREAT|O_EXCL) на ВЕСЬ крок;
друга одночасна сесія відмовляє одразу. Lock знімається у finally. ЗАСТАРІЛИЙ lock (процес помер/обрив) автоматично НЕ знімається (fail-closed): скрипт покаже шлях і вік — перевірте, що інший запуск не йде, і видаліть файл вручну.
Стан RT-частини лежить у .secrets/eva_split/<internal_id>.json — не втрачати цей файл (без нього скрипт не знає про створену ТТН/замовлення RoyalToys).
Кожен крок ідемпотентний (повторний запуск нічого не дублює); реальні дії — лише з --apply І власними воротами модулів (NP_TTN_APPLY=1, RT_ORDER_SUBMIT=1).
Вивід — JSON; секрети (ключі Toysi/НП) не друкуються: payload Toysi показується без auth_user/auth_key."""
import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
SPLIT_DIR = Path(os.environ.get("EVA_SPLIT_DIR", str(HERE / ".secrets" / "eva_split")))
STEPS = ("plan", "park", "confirm", "receipt", "toysi", "rt-ttn", "rt-reseat", "rt-order", "rt-confirm", "eva-ttn")
EVA_TTN_FROM = ("toysi", "rt")
EVA_TTN_CHOICES = ("auto",) + EVA_TTN_FROM
EVA_CANCELLED = (9, 10)
EVA_OK_BEFORE_SHIP = (1, 11, 12)          # живі статуси EVA, за яких крок має сенс (9/10 скасовано, 5/7 вже відправлено/отримано — не наш випадок)
EVA_OK_FOR_TTN = (1, 11)                   # 12 дозволено лише з 11 (зі статусу 1 скрипт спершу ставить 11 — eva_push_ttn); за таблицею переходів 12 ще не виставлено
LOCKED_STEPS = ("confirm", "receipt", "toysi", "rt-ttn", "rt-reseat", "rt-order", "rt-confirm", "eva-ttn")      # кроки з платною/незворотною дією: --apply береться під lock-файл
_PII_KEYS = {"shipping_firstname", "shipping_lastname", "shipping_middlename", "shipping_phone", "shipping_address", "comment", "first_name", "last_name", "middle_name", "phone"}
TTN_RE = re.compile(r"^\d{14}$")                 # номер ТТН НП: 14 цифр
EVA_TTN_MAX = 255                                  # tracking_number в EVA — один рядок (maxLength із запису власника; локально не звірено)
BAD_STATUSES = ("cancelled", "eva_cancelled_before_forward", "sandbox_test", "held_review")
PARK_NOTE = "eva_mixed_split: змішане EVA-замовлення ділиться вручну (Toysi — скриптом, RT — скриптом/вручну); конвеєр RT його не чіпає"
TOYSI_CODE_RE = re.compile(r"^\d+$")


# ───────────────────────── чисті функції ─────────────────────────

def split_items(items: list) -> tuple:
    """(toysi, rt, other): rt — код з «rt-», Toysi — лише цифри; усе інше (kv-, dropt-, порожнє) — other (скрипт такі замовлення не веде)."""
    toysi, rt, other = [], [], []
    for it in items or []:
        code = str((it or {}).get("toysi_code") or "").strip().lower()
        if code.startswith("rt-"):
            rt.append(it)
        elif TOYSI_CODE_RE.match(code):
            toysi.append(it)
        else:
            other.append(it)
    return toysi, rt, other


def items_total(items: list) -> float:
    return round(sum(float((it or {}).get("price") or 0) * int((it or {}).get("qty") or 1) for it in items or []), 2)


def order_blockers(order: dict) -> list:
    """Причини, чому замовлення взагалі не можна вести цим скриптом (fail-closed)."""
    out = []
    if order.get("platform") != "eva":
        out.append("platform не eva")
    if order.get("payment_method") != "prepaid" or not order.get("payment_confirmed"):
        out.append("не оплачене передоплатою (payment_method≠prepaid або payment_confirmed=0)")
    if order.get("cancelled_at") or order.get("status") in BAD_STATUSES:
        out.append(f"скасоване/службове (status={order.get('status')}, cancelled_at={order.get('cancelled_at')})")
    if (order.get("carrier") or "nova_poshta") != "nova_poshta":
        out.append("перевізник не Нова Пошта")
    toysi, rt, other = split_items(order.get("items"))
    if other:
        out.append("є позиції ні Toysi, ні rt- (" + ", ".join(str((i or {}).get("toysi_code")) for i in other) + ") — вручну")
    if not toysi or not rt:
        out.append("замовлення не змішане (Toysi-позицій %d, rt-позицій %d)" % (len(toysi), len(rt)))
    return out


def eva_ttn_len_ok(ttn) -> bool:
    return bool(ttn) and TTN_RE.match(str(ttn)) is not None and len(str(ttn)) <= EVA_TTN_MAX


def mask_pii(d: dict) -> dict:
    """ПІБ/телефон/адреса/коментар у виводі скрипта — маскуються (вивід може потрапити в канали/логи)."""
    return {k: ("***" if k in _PII_KEYS and v else v) for k, v in (d or {}).items()}


def mask_name(s) -> str:
    s = str(s or "")
    return (s[:1] + "***") if s else ""


def choose_eva_ttn(order: dict, requested) -> tuple:
    """(вибір|None, пояснення). auto: більша сума ціни продажу (price×qty з items) — Toysi-частина чи RT-частина; рівність/нуль → None (потрібен явний вибір)."""
    toysi, rt, _ = split_items(order.get("items"))
    st, sr = items_total(toysi), items_total(rt)
    if requested in EVA_TTN_FROM:
        return requested, f"явний вибір власника (Toysi-частина {st}, RT-частина {sr})"
    if st <= 0 or sr <= 0:
        return None, f"auto: сума однієї з частин ≤ 0 (Toysi {st}, RT {sr}) — вкажіть явно --eva-ttn-from toysi|rt"
    if st > sr:
        return "toysi", f"auto: Toysi-частина {st} > RT-частина {sr}"
    if sr > st:
        return "rt", f"auto: RT-частина {sr} > Toysi-частина {st}"
    return None, f"auto: суми рівні/невизначені (Toysi {st}, RT {sr}) — вкажіть явно --eva-ttn-from toysi|rt"


def eva_gate(deps, order: dict, r: dict, apply: bool, allowed=EVA_OK_BEFORE_SHIP) -> bool:
    """ЖИВА перевірка статусу EVA (читання). apply: FAIL-CLOSED — статус не прочитано/скасовано/не з дозволених → проблема, False. dry-run: статус лише показується (недоступність — не проблема, скасовано/чужий — проблема)."""
    st, err = None, ""
    try:
        raw = deps.eva_live_status(order["order_id"])
        st = int(raw) if raw is not None else None
    except Exception as e:  # noqa: BLE001
        err = type(e).__name__
    r["preview"]["eva_status"] = st if st is not None else f"не прочитано ({err or 'порожньо'})"
    if st is None:
        if apply:
            r["problems"].append("EVA: живий статус замовлення не прочитано — fail-closed, нічого не робимо (повторіть пізніше)")
            return False
        return True
    if st in EVA_CANCELLED:
        r["problems"].append(f"EVA: замовлення СКАСОВАНЕ (живий статус {st}) — нічого не робимо")
        return False
    if st not in allowed:
        r["problems"].append(f"EVA: живий статус {st} не з дозволених {list(allowed)} для цього кроку")
        return False
    return True


class Ledger:
    """Журнал стану RT-частини (ТТН/наліпка/замовлення RoyalToys/вибір ТТН для EVA) — окремий JSON, атомарний запис (tmp + replace; ніколи open(w) поверх живого файлу)."""

    def __init__(self, internal_id: str, base: Path = None):
        self.path = Path(base or SPLIT_DIR) / f"{internal_id}.json"

    def load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def update(self, **kw) -> dict:
        d = self.load()
        d.update(kw)
        self.save(d)
        return d


class StepLock:
    """Ексклюзивний lock-файл <iid>.lock на весь --apply-крок (os.open O_CREAT|O_EXCL: атомарно навіть між процесами). Застарілий lock НЕ знімається автоматично."""

    def __init__(self, internal_id: str, base: Path = None):
        self.path = Path(base or SPLIT_DIR) / f"{internal_id}.lock"
        self.held = False

    def acquire(self, step: str):
        """None — lock взято; інакше текст відмови."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = int(datetime.now().timestamp() - self.path.stat().st_mtime)
                who = self.path.read_text(encoding="utf-8", errors="replace")[:120]
            except OSError:
                age, who = -1, "?"
            return (f"крок вже виконується іншою сесією або попередній запуск обірвався: lock-файл {self.path} (вік {age} с; {who}). Перевірте, що інший запуск НЕ йде, "
                    "і видаліть файл вручну — автоматично не знімаємо (платні/незворотні дії, fail-closed)")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"pid={os.getpid()} step={step} at={_now()}")
        self.held = True
        return None

    def release(self) -> None:
        if self.held:
            self.held = False
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _res(step: str, apply: bool) -> dict:
    return {"step": step, "apply": apply, "actions": [], "problems": [], "preview": {}}


# ───────────────────────── зовнішні виклики (підміняються в тестах) ─────────────────────────

class NotClicked(Exception):
    """rt_confirm: збій ДО кліку «З балансу» — гроші не рухались, claim можна зняти."""


class LiveDeps:
    """Справжні виклики на VPS. Усе — ЧЕРЕЗ наявні функції pipeline (нових API-викликів нема)."""

    def __init__(self):
        import rt_order_runner as rr
        self.rr = rr
        self._d = rr._Deps()

    # читання
    def np_warehouse_by_ref(self, ref):
        return self._d.np_warehouse_by_ref(ref)

    def load_supplier(self):
        return self.rr.load_supplier()

    def eva_live_status(self, order_id):
        import eva_orders_client
        return (eva_orders_client.get_order(order_id) or {}).get("status")

    def eva_live_total(self, order_id):
        """Сума замовлення з EVA (поле `price` OrderExtended; живий замір 15.12: 408.09 = сума позицій, 3282.07 для 8-086580537). Лише читання."""
        import eva_orders_client
        return (eva_orders_client.get_order(order_id) or {}).get("price")

    def eva_live_tracking(self, order_id):
        """(живий статус, tracking_number) із EVA — лише читання; для ідемпотентності кроку eva-ttn."""
        import eva_orders_client
        o = eva_orders_client.get_order(order_id) or {}
        return o.get("status"), o.get("tracking_number")

    def eva_confirm(self, order_id):
        import eva_orders_client as ec
        ec.update_order_status(order_id, status=ec.EVA_STATUS_CONFIRMED_BY_SELLER)

    def ensure_cabinet_session(self):
        return self._d.ensure_cabinet_session()

    # чек
    def ensure_receipt(self, conn, order):
        from order_router import _ensure_site_prepaid_receipt
        return _ensure_site_prepaid_receipt(conn, order, include_eva=True)

    # Toysi
    def eva_precheck(self, conn, order):
        from order_router import _check_eva_not_cancelled
        return bool(_check_eva_not_cancelled(conn, order))

    def toysi_build(self, order):
        from order_router import build_toysi_order
        return build_toysi_order(order)

    def toysi_stock(self, order):
        from order_router import _check_toysi_stock
        from parser import fetch_toysi_catalog
        cat = fetch_toysi_catalog()
        return _check_toysi_stock(order, cat) if cat else (True, "каталог Toysi порожній/недоступний — перевірку залишку пропущено (як у route_order)")

    def toysi_submit(self, toysi_order):
        from toysi_order_submit import submit_order
        return submit_order(toysi_order, test_mode=False)

    def toysi_payload_public(self, toysi_order) -> dict:
        from toysi_order_submit import build_order_create_payload
        p = build_order_create_payload(toysi_order, test_mode=True)
        p.pop("auth_user", None)
        p.pop("auth_key", None)
        return p

    def marketplace_accept(self, order):
        from order_router import _update_marketplace_status
        _update_marketplace_status(order)         # EVA 1→11, best-effort (як у route_order)

    # RT
    def ttn_dry_run(self, ttn_order):
        import np_ttn
        r = np_ttn.create_ttn(np_ttn.with_supplier_dims(ttn_order), apply=False, one_seat=True)      # ОДНЕ місце (рішення власника 13.12.2026: клієнт платить доставку — зайві місця не потрібні)
        return r.get("price") or {}

    def create_ttn(self, ttn_order):
        import np_ttn
        return np_ttn.create_ttn(np_ttn.with_supplier_dims(ttn_order), apply=True, one_seat=True)

    def delete_ttn(self, ref):
        import np_ttn
        return np_ttn.delete_ttn(ref, apply=True)      # лише НЕвідправлена ТТН; ворота apply+NP_TTN_APPLY=1 всередині

    def save_marking(self, ref, path):
        return self._d.save_marking(ref, path)

    def rt_dry_run(self, items, recipient):
        return self._d.rt_dry_run(items, recipient)

    def rt_order(self, items, ttn, pdf, recipient):
        return self._d.rt_order(items, ttn, pdf, recipient)

    def rt_final_ok(self):
        import rt_cabinet
        return rt_cabinet.final_implemented(self.rr._order_mode())

    def rt_confirm(self, ref, total, apply):
        """«З балансу» — та сама функція, що й в автопідтвердженні rt_order_runner (_confirm_step → d.rt_confirm): лише статус «Очікує оплати», збіг суми, достатній баланс, рівно одне посилання, один клік."""
        import rt_cabinet
        try:
            return rt_cabinet.confirm_from_balance(ref, total, apply=apply)
        except rt_cabinet.OrderError as e:       # усі raise OrderError у confirm_from_balance — ДО кліку (формат, сума, ворота, сесія); клік і його наслідки повертаються через res, а не винятком
            raise NotClicked(str(e)) from e

    # EVA
    def eva_push_ttn(self, order_id, ttn):
        import eva_orders_client as ec
        try:
            ec.update_order_status(order_id, status=ec.EVA_STATUS_CONFIRMED_BY_SELLER)      # 11 best-effort (якщо вже 11 — помилку ігноруємо)
        except Exception:  # noqa: BLE001
            pass
        ec.update_order_status(order_id, status=ec.EVA_STATUS_CONFIRMED_BY_BUYER, tracking_number=ttn)


# ───────────────────────── кроки ─────────────────────────

def step_plan(conn, order, args, deps, ledger) -> dict:
    r = _res("plan", False)
    toysi, rt, other = split_items(order.get("items"))
    r["preview"] = {
        "order": order["internal_order_id"], "status": order.get("status"), "rt_state": order.get("rt_state"), "rt_error": order.get("rt_error"),
        "receipt_registered_at": order.get("checkbox_ettn_registered_at"), "receipt_claim_at": order.get("receipt_claim_at"),
        "forwarded_to_toysi_at": order.get("forwarded_to_toysi_at"), "toysi_order_id": order.get("toysi_order_id"), "toysi_ttn": order.get("toysi_ttn"),
        "eva_ttn_pushed_at": order.get("eva_ttn_pushed_at"), "ledger": ledger.load(),
        "toysi_part": {"lines": [(i.get("toysi_code"), i.get("qty"), i.get("price")) for i in toysi], "sum": items_total(toysi)},
        "rt_part": {"lines": [(i.get("toysi_code"), i.get("qty"), i.get("price")) for i in rt], "sum": items_total(rt)},
        "items_total": items_total(order.get("items")), "expect_total": args.expect_total,
    }
    r["problems"] += order_blockers(order)
    if args.expect_total is not None and abs(items_total(order.get("items")) - float(args.expect_total)) > 0.01:
        r["problems"].append(f"сума позицій {items_total(order.get('items'))} ≠ очікувана {args.expect_total} (доставка/знижка в сумі EVA? чек за такої розбіжності не видається)")
    if rt:
        try:
            import rt_order_runner as rr
            mapped = rr.map_items({"items": rt}, deps.load_supplier())
            r["preview"]["rt_worksheet"] = [{"code": m["toysi_code"], "vendor_code": m["vendor_code"], "qty": m["qty"], "paid": m["price"], **({"opt_cost": m["cost"]} if args.show_costs else {})} for m in mapped]
            if args.show_costs:
                r["preview"]["rt_wholesale_sum"] = round(sum(m["cost"] * m["qty"] for m in mapped), 2)
        except Exception as e:  # noqa: BLE001
            r["problems"].append(f"RT-частина не проходить перевірки раннера: {e}")
    eva_gate(deps, order, r, False)
    choice, why = choose_eva_ttn(order, args.eva_ttn_from)
    r["preview"]["eva_ttn_choice"] = {"toysi_sum": items_total(toysi), "rt_sum": items_total(rt), "requested": args.eva_ttn_from, "chosen": choice, "why": why}
    if choice is None:
        r["problems"].append(why)
    r["actions"].append("лише читання; кроки: park → [confirm] → receipt → toysi → rt-ttn → rt-order → eva-ttn (див. --help)")
    return r


def step_park(conn, order, args, deps, ledger) -> dict:
    import orders_db
    r = _res("park", args.apply)
    state = order.get("rt_state")
    if state == "manual":
        r["actions"].append("rt_state вже 'manual' — нічого не робимо")
        return r
    if state:
        r["problems"].append(f"rt_state='{state}': RT-раннер уже вів це замовлення — вручну (Код), скрипт не втручається")
        return r
    r["actions"].append("rt_state: NULL → 'manual' (get_rt_orders_pending виключає 'manual' → rt-order-runner не бачить замовлення → не падає)")
    if args.apply:
        orders_db.set_rt_state(conn, order["internal_order_id"], "manual", rt_error=PARK_NOTE)
        conn.commit()
    return r


def step_confirm(conn, order, args, deps, ledger) -> dict:
    """EVA 1→11 окремо від форварду в Toysi. Лише якщо живий статус == 1; уже 11 — нічого (ідемпотентно)."""
    r = _res("confirm", args.apply)
    r["problems"] += [p for p in order_blockers(order) if not p.startswith("замовлення не змішане")]
    if r["problems"]:
        return r
    try:
        raw = deps.eva_live_status(order["order_id"])
        st = int(raw) if raw is not None else None
    except Exception as e:  # noqa: BLE001
        st = None
        r["preview"]["eva_status"] = f"не прочитано ({type(e).__name__})"
    if st is not None:
        r["preview"]["eva_status"] = st
    if st is None:
        r["problems"].append("EVA: живий статус не прочитано — fail-closed, 1→11 не виставляємо")
    elif st == 11:
        r["actions"].append("EVA вже 11 — нічого не робимо")
    elif st == 1:
        r["actions"].append("EVA: 1 → 11 «Підтверджене продавцем» (EVA вимагає ≤24 год)")
        if args.apply:
            deps.eva_confirm(order["order_id"])
            r["actions"].append("EVA 11 виставлено")
    else:
        r["problems"].append(f"EVA: живий статус {st} — 1→11 доречне лише зі статусу 1")
    return r


def _receipt_done(order) -> bool:
    return bool(order.get("checkbox_ettn_registered_at"))


def step_receipt(conn, order, args, deps, ledger) -> dict:
    r = _res("receipt", args.apply)
    toysi, rt, other = split_items(order.get("items"))
    total = items_total(order.get("items"))
    r["preview"] = {"goods": len(order.get("items") or []), "total": total, "footer": f"EVA замовлення {order.get('order_id')}", "payment": "CASHLESS"}
    r["problems"] += order_blockers(order)
    if _receipt_done(order):
        r["actions"].append(f"чек уже видано ({order.get('checkbox_ettn_registered_at')}, id {order.get('checkbox_receipt_id')}) — нічого не робимо")
        r["problems"] = [p for p in r["problems"] if not p.startswith("замовлення не змішане")]
        return r
    if args.expect_total is None:
        r["problems"].append("потрібен --expect-total <сума оплати> (звірка суми чека з реальною оплатою: money-safety)")
    elif abs(total - float(args.expect_total)) > 0.01:
        r["problems"].append(f"сума позицій {total} ≠ --expect-total {args.expect_total} — чек НЕ видаємо (розберіть суму: доставка/знижка/ціна позиції)")
    if order.get("receipt_claim_at"):
        r["problems"].append(f"claim чека вже взято ({order['receipt_claim_at']}) — результат невідомий, звірити Checkbox вручну (Код)")
    r["actions"].append(f"ОДИН фіскальний чек CASHLESS на {total} грн, усі {len(order.get('items') or [])} позицій (order_router._ensure_site_prepaid_receipt, include_eva)")
    eva_gate(deps, order, r, args.apply)      # живий статус EVA ДО чека (скасоване не фіскалізуємо); у --apply fail-closed
    if args.apply and not r["problems"]:
        ok = deps.ensure_receipt(conn, dict(order))
        conn.commit()
        if not ok:
            r["problems"].append("чек НЕ видано (див. алерт/лог _ensure_site_prepaid_receipt); повторний запуск безпечний: claim захищає від дубля")
        else:
            r["actions"].append("чек видано/уже був")
    return r


def step_toysi(conn, order, args, deps, ledger) -> dict:
    import orders_db
    r = _res("toysi", args.apply)
    toysi, rt, other = split_items(order.get("items"))
    r["problems"] += order_blockers(order)
    choice, why = choose_eva_ttn(order, args.eva_ttn_from)
    if choice is None:
        r["problems"].append(why)
    if order.get("forwarded_to_toysi_at"):
        r["actions"].append(f"уже передано в Toysi ({order['forwarded_to_toysi_at']}, №{order.get('toysi_order_id')}) — нічого не робимо")
        r["problems"] = [p for p in r["problems"] if not p.startswith("замовлення не змішане")]
        return r
    if not _receipt_done(order):
        r["problems"].append("чек не видано (checkbox_ettn_registered_at порожнє) — спершу крок receipt (чек — не пізніше передачі товару)")
    if order.get("rt_state") not in ("manual", None):
        r["problems"].append(f"rt_state='{order.get('rt_state')}' — RT-раннер веде це замовлення; вручну (Код)")
    if r["problems"]:
        return r
    if not eva_gate(deps, order, r, args.apply):
        return r
    sub = {**order, "items": toysi}
    t = deps.toysi_build(sub)
    if t is None:
        r["problems"].append("build_toysi_order: CityRef ще не резолвнувся (чекаємо точні дані) — повторіть за ~20 хв")
        return r
    if float(t.get("moneyback") or 0) != 0:
        r["problems"].append(f"moneyback={t.get('moneyback')} ≠ 0 для оплаченого замовлення — зупинено")
        return r
    r["preview"] = {"toysi_items": [(i.get("toysi_code"), i.get("qty")) for i in toysi], "toysi_sum": items_total(toysi), "payload_public": mask_pii(deps.toysi_payload_public(t)), "eva_ttn_from": choice, "eva_ttn_choice_why": why, "eva_status": r["preview"].get("eva_status")}
    ok_stock, detail = deps.toysi_stock(sub) if args.live or args.apply else (True, "не перевірялось (dry-run без --live)")
    r["preview"]["toysi_stock"] = detail or "ok"
    if not ok_stock:
        r["problems"].append(f"залишок Toysi недостатній: {detail}")
        return r
    r["actions"].append("order_create у Toysi ЛИШЕ з Toysi-позиціями (moneyback 0); потім mark_forwarded_to_toysi → трекер веде рядок; EVA 1→11")
    r["actions"].append("УВАГА: після цього get_rt_orders_pending виключає рядок (forwarded_to_toysi_at задано, rt_state порожній/manual) — RT-частину веде лише цей скрипт")
    if choice == "rt":
        r["actions"].append("ТТН для EVA = rt: перед відправкою ставимо eva_ttn_pushed_at, щоб трекер НЕ надіслав ТТН Toysi в EVA (в EVA піде ТТН RT-частини кроком eva-ttn)")
    else:
        r["actions"].append("ТТН для EVA = toysi: ТТН Toysi в EVA передасть сам order_status_tracker (як для звичайних замовлень), коли Toysi її створить")
    if not args.apply:
        return r
    if not deps.eva_precheck(conn, dict(order)):
        r["problems"].append("EVA: замовлення скасоване покупцем — не передаємо (позначено eva_cancelled_before_forward)")
        return r
    hold = choice == "rt"
    if hold:
        orders_db.mark_eva_ttn_pushed(conn, order["internal_order_id"])      # утримання: трекер не надішле ТТН Toysi в EVA
        conn.commit()
        ledger.update(eva_ttn_from="rt", eva_ttn_hold_at=_now())
    else:
        ledger.update(eva_ttn_from="toysi")

    def _release_hold():
        if hold:
            conn.execute("UPDATE orders SET eva_ttn_pushed_at = NULL WHERE internal_order_id = ? AND forwarded_to_toysi_at IS NULL", (order["internal_order_id"],))
            conn.commit()
            ledger.update(eva_ttn_from=None, eva_ttn_hold_at=None)

    try:
        res = deps.toysi_submit(t)
    except Exception as e:  # noqa: BLE001
        _release_hold()
        r["problems"].append(f"Toysi: збій {type(e).__name__}: {str(e)[:200]} — утримання ТТН знято, повторіть")
        return r
    if not res.get("accepted"):
        _release_hold()
        r["problems"].append(f"Toysi не прийняв: code={res.get('response_code')} {res.get('message')}" + (" (тимчасово — повторіть)" if res.get("should_retry") else ""))
        return r
    tid = res.get("toysi_order_id")
    orders_db.mark_forwarded_to_toysi(conn, order["internal_order_id"], str(tid) if tid is not None else "")
    conn.commit()
    r["actions"].append(f"передано в Toysi: №{tid}" + (" (дублікат — вже існував)" if res.get("is_duplicate") else ""))
    deps.marketplace_accept(dict(order))
    return r


def _rt_order_view(order, deps):
    """(items_mapped, recipient, order_with_verified_destination) для RT-частини — ті самі перевірки, що в rt_order_runner.process_order."""
    import rt_order_runner as rr
    _, rt, _ = split_items(order.get("items"))
    mapped = rr.map_items({"items": rt}, deps.load_supplier())
    recipient = rr._recipient(order)
    o = rr._verified_np_destination(order, deps)
    if not (o.get("np_city_ref") and o.get("np_warehouse_number")):
        raise rr.RunnerError("відділення НП не визначено (нема np_city_ref/np_warehouse_number)")
    return mapped, recipient, rr.order_for_ttn(o, mapped)


def _marking_path(order) -> Path:
    return Path(os.environ.get("RT_MARKING_DIR", str(HERE / ".secrets" / "rt_marking"))) / f"{order['internal_order_id']}_rt.pdf"


def _fetch_marking(order, ledger, deps, ref, r) -> bool:
    pdf = _marking_path(order)
    try:
        deps.save_marking(ref, pdf)
    except Exception as e:  # noqa: BLE001
        r["problems"].append(f"наліпку не збережено ({type(e).__name__}) — ТТН створена; повторіть крок rt-ttn (нову ТТН він НЕ створює, лише повторно завантажить наліпку)")
        return False
    ledger.update(marking_path=str(pdf))
    r["actions"].append(f"наліпка збережена: {pdf}")
    return True


def _marking_ok(led: dict) -> bool:
    return bool(led.get("marking_path")) and Path(led["marking_path"]).exists()


def _ttn_apply_gates(deps, r, mapped, recipient) -> bool:
    """Ворота ПЕРЕД платною ТТН (спільні для rt-ttn і rt-reseat): NP_TTN_APPLY, RT_ORDER_SUBMIT, фінал RoyalToys підключено, кабінет готовий. False → проблема вже записана."""
    if os.environ.get("NP_TTN_APPLY") != "1":
        r["problems"].append("NP_TTN_APPLY≠1: реальне створення ТТН не дозволено (ворота np_ttn)")
        return False
    # те саме, що конвеєр робить ДО платної ТТН (rt_order_runner.apply_enabled :101-118, :571-577): ворота RoyalToys і готовність кабінету
    if os.environ.get("RT_ORDER_SUBMIT") != "1":
        r["problems"].append("RT_ORDER_SUBMIT≠1: фінал у RoyalToys не дозволено — ТТН не створюємо (інакше ТТН-сирота)")
        return False
    if not deps.rt_final_ok():
        r["problems"].append("режим фіналу RoyalToys не підключено (є лише reserve) — ТТН не створюємо")
        return False
    try:
        deps.ensure_cabinet_session()
        rt = deps.rt_dry_run(mapped, recipient)
    except Exception as e:  # noqa: BLE001
        r["problems"].append(f"кабінет RoyalToys недоступний ({type(e).__name__}) — ТТН не створюємо")
        return False
    if rt.get("remote_items"):
        r["problems"].append(f"товар віддаленого складу RoyalToys (Одеса): {', '.join(sorted(set(rt['remote_items'])))} — лише по ТТН RT, «По своїй ТТН» неможливе — ТТН не створюємо")
        return False
    if not rt.get("ready"):
        r["problems"].append(f"кабінет RoyalToys не готовий до оформлення: {rt.get('problems')} — ТТН не створюємо")
        return False
    return True


def step_rt_ttn(conn, order, args, deps, ledger) -> dict:
    r = _res("rt-ttn", args.apply)
    r["problems"] += [p for p in order_blockers(order) if not p.startswith("замовлення не змішане")]
    led = ledger.load()
    if led.get("rt_ttn"):
        if _marking_ok(led):
            r["actions"].append(f"ТТН RT-частини вже створено ({led['rt_ttn']}), наліпка є — нічого не робимо")
        elif led.get("rt_ttn_ref"):
            r["actions"].append(f"ТТН {led['rt_ttn']} створена, але наліпки нема/файл зник — повторно завантажуємо наліпку (НОВУ ТТН не створюємо)")
            if args.apply and not r["problems"]:
                _fetch_marking(order, ledger, deps, led["rt_ttn_ref"], r)
        else:
            r["problems"].append(f"у журналі ТТН {led['rt_ttn']} без ref — наліпку завантажити нема з чого; вручну (Код)")
        return r
    if led.get("rt_ttn_state") == "creating":
        r["problems"].append("попередній запуск почав створення ТТН, але результат невідомий — звірте НП вручну (Код); автоповтору НЕ буде (друга платна ТТН)")
    if not _receipt_done(order):
        r["problems"].append("чек не видано — спершу крок receipt (чек до передачі товару)")
    if order.get("rt_state") not in ("manual", None):
        r["problems"].append(f"rt_state='{order.get('rt_state')}' — RT-раннер веде це замовлення; вручну (Код)")
    if r["problems"]:
        return r
    try:
        mapped, recipient, ttn_order = _rt_order_view(order, deps)
    except Exception as e:  # noqa: BLE001
        r["problems"].append(f"RT-частина не проходить перевірки: {e}")
        return r
    if not eva_gate(deps, order, r, args.apply):
        return r
    price = deps.ttn_dry_run(ttn_order) if (args.apply or args.live) else {}
    r["preview"].update({"rt_items": [(m["toysi_code"], m["vendor_code"], m["qty"]) for m in mapped], "recipient": mask_name(recipient[0]), "delivery_price": price.get("cost") if price else "(не запитувалось; --live)"})
    r["actions"].append("створити ТТН НП (відправник RT, ОДНЕ місце на всі rt-позиції) для rt-позицій + зберегти наліпку PDF")
    r["actions"].append("ДАЛІ RT-ЧАСТИНУ ВЕДЕ ЛИШЕ ВЛАСНИК: резерв RoyalToys живе ~2 доби, «З балансу» — крок rt-confirm, відстеження ТТН — вручну; стан лежить у .secrets/eva_split/<internal_id>.json — НЕ ВТРАЧАТИ файл")
    if not args.apply:
        return r
    if not _ttn_apply_gates(deps, r, mapped, recipient):
        return r
    ledger.update(rt_ttn_state="creating", rt_ttn_claim_at=_now())      # claim ДО виклику НП
    try:
        res = deps.create_ttn(ttn_order)
    except Exception as e:  # noqa: BLE001
        r["problems"].append(f"ТТН: збій {type(e).__name__}: {str(e)[:200]} — результат може бути невідомим; повтор лише після звірки в НП (Код)")
        return r
    if not res.get("number"):
        r["problems"].append("НП не повернула номер ТТН (ворота закриті?) — claim лишається, звірте (Код)")
        return r
    print(f"[eva_mixed_split] ТТН НП створено {res['number']} (ref {res.get('ref')}) — далі запис у журнал", flush=True)      # номер у журналі процесу ДО запису у файл
    ledger.update(rt_ttn=str(res["number"]), rt_ttn_ref=res.get("ref"), rt_ttn_state="created", rt_ttn_cost=res.get("cost"), rt_ttn_seats=1)
    r["actions"].append(f"ТТН створено {res['number']}")
    _fetch_marking(order, ledger, deps, res.get("ref"), r)
    return r


def _delete_prev_ttn(deps, ledger, r) -> bool:
    """Видаляє стару (НЕвідправлену) ТТН, замінену rt-reseat. Лише за ref із журналу; ніколи не видаляє поточну ТТН."""
    led = ledger.load()
    ref, cur = led.get("rt_ttn_prev_ref"), led.get("rt_ttn_ref")
    if not ref or ref == cur:
        r["problems"].append("журнал: стара ТТН без ref або збігається з поточною — не видаляємо (Код)")
        return False
    try:
        ok = deps.delete_ttn(ref)
    except Exception as e:  # noqa: BLE001
        r["problems"].append(f"стару ТТН {led.get('rt_ttn_prev')} не видалено ({type(e).__name__}) — повторіть rt-reseat (видалить лише стару) або видаліть її в НП вручну (Код)")
        return False
    if not ok:
        r["problems"].append(f"НП/ворота не видалили стару ТТН {led.get('rt_ttn_prev')} — повторіть rt-reseat або видаліть вручну (Код)")
        return False
    ledger.update(rt_ttn_prev_deleted=_now())
    r["actions"].append(f"стару ТТН {led.get('rt_ttn_prev')} видалено (вона не була відправлена)")
    return True


def step_rt_reseat(conn, order, args, deps, ledger) -> dict:
    """Замінює вже створену ТТН RT-частини на ТТН з ОДНИМ місцем (рішення власника 13.12.2026: товар невеликий, клієнт платить доставку — зайві місця не потрібні).
    Порядок: claim у журналі → НОВА ТТН (одне місце) → запис у журнал → наліпка → лише потім видалення старої. Стара резерв RoyalToys (якщо є) прив'язаний до старої ТТН —
    його не оплачувати («З балансу»); після reseat rt-order оформить НОВИЙ резерв."""
    r = _res("rt-reseat", args.apply)
    r["problems"] += [p for p in order_blockers(order) if not p.startswith("замовлення не змішане")]
    led = ledger.load()
    if not led.get("rt_ttn") or not led.get("rt_ttn_ref"):
        r["problems"].append("у журналі нема ТТН RT-частини з ref — спершу rt-ttn")
        return r
    if led.get("rt_reseat_state") == "creating":
        r["problems"].append("попередній reseat почав створення ТТН, результат невідомий — звірте НП вручну (Код); автоповтору НЕ буде (друга платна ТТН)")
        return r
    if led.get("rt_ttn_state") == "creating":
        r["problems"].append("журнал: створення ТТН не завершено (rt_ttn_state=creating) — звірте НП вручну (Код)")
        return r
    if led.get("rt_ttn_seats") == 1:      # поточна ТТН уже з одним місцем
        if led.get("rt_ttn_prev_ref") and not led.get("rt_ttn_prev_deleted"):
            r["actions"].append(f"нова ТТН (1 місце) {led['rt_ttn']} є; стару {led.get('rt_ttn_prev')} ще не видалено — видаляємо")
            if args.apply and not r["problems"]:
                _delete_prev_ttn(deps, ledger, r)
        else:
            r["actions"].append(f"ТТН RT-частини {led['rt_ttn']} уже з ОДНИМ місцем — нічого не робимо")
        if not _marking_ok(led):
            r["actions"].append("наліпки нема/файл зник — повторно завантажуємо")
            if args.apply and not r["problems"]:
                _fetch_marking(order, ledger, deps, led["rt_ttn_ref"], r)
        return r
    if led.get("rt_order_state") == "ordering":
        r["problems"].append("попередній rt-order почав оформлення в RoyalToys, результат невідомий — звірте кабінет RoyalToys (Код)")
    if led.get("rt_confirmed_at") or led.get("rt_confirm_state"):
        r["problems"].append(f"резерв {led.get('rt_order_ref')} уже підтверджено з балансу (або підтвердження почато: {led.get('rt_confirm_state')}) — заміна ТТН недоречна, гроші списано/невідомо (Код)")
    if led.get("rt_order_ref") and not args.ack_old_reserve:
        r["problems"].append(f"у RoyalToys є резерв {led['rt_order_ref']}, прив'язаний до СТАРОЇ ТТН {led['rt_ttn']}. Після заміни його НЕ оплачувати («З балансу»): скасуйте/залиште спливати. Підтвердіть: --ack-old-reserve")
    if order.get("eva_ttn_pushed_at") or led.get("eva_ttn_pushed"):
        r["problems"].append("ТТН уже передано в EVA — заміна RT-ТТН недоречна (Код)")
    if not _receipt_done(order):
        r["problems"].append("чек не видано — спершу крок receipt")
    if order.get("rt_state") not in ("manual", None):
        r["problems"].append(f"rt_state='{order.get('rt_state')}' — RT-раннер веде це замовлення; вручну (Код)")
    if r["problems"]:
        return r
    try:
        mapped, recipient, ttn_order = _rt_order_view(order, deps)
    except Exception as e:  # noqa: BLE001
        r["problems"].append(f"RT-частина не проходить перевірки: {e}")
        return r
    if not eva_gate(deps, order, r, args.apply):
        return r
    price = deps.ttn_dry_run(ttn_order) if (args.apply or args.live) else {}
    r["preview"].update({"rt_items": [(m["toysi_code"], m["vendor_code"], m["qty"]) for m in mapped], "old_ttn": led["rt_ttn"], "old_seats": led.get("rt_ttn_seats", "невідомо (4 за НП 13.12)"),
                         "delivery_price_one_seat": price.get("cost") if price else "(не запитувалось; --live)"})
    r["actions"].append(f"створити НОВУ ТТН НП з ОДНИМ місцем на всі rt-позиції, зберегти наліпку, потім видалити стару {led['rt_ttn']} (не відправлена)")
    if led.get("rt_order_ref"):
        r["actions"].append(f"резерв {led['rt_order_ref']} стане осиротілим (НЕ оплачувати); rt-order потім оформить новий")
    if not args.apply:
        return r
    if not _ttn_apply_gates(deps, r, mapped, recipient):
        return r
    ledger.update(rt_reseat_state="creating", rt_reseat_claim_at=_now(), rt_ttn_prev=led["rt_ttn"], rt_ttn_prev_ref=led["rt_ttn_ref"], rt_ttn_prev_deleted=None)      # claim ДО виклику НП
    try:
        res = deps.create_ttn(ttn_order)
    except Exception as e:  # noqa: BLE001
        r["problems"].append(f"ТТН: збій {type(e).__name__}: {str(e)[:200]} — результат може бути невідомим; повтор лише після звірки в НП (Код)")
        return r
    if not res.get("number"):
        r["problems"].append("НП не повернула номер нової ТТН — claim лишається, звірте (Код)")
        return r
    print(f"[eva_mixed_split] НОВА ТТН НП (1 місце) {res['number']} (ref {res.get('ref')}) — далі запис у журнал", flush=True)
    old_pdf = _marking_path(order)
    try:
        if old_pdf.exists():
            os.replace(old_pdf, old_pdf.with_name(old_pdf.stem + "_prev.pdf"))      # стара наліпка не має лишитися під «чинним» іменем
    except OSError:
        pass
    ledger.update(rt_ttn=str(res["number"]), rt_ttn_ref=res.get("ref"), rt_ttn_state="created", rt_ttn_cost=res.get("cost"), rt_ttn_seats=1, rt_reseat_state="done",
                  marking_path=None, rt_order_ref_replaced=led.get("rt_order_ref"), rt_order_ref=None, rt_order_state=None, rt_total=None, rt_confirm_state=None, rt_confirmed_at=None)
    r["actions"].append(f"нова ТТН створена {res['number']} (1 місце)")
    _fetch_marking(order, ledger, deps, res.get("ref"), r)
    _delete_prev_ttn(deps, ledger, r)
    return r


def step_rt_order(conn, order, args, deps, ledger) -> dict:
    r = _res("rt-order", args.apply)
    led = ledger.load()
    if led.get("rt_order_ref"):
        r["actions"].append(f"замовлення RoyalToys уже є: {led['rt_order_ref']} — нічого не робимо (підтвердження «З балансу» — крок rt-confirm)")
        return r
    if led.get("rt_order_state") == "ordering":
        r["problems"].append("попередній запуск почав оформлення в RoyalToys, результат невідомий — звірте кабінет RoyalToys (Код); автоповтору НЕ буде")
    r["problems"] += [p for p in order_blockers(order) if not p.startswith("замовлення не змішане")]
    if not led.get("rt_ttn"):
        r["problems"].append("нема ТТН RT-частини в журналі — спершу крок rt-ttn")
    elif not _marking_ok(led):
        r["problems"].append("нема наліпки RT-частини (marking_path порожній або файл зник) — повторіть крок rt-ttn (він дозавантажить наліпку)")
    if r["problems"]:
        return r
    try:
        mapped, recipient, _ = _rt_order_view(order, deps)
    except Exception as e:  # noqa: BLE001
        r["problems"].append(f"RT-частина не проходить перевірки: {e}")
        return r
    if not eva_gate(deps, order, r, args.apply):
        return r
    r["preview"].update({"rt_items": [(m["toysi_code"], m["vendor_code"], m["qty"]) for m in mapped], "ttn": led["rt_ttn"], **({"wholesale_sum": round(sum(m["cost"] * m["qty"] for m in mapped), 2)} if args.show_costs else {})})
    r["actions"].append("ДАЛІ RT-ЧАСТИНУ ВЕДЕ ЛИШЕ ВЛАСНИК: резерв RoyalToys живе ~2 доби, «З балансу» — крок rt-confirm, відстеження ТТН — вручну; стан лежить у .secrets/eva_split/<internal_id>.json — НЕ ВТРАЧАТИ файл")
    r["actions"].append("оформити «Резерв» у кабінеті RoyalToys (По своїй ТТН). Далі: поповнити баланс і крок rt-confirm («З балансу», коли менеджер RT виставить «Очікує оплати»; відсікання 14:00 пн–пт; резерв живе 2 дні)")
    if args.cabinet_check:
        rt = deps.rt_dry_run(mapped, recipient)
        r["preview"]["cabinet"] = {"ready": rt.get("ready"), "cart_total": rt.get("cart_total"), "problems": rt.get("problems")}
        if rt.get("remote_items"):
            r["problems"].append(f"товар віддаленого складу RoyalToys (Одеса): {', '.join(sorted(set(rt['remote_items'])))} — лише по ТТН RT; «По своїй ТТН» неможливе")
            return r
        if not rt.get("ready"):
            r["problems"].append(f"кабінет RoyalToys не готовий: {rt.get('problems')}")
            return r
    if not args.apply:
        return r
    if os.environ.get("RT_ORDER_SUBMIT") != "1":
        r["problems"].append("RT_ORDER_SUBMIT≠1: фінальне оформлення в RoyalToys не дозволено (ворота власника)")
        return r
    if not deps.rt_final_ok():
        r["problems"].append("режим фіналу RoyalToys не підключено (є лише reserve)")
        return r
    ledger.update(rt_order_state="ordering", rt_order_claim_at=_now())      # claim ДО кліку
    res = deps.rt_order(mapped, led["rt_ttn"], led["marking_path"], recipient)
    if res.get("submitted") and res.get("rt_order_ref"):
        ledger.update(rt_order_state="ordered", rt_order_ref=str(res["rt_order_ref"]), rt_total=res.get("total_on_checkout"))
        r["actions"].append(f"замовлення RoyalToys {res['rt_order_ref']} (резерв). Далі — крок rt-confirm («З балансу»)")
        return r
    if res.get("not_submitted_certain") is True and not res.get("submitted"):
        ledger.update(rt_order_state=None)                                  # однозначно НЕ відправлено — крок можна повторити
    r["problems"].append(f"оформлення в RoyalToys не підтверджено: {res.get('problems')}")
    return r


def step_rt_confirm(conn, order, args, deps, ledger) -> dict:
    """Резерв RoyalToys → «З балансу (На відправку)». Та сама перевірена функція, що й в автопідтвердженні rt_order_runner (rt_cabinet.confirm_from_balance): dry-run (без --apply) нічого не тисне, але відкриває кабінет RT і за потреби робить автовхід (rt_cabinet.ensure_session); діє ЛИШЕ коли статус у кабінеті «Очікує оплати» (поки менеджер RT не опрацював резерв — «Новий»/«В обробці» — нічого не тисне), сума в кабінеті = rt_total із журналу, баланс ≥ суми, рівно одне посилання. Claim у журналі ДО кліку; невідомий результат → без автоповтору. Ворота: RT_ORDER_SUBMIT=1 і RT_AUTO_CONFIRM=1 (рішення власника 20.10), EVA живий статус у дозволених."""
    r = _res("rt-confirm", args.apply)
    led = ledger.load()
    ref = str(led.get("rt_order_ref") or "")
    if led.get("rt_confirmed_at"):
        r["actions"].append(f"резерв {ref} уже підтверджено з балансу ({led['rt_confirmed_at']}) — повторно не тиснемо")
        return r
    if led.get("rt_confirm_state") == "confirming":
        r["problems"].append("попередній запуск натиснув «З балансу», результат невідомий — звірте кабінет і баланс RoyalToys (Код); автоповтору НЕ буде")
    if led.get("rt_reseat_state") == "creating":
        r["problems"].append("попередній reseat почав створення ТТН, результат невідомий — «З балансу» не тискаємо, щоб не списати резерв під стару/невідому ТТН; звірте НП вручну (Код)")
    if led.get("rt_ttn_state") == "creating":
        r["problems"].append("журнал: створення ТТН не завершено (rt_ttn_state=creating) — «З балансу» не тискаємо; звірте НП вручну (Код)")
    r["problems"] += [p for p in order_blockers(order) if not p.startswith("замовлення не змішане")]
    if order.get("rt_state") not in ("manual", None):
        r["problems"].append(f"rt_state='{order.get('rt_state')}' — RT-раннер веде це замовлення і сам підтверджує «З балансу»; вручну (Код)")
    if not re.fullmatch(r"RT\d{6,}", ref):
        r["problems"].append("нема номера резерву RoyalToys у журналі (крок rt-order)")
    total = led.get("rt_total")
    if isinstance(total, bool) or not isinstance(total, (int, float)) or not 0 < float(total) < 1e6:
        r["problems"].append("нема суми резерву rt_total у журналі — без звірки суми «З балансу» не тискаємо")
    if r["problems"]:
        return r
    # вибір ТТН toysi: трекер передає ТТН Toysi в EVA, EVA сама ставить 5/7 — «З балансу» за RT-частину все одно треба виконати (аудит #2806 Б5); скасоване (9/10) і далі блокується
    if not eva_gate(deps, order, r, args.apply, allowed=EVA_OK_BEFORE_SHIP + ((5, 7) if led.get("eva_ttn_from") == "toysi" else ())):
        return r
    r["preview"].update({"rt_order_ref": ref, "rt_total": float(total)})
    r["actions"].append(f"«З балансу» для {ref} на {float(total):.2f} грн: спишеться з балансу RoyalToys, замовлення піде на відправку (відсікання RT 14:00 пн–пт). Діє лише коли статус у кабінеті «Очікує оплати»")
    pre = deps.rt_confirm(ref, float(total), False)            # лише перевірки, нічого не натискається
    r["preview"]["cabinet"] = {"ready": pre.get("ready"), "status": pre.get("status_block"), "balance": pre.get("balance_before"), "problems": pre.get("problems")}
    if not pre.get("ready"):
        if pre.get("already"):
            r["actions"].append("статус у кабінеті вже не «Очікує оплати» (підтверджене) — нічого не робимо")
        elif pre.get("unknown_status"):
            r["actions"].append("менеджер RoyalToys ще не виставив «Очікує оплати» (статус «Новий»/«В обробці») — чекаємо, повторіть пізніше (у робочі години RT)")
        else:
            r["problems"].append(f"«З балансу» зараз неможливе: {pre.get('problems')}")
        return r
    if not args.apply:
        return r
    if os.environ.get("RT_ORDER_SUBMIT") != "1":
        r["problems"].append("RT_ORDER_SUBMIT≠1: списання з балансу RoyalToys не дозволено (ворота власника)")
        return r
    if os.environ.get("RT_AUTO_CONFIRM") != "1":
        r["problems"].append("RT_AUTO_CONFIRM≠1: автопідтвердження «З балансу» не ввімкнене (рішення власника 20.10)")
        return r
    ledger.update(rt_confirm_state="confirming", rt_confirm_claim_at=_now())      # claim ДО кліку
    try:
        res = deps.rt_confirm(ref, float(total), True)
    except NotClicked as e:                                                       # сесія/ворота/формат: однозначно ДО кліку
        ledger.update(rt_confirm_state=None)                                      # claim знято — крок можна повторити
        r["problems"].append(f"«З балансу»: клік не робився ({str(e)[:160]}) — можна повторити")
        return r
    except Exception as e:  # noqa: BLE001 — будь-що інше: клік міг статися, результат невідомий
        r["problems"].append(f"«З балансу»: виняток {type(e).__name__}: {str(e)[:160]} — результат НЕВІДОМИЙ: звірте кабінет і баланс RoyalToys (Код); автоповтору нема")
        return r
    if res.get("confirmed"):
        ledger.update(rt_confirm_state="confirmed", rt_confirmed_at=_now(), rt_balance_before=res.get("balance_before"), rt_balance_after=res.get("balance_after"))
        r["actions"].append(f"«З балансу»: підтверджено {ref} — передано на відправку")
        return r
    if not res.get("clicked"):
        ledger.update(rt_confirm_state=None)                                      # клік не робився — крок можна повторити
    r["problems"].append(f"«З балансу» не підтверджено: {res.get('problems')}")
    return r


def step_eva_ttn(conn, order, args, deps, ledger) -> dict:
    import orders_db
    r = _res("eva-ttn", args.apply)
    led = ledger.load()
    r["problems"] += [p for p in order_blockers(order) if not p.startswith("замовлення не змішане")]
    if r["problems"]:
        return r
    choice, why = choose_eva_ttn(order, args.eva_ttn_from)
    r["preview"]["eva_ttn_choice"] = why
    if choice is None:
        r["problems"].append(why)
        return r
    if led.get("eva_ttn_from") and led["eva_ttn_from"] != choice:
        r["problems"].append(f"вибір ТТН ({choice}) не збігається з тим, що зафіксовано на кроці toysi ({led['eva_ttn_from']}) — не передаємо")
        return r
    if led.get("eva_ttn_pushed"):
        r["actions"].append(f"ТТН уже передано в EVA ({led['eva_ttn_pushed']}) — повторно не передаємо (консервативно: 12 незворотний)")
        return r
    if choice == "rt":
        if led.get("eva_ttn_from") != "rt" or not led.get("eva_ttn_hold_at"):
            r["problems"].append("крок toysi не запускався з вибором rt (нема утримання ТТН) — трекер міг сам передати ТТН Toysi")
        if not order.get("forwarded_to_toysi_at"):
            r["problems"].append("Toysi-частина ще не передана (forwarded_to_toysi_at порожнє) — спершу крок toysi; ТТН в EVA не передаємо")
        if not led.get("rt_order_ref"):
            r["problems"].append("RT-частина не оформлена (нема rt_order_ref у журналі, крок rt-order) — ТТН в EVA не передаємо")
        ttn = led.get("rt_ttn")
        if not ttn:
            r["problems"].append("нема ТТН RT-частини (крок rt-ttn)")
    else:
        if order.get("eva_ttn_pushed_at"):
            r["actions"].append(f"ТТН Toysi уже передав трекер ({order['eva_ttn_pushed_at']}) — нічого не робимо")
            return r
        ttn = order.get("toysi_ttn")
        if not ttn:
            r["problems"].append("Toysi ще не створив ТТН (toysi_ttn порожнє) — зазвичай її передає трекер сам; почекайте")
    if not r["problems"] and not eva_ttn_len_ok(ttn):
        r["problems"].append(f"ТТН «{ttn}» не схожа на номер НП (14 цифр) — не передаємо")
    if not r["problems"]:
        # Ідемпотентність (15.12: EVA прийняла 11→12+ТТН, але запис у БД впав «database is locked» → повтор вічно бачив статус 12):
        # якщо EVA ВЖЕ на 12 з ТОЧНО цією ТТН — передання відбулося, лише дописуємо власний облік (EVA не чіпаємо).
        try:
            live_st, live_trk = deps.eva_live_tracking(order["order_id"])
        except Exception:  # noqa: BLE001 — не прочитано → звичайна перевірка нижче (fail-closed)
            live_st, live_trk = None, None
        if live_st is not None and int(live_st) == 12 and str(live_trk or "").strip() == str(ttn):
            r["preview"]["eva_status"] = 12
            r["actions"].append(f"EVA уже має статус 12 з ТТН {ttn} — передання відбулося раніше; EVA не чіпаємо, дописуємо облік")
            if args.apply:
                orders_db.mark_eva_ttn_pushed(conn, order["internal_order_id"])
                conn.commit()
                ledger.update(eva_ttn_pushed=f"{ttn} @ {_now()} (знайдено в EVA)")
            return r
    if not r["problems"]:
        eva_gate(deps, order, r, args.apply, allowed=EVA_OK_FOR_TTN)      # живий статус має бути 1 або 11 (не 9/10, не 12/5/7)
    if r["problems"]:
        return r
    r["preview"].update({"ttn": ttn, "from": choice})
    r["actions"].append(f"EVA: 11 → 12 з tracking_number={ttn} (консервативно вважаємо НЕЗВОРОТНИМ: за таблицею переходів з 12 лише 9/10)")
    if args.apply:
        deps.eva_push_ttn(order["order_id"], ttn)
        orders_db.mark_eva_ttn_pushed(conn, order["internal_order_id"])
        conn.commit()
        ledger.update(eva_ttn_pushed=f"{ttn} @ {_now()}")
        r["actions"].append("ТТН передано в EVA")
    return r


STEP_FUNCS = {"plan": step_plan, "park": step_park, "confirm": step_confirm, "receipt": step_receipt, "toysi": step_toysi, "rt-ttn": step_rt_ttn, "rt-reseat": step_rt_reseat, "rt-order": step_rt_order, "rt-confirm": step_rt_confirm, "eva-ttn": step_eva_ttn}


def run_step(step: str, args, deps, db_path=None, ledger_dir=None) -> dict:
    import orders_db
    iid = f"eva_{args.order}"
    lock = None
    if args.apply and step in LOCKED_STEPS:
        lock = StepLock(iid, ledger_dir)
        err = lock.acquire(step)      # lock ДО читання стану (інакше знімок застаріє, поки інша сесія виконує крок)
        if err:
            return {"step": step, "apply": True, "actions": [], "preview": {}, "problems": [err]}
    try:
        with orders_db.get_connection(db_path) if db_path else orders_db.get_connection() as conn:
            order = orders_db.get_order(conn, iid)
            if order is None:
                return {"step": step, "apply": args.apply, "actions": [], "preview": {}, "problems": [f"замовлення {iid} нема в orders.db"]}
            ledger = Ledger(iid, ledger_dir)
            try:
                return STEP_FUNCS[step](conn, order, args, deps, ledger)
            except Exception as e:  # noqa: BLE001 — крок не має падати мовчки; нічого не прихований «ok»
                return {"step": step, "apply": args.apply, "actions": [], "preview": {}, "problems": [f"збій {type(e).__name__}: {str(e)[:300]}"]}
    finally:
        if lock:
            lock.release()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Розділення змішаного оплаченого замовлення EVA (DRY-RUN без --apply)")
    p.add_argument("--order", required=True, help="номер замовлення EVA, напр. 8-086580537 (internal id = eva_<номер>)")
    p.add_argument("--db", default=None)
    p.add_argument("step", choices=STEPS)
    p.add_argument("--apply", action="store_true", help="РЕАЛЬНА дія (без нього — лише показ)")
    p.add_argument("--expect-total", type=float, default=None, help="сума реальної оплати, грн (обов'язково для receipt)")
    p.add_argument("--eva-ttn-from", choices=EVA_TTN_CHOICES, default="auto", help="чия ТТН піде в EVA (ОДНА, консервативно незворотно): auto = тієї частини, чия сума продажу БІЛЬША (рівність — зупинка); toysi|rt — явно")
    p.add_argument("--ack-old-reserve", action="store_true", help="rt-reseat: підтверджую, що старий резерв RoyalToys (прив'язаний до старої ТТН) НЕ буде оплачено")
    p.add_argument("--show-costs", action="store_true", help="plan/rt-order: показати ОПТОВІ ціни RoyalToys (за замовчуванням приховані — вивід може потрапити в канали)")
    p.add_argument("--live", action="store_true", help="plan/rt-ttn/toysi: додаткові ЧИТАННЯ (ціна доставки НП, залишок Toysi); нічого не пише. Живий статус EVA показується завжди")
    p.add_argument("--cabinet-check", action="store_true", help="rt-order: перевірка форми кабінету RoyalToys. УВАГА: ЗМІНЮЄ спільний кошик акаунта RoyalToys НАВІТЬ БЕЗ --apply (кошик потім чиститься) — не запускати, поки власник оформлює там вручну")
    return p


def main(argv=None, deps=None, db_path=None, ledger_dir=None) -> int:
    args = build_parser().parse_args(argv)
    if deps is None:
        try:
            from dotenv import load_dotenv
            load_dotenv(HERE / ".env")
        except ImportError:
            pass
        deps = LiveDeps()
    rep = run_step(args.step, args, deps, db_path or args.db, ledger_dir)
    print(json.dumps(rep, ensure_ascii=False, indent=1, default=str))
    return 0 if args.step == "plan" or not rep["problems"] else 1


if __name__ == "__main__":
    sys.exit(main())
