#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_checkout_funnel_events.py — 28.11.2026 (власник: «п.2 та виправлення GA4»). Дві зміни в site/assets/app.js, форма оформлення:
  (1) Поле «Відділення Нової Пошти» показує перші відділення міста ОДРАЗУ після вибору міста (і при фокусі на порожнє поле) — раніше список з'являвся лише після першого
      надрукованого символу, і покупець, що не знає номера/адреси, бачив порожнє поле (Apache 14–27.11: з 18 покинутих кошиків до довідника дійшов 1).
  (2) Кроки воронки оформлення в GA4 (без персональних даних — лише імена подій і службові параметри): checkout_city_picked {via:list|manual}, checkout_warehouse_picked {via:list},
      checkout_error {field:name|phone|city|server}, add_shipping_info + add_payment_info (форма пройшла перевірку, перед POST /api/order); begin_checkout і purchase — були.
Поведінка перевіряється в node (vm зі стабами DOM). Без node тест падає ЯВНО."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "site", "assets", "app.js")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


src = open(APP, encoding="utf-8").read().replace("\r\n", "\n")

# ── статика: події на місці й не несуть персональних даних ──
chk("checkout_city_picked: список і «Мого міста немає» (via list/manual)", 'trackRaw("checkout_city_picked", {via:"list"})' in src and 'trackRaw("checkout_city_picked", {via:"manual"})' in src)
chk("checkout_warehouse_picked (via list)", 'trackRaw("checkout_warehouse_picked", {via:"list"})' in src)
chk("checkout_error для name/phone/city/server", all(f'trackRaw("checkout_error", {{field:"{x}"' in src for x in ("name", "phone", "city", "server")))
chk("add_shipping_info і add_payment_info шлються ПЕРЕД POST /api/order", 0 < src.index('track("add_shipping_info"') < src.index('track("add_payment_info"') < src.index('fetch("api/order"'))
ev_calls = re.findall(r'trackRaw\("checkout_[^;]*;|track\("add_(?:shipping|payment)_info"[^;]*;', src)
chk("події кроків не передають значення полів (ім'я, телефон, місто, відділення, email)",
    len(ev_calls) >= 8 and not any(re.search(r'\.value|f-name|f-phone|f-email|city_name|warehouse_name', c) for c in ev_calls))
chk("відділення: список одразу — focus-обробник викликає loadWarehouses(\"\") лише при обраному місті й порожньому полі",
    re.search(r'wh\.addEventListener\("focus", function\(\)\{\s*if\(!selectedCityRef \|\| wh\.value\.trim\(\) \|\| acWh\.innerHTML\) return;\s*loadWarehouses\(""\);', src) is not None)

node = shutil.which("node")
if not node:
    chk("node доступний (без нього поведінку не перевірити)", False)
