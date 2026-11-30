#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_pinterest_feed.py — генератор Pinterest-каталогу. `python test_pinterest_feed.py` -> exit 0/1."""
import sys, tempfile
from datetime import date
from pathlib import Path
import generate_pinterest_feed as gp

fails = []
def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c: fails.append(n)

XML = """<?xml version="1.0" encoding="UTF-8"?><rss xmlns:g="http://base.google.com/ns/1.0" version="2.0"><channel>
{items}</channel></rss>"""
def item(i, name, price="200.00 UAH", avail="in stock", img="https://x/1.jpg", desc="Опис\tз табом\nі переносом"):
    return f"<item><g:id>{i}</g:id><title>{name}</title><description>{desc}</description><link>https://plutustoys.com.ua/product-{i}.html</link><g:image_link>{img}</g:image_link><g:price>{price}</g:price><g:availability>{avail}</g:availability><g:condition>new</g:condition><g:brand>B</g:brand></item>"

with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    src = td / "meta.xml"
    src.write_text(XML.format(items="".join([
        item(1, "Пазл Весела ферма"), item(2, "Водний пістолет Динозавр"), item(3, "Лялька Софі", price="50.00 UAH"),
        item(4, "Лялька Дорога", price="3000.00 UAH"), item(5, "Конструктор Блоки", avail="out of stock"),
        item(6, "Настільна гра Квест", img=""), item(7, "Плюшевий ведмідь Тедді", price="320.00 UAH")])), encoding="utf-8")
    items = gp.load_items(src)
    chk("load_items: лише in stock з фото", sorted(p["sku"] for p in items) == ["1", "2", "3", "4", "7"])
    rows = gp.build_rows(items, today=date(2026, 11, 27))
    ids = sorted(r[0] for r in rows)
    chk("відсів: зброя (2), ціна <80 (3) і >1500 (4) прибрані; лишилось 1 і 7", ids == ["1", "7"])
    r1 = next(r for r in rows if r[0] == "1")
    chk("link має UTM pinterest/catalog", "utm_source=pinterest" in r1[3] and "utm_medium=catalog" in r1[3])
    chk("таб/перенос у описі прибрані", "\t" not in r1[2] and "\n" not in r1[2])
    out = td / "p.xml"; gp.write_xml(rows, out)
    back = gp.load_items(out)
    chk("XML: валідний, 2 товари in stock, читається тим самим load_items", sorted(p["sku"] for p in back) == ["1", "7"])
    chk("XML: link зберіг UTM", all("utm_source=pinterest" in p["url"] for p in back))
    chk("with_utm: не дублює utm_source", gp.with_utm("https://a/b.html?utm_source=x") == "https://a/b.html?utm_source=x")
    (td / "bad.xml").write_text("<rss", encoding="utf-8")
    chk("биті XML -> код 1, вихідний файл не створено", gp.main.__globals__["ET"] is not None and (lambda: (sys.argv.__setitem__(slice(None), ["x", "--src", str(td / "bad.xml"), "--out", str(td / "o.xml")]) or gp.main()))() == 1 and not (td / "o.xml").exists())
