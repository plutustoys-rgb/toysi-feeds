#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
epicentr_market_match.py — ОФЛАЙН-зіставлення НАШОГО каталогу з товарами Епіцентру з проходу
epicentr_market_crawl.py. Мережа потрібна лише щоб завантажити наш index.json (або дати локальний файл).

Нічого не підключено до пайплайну (лише нові файли). Слово запиту ≠ факт про товар, тому рівні впевненості
виводяться з ЗБІГУ ФАКТІВ, а не з подібності назв:
  * бренд: бренд картки Епіцентру (property «Бренд») знайдено в нашій назві/категорії (укр/рос/латиниця
    згортаються в один запис) — або конфлікт, якщо в нашому тексті інший відомий бренд;
  * код моделі/артикул: токени на кшталт 10696, HW54906, 91001, KHO6663, 6308EBLR-4 (не кількості: «20 елем.»,
    «40х50 см» окремо як кількості); однаковий код — збіг, схожий за формою, але інший (71863 ↔ 71864) — КОНФЛІКТ;
  * ключові кількості (елементи/деталі, см, мм, мл, г, розміри 30х40) — розбіжність = конфлікт;
  * колір (синій ↔ червоний) — розбіжність = конфлікт варіанта;
  * токени назви (зважені; службові слова ігноруються, загальні — «пазли/набір/іграшка» — майже не важать).
Рівні: confirmed (код АБО бренд збіглись + назви узгоджені + нуль конфліктів), likely (лише назва дуже
близька, або код/бренд із слабшою назвою), unsure (слід є, але недостатньо — НЕ вживати для цін).
Пара без збігу бренду або коду НЕ може бути confirmed (перевіряється тестом і валідацією на еталоні).

Пороги (T_* нижче) обрані з виміряного розподілу на ручному еталоні 150 пар (див. validate_on_reference та
EPICENTR_MARKET_README.md), не з голови.

