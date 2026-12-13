"""Тест підняття алертів np_returns_watch до 🟠 у health_check (без мережі)."""
import sys
from datetime import datetime, timezone, timedelta
sys.path.insert(0, ".")
import health_check as h

F = []
def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)

now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
iso = lambda d: (now - timedelta(hours=d)).isoformat()
snap = {"alerts": [
    {"at": iso(2), "text": "⚠️ Відмова без зворотного документа: eva_8-1 (eva), ТТН 204 — 3 діб після відмови\nдеталі"},
    {"at": iso(5), "text": "⚠️ Відмова без зворотного документа: eva_8-1 (eva), ТТН 204 — 3 діб (старіший дубль)"},
    {"at": iso(1), "text": "⚠️ Повернення НП не доїхало: prom_5 (prom), відмова за ТТН 1, зворотна ТТН 2 досі «В дорозі» вже 8 діб"},
    {"at": iso(100), "text": "⚠️ Повернення НП не доїхало: prom_OLD (prom), ..."},
    {"at": iso(1), "text": "⚠️ Інший алерт без нашого шаблону"},
]}
out = h.check_np_return_alerts(snap, now)
ids = sorted(i["id"] for i in out)
chk("два алерти (дубль згорнуто, старіше вікна і чужий відкинуто)", ids == ["vps:np_return:eva_8-1:nodoc", "vps:np_return:prom_5:stuck"])
chk("severity warn (=🟠)", all(i["sev"] == "warn" for i in out))
chk("порожній знімок → порожньо", h.check_np_return_alerts({}, now) == [])
print("\nВСЕ ОК" if not F else f"\nПРОВАЛИ: {F}")
sys.exit(1 if F else 0)
