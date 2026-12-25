"""epicentr_text.py — нормалізація НАЗВ і ОПИСІВ для фіду Епіцентру за їхніми правилами (zagalnivymogydokontentu, 25.12.2026):

НАЗВА: ≤150; шаблон «Тип + Особливість + Бренд + Модель + Інше + Колір + (Артикул)»; без CAPS, «Акція/Знижка/Розпродаж/Уцінка/Original», посилань і
сайтів, спецсимволів; без розділових знаків (коми/крапки/двокрапки/тире), окрім «/»; розмір «60х60х5 см», одиниця з малої без крапки; колір з великої,
наприкінці; артикул у дужках; бренд у назві = бренд в атрибутах.
ОПИС: ≤1000 символів тексту (суворіше з «1000 рекомендовано / 1500 максимум»), без «!», посилань/контактів/оплати й доставки, назва моделі ≤1 раз,
не дублюємо перелік характеристик (<ul> прибрано), обрізання лише по межі речення/слова (теги додаються ПІСЛЯ обрізання — розірвати їх неможливо).

Обережність: нормалізація лише ВИДАЛЯЄ/перевпорядковує шум і не вигадує фактів (колір виносимо лише з кінця назви або з дужок наприкінці).
"""
from __future__ import annotations

import html
import re

NAME_MAX = 150
DESC_TEXT_MAX = 1000

_UNITS = r"(?:см|мм|м|мл|л|кг|г|шт|вт|в|а|мг|мач|гб|мб|дм)"
_PROMO_UA = re.compile(r"(?<![0-9A-Za-zА-Яа-яІіЇїЄєҐґ'])(?:акці[яюїєй]\w*|знижк\w*|розпродаж\w*|уцінк\w*|original)(?![0-9A-Za-zА-Яа-яІіЇїЄєҐґ'])", re.I)
_PROMO_RU = re.compile(r"(?<![0-9A-Za-zА-Яа-яЁё])(?:акци[яюиейё]\w*|скидк\w*|распродаж\w*|уценк\w*|original)(?![0-9A-Za-zА-Яа-яЁё])", re.I)
_URL_RE = re.compile(r"https?://\S+|www\.\S+|\b[\w-]+\.(?:ua|com|net|org|ru|info|shop|store)\b", re.I)
_SYMS_RE = re.compile(r"[®™©°§¶†‡≅≈∝≡≠≤≥★☆✔✓✅❗‼️♥♡•·]")
_QUOTES_RE = re.compile(r"[«»“”„\"]")

# Кольори: корінь + закінчення прикметника (повне збігання, тому «сірники», «білка», «серія» не плутаються з кольором).
_ROOTS_UA = ("червон", "син", "блакитн", "голуб", "зелен", "жовт", "помаранчев", "оранжев", "рожев", "фіолетов", "біл", "чорн", "сір", "коричнев",
             "бежев", "золот", "срібн", "сріблист", "різнокольоров", "різнобарвн", "бірюзов", "бордов", "малинов", "салатов", "прозор")
_ROOTS_RU = ("красн", "син", "голуб", "зелен", "зелён", "жёлт", "желт", "оранжев", "розов", "фиолетов", "бел", "чёрн", "черн", "сер", "коричнев",
             "бежев", "золот", "серебрист", "разноцветн", "бирюзов", "бордов", "малинов", "салатов", "прозрачн")
_COLOR_UA = re.compile(r"^(?:{})(?:ий|а|е|і|ого|ої|ій|я|є)$".format("|".join(_ROOTS_UA)), re.I)
_COLOR_RU = re.compile(r"^(?:{})(?:ый|ий|ая|ое|ые|ого|ой|ую|яя|ее)$".format("|".join(_ROOTS_RU)), re.I)
_PREFIX_UA = re.compile(r"^(?:{})(?:о|ьо)$|^(?:темно|світло)$".format("|".join(_ROOTS_UA)), re.I)
_PREFIX_RU = re.compile(r"^(?:{})(?:о)$|^(?:тёмно|темно|светло)$".format("|".join(_ROOTS_RU)), re.I)


def _is_color_word(w: str, lang: str) -> bool:
    wl = w.lower().strip()
    if len(wl) < 3:
        return False
    rx, px = (_COLOR_RU, _PREFIX_RU) if lang == "ru" else (_COLOR_UA, _PREFIX_UA)
    parts = wl.split("-")
    return all(px.match(x) for x in parts[:-1]) and bool(rx.match(parts[-1]))


_SPEC_WORDS = frozenset({"розмір", "размер", "довжина", "длина", "висота", "высота", "ширина", "глибина", "діаметр", "диаметр", "вид", "під", "з", "d", "ø",
                         "об'єм", "обʼєм", "объем", "вага", "вес", "шт", "см", "мм", "мл", "л", "кг", "г", "м", "ел", "елементів", "елемент", "деталей",
                         "деталі", "штук", "предметів", "предмет", "цифра", "в", "на", "для", "із", "x", "х"})