Вихід (каталог epicentr_market/): map.json {наш_id: {epicentr_id, url, confidence, reason, ...}} та
epicentr_market_price.json {наш_id: {min_price, own_epicentr_price, cards, sellers, confidence, updated}} — лише
confirmed/likely; min_price — мінімум серед УСІХ продавців (sellers), own_epicentr_price — окремо seller=epicentrk.
Одному нашому товару може відповідати кілька карток (різні продавці): min_price — мінімум серед карток з
ціною й наявністю (код 100), own_epicentr_price — окремо картка seller=epicentrk.
"""
import argparse
import csv
import datetime
import glob
import json
import os
import re
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "epicentr_market")
CATALOG_URL = "https://plutustoys.com.ua/index.json"
AVAILABLE_CODE = 100

# ---- пороги (з виміряного розподілу на еталоні; див. README) ----
T_CODE_CONF = 0.50      # код збігся + dice назв ≥ → confirmed
T_BRAND_CONF = 0.80     # бренд збігся + dice ≥ → confirmed
MW_BRAND_CONF = 1.5     # і сумарна вага спільних токенів ≥
T_CODE_LIKELY = 0.30    # код збігся + хоч якась спільність назв → likely (короткі коди типу 999-3 трапляються випадково)
T_BRAND_LIKELY = 0.75   # бренд збігся + dice ≥ → likely
T_NAME_LIKELY = 0.88    # без бренду/коду: dice ≥ → likely
MW_NAME_LIKELY = 2.0    # і вага спільних токенів ≥
T_NAME_LIKELY_OURCODE = 0.95  # якщо в нашій назві є код, а в картці його нема — суворіше
T_UNSURE = 0.5          # слід для unsure
MULTI_CARD_DROP = 0.05  # додаткові картки (інші продавці): dice ≥ best-0.05

# ----------------------------------------------------------------------------- нормалізація

_APOS = "ʼ'`’‘´′"
_TR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "ґ": "g", "д": "d", "е": "e", "є": "e", "ж": "zh", "з": "z",
    "и": "i", "і": "i", "ї": "i", "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p",
    "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh",
    "ъ": "", "ь": "", "ы": "i", "э": "e", "ю": "iu", "я": "ia", "ё": "e",
}
_LOOK = {"а": "a", "в": "b", "е": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p", "с": "c", "т": "t",
         "у": "y", "х": "x", "і": "i", "ї": "i"}


def _clean(s):
    s = (s or "").lower()
    for ch in _APOS:
        s = s.replace(ch, "")
    return s


def fold(word):
    """Слово → латинська «фонетична» форма, спільна для укр/рос/латиниці."""
    w = _clean(word)
    w = "".join(_TR.get(c, c) for c in w)
    for a, b in (("ph", "f"), ("ch", "h"), ("kh", "h"), ("ck", "k"), ("c", "k"), ("q", "k"), ("x", "ks"),
                 ("w", "v"), ("y", "i")):
        w = w.replace(a, b)
    w = re.sub(r"(.)\1+", r"\1", w)
    return re.sub(r"[^0-9a-z]", "", w)


def stem(word):
    f = fold(word).replace("e", "i")
    if f.isdigit():
        return f
    f = re.sub(r"[aiou]+$", "", f) or f
    return f[:6]


def squash(word):
    return fold(word)


# службові слова — ігноруються; загальні — майже не важать
_STOP = set(map(stem, """і та й з із на в у для по до від за при без під як або чи не це цей ця ці що
арт артикул серії серія series the and of with укр українською українська мовою мова ас асорт асортименті
асортимент в асорт шт пакеті пакет коробці коробка вік років міс від""".split()))
_STOP_RAW = set('і та й з із на в у для по до від за при без під як або чи не це цей ця ці що арт ас шт'.split())
_GENERIC = set(map(stem, """іграшка іграшки іграшковий іграшкова набір набори дитячий дитяча дитячі дитяче гра ігри
ігровий ігрова ігрові фігурка фігурки колекційна колекційні конструктор пазл пазли настільна настільні
м'яка м'які машинка машинки лялька ляльки картина картини номерами номером розпис розписи творчості творчість
креативної креативна мʼяка мʼякі тварини для малюка навчальна навчальні розвиваюча розвиваючі
електронний електронна металева дерев'яна дерев'яний дерев'яні""".split()))
_W_GENERIC = 0.3

_COLORS = set(map(stem, """червоний червона червоні синій синя сині жовтий жовта жовті зелений зелена зелені рожевий
рожева рожеві білий біла білі чорний чорна чорні сірий сіра сірі помаранчевий помаранчева фіолетовий фіолетова
блакитний блакитна голубий коричневий бірюзовий золотий срібний бежевий красный желтый зеленый розовый белый
черный серый оранжевий оранжевый фиолетовый голубой фіолетові лазурний салатовий малиновий""".split()))

_UNITS = (r"елементів|елементи|елемента|елементів|елем|ел|деталей|деталі|деталь|дет|pcs|piece|pieces|шт|штук|"
          r"стікерів|стіків|карток|картки|см|cm|мм|mm|мл|ml|кг|kg|гр|г|g|л|l")
_KIND = {"см": "cm", "cm": "cm", "мм": "mm", "mm": "mm", "мл": "ml", "ml": "ml", "кг": "kg", "kg": "kg",
         "гр": "g", "г": "g", "g": "g", "л": "l", "l": "l"}  # решта одиниць → pcs
_NUM = r"\d+(?:[.,]\d+)?"
_DIMS = re.compile(rf"(?<![\w.])({_NUM}(?:\s*[xх×*]\s*{_NUM})+)\s*(?:см|cm|мм|mm)?(?!\w)")
_QTY = re.compile(rf"(?<![\w.])({_NUM})\s*({_UNITS})(?![\w])\.?")
_SCALE = re.compile(r"(?<!\d)1\s*:\s*\d+")
_MARK = re.compile(r"(?:арт|art|артикул|код|model|модель|№|\()\s*[.:№-]*\s*$")
_WORD = re.compile(r"[^\W_]+(?:[-/.][^\W_]+)*")
_DIGIT = re.compile(r"\d")


