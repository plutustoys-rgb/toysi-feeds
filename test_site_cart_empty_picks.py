#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_cart_empty_picks.py — 29.11.2026 (SMM, GA4: 6 сеансів із chatgpt.com прямо на /cart.html): порожній кошик був глухим кутом («Кошик порожній. Оберіть іграшки в каталозі»).
Тепер у cart.html статично є секція #cart-empty-picks («Популярне зараз», ті самі перевірені картки, що на головній), атрибут hidden; app.js показує її ЛИШЕ коли кошик порожній і ховає, коли в кошику є товари.
Інваріанти: (1) write_cart() без picks — як було (секції немає); (2) з picks — секція є й схована за замовчуванням (без JS не видно, не заважає оформленню); (3) порожній кошик → hidden=false;
(4) кошик із товаром → hidden=true; (5) сторінка без секції (старий HTML) — без винятку; (6) CSS: .err-picks[hidden]{display:none}; (7) build() один раз рахує _pop_picks і дає його і кошику, і сторінці помилки."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["AUDIT_NO_TELEGRAM"] = "1"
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


def render(**kw):
    out = tempfile.mkdtemp()
    bs.OUT = out
    bs.write_cart(addons=[], **kw)
    return (Path(out) / "cart.html").read_text(encoding="utf-8")


h0 = render()
chk("без picks: секції немає, кошик як був", "cart-empty-picks" not in h0 and 'id="cart-body"' in h0)
orig = bs.grid
bs.grid = lambda prods, eager_n=0, badge=False, buy=False: '<div class="grid">MARK-' + ",".join(str(p["id"]) for p in prods) + "</div>"
try:
    h1 = render(picks=[{"id": "111"}, {"id": "222"}])
finally:
    bs.grid = orig
m = re.search(r'<section id="cart-empty-picks"[^>]*>.*?</section>', h1, re.S)
chk("з picks: секція «Популярне зараз» із сіткою", m is not None and "Популярне зараз" in m.group(0) and "MARK-111,222" in m.group(0))
chk("секція схована за замовчуванням (атрибут hidden)", m is not None and re.match(r"<section[^>]*\shidden[\s>]", m.group(0)) is not None)

css = (HERE / "site" / "assets" / "styles.css").read_text(encoding="utf-8")
chk("CSS: .err-picks[hidden]{display:none} (hidden не перебивається display секції)", ".err-picks[hidden]{display:none}" in css)

src = (HERE / "site" / "build_site.py").read_text(encoding="utf-8").replace("\r\n", "\n")
chk("build(): _pop_picks рахується один раз і йде і в write_cart, і в write_404", src.count("_pop_picks = _demand_ok(toysi_prods)[:6]") == 1 and "write_cart(_cart_addons(toysi_prods), picks=_pop_picks)" in src and "write_404(picks=_pop_picks," in src)

node = shutil.which("node")
if not node:
    chk("node доступний (без нього поведінку не перевірити)", False)
else:
    harness = r'''
const fs=require("fs"), vm=require("vm");
const code=fs.readFileSync(process.argv[2],"utf8"); const cartJson=process.argv[3]; const withSection=process.argv[4]==="1";
function store(){ const m={}; return {getItem:k=>(k in m?m[k]:null), setItem:(k,v)=>{m[k]=String(v)}, removeItem:k=>{delete m[k]}}; }
function el(id){ const h={}; const e={id,value:"",textContent:"",_inner:"",style:{},disabled:false,hidden:true,classList:{add(){},remove(){},toggle(){},contains(){return false}},addEventListener(t,f){(h[t]=h[t]||[]).push(f)},h,
  set innerHTML(v){this._inner=v}, get innerHTML(){return this._inner}, querySelectorAll(){return []}, querySelector(){return null}, closest(){return null}, getAttribute(){return null}, setAttribute(){}, focus(){}}; return e; }
const ls=store(), ss=store(); ls.setItem("pt_cart_v1", cartJson);
const E={}, ready=[], docH={};
["cart-body","cart-summary","checkout-form","checkout-msg","checkout-submit","f-name","f-phone","f-email","f-city","f-warehouse","ac-city","ac-warehouse","cart-badge","cart-aside","aside-items","aside-goods","aside-total","ship-today","sum-goods","sum-delivery","sum-total","cod-limit-note","checkout-title"].forEach(i=>E[i]=el(i));
if(withSection) E["cart-empty-picks"]=el("cart-empty-picks");
const doc={addEventListener(t,f){ if(t==="DOMContentLoaded") ready.push(f); else (docH[t]=docH[t]||[]).push(f); }, getElementById(id){return E[id]||null}, querySelector(sel){ if(sel==='input[name="payment"]:checked') return {value:"cod"}; return null; },
  querySelectorAll(){return []}, body:{addEventListener(t,f){ (docH[t]=docH[t]||[]).push(f); },appendChild(){}}, createElement(){return {style:{},appendChild(){}}}};
const ctx={document:doc, localStorage:ls, sessionStorage:ss, console, fetch(){return Promise.resolve({ok:true,json(){return Promise.resolve({})}})}, navigator:{}, location:{href:"cart.html",pathname:"/cart.html"}, setTimeout, clearTimeout, setInterval(){return 1;}, addEventListener(){}};
ctx.window=ctx; ctx.self=ctx; ctx.matchMedia=function(){ return {matches:false}; };
vm.createContext(ctx); vm.runInContext(code,ctx);
let err=null; try{ ready.forEach(f=>f()); }catch(e){ err=String(e); }
console.log(JSON.stringify({err, hidden: withSection ? E["cart-empty-picks"].hidden : null, body:E["cart-body"].innerHTML.slice(0,500)}));
'''
    tmp = tempfile.mkdtemp()
    hf = os.path.join(tmp, "h.js")
    open(hf, "w", encoding="utf-8").write(harness)
    app = str(HERE / "site" / "assets" / "app.js")

    def run(cart, with_section=True):
        r = subprocess.run([node, hf, app, json.dumps(cart), "1" if with_section else "0"], capture_output=True, text=True, encoding="utf-8", timeout=60)
        try:
            return json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            print("   харнес:", r.stdout[-300:], r.stderr[-400:])
            return None

    good = {"1": {"id": "1", "name": "Картина", "price": 468, "photo": "x", "qty": 2}}
    o = run({})
    chk("порожній кошик: «Популярне зараз» показано (hidden=false), без винятків", o is not None and o["err"] is None and o["hidden"] is False and "порожній" in o["body"])
    o = run(good)
    chk("кошик із товаром: «Популярне зараз» сховано (hidden=true), без винятків", o is not None and o["err"] is None and o["hidden"] is True)
    o = run({}, with_section=False)
    chk("сторінка без секції (старий HTML): порожній кошик без винятку", o is not None and o["err"] is None and "порожній" in o["body"])

print()
if F:
    print(f"FAILED ({len(F)}):")
    for n in F:
        print("  -", n)
    sys.exit(1)
print("ALL OK")