def _cap(w: str) -> str:
    return w[:1].upper() + w[1:].lower() if w else w


def _is_cyr(w: str) -> bool:
    return bool(re.search(r"[А-Яа-яІіЇїЄєҐґЁё]", w))


def _dims(s: str) -> str:
    """60 x 60 x 5 см / 60*60*5см / 60Х60 -> 60х60х5 см; 15мл -> 15 мл; 5 в 1 -> 5в1."""
    num = r"\d+(?:[.,]\d+)?"
    s = re.sub(r"(?<![\w.,])(%s)(?:\s*[xXхХ×*]\s*(%s))+" % (num, num), lambda m: re.sub(r"\s*[xXхХ×*]\s*", "х", m.group(0)), s)
    s = re.sub(r"(?<![\w.,])(%s(?:х%s)*)\s*(%s)\.?(?![\w])" % (num, num, _UNITS), lambda m: f"{m.group(1)} {m.group(2).lower()}", s, flags=re.I)
    s = re.sub(r"(?<!\d)(\d)\s*[вВ]\s*(\d)(?!\d)", r"\1в\2", s)
    return s


def _cut_words(s: str, limit: int) -> str:
    s = s.strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > limit * 0.5 else cut).rstrip(" ,.;:-/")


def normalize_name(name: str, brand: str = "", article: str = "", lang: str = "ua", limit: int = NAME_MAX) -> str:
    """Назва за шаблоном Епіцентру. Порожній вхід -> ''. article — у дужках наприкінці (якщо задано)."""
    s = html.unescape(name or "").replace("\xa0", " ")
    s = _URL_RE.sub(" ", s)
    s = (_PROMO_RU if lang == "ru" else _PROMO_UA).sub(" ", s)
    s = _SYMS_RE.sub(" ", s)
    mq = _QUOTES_RE.search(s)                       # перша лапка = початок моделі/серії: бренд вставимо ПЕРЕД нею (позначка-невидимка)
    if mq:
        s = s[:mq.start()] + " \u2063" + s[mq.end():]
    s = _QUOTES_RE.sub(" ", s)
    s = re.sub(r"(?<![\w])сайт\w*", " ", s, flags=re.I)
    s = re.sub(r"[‐‑‒–—―]", "-", s)
    # колір у дужках наприкінці: «… (ЧЕРВОНИЙ)» / «(червоний/синій)»
    color = ""
    m = re.search(r"\(([^()]{2,40})\)\s*$", s)
    if m:
        words = [w for w in re.split(r"[\s/,-]+", m.group(1).strip()) if w]
        if words and all(_is_color_word(w, lang) for w in words) and len(words) <= 3:
            color = "/".join(_cap(w) for w in words)
            s = s[:m.start()]
    s = s.replace("(", " ").replace(")", " ")
    s = _dims(s)
    s = re.sub(r"[`#@\[\]\\*\u00ad\u200b]", " ", s)
    # розділові знаки: « - » -> пробіл; коми/;/: -> пробіл (десяткову кому між цифрами лишаємо); крапка перед пробілом/кінцем -> прибрати
    s = re.sub(r"\s+-\s+", " ", s)
    s = re.sub(r"(?<!\d)[,;:]+|[,;:]+(?!\d)", " ", s)
    s = re.sub(r"(?<=\D)\.(?=\s|$)|(?<=\d)\.(?=\s|$)", " ", s)
    s = re.sub(r"(?<=\s)\.|^\.", " ", s)
    s = re.sub(r"[!?]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -/")
    if not s:
        return ""
    tokens = s.split(" ")
    # CAPS: якщо назва «кричить» (>70 % великих літер) — все, крім токенів з цифрами, у нижній регістр; інакше лише кириличні CAPS-токени
    letters = [c for c in s if c.isalpha()]
    shout = bool(letters) and sum(c.isupper() for c in letters) / len(letters) > 0.7
    out = []
    for t in tokens:
        core = re.sub(r"[^\w]", "", t)
        has_digit = bool(re.search(r"\d", t))
        if has_digit or len(core) < 2:
            out.append(t)
        elif t.upper() == t and (shout or _is_cyr(t)) and len(core) >= 2:
            out.append(t.lower())
        else:
            out.append(t)
    s = " ".join(out)
    # колір з кінця назви (1–3 кольорові слова поспіль, ПІСЛЯ яких нічого, крім розміру/кількості не стоїть)
    if not color:
        toks = s.split(" ")
        k = len(toks)
        while k > 1 and len(toks) - k < 3 and _is_color_word(toks[k - 1].strip("/"), lang):
            k -= 1
        if k < len(toks) and k >= 1:
            color = "/".join(_cap(w) for w in " ".join(toks[k:]).split("/") if w)
            s = " ".join(toks[:k])
    # бренд: узгодити написання з атрибутом; якщо немає в назві — вставити перед першим токеном з цифрою (модель/розмір), інакше в кінець
    b = (brand or "").strip()
    if b and b.lower() not in {"інше", "other", "без бренду", "no brand", "іншe"}:
        rb = re.compile(r"(?<![0-9A-Za-zА-Яа-яІіЇїЄєҐґ])" + re.escape(b) + r"(?![0-9A-Za-zА-Яа-яІіЇїЄєҐґ])", re.I)
        squash = lambda x: re.sub(r"[\W_]+", "", x.lower())
        if rb.search(s):
            s = rb.sub(lambda _m: b, s, count=1)
        elif squash(b) and squash(b) in squash(s.replace("\u2063", "")):
            pass                                        # бренд уже є в іншому написанні («Best Trike»/«BestTrike») — не дублюємо
        else:
            toks = s.split(" ")
            pos = next((i for i, t in enumerate(toks) if "\u2063" in t), None)      # перед моделлю в лапках
            if pos is None:
                # інакше — перед завершальним блоком «розмір/кількість» (цифри, одиниці, слова-уточнювачі), а без нього — в кінець тіла назви
                k = len(toks)
                while k > 1 and (re.search(r"\d", toks[k - 1]) or toks[k - 1].lower().strip("./") in _SPEC_WORDS):
                    k -= 1
                pos = k
            pos = max(pos, 1)
            toks.insert(pos, b)
            s = " ".join(toks)
    s = re.sub(r"\s+", " ", s.replace("\u2063", "")).strip()
    if s:
        s = s[0].upper() + s[1:]
    tail = (" " + color if color else "") + (f" ({article})" if article else "")
    body = _cut_words(s, max(10, limit - len(tail)))
    return (body + tail).strip()


