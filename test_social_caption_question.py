#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_social_caption_question.py — підписи автопосту FB/IG: питання до батьків замість шаблонних хуків,
вузькі/місцеві хештеги (аудит IG 25.12.2026, запит SMM). `python test_social_caption_question.py` -> exit 0/1."""
import sys
import social_auto_poster as sp

fails = []
def chk(n, c):
    print(f"[{'OK ' if c else 'FAIL'}] {n}")
    if not c: fails.append(n)

U = "https://plutustoys.com.ua/product-y49155.html"
OLD_HOOKS = ("Нова іграшка вже в наявності! 🎉", "Чудова ідея для подарунка! 🎁")
chk("шаблони «Нова іграшка…» і «Чудова ідея…» прибрано з HOOKS", not any(h in sp.HOOKS for h in OLD_HOOKS))
chk("є питання до батьків, усі зі знаком питання або закликом до коментаря", len(sp.QUESTIONS) >= 3
    and all("коментар" in q for q in sp.QUESTIONS))
chk("у питаннях нема обіцянок/фактів про товар («підкажемо», «в наявності»)",
    not any(w in q.lower() for q in sp.QUESTIONS for w in ("підкаж", "наявн", "знижк", "грн")))

seen_q, seen_h = set(), set()
for sku in range(1, 200):
    p = {"sku": str(sku), "name": "Пазл «Тест»", "url": U, "price": "100 UAH"}
    for pl, tagged in (("fb", False), ("ig", False), ("ig", True)):
        cap = sp.build_caption(p, pl, tagged)
        chk_name = f"sku={sku} {pl} tagged={tagged}"
        lines = cap.split("\n")
        ok = (any(q in cap for q in sp.QUESTIONS)
              and not any(h in cap for h in OLD_HOOKS)
              and lines[-1].startswith("#")
              and lines[-2] in sp.QUESTIONS)          # питання — одразу перед хештегами
        if not ok:
            fails.append(chk_name)
    cap = sp.build_caption(p, "ig")
    seen_q.add(cap.split("\n")[-2]); seen_h.add(cap.split("\n")[0])
chk("питання варіюються за sku (не один шаблон)", len(seen_q) == len(sp.QUESTIONS))
chk("хуки варіюються за sku", len(seen_h) == len(sp.HOOKS))

tags = sp._hashtags("Пазл «Тест»").split()
chk("вузькі/місцеві теги є: #подарунокдитині #мамаукраїна #іграшкикиїв #plutustoys",
    all(t in tags for t in ("#подарунокдитині", "#мамаукраїна", "#іграшкикиїв", "#plutustoys")))
chk("тег категорії лишається першим (#пазли)", tags[0] == "#пазли")
chk("загальні #дитячііграшки/#іграшкиукраїна більше не в типових", "#дитячііграшки" not in tags and "#іграшкиукраїна" not in tags)
tags2 = sp._hashtags("Невідома штука XYZ").split()
chk("товар без ключа категорії: усі 4 типові, #plutustoys не відрізано", tags2 == sp.DEFAULT_HASHTAGS)
chk("ніколи більше MAX_HASHTAGS тегів", len(tags) <= sp.MAX_HASHTAGS and len(tags2) <= sp.MAX_HASHTAGS)
chk("дубль тегу не повторюється", len(set(tags)) == len(tags))

p = {"sku": "49155", "name": "Тест", "url": U, "price": "100 UAH"}
cap_fb = sp.build_caption(p, "fb")
chk("FB: UTM у посиланні лишився", "utm_source=facebook" in cap_fb and U in cap_fb)
chk("IG: без посилання в підписі, як було", "product-y49155" not in sp.build_caption(p, "ig"))
chk("ціна лишилась у підписі", "Ціна:" in cap_fb)
print("ALL OK" if not fails else f"FAILED: {fails}")
sys.exit(1 if fails else 0)
