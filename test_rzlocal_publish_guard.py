"""Захист публікації feed-data у run_rozetka_local._publish (інцидент 26.12.2026 20:25: дерево стало з 2 файлів замість 37).
Без мережі: _run підміняється, перевіряємо — push НЕ викликається, коли чужих фідів замало, і викликається, коли норма."""
import sys
import types
import tempfile
from pathlib import Path

import run_rozetka_local as rz

fails = 0


def chk(name, cond):
    global fails
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        fails += 1


def run_case(tracked_files, fetch_rc=0, origin_files=None):
    calls = []

    def fake_run(cmd, cwd=None, check=False, quiet=False):
        calls.append(cmd[1] if cmd[0] == "git" else cmd[0])
        r = types.SimpleNamespace(returncode=0, stdout="")
        if cmd[:2] == ["git", "fetch"]:
            r.returncode = fetch_rc
            if check and fetch_rc != 0:
                raise RuntimeError("fetch впав")
        if cmd[:2] == ["git", "ls-files"]:
            r.stdout = "\n".join(tracked_files)
        if cmd[:2] == ["git", "ls-tree"]:
            r.stdout = "\n".join(origin_files if origin_files is not None else tracked_files)
        return r

    tmp = Path(tempfile.mkdtemp())
    feed = tmp / "rozetka_feed.xml"
    feed.write_bytes(b"<x/>")
    old = (rz._run, rz._git_token, rz.FEED_FILE, rz.STATIC_SEL)
    rz._run, rz._git_token, rz.FEED_FILE, rz.STATIC_SEL = fake_run, (lambda: "tok"), feed, tmp / "none.json"
    err = None
    try:
        rz._publish(False)
    except RuntimeError as e:
        err = str(e)
    finally:
        rz._run, rz._git_token, rz.FEED_FILE, rz.STATIC_SEL = old
    return calls, err


origin = ["feeds/rozetka_feed.xml", "rozetka_static_selection.json"] + [f"feeds/f{i}.xml" for i in range(12)] + [f"media/m{i}.mp4" for i in range(21)]
two = ["feeds/rozetka_feed.xml", "rozetka_static_selection.json"]
calls, err = run_case(two, origin_files=origin)
chk("2 файли проти 35 в origin → RuntimeError, push не викликано", err and "захист" in err and "push" not in calls)
calls, err = run_case(origin, origin_files=origin)
chk("повний restore → push викликано", err is None and "push" in calls)
calls, err = run_case(origin, fetch_rc=1, origin_files=origin)
chk("fetch впав → помилка до push", err is not None and "push" not in calls)
calls, err = run_case(origin[:-1], origin_files=origin)
chk("не вистачає 1 файла → заблоковано", err is not None and "push" not in calls)
calls, err = run_case([], origin_files=[])
chk("порожній origin → заблоковано", err is not None and "push" not in calls)
print("ALL OK" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