# ───────────────────────────── опис ─────────────────────────────

_CONTACT_RE = re.compile(r"https?://\S+|www\.\S+|[\w.+-]+@[\w-]+\.[\w.]+|(?<!\d)(?:\+?38)?[\s-]?\(?0\d{2}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)|"
                         r"\+\d[\d\s()\-]{9,}\d|\b[\w-]+\.(?:ua|com|net|org|ru|shop|store)\b", re.I)
# Службові речення (оплата/доставка/контакти) — вузькі шаблони, щоб не різати опис іграшкового телефона, «контакт з водою» тощо.
_SERVICE_SENTENCE = re.compile(r"оплат[аиуі]\s+(?:замовлення|товару|при\s+отриман|на\s+карт|карт|готівк|частинами)|доставк\w*\s+(?:по\s+україн|кур[’'ʼ]єр|нов|укрпошт|у\s+будь|в\s+будь|безкошт|від\s+\d)|"
                               r"кур[’'ʼ]єрськ\w+\s+доставк|нов\w+\s+пошт|післяплат|телефон\w*\s*[:+(]|\bтел\.|viber|вайбер|telegram|телеграм|whatsapp|instagram|"
                               r"звертайтесь|дзвоніть|замовляйте|інтернет-магазин|наш\w*\s+(?:сайт|магазин)|на\s+сайті|контакт\w*\s+(?:з\s+нами|менеджер)|заказ\w*\s+по\s+телефон|звоните",
                               re.I)
_SENT_SPLIT = re.compile(r"(?<=[.!?…])\s+")


def clean_description_text(txt: str, name: str = "", limit: int = DESC_TEXT_MAX) -> list[str]:
    """Абзаци (звичайний текст) для <p>: без «!», контактів/посилань/оплати/доставки, назва ≤1 раз; сумарно ≤ limit символів, обрізка по реченню/слову."""
    paras_in = [p.strip() for p in (txt or "").split("\n") if p.strip()]
    name_l = re.sub(r"\s+", " ", _QUOTES_RE.sub("", name or "").lower()).strip()
    seen_name = False
    out: list[str] = []
    total = 0
    full = False
    for p in paras_in:
        p = re.sub(r"!+", ".", p)
        p = re.sub(r"\.{2,}|…", ".", p)
        p = re.sub(r"\?\.", "?", p)
        sents = [x.strip() for x in _SENT_SPLIT.split(p) if x.strip()]
        keep = []
        for sn in sents:
            if _SERVICE_SENTENCE.search(sn):
                continue
            sn = _CONTACT_RE.sub("", sn).strip()
            if not sn or not re.search(r"\w", sn):
                continue
            if len(name_l) >= 8 and name_l in re.sub(r"\s+", " ", _QUOTES_RE.sub("", sn).lower()):
                if seen_name:
                    continue
                seen_name = True
            if total + len(sn) + (1 if keep else 0) > limit:
                if not out and not keep:
                    keep.append(_cut_words(sn, limit).rstrip(" ,;:-") + ("" if sn.endswith(".") else "."))
                    total = len(keep[0])
                full = True
                break
            keep.append(sn)
            total += len(sn) + (1 if len(keep) > 1 else 0)
        if keep:
            out.append(" ".join(keep))
        if full or total >= limit - 20:
            break
    return out
