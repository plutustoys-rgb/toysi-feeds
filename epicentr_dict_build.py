"""Пакує словники PIM Епіцентру з локальної теки epicentr_market/ (ноутбук; дані з Merchant API) у epicentr_dict/*.gz для git/VPS.

Що пакуємо: pim_options.json (бренди/країни/міри), attr_sets.jsonl (обов'язкові характеристики й опції наборів), leaf_paths.json
(шляхи листових категорій). Це публічні довідники PIM (без токенів і фінансів). Ціни ринку сюди НЕ входять — вони окремо
(гілка epicentr-market-data, `epicentr_market_publish.py`).

Запуск:  python epicentr_dict_build.py [--src epicentr_market] [--dst epicentr_dict]
"""
import argparse
import gzip
import os
import sys

FILES = ("pim_options.json", "attr_sets.jsonl", "leaf_paths.json")


def pack(src: str, dst: str) -> int:
    os.makedirs(dst, exist_ok=True)
    rc = 0
    for name in FILES:
        sp = os.path.join(src, name)
        if not os.path.isfile(sp) or os.path.getsize(sp) == 0:
            print(f"нема або порожній: {sp}", file=sys.stderr)
            rc = 1
            continue
        with open(sp, "rb") as f:
            raw = f.read()
        out = os.path.join(dst, name + ".gz")
        with open(out + ".tmp", "wb") as f:
            f.write(gzip.compress(raw, 9, ))
        os.replace(out + ".tmp", out)
        print(f"{name}: {len(raw)} -> {os.path.getsize(out)} байт")
    return rc


def main(argv=None) -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--src", default=os.path.join(here, "epicentr_market"))
    ap.add_argument("--dst", default=os.path.join(here, "epicentr_dict"))
    a = ap.parse_args(argv)
    return pack(a.src, a.dst)


if __name__ == "__main__":
    sys.exit(main())
