#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_trustpilot_verification.py — 18.12.2026 (SEO): одноразовий мета-тег підтвердження домену Trustpilot лише в <head> головної."""
import os
import sys
import tempfile
from pathlib import Path

os.environ["AUDIT_NO_TELEGRAM"] = "1"
HERE = Path(__file__).parent
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(HERE / "site"))
sys.path.insert(0, str(HERE))
import build_site as bs  # noqa: E402

F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


TAG = '<meta name="trustpilot-one-time-domain-verification-id" content="085e0475-f52c-4590-927e-6c3d7167aa16"/>'
tmp = tempfile.mkdtemp()
bs.OUT = tmp
bs._write("index.html", bs.page("Тест", "<p>x</p>", canonical="index.html"))
bs._write("other.html", bs.page("Тест", "<p>x</p>", canonical="other.html"))
home = (Path(tmp) / "index.html").read_text(encoding="utf-8")
other = (Path(tmp) / "other.html").read_text(encoding="utf-8")
chk("головна: тег Trustpilot у <head>, рівно один", home.split("</head>")[0].count(TAG) == 1 and home.count("trustpilot-one-time") == 1)
chk("інші сторінки: тега Trustpilot нема", "trustpilot" not in other)
chk("головна: теги Meta/Pinterest/GSC лишились", all(x in home.split("</head>")[0] for x in ("facebook-domain-verification", "p:domain_verify", "google-site-verification")))
print()
if F:
    print(f"FAILED ({len(F)}):")
    sys.exit(1)
print("ALL OK")
