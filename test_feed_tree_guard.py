"""feed_tree_guard.sh: захист публікацій feed-data (інцидент 26.12.2026). Без мережі: «origin» — локальний репо."""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "feed_tree_guard.sh").replace("\\", "/")
fails = 0


def chk(name, cond):
    global fails
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        fails += 1


def sh(cmd, cwd, env=None):
    e = dict(os.environ)
    e.update(env or {})
    return subprocess.run(["bash", "-c", cmd], cwd=cwd, capture_output=True, text=True, env=e)


def make_origin(files):
    d = tempfile.mkdtemp()
    sh("git init -q && git checkout -q -b feed-data && git config user.email a@b && git config user.name t", d)
    for f in files:
        p = os.path.join(d, f)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").write("x")
    sh("git add -A && git commit -q -m c", d)
    return d.replace("\\", "/")


def restore(origin, extra=""):
    w = tempfile.mkdtemp()
    sh(f"git init -q && git remote add origin '{origin}' && git fetch -q --depth 1 origin feed-data 2>/dev/null || true; "
       "git checkout -q --orphan feed-data; git checkout origin/feed-data -- . 2>/dev/null || true; " + extra, w)
    return w


def guard(w, env=None):
    return sh(f". '{GUARD}'; feed_tree_guard", w, env)


files = ["feeds/a.xml", "feeds/b.xml", "feeds/c.xml", "media/m.mp4", "own.json"]
o = make_origin(files)
w = restore(o)
chk("повний restore → 0", guard(w).returncode == 0)
w2 = restore(o, "git rm -q --cached feeds/b.xml media/m.mp4")
r = guard(w2)
chk("неповний restore → 1 і повідомлення", r.returncode == 1 and "неповний" in r.stderr)
w3 = restore("/nonexistent/path/repo")
r = guard(w3)
chk("fetch не вдався (origin/feed-data немає) → 1", r.returncode == 1 and "fetch не вдався" in r.stderr)
r = guard(w3, {"FEED_TREE_GUARD_SKIP": "1"})
chk("FEED_TREE_GUARD_SKIP=1 → 0", r.returncode == 0)
o2 = make_origin(files)
sh("git rm -q -r . && git commit -q -m empty --allow-empty", o2)
w4 = restore(o2)
chk("порожня гілка origin → 1", guard(w4).returncode == 1)
print("ALL OK" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