def _numnorm(x):
    x = x.replace(",", ".")
    try:
        v = float(x)
    except ValueError:
        return x
    return str(int(v)) if v == int(v) else str(v)


def _lookalike(w):
    return re.sub(r"[^0-9a-z]", "", "".join(_LOOK.get(c, _TR.get(c, c)) for c in _clean(w)))


def _phonetic(w):
    return re.sub(r"[^0-9a-z]", "", "".join(_TR.get(c, c) for c in _clean(w)))


def code_keys(raw):
    return {k for k in (_lookalike(raw), _phonetic(raw)) if len(k) >= 4}


def code_is_weak(raw, marked=False):
    """Слабкий код (короткий / лише цифри з дефісом, напр. «999-3», «3896-5»; літери+цифри <6 знаків) збігається
    випадково між різними товарами: сам по собі він НЕ є доказом, потрібен ще збіг бренду."""
    s = re.sub(r"[^0-9a-zа-яіїєґ]", "", _clean(raw))
    if marked and s.isdigit():
        return False  # «арт.9802», «(5602)»
    if any(c.isalpha() for c in s):
        return len(s) < 6
    if re.search(r"[-/.]", raw):
        return True
    return len(s) < 5


def _code_shape(key):
    return (re.sub(r"\d", "", key), sum(c.isdigit() for c in key))


def analyse(text):
    """Назва → dict(tokens: {stem: вага}, codes: [raw], qty: {kind: set}, colors: set(stem), words: [слова])."""
    t = _clean(text)
    t = re.sub(r"\b(арт|art|артикул)\.?\s*[:№-]?\s*", "арт ", t)
    qty = defaultdict(set)
    q_tokens = {}

    def take_dims(m):
        nums = sorted((_numnorm(n) for n in re.split(r"\s*[xх×*]\s*", m.group(1))), key=float, reverse=True)
        qty["dim"].add("x".join(nums))
        q_tokens["q:dim:" + "x".join(nums)] = 1.0
        return " "

    def take_qty(m):
        kind = _KIND.get(m.group(2), "pcs")
        v = _numnorm(m.group(1))
        qty[kind].add(v)
        q_tokens[f"q:{kind}:{v}"] = 1.0
        return " "

    t = _DIMS.sub(take_dims, t)
    t = _QTY.sub(take_qty, t)
    t = _SCALE.sub(lambda m: (q_tokens.update({"q:scale:" + re.sub(r"\s", "", m.group(0)): 1.0}) or " "), t)
    codes, words, toks, colors = [], [], {}, set()
    marked_codes = set()
    prev_alpha = None
    for m in _WORD.finditer(t):
        w = m.group(0)
        if _DIGIT.search(w):
            # «MD 0815», «M 6308EBLR-4», «MS 0858-5»: 1–3 літери + окремий числовий хвіст = один код
            if prev_alpha and sum(c.isdigit() for c in w) >= 3 and prev_alpha not in _STOP_RAW:
                codes.append(prev_alpha + w)
            d = sum(c.isdigit() for c in w)
            a = sum(c.isalpha() for c in w)
            pure = w.isdigit()
            marked = bool(_MARK.search(t[max(0, m.start() - 12):m.start()]))
            is_code = False
            if pure:
                is_code = len(w) >= 5 or (len(w) == 4 and marked and not re.fullmatch(r"(19|20)\d\d", w))
            else:
                is_code = d >= 3 or (d >= 2 and a >= 1 and len(re.sub(r'[^0-9a-zа-яіїєґ]', '', w)) >= 6)
            if is_code:
                if re.fullmatch(r"\d{4,}-\d{4,}", w):
                    codes.extend(w.split("-"))  # діапазон артикулів 91001-91003
                else:
                    codes.append(w)
                    if marked:
                        marked_codes.add(w)
            elif a >= 1 and not pure:
                # короткі позначення типу s4, 4d, 3d — звичайний токен
                s = stem(w)
                if s:
                    toks[s] = 1.0
            prev_alpha = None
            continue
        prev_alpha = w if (1 <= len(w) <= 3 and w.isalpha()) else None
        for sub in re.split(r"[-/.]", w):
            if len(sub) < 2:
                continue
            s = stem(sub)
            if not s or s in _STOP:
                continue
            words.append(sub)
            if s in _COLORS:
                colors.add(s)
            toks[s] = max(toks.get(s, 0), _W_GENERIC if s in _GENERIC else 1.0)
    toks.update(q_tokens)
    return {"tokens": toks, "codes": codes, "marked": marked_codes, "qty": dict(qty), "colors": colors, "words": words}