# ── рішення SMM 27.11 (P1 фото images.prom.ua, P2 військові набори) ──
with tempfile.TemporaryDirectory() as td2:
    td2 = Path(td2)
    s2 = td2 / "m.xml"
    s2.write_text(XML.format(items="".join([
        item(11, "Пазл Весела ферма", img="https://plutustoys.com.ua/img/p/11-1.jpg"),
        item(12, "Пазл Лісові друзі", img="https://images.prom.ua/123_w1024_h1024_x.jpg"),
        item(13, "Набір Солдатики. Блок-пост", img="https://plutustoys.com.ua/img/p/13-1.jpg"),
        item(14, "Фігурка Солдат ЗСУ", img="https://plutustoys.com.ua/img/p/14-1.jpg"),
        item(15, "Лялька Софі і сад", img="https://plutustoys.com.ua/img/p/15-1.jpg", price="300.00 UAH")])), encoding="utf-8")
    ids2 = sorted(r[0] for r in gp.build_rows(gp.load_items(s2), today=date(2026, 11, 27)))
    chk("P1: фото images.prom.ua виключено (12)", "12" not in ids2)
    chk("P2: «Солдатики. Блок-пост» (13) і «Солдат ЗСУ» (14) виключено", "13" not in ids2 and "14" not in ids2)
    chk("звичайні товари з нашим доменом лишились (11, 15)", ids2 == ["11", "15"])
    s3 = td2 / "m3.xml"
    s3.write_text(XML.format(items="".join([item("y35922", "Настільна гра Прорив", img="https://plutustoys.com.ua/img/p/a.jpg"), item("279290", "Ігровий набір A.C.I.D. MorphoZor", img="https://plutustoys.com.ua/img/p/b.jpg"),
        item(21, "Пазл Весела ферма", img="https://plutustoys.com.ua/img/p/c.jpg")])), encoding="utf-8")
    chk("явне виключення за id (y35922, 279290)", sorted(r[0] for r in gp.build_rows(gp.load_items(s3), today=date(2026, 11, 27))) == ["21"])

# ── аудит #2090: гілка ЗСУ без керівних символів і з межами слова ──
import re as _re
chk("MILITARY_RE: у патерні нема керівних символів (0x08 тощо)", not any(ord(ch) < 32 for ch in gp.MILITARY_RE.pattern))
chk("ЗСУ-назви виключаються (окремо від 'солдат')", all(gp.MILITARY_RE.search(n) for n in ("Пазл Котики ЗСУ та танк", "Набір з джавеліном ЗСУ", "Сухопутні війська ЗСУ")))
chk("цивільні слова зі складом 'зсу' лишаються", not any(gp.MILITARY_RE.search(n) for n in ("Дитячі розсувні ролики", "Розсувна каталка", "Пазл Весела ферма")))

# --- google_product_category із meta_feed (29.11: Pinterest-діагностика «відсутні значення GPC» на всі товари) ---------------------------------
with tempfile.TemporaryDirectory() as td2:
    td2 = Path(td2)
    def gitem(i, name, gpc=None):
        g = f"<g:google_product_category>{gpc}</g:google_product_category>" if gpc is not None else ""
        return (f"<item><g:id>{i}</g:id><title>{name}</title><description>Опис</description><link>https://plutustoys.com.ua/product-{i}.html</link>"
                f"<g:image_link>https://plutustoys.com.ua/i/{i}.jpg</g:image_link><g:price>200.00 UAH</g:price><g:availability>in stock</g:availability>{g}</item>")
    src2 = td2 / "m.xml"
    src2.write_text(XML.format(items=gitem(21, "Пазл Весела ферма", "1239") + gitem(22, "Невідома штучка без правил", None)), encoding="utf-8")
    it2 = gp.load_items(src2)
    chk("load_items читає g:google_product_category (є — значення, нема — порожньо)", {p["sku"]: p["gpc"] for p in it2} == {"21": "2618", "22": ""})
    rows2 = gp.build_rows(it2, today=date(2026, 11, 27))
    chk("build_rows: GPC — останній стовпець, збігається з COLUMNS", gp.COLUMNS[-1] == "google_product_category" and all(len(r) == len(gp.COLUMNS) for r in rows2))
    out2 = td2 / "p2.xml"; gp.write_xml(rows2, out2)
    import xml.etree.ElementTree as _ET
    _G = "{http://base.google.com/ns/1.0}"
    its = {i.findtext(_G + "id"): i for i in _ET.parse(out2).getroot().iter("item")}
    chk("XML: у товару з GPC є <g:google_product_category> (пазл 1239 → 2618, Jigsaw); без GPC тегу нема (не порожній тег)",
        its["21"].findtext(_G + "google_product_category") == "2618" and its["22"].find(_G + "google_product_category") is None)

print("ALL OK" if not fails else f"FAILED: {fails}")
sys.exit(1 if fails else 0)
