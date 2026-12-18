#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_site_cat_intro_clamp.py — 29.11.2026 (огляд власника: на телефоні вступний SEO-текст категорії займав ≈1/3 першого екрана й відсував товари; відскок 60 %).
app.js initCatIntroClamp: ТІЛЬКИ на ≤600 px і лише для довгого вступу (≥220 знаків без рядка «Також шукають») — згортає до 3 рядків із кнопкою «Читати далі»/«Згорнути».
Інваріанти: (1) текст лишається в HTML (індексується) — JS нічого не видаляє, лише додає класи й кнопку; (2) рядок p.cat-alt («Також шукають…», SEO 19.10 «видимий») НЕ згортається;
(3) на широкому екрані, без matchMedia, з коротким текстом, без .cat-intro — нічого не змінюється; (4) повторний виклик не дублює кнопку; (5) подія GA4 cat_intro_expand без PII — лише при розгортанні;
(6) CSS: згортання діє тільки під .cat-intro--clamp:not(.open) (без JS — як було), решта p сховані лише в згорнутому стані, кнопка має зону дотику ≥32 px.
Поведінка в node (vm зі стабами DOM). Без node тест падає ЯВНО."""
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
chk("CSS: ховає наступні абзаци лише в згорнутому стані (.cat-intro--clamp:not(.open) .cat-intro-p ~ .cat-intro-p)", ".cat-intro--clamp:not(.open) .cat-intro-p ~ .cat-intro-p{display:none}" in css)
chk("CSS: перший абзац обрізається до 3 рядків лише в згорнутому стані", re.search(r"\.cat-intro--clamp:not\(\.open\) \.cat-intro-p\{[^}]*-webkit-line-clamp:3", css) is not None)
chk("CSS: кнопка «Читати далі» має зону дотику ≥32 px", re.search(r"\.cat-intro-more\{[^}]*min-height:32px", css) is not None)
chk("CSS: жодне правило не ховає .cat-alt", "cat-alt" not in re.search(r"/\* 29\.11: на телефоні вступ.*?\n(.*?\n){3}", css, re.S).group(0).split("*/")[1])

node = shutil.which("node")
if not node:
    chk("node доступний (без нього поведінку не перевірити)", False)
else:
    harness = r'''
const fs=require("fs"), vm=require("vm");
const code=fs.readFileSync(process.argv[2],"utf8");
const scen=JSON.parse(process.argv[3]);
function cls(){ const s=new Set(); return {add(c){s.add(c)}, remove(c){s.delete(c)}, contains(c){return s.has(c)}, toggle(c){ if(s.has(c)){s.delete(c);return false;} s.add(c);return true; }, _s:s}; }
function P(text,isAlt){ const e={textContent:text, classList:cls(), isAlt}; return e; }
function mkBox(paras, alt){
  const ps=[]; if(alt) ps.push(P("Також шукають: сквиши",true)); paras.forEach(t=>ps.push(P(t,false)));
  const attrs={}; const kids=[];
  return {ps, classList:cls(), kids,
    getAttribute(k){ return attrs[k]===undefined?null:attrs[k]; }, setAttribute(k,v){ attrs[k]=v; },
    querySelectorAll(sel){ return sel==="p:not(.cat-alt)" ? ps.filter(p=>!p.isAlt) : []; },
    appendChild(b){ kids.push(b); } };
}
let boxes=[]; const ready=[]; const events=[];
const doc={addEventListener(t,f){ if(t==="DOMContentLoaded") ready.push(f); }, getElementById(){return null}, querySelector(sel){
    if(scen.gift){ if(sel===".cat-intro") return null; if(sel==='#gift-list[data-list="gift_page"]') return {}; if(sel===".gift-intro") return (boxes[0]||null); return null; }
    if(scen.giftOther){ return null; }   // бренд-/добірки-сторінки: #gift-list[data-list="gift_page"] нема
    return sel===".cat-intro" ? (boxes[0]||null) : null; },
  querySelectorAll(){return []}, body:{addEventListener(){}},
  createElement(tag){ const h={}; const e={tag, className:"", textContent:"", attrs:{}, h, type:"", addEventListener(t,f){ (h[t]=h[t]||[]).push(f); }, setAttribute(k,v){ e.attrs[k]=v; }}; return e; }};
const win={PT_ANALYTICS:{ga4:true}, gtag:function(){ events.push(Array.prototype.slice.call(arguments)); }, matchMedia: scen.noMatchMedia ? undefined : function(q){ return {matches: scen.mobile}; }};
const ctx={window:win,document:doc,location:{pathname:"/category-skvishi.html"},localStorage:{getItem(){return null},setItem(){}},sessionStorage:{getItem(){return null},setItem(){}},console,fetch(){return Promise.reject(new Error("x"))},navigator:{},setTimeout,clearTimeout};
ctx.self=ctx; vm.createContext(ctx); vm.runInContext(code,ctx);
if(!scen.noBox){ boxes=[mkBox(scen.paras, scen.alt)]; }
ready.forEach(f=>{ try{ f(); }catch(e){ events.push(["ERR", String(e)]); } });
const box=boxes[0]||null;
const out={err:events.filter(e=>e[0]==="ERR").length};
if(box){
  out.clamped=box.classList.contains("cat-intro--clamp"); out.buttons=box.kids.length;
  out.pMarked=box.ps.filter(p=>p.classList.contains("cat-intro-p")).length; out.altMarked=box.ps.filter(p=>p.isAlt&&p.classList.contains("cat-intro-p")).length;
  out.textIntact=box.ps.map(p=>p.textContent).join("|");
  const btn=box.kids[0];
  if(btn){
    out.label0=btn.textContent; out.aria0=btn.attrs["aria-expanded"];
    (btn.h.click||[]).forEach(f=>f()); out.open1=box.classList.contains("open"); out.label1=btn.textContent; out.aria1=btn.attrs["aria-expanded"];
    out.evAfterOpen=events.filter(e=>e[0]==="event"&&e[1]==="cat_intro_expand").map(e=>e[2]);
    (btn.h.click||[]).forEach(f=>f()); out.open2=box.classList.contains("open"); out.label2=btn.textContent;
    out.evAfterClose=events.filter(e=>e[0]==="event"&&e[1]==="cat_intro_expand").length;
    out.evGift=events.filter(e=>e[0]==="event"&&e[1]==="gift_intro_expand").map(e=>e[2]); out.evCatInGift=events.filter(e=>e[0]==="event"&&e[1]==="cat_intro_expand").length;
  }
  ready.forEach(f=>{ try{ f(); }catch(e){} }); out.buttonsAfterRerun=box.kids.length;   // повторний DOMContentLoaded не дублює кнопку
}
console.log(JSON.stringify(out));
'''
    tmp = tempfile.mkdtemp()
    hf = os.path.join(tmp, "h.js")
    open(hf, "w", encoding="utf-8").write(harness)
    LONG = ["Сквіші, або ж сквиши, — іграшки-антистрес: у назвах більшості товарів розділу є слово «сквіш» чи «антистрес». Розмір у сантиметрах указано в назві частини товарів. Часто трапляються сквіші у вигляді їжі й солодощів — масла, шоколаду, батончиків, тортів, морозива; є й монстрики та сквіші-стікери.", "Другий абзац вступу категорії, довший за кілька слів."]

    def run(sc):
        r = subprocess.run([node, hf, APP, json.dumps(sc)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        try:
            return json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            print("   харнес:", r.stdout[-200:], r.stderr[-300:])
            return None

    o = run({"mobile": True, "paras": LONG, "alt": True})
    if o is None:
        chk("[mobile+alt] харнес відпрацював", False)
    else:
        chk("[mobile+alt] без винятків", o["err"] == 0)
        chk("[mobile+alt] довгий вступ згорнуто, кнопка одна", o["clamped"] is True and o["buttons"] == 1)
        chk("[mobile+alt] позначено лише абзаци вступу, НЕ рядок «Також шукають»", o["pMarked"] == 2 and o["altMarked"] == 0)
        chk("[mobile+alt] текст у DOM не змінено (індексується)", o["textIntact"].count("|") == 2 and "Також шукають: сквиши" in o["textIntact"] and "Другий абзац" in o["textIntact"])
        chk("[mobile+alt] кнопка: «Читати далі», aria-expanded=false", o["label0"] == "Читати далі" and o["aria0"] == "false")
        chk("[mobile+alt] клік розгортає: open, «Згорнути», aria-expanded=true, подія cat_intro_expand без PII", o["open1"] is True and o["label1"] == "Згорнути" and o["aria1"] == "true" and o["evAfterOpen"] == [{"page_path": "/category-skvishi.html"}])
        chk("[mobile+alt] другий клік згортає назад і подію НЕ шле", o["open2"] is False and o["label2"] == "Читати далі" and o["evAfterClose"] == 1)
        chk("[mobile+alt] повторна ініціалізація не дублює кнопку", o["buttonsAfterRerun"] == 1)
    o = run({"mobile": False, "paras": LONG, "alt": False})
    chk("[широкий екран] нічого не змінюється", o is not None and o["clamped"] is False and o["buttons"] == 0 and o["pMarked"] == 0)
    o = run({"mobile": True, "paras": ["Короткий вступ категорії."], "alt": False})
    chk("[mobile, короткий текст <220] нічого не змінюється", o is not None and o["clamped"] is False and o["buttons"] == 0)
    o = run({"mobile": True, "paras": ["Короткий вступ."], "alt": True})
    chk("[mobile, «Також шукають» не рахується в довжину] короткий вступ + alt — не згортається", o is not None and o["clamped"] is False)
    o = run({"mobile": True, "paras": LONG, "alt": False, "gift": True})
    chk("[сторінка подарунків, mobile] .gift-intro згортається тим самим кодом: кнопка, 2 абзаци позначено, текст у DOM цілий", o is not None and o["err"] == 0 and o["clamped"] is True and o["buttons"] == 1 and o["pMarked"] == 2 and o["textIntact"].count("|") == 1 and o["label0"] == "Читати далі" and o["aria0"] == "false")
    chk("[сторінка подарунків] клік розгортає й шле gift_intro_expand (не cat_intro_expand) без PII", o is not None and o["open1"] is True and o["label1"] == "Згорнути" and len(o["evGift"]) == 1 and o["evGift"][0] == {"page_path": "/category-skvishi.html"} and o["evCatInGift"] == 0)
    o = run({"mobile": False, "paras": LONG, "alt": False, "gift": True})
    chk("[сторінка подарунків, широкий екран] нічого не змінюється", o is not None and o["clamped"] is False and o["buttons"] == 0 and o["pMarked"] == 0)
    o = run({"mobile": True, "paras": ["Короткий вступ подарунків."], "alt": False, "gift": True})
    chk("[сторінка подарунків, короткий текст] нічого не змінюється", o is not None and o["clamped"] is False and o["buttons"] == 0)
    o = run({"mobile": True, "paras": LONG, "alt": False, "giftOther": True})
    chk("[бренд-/добірки-сторінка з .gift-intro, але без data-list=gift_page] не чіпаємо", o is not None and o["err"] == 0 and o["buttons"] == 0 and o["clamped"] is False)
    o = run({"noMatchMedia": True, "paras": LONG, "alt": False})
    chk("[без matchMedia] нічого не змінюється, без винятків", o is not None and o["clamped"] is False and o["err"] == 0)
    o = run({"mobile": True, "paras": LONG, "alt": False, "noBox": True})
    chk("[сторінка без .cat-intro] без винятків", o is not None and o["err"] == 0)

print()
if F:
    print(f"FAILED ({len(F)}):")
    for n in F:
        print("  -", n)
    sys.exit(1)
print("ALL OK")