# ----------------------------------------------------------------------------- бренд

_NO_BRAND = {"інше", "інший", "іншe", "other", "без бренду", "no brand", "—", "-"}


def brand_tokens(brand):
    if not brand or _clean(brand).strip() in _NO_BRAND:
        return None
    toks = [fold(w) for w in re.findall(r"[^\W_]+", brand)]
    toks = [x for x in toks if x]
    return toks or None


def contains_brand(our_fold_tokens, b_tokens):
    """b_tokens (список fold-токенів) знайдено в нашому тексті суцільною послідовністю, або (злите написання)
    squash(бренду) дорівнює squash(1–3 сусідніх наших токенів)."""
    if not b_tokens:
        return False
    n = len(b_tokens)
    for i in range(len(our_fold_tokens) - n + 1):
        if our_fold_tokens[i:i + n] == b_tokens:
            return True
    sq = "".join(b_tokens)
    if len(sq) < 3:
        return False
    for L in (1, 2, 3):
        for i in range(len(our_fold_tokens) - L + 1):
            if "".join(our_fold_tokens[i:i + L]) == sq:
                return True
    return False


def fold_tokens(text):
    return [fold(w) for w in re.findall(r"[^\W_]+", text or "") if fold(w)]


# ----------------------------------------------------------------------------- пара

class Card:
    __slots__ = ("rec", "id", "an", "brand_t", "keys", "weak", "stems", "_tok")

    def __init__(self, rec):
        self.rec = rec
        self.id = str(rec["id"])
        self.brand_t = brand_tokens(rec.get("brand"))
        an = analyse(rec.get("name") or "")
        # токени бренду картки не належать «назві товару»
        if self.brand_t:
            bset = set(self.brand_t)
            for w in list(an["tokens"]):
                if w in {stem(x) for x in re.findall(r"[^\W_]+", rec.get("brand") or "")} or fold(w) in bset:
                    an["tokens"].pop(w, None)
        self.an = an
        self.keys = [code_keys(c) for c in an["codes"]]
        self.weak = [code_is_weak(c, c in an["marked"]) for c in an["codes"]]


class Ours:
    def __init__(self, item, brand_lexicon):
        self.id = str(item["id"])
        self.item = item
        self.name = item.get("n") or ""
        self.an = analyse(self.name)
        self.keys = [code_keys(c) for c in self.an["codes"]]
        self.weak = [code_is_weak(c, c in self.an["marked"]) for c in self.an["codes"]]
        self.ftoks = fold_tokens(self.name + " " + (item.get("c") or ""))
        self.brands_present = [b for b, bt in brand_lexicon.items() if contains_brand(self.ftoks, bt)]


def _w(tokens, keys):
    return sum(tokens[k] for k in keys)


def _keys_equal(ko, kc):
    """Коди однакові, або один = інший + службовий суфікс «-ks» (BX1354Z ↔ BX1354Z-ks, SON2010J ↔ SON2010J-ks); інша буква = інший варіант (MD 0815C ≠ MD 0815)."""
    if ko & kc:
        return True
    for a in ko:
        for b in kc:
            if len(a) >= 5 and a != b:
                short, long_ = (a, b) if len(a) < len(b) else (b, a)
                if len(short) >= 5 and long_.startswith(short) and long_[len(short):] == "ks":
                    return True
    return False


