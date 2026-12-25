"""Розбір структурованого блоку в описі постачальника (Toysi) для фіду Епіцентру.

Опис Toysi = вільний текст + хвіст `<br/><br/><b>Мітка:</b> значення<br/>...` (бренд, країна, вага з упаковкою, габарити,
матеріал, колір, комплектація...). Окремих полів ваги/матеріалу у фіді Toysi НЕМАЄ — вага лежить лише тут (виміряно
14.12.2026 на VPS: «Вага з упаковкою» у 12 820 з 20 818 товарів у наявності; укр. і рос. фіди мають однакові блоки,
мітки різні: «Країна виробник»/«Cтрана производитель», «Вага з упаковкою»/«Вес в упаковке»).

Чиста функція, без мережі. Вихід:
  free_text   — опис без хвоста характеристик (для <description>)
  specs       — {канонічний_ключ: значення(str)}: brand, country, weight_g, dims_mm, material, color, equipment, pack, age
"""
from __future__ import annotations

import html
import re

# Канонічний ключ -> набір міток (нижній регістр, без двокрапки), укр. + рос.
_LABELS = {
    "brand": ("бренд",),
    "country": ("країна виробник", "країна-виробник", "cтрана производитель", "страна производитель",
                "страна-производитель"),
    "weight_pack": ("вага з упаковкою", "вес в упаковке", "вес с упаковкой"),
    "weight_nopack": ("вага без упаковки", "вес без упаковки"),
    "dims_pack": ("габарити в упаковці", "габариты в упаковке"),
    "dims_nopack": ("габарити без упаковки", "габариты без упаковки"),
    "material": ("матеріал", "материал"),
    "color": ("колір", "цвет"),
    "equipment": ("комплектація", "комплектация"),
    "pack": ("упаковка",),
    "age": ("вік", "возраст"),
}
_LABEL_TO_KEY = {lab: key for key, labs in _LABELS.items() for lab in labs}

_PAIR_RX = re.compile(r"<b>\s*([^<]{2,40}?)\s*:?\s*</b>\s*:?\s*([^<]*)", re.I)
_TAIL_RX = re.compile(r"(?:<br\s*/?>\s*){1,}<b>\s*[^<]{2,40}?\s*:?\s*</b>", re.I)
_TAG_RX = re.compile(r"<[^>]+>")
_NUM_RX = re.compile(r"(\d+(?:[.,]\d+)?)")

# Межі правдоподібності (відсікають явні помилки введення, не «пороги якості»): вага 1 г…100 кг, ребро 1 мм…3 м.
_W_MIN_G, _W_MAX_G = 1.0, 100_000.0
_D_MIN_MM, _D_MAX_MM = 1.0, 3_000.0


def _to_float(s: str) -> float | None:
    m = _NUM_RX.search(s or "")
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def parse_weight_g(raw: str) -> float | None:
    """«150 г» / «1,2 кг» / «1 кг 200 г» -> грами. Нечисле/поза межами -> None."""
    s = (raw or "").lower()
    v = _to_float(s)
    if v is None:
        return None
    if re.search(r"\bкг\b|\bkg\b", s):
        v *= 1000.0
    return v if _W_MIN_G <= v <= _W_MAX_G else None


def parse_dims_mm(raw: str) -> tuple[float, float, float] | None:
    """«16 x 8 x 7 см» (також × / х кирилицею, «мм») -> (довжина, ширина, висота) у ММ. Рівно 3 числа, інакше None."""
    s = (raw or "").lower()
    nums = _NUM_RX.findall(s)
    if len(nums) != 3:
        return None
    try:
        vals = [float(n.replace(",", ".")) for n in nums]
    except ValueError:
        return None
    mult = 1.0 if re.search(r"\bмм\b", s) else 10.0          # без одиниці/«см» -> сантиметри (так у всіх виміряних Toysi)
    mm = tuple(round(v * mult, 1) for v in vals)
    if not all(_D_MIN_MM <= v <= _D_MAX_MM for v in mm):
        return None
    return mm  # type: ignore[return-value]


def parse_specs(description_html: str) -> dict:
    """Видобуває характеристики з хвоста опису. Порожній/без хвоста -> {}. Значення — прості рядки без тегів."""
    out: dict = {}
    if not description_html:
        return out
    for label, value in _PAIR_RX.findall(description_html):
        key = _LABEL_TO_KEY.get(label.strip(": ").lower())
        if not key or key in out:
            continue
        val = html.unescape(_TAG_RX.sub("", value)).strip(" \t\r\n;,")
        if val:
            out[key] = val
    res: dict = {}
    for k in ("brand", "country", "material", "color", "equipment", "pack", "age"):
        if k in out:
            res[k] = out[k]
    w = parse_weight_g(out.get("weight_pack", ""))
    if w is not None:
        res["weight_g"] = w
        res["weight_kind"] = "pack"
    else:
        w = parse_weight_g(out.get("weight_nopack", ""))
        if w is not None:
            res["weight_g"] = w
            res["weight_kind"] = "nopack"        # без упаковки: Епіцентр просить з упаковкою — генератор лише позначає
    d = parse_dims_mm(out.get("dims_pack", ""))
    if d is not None:
        res["dims_mm"] = d
    return res


def free_text(description_html: str) -> str:
    """Опис без хвоста характеристик: усе до першого `<br/><br/><b>Мітка:</b>`. Теги прибрано, <br> -> перенос рядка."""
    s = description_html or ""
    m = _TAIL_RX.search(s)
    if m:
        s = s[:m.start()]
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = html.unescape(_TAG_RX.sub("", s))
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    # Артефакт Toysi: рядок/абзац закінчується підкресленням («…детализация._») — прибираємо лише наприкінці рядка.
    s = re.sub(r"_+(?=\n|$)", "", s)
    return s.strip()
