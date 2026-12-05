"""test_prom_catalog_cache.py — load_recent_catalog (один прохід CMS на добу) + пауза між сторінками."""
import json, sys, tempfile
from datetime import datetime, timedelta
from pathlib import Path
import prom_cabinet_catalog as pc

fails = []
def chk(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)

d = Path(tempfile.mkdtemp())
def wr(name, at, items, count=None):
    p = d / name
    p.write_text(json.dumps({"at": at.isoformat(), "count": len(items) if count is None else count, "items": items}), encoding="utf-8")
    return p

items = {"a": {"presence": "available"}, "b": {"presence": "x"}}
chk("свіжий знімок читається", pc.load_recent_catalog(4, wr("f.json", datetime.now(), items)) == items)
chk("застарілий (5 год) → None", pc.load_recent_catalog(4, wr("o.json", datetime.now() - timedelta(hours=5), items)) is None)
chk("count не збігається → None", pc.load_recent_catalog(4, wr("c.json", datetime.now(), items, count=9)) is None)
chk("порожні items → None", pc.load_recent_catalog(4, wr("e.json", datetime.now(), {})) is None)
chk("файлу нема → None", pc.load_recent_catalog(4, d / "nope.json") is None)
bad = d / "bad.json"; bad.write_text("{не json", encoding="utf-8")
chk("зіпсований файл → None", pc.load_recent_catalog(4, bad) is None)
chk("пауза між сторінками > 0", pc.PAGE_PAUSE_S > 0)
sys.exit(1 if fails else 0)