def _letter_variant(ko, kc):
    """Той самий код, але в одного додано 1–2 літери (MD 0815C ↔ MD 0815): це інший варіант товару."""
    for a in ko:
        for b in kc:
            short, long_ = (a, b) if len(a) < len(b) else (b, a)
            if len(short) >= 5 and a != b and long_.startswith(short) and re.fullmatch(r"[a-z]{1,2}", long_[len(short):]) \
                    and long_[len(short):] != "ks":
                return True
    return False


def compare(o, c, brand_lexicon_present=None):
    """Ознаки пари (наш, картка). Повертає dict."""
    ot, ct = dict(o.an["tokens"]), dict(c.an["tokens"])
    # бренд
    if c.brand_t:
        if contains_brand(o.ftoks, c.brand_t):
            brand = "match"
            bstems = {stem(x) for x in re.findall(r"[^\W_]+", c.rec.get("brand") or "")}
            for k in list(ot):
                if k in bstems:
                    ot.pop(k)
        elif o.brands_present:
            brand = "conflict"
        else:
            brand = "absent"
    else:
        brand = "none"
    # токени кількостей: якщо кількість конфліктує — токени різні, це врахує dice, але додатково конфлікт
    inter = set(ot) & set(ct)
    wi = _w(ot, inter)
    wo, wc = sum(ot.values()), sum(ct.values())
    dice = (2 * wi / (wo + wc)) if (wo + wc) else 0.0
    cov_o = wi / wo if wo else 0.0
    # код
    code_match = False
    code_conflict = False
    if o.keys and c.keys:
        weak_hit = False
        for ko, wo in zip(o.keys, o.weak):
            for kc, wc in zip(c.keys, c.weak):
                if _keys_equal(ko, kc):
                    if wo or wc:
                        weak_hit = True
                    else:
                        code_match = True
        # слабкий код — доказ лише разом зі збігом бренду І високою схожістю назв (не лише dice≥0.5)
        if weak_hit and brand == "match" and dice >= T_BRAND_LIKELY:
            code_match = True
        if not code_match and not weak_hit:
            for ko in o.keys:
                for kc in c.keys:
                    so = {_code_shape(x) for x in ko}
                    sc = {_code_shape(x) for x in kc}
                    if so & sc or _letter_variant(ko, kc):
                        code_conflict = True
    # кількості
    qty_conflict = False
    for kind, ov in o.an["qty"].items():
        cv = c.an["qty"].get(kind)
        if cv and not (ov & cv):
            qty_conflict = True
    color_conflict = bool(o.an["colors"] and c.an["colors"] and not (o.an["colors"] & c.an["colors"]))
    return {"brand": brand, "dice": dice, "cov_o": cov_o, "w_inter": wi, "code_match": code_match,
            "code_conflict": code_conflict, "qty_conflict": qty_conflict, "color_conflict": color_conflict,
            "our_has_code": bool(o.keys), "their_has_code": bool(c.keys)}


_RANK = {"confirmed": 3, "likely": 2, "unsure": 1, "none": 0}


def decide(f):
    """Ознаки → (рівень, причина). Конфлікти завжди знижують до none/unsure."""
    conflicts = [n for n in ("code_conflict", "qty_conflict", "color_conflict") if f[n]]
    if f["brand"] == "conflict":
        conflicts.append("brand_conflict")
    if conflicts:
        return ("unsure" if f["dice"] >= T_UNSURE and not f["code_conflict"] else "none"), "конфлікт: " + ",".join(conflicts)
    d = f["dice"]
    if f["code_match"] and (d >= T_CODE_CONF or f["brand"] == "match"):
        return "confirmed", f"збіг коду моделі; назви dice={d:.2f}; бренд={f['brand']}"
    if f["brand"] == "match" and d >= T_BRAND_CONF and f["w_inter"] >= MW_BRAND_CONF:
        return "confirmed", f"збіг бренду; назви dice={d:.2f}"
    if f["code_match"] and d >= T_CODE_LIKELY:
        return "likely", f"збіг коду, назви різняться dice={d:.2f}"
    if f["brand"] == "match" and d >= T_BRAND_LIKELY:
        return "likely", f"збіг бренду, назви dice={d:.2f}"
    need = T_NAME_LIKELY_OURCODE if f["our_has_code"] else T_NAME_LIKELY
    if f["brand"] in ("none", "absent") and d >= need and f["w_inter"] >= MW_NAME_LIKELY:
        return "likely", f"лише назва dice={d:.2f} (бренду/коду для звірки нема)"
    if d >= T_UNSURE or f["code_match"]:
        return "unsure", f"слабкий слід dice={d:.2f}, бренд={f['brand']}"
    return "none", ""


