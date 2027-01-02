# -*- coding: utf-8 -*-
"""02.01.2027 (сигнал SMM): 1) опис для сніпета картки з хибним текстом постачальника — наш текст; 2) підпис поста без «Іграшка…», коли тип товару невідомий."""
import sys
from pathlib import Path
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).parent
sys.path.insert(0, str(HERE / "site"))
import build_site as bs
import social_auto_poster as sp

F = []


def chk(name, cond):
    print(("OK  " if cond else "FAIL") + " " + name)
    if not cond:
        F.append(name)


bs._load_product_texts()
wrong = "Набір стильних татуювань-перебивок. В упаковці 1 аркуш із патріотичними татуюваннями. Спосіб застосування: вирізати й наклеїти."
for gate in (False, True):
    bs.SNIPPET_OWN_TEXT = gate
    chk(f"212681: наш текст (ворота={gate})", bs.snippet_use_own_text(wrong, "212681", "Тату"))
    chk(f"інший id з тим самим описом — як було (ворота={gate})", not bs.snippet_use_own_text(wrong, "999999999", "Тату"))
chk("у нашому тексті нема «патріот»", "патріот" not in bs._product_text_first_para("212681").lower())

p = {"sku": "212681", "name": "Тимчасові тату-перебивки \"Акварельні квіти\"", "price": "161", "url": "https://plutustoys.com.ua/product-212681.html"}
for pl in ("fb", "ig"):
    cap = sp.build_caption(p, pl)
    chk(f"{pl}: нема «Іграшка» на тату", "грашк" not in cap.split("#")[0].lower().replace("іграшки-антистрес", ""))
    chk(f"{pl}: нема порожнього рядка", "\n\n" not in cap)
bear = dict(p, sku="1", name="М'який ведмедик")
chk("відомий тип — речення про користь лишилось", any(v in sp.build_caption(bear, "fb") for vs in sp.CATEGORY_BENEFIT.values() for v in vs))

print("FAILED:" if F else "ALL OK", F if F else "")
sys.exit(1 if F else 0)
