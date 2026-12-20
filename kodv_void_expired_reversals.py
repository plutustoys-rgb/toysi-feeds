# -*- coding: utf-8 -*-
"""kodv_void_expired_reversals.py — компенсація ХИБНИХ сторно reason="expired" у kodv_ledger.jsonl (PR #2918, 20.12.2026).

Чому: «expired» = Toysi через 40 днів віддає status 503, а не повернення; до PR #2918 daily_report сторнував такі замовлення на 39–41-й день.
Що робить: на кожен запис {"type":"reversal","reason":"expired"} без пари дописує рядок {"type":"reversal_void","voids":"<platform>:<order_id>:<date>",
"order_id","platform","amount":+revenue,"revenue":+,"graph6_cogs":+,"graph9_commission":+,"reason":...,"fixed_in":"PR #2918","date"}. Сума reversal + void = 0.
Нічого не видаляє й не переписує: лише дописує (a). Ідемпотентно (пара шукається за ключем voids). За замовчуванням DRY-RUN; --apply потребує слова власника
(запис на VPS). Перед записом копія файлу kodv_ledger.jsonl.bak_void_<час>.

Запуск (VPS): ./venv/bin/python3 kodv_void_expired_reversals.py [--apply] [--file шлях]"""
import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
VOID_REASON = "expired=Toysi 503 після 40 днів, не повернення"
FIXED_IN = "PR #2918"


def _read(path: Path):
    out = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def _key(e: dict) -> str:
    return f"{e.get('platform')}:{e.get('order_id')}:{e.get('date')}"


def build_voids(entries: list, today: str) -> list:
    already = {e.get("voids") for e in entries if e.get("type") == "reversal_void"}
    voids = []
    seen = {}
    for e in entries:
        if e.get("type") != "reversal" or e.get("reason") != "expired":
            continue
        base = _key(e)
        seen[base] = seen.get(base, 0) + 1
        k = base if seen[base] == 1 else f"{base}#{seen[base]}"      # два сторно одного замовлення в один день — різні ключі
        if k in already:
            continue
        already.add(k)
        rev = -float(e.get("revenue") or 0)
        voids.append({
            "date": today, "type": "reversal_void", "voids": k, "order_id": e.get("order_id"), "platform": e.get("platform"), "product": e.get("product", ""), "reversal_date": e.get("date"),
            "amount": round(rev, 2), "revenue": round(rev, 2),
            "graph6_cogs": round(-float(e.get("graph6_cogs") or 0), 2),
            "graph9_commission": round(-float(e.get("graph9_commission") or 0), 2),
            "reason": VOID_REASON, "fixed_in": FIXED_IN,
        })
    return voids


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--file", default=str(HERE / "kodv_ledger.jsonl"))
    a = ap.parse_args(argv)
    path = Path(a.file)
    if not path.exists():
        print(f"нема файлу {path}")
        return 1
    voids = build_voids(_read(path), datetime.now().strftime("%Y-%m-%d"))
    total = round(sum(v["amount"] for v in voids), 2)
    print(f"{'APPLY' if a.apply else 'DRY-RUN'}: хибних сторно expired без пари: {len(voids)}, сума компенсації: {total}")
    if not a.apply or not voids:
        return 0
    bak = path.with_name(path.name + ".bak_void_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    shutil.copy2(path, bak)
    with path.open("rb") as rf:
        rf.seek(0, 2)
        ends_nl = rf.tell() == 0
        if not ends_nl:
            rf.seek(-1, 2)
            ends_nl = rf.read(1) == b"\n"
    with path.open("a", encoding="utf-8", newline="") as f:
        if not ends_nl:
            f.write("\n")          # файл без фінального \n: інакше перший доданий рядок склеїться з останнім наявним і пошкодить обидва
        f.write("".join(json.dumps(v, ensure_ascii=False) + "\n" for v in voids))
    print(f"дописано {len(voids)} рядків; резервна копія {bak.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