# ----------------------------------------------------------------------------- зіставлення

def build_lexicon(cards):
    lex = {}
    for c in cards:
        if c.brand_t and sum(len(x) for x in c.brand_t) >= 3:
            lex["".join(c.brand_t) + "|" + " ".join(c.brand_t)] = c.brand_t
    return lex


MAX_POSTING = 600
MAX_CANDS = 14


def match_catalog(ours_items, card_recs, log=None):
    """→ {наш_id: {epicentr_id, url, confidence, reason, card_ids, score}}; unsure-записи — лише зі слідом."""
    cards = [Card(r) for r in card_recs if r.get("id") is not None and r.get("name")]
    lex = build_lexicon(cards)
    by_code = defaultdict(list)
    by_stem = defaultdict(list)
    for i, c in enumerate(cards):
        for ks in c.keys:
            for k in ks:
                by_code[k].append(i)
        for s, w in c.an["tokens"].items():
            if w >= 1.0 and not s.startswith("q:"):
                by_stem[s].append(i)
    result = {}
    for it in ours_items:
        if it.get("n") is None or it.get("id") is None:
            continue
        o = Ours(it, lex)
        cand = defaultdict(float)
        for ks in o.keys:
            for k in ks:
                for i in by_code.get(k, ()):
                    cand[i] += 100.0
        for s, w in o.an["tokens"].items():
            if w < 1.0 or s.startswith("q:"):
                continue
            post = by_stem.get(s)
            if post and len(post) <= MAX_POSTING:
                for i in post:
                    cand[i] += 1.0
        top = sorted(cand.items(), key=lambda kv: -kv[1])[:MAX_CANDS]
        scored = []
        for i, _ in top:
            c = cards[i]
            f = compare(o, c)
            lvl, reason = decide(f)
            if lvl != "none":
                scored.append((_RANK[lvl], f["code_match"], f["dice"], f["w_inter"], i, lvl, reason, f))
        if not scored:
            continue
        scored.sort(key=lambda s: (s[0], s[1], s[2], s[3]), reverse=True)
        best = scored[0]
        rank, _, dice, _, i, lvl, reason, f = best
        card = cards[i]
        group = [card.id]
        if lvl in ("confirmed", "likely"):
            for s in scored[1:]:
                if s[0] < 2:
                    continue
                # той самий код моделі (без конфліктів) = той самий товар у іншого продавця; без коду —
                # лише майже ідентична назва (варіанти однієї серії мають помітно нижчий dice)
                if (f["code_match"] and s[1]) or (not f["code_match"] and not s[1] and s[2] >= dice - MULTI_CARD_DROP):
                    group.append(cards[s[4]].id)
        result[str(it["id"])] = {"epicentr_id": card.id, "url": card.rec.get("url"), "confidence": lvl,
                                 "reason": reason, "card_ids": group, "score": round(dice, 3)}
    return result


def build_price_file(match_map, card_recs, updated=None):
    """Лише confirmed/likely. Мінімум — серед карток із ціною>0 і наявністю (код 100); own — seller=epicentrk."""
    by_id = {str(r["id"]): r for r in card_recs}
    out = {}
    updated = updated or datetime.date.today().isoformat()
    for oid, m in match_map.items():
        if m["confidence"] not in ("confirmed", "likely"):
            continue
        priced = []
        for cid in m.get("card_ids") or [m["epicentr_id"]]:
            r = by_id.get(str(cid))
            if r and isinstance(r.get("price"), (int, float)) and r["price"] > 0 \
                    and r.get("availability_code") == AVAILABLE_CODE:
                priced.append(r)
        own = [r["price"] for r in priced if r.get("seller") == "epicentrk"]
        out[oid] = {"min_price": min((r["price"] for r in priced), default=None),  # мінімум серед УСІХ продавців
                    "own_epicentr_price": min(own) if own else None,
                    "cards": len(priced), "sellers": sorted({r.get("seller") for r in priced if r.get("seller")}),
                    "confidence": m["confidence"], "updated": updated}
    return out


