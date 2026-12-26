"""Підбір значень обов'язкових характеристик категорій Епіцентру (select/multiselect) із даних Toysi.

Епіцентр вимагає в кожній листковій категорії власний набір обов'язкових характеристик (вік, стать, колір, матеріал, тип,
вид, тематика, мова…); значення — лише з довідника опцій набору (`valuecode` = код опції). Заповнюємо ТІЛЬКИ те, що
прямо сказано в даних постачальника (назва, блок характеристик, вільний опис) і що ТОЧНО збігається зі значенням довідника.
Вік за назвою категорії/фото не вгадуємо. Нічого не знайшли — повертаємо None (товар лишається без цієї характеристики,
причина — `missing_attr:<код>` у звіті генератора).

Чиста функція, без мережі й без читання файлів.
"""
from __future__ import annotations

import re

_UA_LETTERS = re.compile(r"[іїєґІЇЄҐ]")
_WORD = re.compile(r"[0-9a-zа-щьюяєіїґ']+", re.I)

_BOY = re.compile(r"для\s+хлопч\w*|для\s+хлоп['’ʼ]?ят\w*|для\s+хлопців|хлопчик\w*", re.I)
_GIRL = re.compile(r"для\s+дівч\w*|для\s+дівоч\w*|дівчинк\w*|дівчат\w*", re.I)
# Явні «дівочі» види товару (за самим видом товару, не за здогадом про смаки): лялька/пупс/принцеса/косметика для дітей.
_GIRL_KIND = re.compile(r"\b(лялька|ляльок|ляльку|ляльки|пупс\w*|барбі|barbie|принцес\w*|русалк\w*|єдиноріг\w*|"
                        r"набір краси|косметик\w*|манікюр\w*|сумочк\w*)\b", re.I)


def norm(s: str) -> str:
    s = (s or "").replace("&#039;", "'").replace("’", "'").replace("ʼ", "'").replace("`", "'")
    return re.sub(r"\s+", " ", s).strip().lower()


def _tokens(s: str) -> list[str]:
    return [t.strip("-'") for t in _WORD.findall(norm(s)) if len(t.strip("-'")) > 1]


def _same_word(a: str, w: str) -> bool:
    """Слова збігаються з точністю до закінчення («пазли»/«пазлів»/«пазл», «українська»/«українською»): спільний префікс
    не коротший за min(довжина)−2 і не менший за 4; слова ≤3 літер — лише точний збіг."""
    if a == w:
        return True
    n = min(len(a), len(w))
    if n <= 3:
        return False
    cp = 0
    while cp < n and a[cp] == w[cp]:
        cp += 1
    return cp >= max(4, n - 2)


def match_options(opts: list, text: str, multi: bool, max_values: int = 3):
    """Опції довідника [[код, ua, ru], ...], усі токени (основи) яких є в тексті. select — єдиний найконкретніший збіг
    (за кількістю токенів); нічия між РІЗНИМИ кодами = неоднозначність -> None. multiselect — усі максимально
    конкретні збіги, що не вкладені в інший збіг, до max_values. Повертає [(код, назва_ua), ...] або None."""
    tt = _tokens(text)
    if not tt:
        return None
    hits = []
    for code, ua, ru in opts:
        for nm in (ua, ru):
            toks = _tokens(nm)
            if toks and all(any(_same_word(t, w) for w in tt) for t in toks):
                hits.append((len(toks), len(norm(nm)), code, ua or ru, frozenset(toks)))
                break
    if not hits:
        return None
    hits.sort(key=lambda h: (-h[0], -h[1]))
    if not multi:
        top = [h for h in hits if h[0] == hits[0][0]]
        if len({h[2] for h in top}) > 1:
            return None
        return [(top[0][2], top[0][3])]
    out, covered = [], []
    for h in hits:
        if any(h[4] <= c for c in covered):          # вкладений у вже взятий (більш конкретний) збіг
            continue
        out.append((h[2], h[3]))
        covered.append(h[4])
        if len(out) >= max_values:
            break
    return out


def pick_gender(opts: list, text: str):
    """Стать дитини ТІЛЬКИ за прямою вказівкою («для хлопчиків/дівчаток») або за явним видом (лялька/пупс/принцеса -> дівчинка).
    Обидві статі згадано, або жодної й вид нейтральний -> «унісекс» (товар без цільової статі). Нема варіанта -> None."""
    t = norm(text)
    boy, girl = bool(_BOY.search(t)), bool(_GIRL.search(t))
    if not boy and not girl and _GIRL_KIND.search(t):
        girl = True
    want = "unisex" if (boy == girl) else ("boy" if boy else "girl")
    for code, ua, ru in opts:
        n = norm(ua)
        if (want == "boy" and "хлопч" in n) or (want == "girl" and "дівч" in n) or (want == "unisex" and "уніс" in n):
            return [(code, ua)]
    return None


# сюжетні/словесні ознаки статі, яких нема в _BOY/_GIRL/_GIRL_KIND: для «нейтральних» класів (книги, зошити, розмальовки) їх наявність забороняє «унісекс»
_GENDER_SIGNS = re.compile(r"хлопчач\w*|дівчач\w*|\bboys?\b|\bgirls?\b|\bтачк\w*|\bфе[їяє]\w*|\bфеї\b|\bпоні\b|\bпіратс?\w*|\bмодниц\w*|\bпринц\w*|\bрусалоч\w*|\bроботи?\b|військов\w*|\bкорабл\w*|\bмашинк\w*|\bавто\w*|\bфіксик\w*|\bмаша\b|футбол\w*|\bсупергер\w*|\bлегенд\w*|\bбарбі\b|\bhello\s+kitty|\bкотик\w*\s+дівч", re.I)


def gender_explicit(text: str) -> bool:
    """Є ПРЯМЕ слово про стать («для хлопчиків/дівчаток», «хлопчик», «дівчинка»), а не лише вид товару (лялька, принцеса…)."""
    t = norm(text)
    return bool(_BOY.search(t) or _GIRL.search(t))


def pick_gender_neutral(opts: list, text: str):
    """Класи без гендерної ознаки (дитячі книги, зошити, розмальовки), де довідник має ЛИШЕ «для дівчаток»+«для хлопчиків» (унісекс-опції нема, поле multiselect):
    «унісекс» = обидві опції. Працює тільки коли в тексті нема жодної статевої ознаки (_BOY/_GIRL/_GIRL_KIND); інакше — None (звичайна логіка pick_gender)."""
    t = norm(text)
    if _BOY.search(t) or _GIRL.search(t) or _GIRL_KIND.search(t) or _GENDER_SIGNS.search(t):
        return None
    boy = [(c, ua) for c, ua, _ru in opts if "хлопч" in norm(ua) and "дівч" not in norm(ua)]
    girl = [(c, ua) for c, ua, _ru in opts if "дівч" in norm(ua) and "хлопч" not in norm(ua)]
    if len(boy) != 1 or len(girl) != 1 or any("уніс" in norm(ua) for _c, ua, _ru in opts):
        return None
    return [girl[0], boy[0]]


def pick_language(opts: list, text: str):
    """Мова книги/гри: назва мови в тексті; інакше «українська», якщо текст містить суто українські літери (і ї є ґ)."""
    m = match_options(opts, text, multi=True, max_values=2)
    if m:
        return m
    if _UA_LETTERS.search(text or ""):
        for code, ua, ru in opts:
            if norm(ua) == "українська":
                return [(code, ua)]
    return None
