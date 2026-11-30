"""stock_policy.py — спільна політика «коли товар показуємо як наявний» для фідів майданчиків із передоплатою (Prom, Rozetka).

НАВІЩО (30.11.2026, слово власника «усе роби» + «цього всього не було б, якби відсутній товар не продався»): залишок у Toysi змінюється швидше, ніж оновлюються фіди (зріз раз на 6 год) —
товар із залишком 1–2 встигає розпродатись між зрізом і замовленням, і майданчик уже має ОПЛАЧЕНЕ замовлення на неіснуючий товар (Prom 443698513, Rozetka 913410285 — 30.11).
Тому майданчикам показуємо товар «в наявності» лише коли в Toysi залишок ≥ MARKETPLACE_MIN_STOCK (за замовчуванням 2: товар із залишком 1 не показуємо як наявний).
Запас захищає від одного пізнього продажу між зрізами; поріг можна змінити env `MARKETPLACE_MIN_STOCK` (1 = стара поведінка «>0»), без правки коду.
EVA вже має свій поріг (generate_eva_feed.EVA_SELECTION_MIN_STOCK: строго більше 1 = ≥ 2) — та сама політика.
Вимір (рішення «чи ховати 2, 3»): окремо — журнал залишку при передачі замовлення (order_router); поріг міняти лише за цифрами, не на око."""
import os

try:
    MARKETPLACE_MIN_STOCK = max(1, int(os.environ.get("MARKETPLACE_MIN_STOCK", "2")))
except ValueError:
    MARKETPLACE_MIN_STOCK = 2


def sellable(stock) -> bool:
    """True, якщо залишок дозволяє показати товар «в наявності» на майданчику."""
    try:
        return int(stock or 0) >= MARKETPLACE_MIN_STOCK
    except (TypeError, ValueError):
        return False


def published_qty(stock) -> int:
    """Кількість, яку публікуємо в фід: реальний залишок, якщо товар «sellable», інакше 0 (узгоджено з available="false")."""
    try:
        q = int(stock or 0)
    except (TypeError, ValueError):
        return 0
    return q if sellable(q) else 0