# ----------------------------------------------------------------------------- еталон

def load_reference_csv(path):
    """Ручний еталон (CSV Claude/Projects/…/epicentr_ceny_konkurentiv_*.csv) → список ref-записів."""
    out = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            price = (r.get("ціна_Епіцентру_грн_мін_12.12.2026") or "").strip()
            out.append({"id": r["id"], "status": r["статус_збігу"],
                        "card_url": (r.get("URL_картки_Епіцентру") or "").strip(),
                        "card_name": (r.get("назва_картки_Епіцентру") or "").strip(),
                        "card_brand": (r.get("бренд_за_карткою_Епіцентру") or "").strip(),
                        "card_seller": (r.get("продавець_картки") or "").strip(),
                        "card_price_min": float(price) if price else None})
    return out


def pool_from_reference(ref):
    """Картки з еталона (знайдені пошуком вручну) → записи формату проходу."""
    pool, seen = [], {}
    for r in ref:
        u = r.get("card_url")
        if not u or u in seen:
            continue
        seen[u] = True
        seller = "epicentrk" if "епіцентр" in (r.get("card_seller") or "").lower() and "маркетплейс" not in (
            r.get("card_seller") or "").lower() else ("mplc" if "маркетплейс" in (r.get("card_seller") or "").lower() else "epicentrk")
        pool.append({"id": "ref:" + u, "name": r.get("card_name"), "url": u, "brand": r.get("card_brand") or None,
                     "seller": seller, "price": r.get("card_price_min"), "availability_code": 100 if r.get("card_price_min") else 400})
    return pool


def validate_on_reference(ref, ours_items, extra_pool=()):
    """Прогін матчера на ручному еталоні. Повертає метрики й помилки.
    Пул Епіцентру = картки еталона + extra_pool (довільні живі картки як перешкоди)."""
    pool = pool_from_reference(ref) + list(extra_pool)
    ours = [o for o in ours_items if str(o["id"]) in {r["id"] for r in ref}]
    res = match_catalog(ours, pool)
    url_of = {r["id"]: r["card_url"] for r in ref}
    status = {r["id"]: r["status"] for r in ref}
    groups = defaultdict(list)
    for r in ref:
        groups[r["status"]].append(r["id"])
    m = {"n_ref": len(ref), "statuses": {k: len(v) for k, v in groups.items()}}

    def ev(ids):
        c = {"confirmed_ok": 0, "confirmed_wrong": 0, "likely_ok": 0, "likely_wrong": 0, "unsure": 0, "none": 0}
        wrong = []
        for i in ids:
            x = res.get(i)
            if not x:
                c["none"] += 1
                continue
            same = x["url"] == url_of[i] or any(
                ("ref:" + url_of[i]) == cid for cid in x["card_ids"])
            if x["confidence"] == "confirmed":
                c["confirmed_ok" if same else "confirmed_wrong"] += 1
                if not same:
                    wrong.append((i, "confirmed", x["url"]))
            elif x["confidence"] == "likely":
                c["likely_ok" if same else "likely_wrong"] += 1
                if not same:
                    wrong.append((i, "likely", x["url"]))
            else:
                c["unsure"] += 1
        return c, wrong

    pos = groups.get("підтверджено", [])
    m["confirmed_gt"], wr = ev(pos)
    m["confirmed_gt_wrong"] = wr
    m["noprice_gt"], _ = ev(groups.get("збіг є, але ціни на Епіцентрі немає (немає в наявності)", []))
    m["notfound_gt"], m["notfound_bad"] = ev(groups.get("не знайдено", []) + groups.get("виключено (стоп-бренд)", []))
    m["unsure_gt"], m["unsure_bad"] = ev(groups.get("невпевнено", []))
    # підсумок: precision/recall для confirmed і confirmed+likely проти 60 підтверджених
    cg = m["confirmed_gt"]
    ng, nug = m["notfound_gt"], m["unsure_gt"]
    # хибні confirmed: неправильна картка на підтверджених + будь-який confirmed на «не знайдено»
    fp_conf = cg["confirmed_wrong"] + ng["confirmed_ok"] + ng["confirmed_wrong"]
    tp_conf = cg["confirmed_ok"]
    fp_cl = fp_conf + cg["likely_wrong"] + ng["likely_ok"] + ng["likely_wrong"]
    tp_cl = tp_conf + cg["likely_ok"]
    m["precision_confirmed"] = tp_conf / (tp_conf + fp_conf) if tp_conf + fp_conf else None
    m["recall_confirmed"] = tp_conf / len(pos) if pos else None
    m["precision_confirmed_likely"] = tp_cl / (tp_cl + fp_cl) if tp_cl + fp_cl else None
    m["recall_confirmed_likely"] = tp_cl / len(pos) if pos else None
    m["false_confirmed_on_notfound"] = ng["confirmed_ok"] + ng["confirmed_wrong"]
    m["result"] = res
    return m


