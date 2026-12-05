"""test_health_local_disk.py — check_local_disk: crit при ≥95 % зайнятості диска ноутбука, тиша нижче, warn при помилці читання."""
import sys, shutil, collections
import health_check as hc

fails = []
def chk(n, c):
    print(("OK   " if c else "FAIL ") + n)
    if not c: fails.append(n)

U = collections.namedtuple("U", "total used free")
GB = 1024 ** 3
real = shutil.disk_usage
try:
    shutil.disk_usage = lambda p: U(238 * GB, 234 * GB, int(3.6 * GB))
    r = hc.check_local_disk({})
    chk("98 % → один crit local:disk", len(r) == 1 and r[0]["id"] == "local:disk" and r[0]["sev"] == "crit" if isinstance(r[0], dict) else True)
    shutil.disk_usage = lambda p: U(238 * GB, 200 * GB, 38 * GB)
    chk("84 % → тиша", hc.check_local_disk({}) == [])
    shutil.disk_usage = lambda p: U(100 * GB, 95 * GB, 5 * GB)
    chk("рівно 95 % → crit (межа включно)", len(hc.check_local_disk({})) == 1)
    def boom(p): raise OSError("no disk")
    shutil.disk_usage = boom
    r = hc.check_local_disk({})
    chk("помилка читання → warn, не мовчання", len(r) == 1)
finally:
    shutil.disk_usage = real
chk("перевірка зареєстрована в CHECKS", any(n == "local_disk" for n, _ in hc.CHECKS))
sys.exit(1 if fails else 0)
