#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_checkout_field_errors.py — 29.11.2026 (SMM: GA4, мобільний кошик → оформлення 5 з 26; огляд власника на телефоні 360 px):
  (1) Помилка перевірки форми (ім'я без прізвища, телефон не +380…, місто не обране зі списку) показувалась у #checkout-msg ВНИЗУ форми, а фокус стрибав на поле ВГОРІ — на телефоні
      повідомлення було за екраном: покупець бачив лише підсвічене поле без пояснення й думав, що кнопка «не працює». Тепер текст — РЯДКОМ ПІД САМИМ ПОЛЕМ (role=alert, aria-invalid, aria-describedby),
      зникає при введенні; помилка без поля (сервер/мережа/порожній кошик) — прокручуємо до #checkout-msg.
  (2) Поля форми мали 15px → iPhone (Safari) збільшував сторінку при фокусі на полі й «ламав» оформлення; тепер 16px на ≤600 px (також поле пошуку в оверлеї).
Поведінка app.js — у node (vm зі стабами DOM). Без node тест падає ЯВНО."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "site", "assets", "app.js")
CSS = os.path.join(HERE, "site", "assets", "styles.css")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
F = []


def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c:
        F.append(n)


css = open(CSS, encoding="utf-8").read().replace("\r\n", "\n")
chk("CSS: на ≤600 px поля форми мають font-size:16px (без авто-зуму iOS)", re.search(r"@media\(max-width:600px\)\{ \.field input,\.field textarea\{font-size:16px\} \}", css) is not None)
base = css.find(".overlay .obar input{flex:1;")
ovr = css.find("@media(max-width:600px){ .overlay .obar input{font-size:16px} }")
chk("CSS: 16px для поля пошуку в оверлеї стоїть ПІСЛЯ базового правила (15px) — інакше воно перемагає за порядком і зум лишається", base >= 0 and ovr > base)
chk("CSS: стиль помилки поля (.field-err, aria-invalid)", ".field-err{" in css and ".field input[aria-invalid=true]{" in css)

app_src = open(APP, encoding="utf-8").read().replace("\r\n", "\n")
chk("listener input→clearFieldErr зареєстровано ОДИН раз на рівні initCheckout (не всередині submit — без накопичення)",
    app_src.count('form.addEventListener("input", clearFieldErr)') == 1 and app_src.index('form.addEventListener("input", clearFieldErr)') < app_src.index('form.addEventListener("submit"'))
chk("вибір міста зі списку і «Мого міста немає» прибирають рядок помилки міста", app_src.count('wh.placeholder="Номер або адреса відділення"; clearFieldErr();') == 1 and app_src.count('wh.placeholder="Номер відділення"; clearFieldErr();') == 1)
chk("початок submit чистить і рядок під полем (застарілий не висить під час відправки)", 'msg.textContent=""; }\n      clearFieldErr();' in app_src)
chk("рядок помилки поля без role=alert (текст озвучує #checkout-msg; поле має aria-describedby) — без подвійного озвучення", 'd.className="field-err"; d.textContent=t;' in app_src and 'setAttribute("role","alert")' not in app_src.split("function fieldErr")[1].split("function initNpAutocomplete")[0])

node = shutil.which("node")
if not node:
    chk("node доступний (без нього поведінку не перевірити)", False)
else:
    harness = r'''
const fs=require("fs"), vm=require("vm");
const code=fs.readFileSync(process.argv[2],"utf8"); const scenario=process.argv[3];
function store(){ const m={}; return {getItem:k=>(k in m?m[k]:null), setItem:(k,v)=>{m[k]=String(v)}, removeItem:k=>{delete m[k]}}; }
// мінімальний DOM: у кожного елемента є parentNode/insertBefore/removeChild/previousElementSibling, щоб перевірити вставку помилки під полем
const reg={}; function mk(id, parent){
  const h={}; const attrs={}; const kids=[];
  const e={id, value:"", textContent:"", style:{}, disabled:false, className:"", h, attrs, kids, parentNode:parent||null, _focused:0, _scrolled:0,
    classList:{add(){},remove(){},toggle(){},contains(){return false}},
    addEventListener(t,f){(h[t]=h[t]||[]).push(f)}, set innerHTML(v){this._inner=v}, get innerHTML(){return this._inner||""},
    querySelectorAll(){return []}, querySelector(){return null}, closest(){return null},
    getAttribute(k){ return k in attrs?attrs[k]:null }, setAttribute(k,v){ attrs[k]=String(v) }, removeAttribute(k){ delete attrs[k] },
    focus(){ e._focused++; }, scrollIntoView(o){ e._scrolled++; e._scrollOpt=o; },
    insertBefore(n, ref){ const i=ref?kids.indexOf(ref):-1; if(i<0) kids.push(n); else kids.splice(i,0,n); n.parentNode=e; },
    removeChild(n){ const i=kids.indexOf(n); if(i>=0) kids.splice(i,1); n.parentNode=null; },
    get nextSibling(){ const p=e.parentNode; if(!p) return null; const i=p.kids.indexOf(e); return p.kids[i+1]||null; },
    get previousElementSibling(){ const p=e.parentNode; if(!p) return null; const i=p.kids.indexOf(e); return i>0?p.kids[i-1]:null; }
  };
  if(parent){ parent.kids.push(e); } if(id) reg[id]=e; return e; }
const ready=[], docH={}, posts=[];
const wrapName=mk(null), wrapPhone=mk(null), wrapCity=mk(null), formWrap=mk(null);
mk("checkout-form", formWrap); mk("checkout-msg", formWrap); mk("checkout-submit", formWrap);
mk("f-name", wrapName); mk("f-phone", wrapPhone); mk("f-city", wrapCity); mk("f-email", formWrap); mk("f-warehouse", formWrap); mk("ac-city", formWrap); mk("ac-warehouse", formWrap);
["cart-body","cart-summary","cart-badge","cart-aside"].forEach(i=>mk(i, formWrap));
const E=reg;
const doc={addEventListener(t,f){ if(t==="DOMContentLoaded") ready.push(f); else (docH[t]=docH[t]||[]).push(f); }, getElementById(id){ if(E[id]) return E[id]; for(const w of [wrapName,wrapPhone,wrapCity,formWrap]){ const k=w.kids.find(x=>x.id===id); if(k) return k; } return null; },
  querySelector(sel){ if(sel==='input[name="payment"]:checked') return {value:"cod",getAttribute(){return null}}; return null; }, querySelectorAll(){return []},
  body:{addEventListener(){},appendChild(){}}, createElement(tag){ const n=mk(null); n.tagName=tag; return n; }};
const ls=store(), ss=store(); ls.setItem("pt_cart_v1", JSON.stringify({"1":{id:"1",name:"Картина",price:468,photo:"x",qty:2}}));
const fetchStub=function(url, init){ if(String(url).indexOf("api/order")===0){ posts.push(1); return Promise.resolve({ok:false,status:500,json(){return Promise.resolve({error:"Помилка сервера тест"})}}); } return Promise.resolve({ok:true,json(){return Promise.resolve({cities:[],warehouses:[]})}}); };
const ctx={document:doc, localStorage:ls, sessionStorage:ss, console, fetch:fetchStub, navigator:{}, location:{href:"cart.html",pathname:"/cart.html"}, setTimeout, clearTimeout, setInterval(){return 1;}, addEventListener(){}};
ctx.window=ctx; ctx.self=ctx; ctx.matchMedia=function(){ return {matches:false}; };
vm.createContext(ctx); vm.runInContext(code,ctx); ready.forEach(f=>f());
const sleep=ms=>new Promise(x=>setTimeout(x,ms));
const form=E["checkout-form"];
const submit=async()=>{ (form.h.submit||[]).forEach(f=>f({preventDefault(){}})); await sleep(80); };
const errBox=(wrap)=>wrap.kids.find(k=>k.id==="field-err")||null;
(async()=>{
  const out={};
  E["f-warehouse"].value="відділення 5"; E["f-city"].value="Київ";
  if(scenario==="name"){
    E["f-name"].value="Іван"; E["f-phone"].value="0501234567"; await submit();
    const eb=errBox(wrapName); out.errUnderName=!!eb; out.errText=eb?eb.textContent:""; out.errAfterInput=eb?(wrapName.kids.indexOf(eb)===wrapName.kids.indexOf(E["f-name"])+1):false;
    out.role=eb?(eb.attrs.role||null):null; out.ariaInvalid=E["f-name"].attrs["aria-invalid"]; out.describedby=E["f-name"].attrs["aria-describedby"];
    out.focusName=E["f-name"]._focused>0; out.msgScrolled=E["checkout-msg"]._scrolled; out.msgText=E["checkout-msg"].textContent; out.posts=posts.length;
    (form.h.input||[]).forEach(f=>f({}));          // введення ховає помилку (один listener на форму)
    out.errGoneAfterInput=!errBox(wrapName); out.ariaAfter=E["f-name"].attrs["aria-invalid"]||null;
  } else if(scenario==="phone"){
    E["f-name"].value="Іван Петренко"; E["f-phone"].value="123"; await submit();
    const eb=errBox(wrapPhone); out.errUnderPhone=!!eb; out.errText=eb?eb.textContent:""; out.nameHasNoErr=!errBox(wrapName); out.focusPhone=E["f-phone"]._focused>0; out.posts=posts.length;
  } else if(scenario==="twice"){
    E["f-name"].value="Іван"; E["f-phone"].value="0501234567"; await submit(); await submit();
    out.errCount=wrapName.kids.filter(k=>k.id==="field-err").length;                     // повторна помилка не дублює рядок
    E["f-name"].value="Іван Петренко"; E["f-phone"].value="123"; await submit();
    out.nameErrMoved=!errBox(wrapName); out.phoneErr=!!errBox(wrapPhone);                // помилка переїхала на інше поле, стара прибрана
  } else if(scenario==="stale"){
    E["f-name"].value="Іван"; E["f-phone"].value="0501234567"; await submit();
    out.errBefore=!!errBox(wrapName);
    E["f-name"].value="Іван Петренко"; await submit(); await sleep(80);                // без події input (як при виборі зі списку) — початок submit має прибрати стару помилку
    out.errAfterValidSubmit=!!errBox(wrapName); out.ariaAfter=E["f-name"].attrs["aria-invalid"]||null; out.posts=posts.length;
    out.listenersInput=(form.h.input||[]).length;
  } else if(scenario==="server"){
    E["f-name"].value="Іван Петренко"; E["f-phone"].value="0501234567"; await submit(); await sleep(80);
    out.posts=posts.length; out.msgText=E["checkout-msg"].textContent; out.msgScrolled=E["checkout-msg"]._scrolled; out.msgScrollOpt=E["checkout-msg"]._scrollOpt||null;
    out.anyFieldErr=[wrapName,wrapPhone,wrapCity].some(w=>!!errBox(w));                  // помилка без поля — без рядка під полем, лише прокрутка до повідомлення
  }
  console.log(JSON.stringify(out));
})();
'''
    tmp = tempfile.mkdtemp()
    hf = os.path.join(tmp, "h.js")
    open(hf, "w", encoding="utf-8").write(harness)

    def run(sc):
        r = subprocess.run([node, hf, APP, sc], capture_output=True, text=True, encoding="utf-8", timeout=60)
        try:
            return json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            print("   харнес:", r.stdout[-300:], r.stderr[-500:])
            return None

    o = run("name")
    if o is None:
        chk("[ім'я] харнес відпрацював", False)
    else:
        chk("[ім'я без прізвища] рядок помилки ПРЯМО ПІД полем імені з поясненням", o["errUnderName"] and "ім" in o["errText"] and o["errAfterInput"])
        chk("[ім'я] aria-invalid=true, aria-describedby вказує на рядок, role=alert НЕМАЄ (без подвійного озвучення)", o["role"] is None and o["ariaInvalid"] == "true" and o["describedby"] == "field-err")
        chk("[ім'я] фокус на полі, запит НЕ відправлено, текст лишився й у #checkout-msg, до повідомлення не прокручуємо (поле і є пояснення)", o["focusName"] and o["posts"] == 0 and "ім" in o["msgText"] and o["msgScrolled"] == 0)
        chk("[ім'я] введення тексту прибирає помилку й aria-invalid", o["errGoneAfterInput"] and o["ariaAfter"] is None)
    o = run("phone")
    chk("[телефон «123»] помилка під полем ТЕЛЕФОНУ, у імені її нема, фокус на телефоні, запиту нема", o is not None and o["errUnderPhone"] and "телефон" in o["errText"] and o["nameHasNoErr"] and o["focusPhone"] and o["posts"] == 0)
    o = run("twice")
    chk("[повторна помилка] рядок не дублюється; при помилці в іншому полі стара прибирається", o is not None and o["errCount"] == 1 and o["nameErrMoved"] and o["phoneErr"])
    o = run("stale")
    chk("[застаріла помилка] після виправлення й нового submit рядок під полем зникає навіть без події input; aria-invalid знято", o is not None and o["errBefore"] and o["errAfterValidSubmit"] is False and o["ariaAfter"] is None and o["posts"] == 1)
    chk("[listener-и] після кількох submit на формі рівно один input-обробник (без накопичення)", o is not None and o["listenersInput"] == 1)
    o = run("server")
    chk("[помилка сервера без поля] запит пішов, текст у #checkout-msg, до нього прокручуємо (center), рядка під полем нема",
        o is not None and o["posts"] == 1 and "сервера" in o["msgText"] and o["msgScrolled"] >= 1 and o["msgScrollOpt"] and o["msgScrollOpt"].get("block") == "center" and o["anyFieldErr"] is False)

print()
if F:
    print(f"FAILED ({len(F)}):")
    for n in F:
        print("  -", n)
    sys.exit(1)
print("ALL OK")