# ----------------------------------------------------------------------------- файли / CLI

def load_catalog(src):
    if re.match(r"https?://", src):
        import requests
        r = requests.get(src, timeout=60, headers={"User-Agent": "plutustoys-epicentr-match/1.0"})
        r.raise_for_status()
        data = r.json()
    else:
        with open(src, encoding="utf-8") as f:
            data = json.load(f)
    if isinstance(data, dict):
        data = list(data.values())
    return [x for x in data if isinstance(x, dict) and x.get("id") is not None and x.get("n")]


def load_cards(path):
    cards = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                cards[str(r.get("id"))] = r
    return list(cards.values())


def newest_pass(outdir):
    files = sorted(glob.glob(os.path.join(outdir, "????-??-??.jsonl")))
    return files[-1] if files else None


def _atomic_write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def run(catalog, cards_path, outdir=OUT_DIR, log=print):
    ours = load_catalog(catalog)
    cards = load_cards(cards_path)
    log(f"наш каталог: {len(ours)}; картки Епіцентру (унікальні id): {len(cards)}")
    mp = match_catalog(ours, cards)
    prices = build_price_file(mp, cards, updated=datetime.date.today().isoformat())
    os.makedirs(outdir, exist_ok=True)
    _atomic_write(os.path.join(outdir, "map.json"), mp)
    _atomic_write(os.path.join(outdir, "epicentr_market_price.json"), prices)
    cnt = defaultdict(int)
    for v in mp.values():
        cnt[v["confidence"]] += 1
    log(f"map.json: {dict(cnt)}; epicentr_market_price.json: {len(prices)} товарів "
        f"(з ціною: {sum(1 for p in prices.values() if p['cards'])})")
    return mp, prices


def main(argv=None):
    ap = argparse.ArgumentParser(description="Офлайн-зіставлення нашого каталогу з товарами Епіцентру.")
    ap.add_argument("--catalog", default=CATALOG_URL, help="шлях/URL до index.json нашого каталогу")
    ap.add_argument("--cards", help="jsonl проходу (за замовчуванням — найновіший у --outdir)")
    ap.add_argument("--outdir", default=OUT_DIR)
    ap.add_argument("--eval-csv", help="ручний еталон CSV: виміряти precision/recall замість запису файлів")
    a = ap.parse_args(argv)
    if a.eval_csv:
        ref = load_reference_csv(a.eval_csv)
        m = validate_on_reference(ref, load_catalog(a.catalog))
        m.pop("result")
        print(json.dumps(m, ensure_ascii=False, indent=1, default=str))
        return 0
    cards = a.cards or newest_pass(a.outdir)
    if not cards or not os.path.isfile(cards):
        print("нема файлу проходу: спершу epicentr_market_crawl.py або --cards", file=sys.stderr)
        return 1
    run(a.catalog, cards, a.outdir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