else:
    harness = r'''
const fs=require("fs"), vm=require("vm");
const code=fs.readFileSync(process.argv[2],"utf8");
function mk(id){ const h={}; const e={id, value:"", disabled:false, placeholder:"", style:{}, h, _html:"", opts:[],
  addEventListener(t,f){ (h[t]=h[t]||[]).push(f); },
  setAttribute(){}, closest(){return null}, getAttribute(){return null},
  focus(){ e.focused=(e.focused||0)+1; (h.focus||[]).forEach(f=>f.call(e)); },
  querySelectorAll(){ return e.opts; } };
  Object.defineProperty(e,"innerHTML",{ get(){return e._html}, set(v){ e._html=v; e.opts=[];
    const rx=/data-i="(-?\d+)"/g; let m; while((m=rx.exec(v))){ const i=m[1]; const o={h:{}, addEventListener(t,f){ (o.h[t]=o.h[t]||[]).push(f); }, getAttribute(){return i}}; e.opts.push(o); } } });
  return e; }
const E={}; ["f-city","ac-city","f-warehouse","ac-warehouse"].forEach(i=>E[i]=mk(i));
E["f-warehouse"].disabled=true;
const ready=[]; const gt=[];
const doc={addEventListener(t,f){ if(t==="DOMContentLoaded") ready.push(f); }, getElementById(id){return E[id]||null},
  querySelector(){return null}, querySelectorAll(){return []}, body:{addEventListener(){}}, createElement(){return {style:{}}}};
const urls=[];
const mode=process.argv[3];
const fetchStub=function(u){ urls.push(u);
  if(u.indexOf("api/np/city")===0) return Promise.resolve({ok:true,json(){return Promise.resolve({cities:[{name:"Київ",area:"Київська",ref:"r1"}]})}});
  return Promise.resolve({ok:true,json(){return Promise.resolve({warehouses:[{description:"Відділення №1: вул. Пирогівський шлях, 135", number:"1", ref:"w1"},{description:"Відділення №2", number:"2", ref:"w2"}]})}}); };
const win={PT_ANALYTICS:{ga4:true}, gtag:function(){ gt.push(Array.prototype.slice.call(arguments)); }};
const ctx={window:win,document:doc,localStorage:{getItem(){return null},setItem(){}},sessionStorage:{getItem(){return null},setItem(){}},console,fetch:fetchStub,navigator:{},setTimeout,clearTimeout};
ctx.self=ctx; vm.createContext(ctx); vm.runInContext(code,ctx);
ready.forEach(f=>f());
const city=E["f-city"], wh=E["f-warehouse"], acC=E["ac-city"], acW=E["ac-warehouse"];
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const down=(o)=>(o.h.mousedown||[]).forEach(f=>f({preventDefault(){}}));
(async()=>{
  const out={};
  city.value="Київ"; (city.h.input||[]).forEach(f=>f.call(city)); await sleep(500);
  out.cityOpts=acC.opts.length;
  if(mode==="list"){
    down(acC.opts[0]); await sleep(300);                       // вибір міста зі списку → wh.focus() → список відділень без друку
    out.whFocused=wh.focused||0;
    out.whUrls=urls.filter(u=>u.indexOf("api/np/warehouse")===0);
    out.whOpts=acW.opts.length;
    down(acW.opts[0]); await sleep(50);                        // вибір відділення
    out.whValue=wh.value;
  } else {
    down(acC.opts[acC.opts.length-1]); await sleep(300);       // «Мого міста немає в списку» (data-i=-1 — останній)
    out.whFocused=wh.focused||0;
    out.whUrls=urls.filter(u=>u.indexOf("api/np/warehouse")===0);
    out.whOpts=acW.opts.length;
  }
  out.events=gt.filter(a=>a[0]==="event").map(a=>[a[1], a[2]]);
  console.log(JSON.stringify(out));
})();
'''
    tmp = tempfile.mkdtemp()
    hf = os.path.join(tmp, "h.js")
    open(hf, "w", encoding="utf-8").write(harness)
    for mode in ("list", "manual"):
        r = subprocess.run([node, hf, APP, mode], capture_output=True, text=True, encoding="utf-8", timeout=60)
        try:
            o = json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            chk(f"[{mode}] харнес відпрацював (stdout={r.stdout[-200:]!r} stderr={r.stderr[-300:]!r})", False)
            continue
        names = [e[0] for e in o["events"]]
        chk(f"[{mode}] довідник міст дав підказки", o["cityOpts"] >= 2 or (mode == "list" and o["cityOpts"] >= 1))
        if mode == "list":
            chk("[list] після вибору міста поле відділення отримало фокус", o["whFocused"] >= 1)
            chk("[list] без жодного надрукованого символу запитано відділення міста (q порожній, city_ref обраного міста)",
                any("city_ref=r1" in u and u.endswith("&q=") for u in o["whUrls"]))
            chk("[list] перші відділення показано у випадайці", o["whOpts"] == 2)
            chk("[list] вибір відділення заповнив поле", o["whValue"].startswith("Відділення №1"))
            chk("[list] події GA4: checkout_city_picked(list) і checkout_warehouse_picked(list)",
                ["checkout_city_picked", {"via": "list"}] in o["events"] and ["checkout_warehouse_picked", {"via": "list"}] in o["events"])
        else:
            chk("[manual] «Мого міста немає»: запиту відділень НЕМАЄ (нема CityRef) — ручний ввід лишається як був", o["whUrls"] == [] and o["whOpts"] == 0)
            chk("[manual] подія checkout_city_picked(manual)", ["checkout_city_picked", {"via": "manual"}] in o["events"])
        chk(f"[{mode}] жодна подія не несе значень полів", all(not any(isinstance(v, str) and ("Київ" in v or "Відділення" in v) for v in e[1].values()) for e in o["events"]))

print()
if F:
    print(f"FAILED ({len(F)}):")
    for n in F:
        print("  -", n)
    sys.exit(1)
print("ALL OK")
