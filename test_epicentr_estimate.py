"""Тести epicentr_estimate: оцінка ваги/габаритів/країни лише там, де фактів нема; факти не перезаписуються (без мережі)."""
import os
import unittest

from datetime import date

import epicentr_attrs as ea
import epicentr_estimate as ee
import generate_epicentr_feed as g
from test_generate_epicentr_feed import COST, DESC_UA, mk_dicts, mk_item


def facts(n, dims=(200.0, 100.0, 100.0), w=400.0, cat="10", vendor="Kinsmart", leaf="782", country="Китай"):
    """n однакових фактичних товарів (щільність = 400 г / 2000 см³ = 0,2 г/см³)."""
    return [{"cat": cat, "vendor": vendor, "leaf": leaf, "dims": dims, "w": w, "country": country} for _ in range(n)]


_ENV_OLD = os.environ.get("EPICENTR_INVENT")


def setUpModule():
    os.environ["EPICENTR_INVENT"] = "0"  # ці тести — про факти й оцінки без запасних значень (рішення власника 27.12.2026: їх тести див. test_epicentr_invent.py)


def tearDownModule():
    if _ENV_OLD is None:
        os.environ.pop("EPICENTR_INVENT", None)
    else:
        os.environ["EPICENTR_INVENT"] = _ENV_OLD


class TestTable(unittest.TestCase):
    def test_group_thresholds(self):
        t = ee.build_table(facts(4) + facts(5, cat="11", vendor="X") + facts(9, cat="12", vendor="Y", leaf="900"))
        self.assertNotIn("10|kinsmart", t["cv"])            # 4 < MIN_CV_GROUP
        self.assertIn("11|x", t["cv"])
        self.assertNotIn("11", t["cat"])                    # 5 < MIN_GROUP
        self.assertIn("12", t["cat"])
        self.assertIn("900", t["leaf"])

    def test_density_is_p75_and_dims_median_item(self):
        rows = [{"cat": "1", "vendor": "v", "leaf": "7", "dims": (100.0, 100.0, 100.0), "w": w, "country": None}
                for w in (100.0, 200.0, 300.0, 400.0, 500.0, 600.0, 700.0, 800.0, 900.0)]
        t = ee.build_table(rows)
        self.assertAlmostEqual(t["cat"]["1"]["dens"], 0.7, places=3)           # обʼєм 1000 см³; p75 ваги = 700 г
        self.assertEqual(t["cat"]["1"]["dims_mm"], [100.0, 100.0, 100.0])

    def test_rows_without_both_facts_not_used(self):
        rows = facts(9)
        rows += [{"cat": "10", "vendor": "Kinsmart", "leaf": "782", "dims": (200.0, 100.0, 100.0), "w": None, "country": None}] * 30
        self.assertEqual(ee.build_table(rows)["cat"]["10"]["n"], 9)

    def test_country_only_if_unanimous(self):
        rows = [{"cat": "1", "vendor": "Mic", "leaf": None, "dims": None, "w": None, "country": "Китай"}] * 5 + \
               [{"cat": "1", "vendor": "Mic", "leaf": None, "dims": None, "w": None, "country": "Україна"}]
        rows += [{"cat": "1", "vendor": "Ideyka", "leaf": None, "dims": None, "w": None, "country": "Україна"}] * 5
        rows += [{"cat": "1", "vendor": "Rare", "leaf": None, "dims": None, "w": None, "country": "Китай"}] * 4
        t = ee.build_table(rows)
        self.assertIsNone(ee.estimate_country(t, "MIC"))                      # змішане походження
        self.assertEqual(ee.estimate_country(t, " ideyka "), "Україна")
        self.assertIsNone(ee.estimate_country(t, "Rare"))                     # менше MIN_COUNTRY_FACTS фактів


class TestEstimatePack(unittest.TestCase):
    def setUp(self):
        self.t = ee.build_table(facts(9))

    def test_facts_never_overwritten(self):
        e = ee.estimate_pack(self.t, "10", "Kinsmart", "782", (160.0, 80.0, 70.0), 150.0)
        self.assertEqual((e["dims"], e["weight"], e["est_dims"], e["est_weight"]), ((160.0, 80.0, 70.0), 150.0, False, False))

    def test_weight_from_known_dims(self):
        e = ee.estimate_pack(self.t, "10", "Kinsmart", "782", (100.0, 100.0, 100.0), None)     # 1000 см³ × 0,2
        self.assertEqual((e["weight"], e["est_weight"], e["est_dims"], e["rule"]), (200.0, True, False, "cv"))

    def test_dims_only_when_weight_known(self):
        e = ee.estimate_pack(self.t, "10", "Kinsmart", "782", None, 123.0)
        self.assertEqual((e["dims"], e["weight"], e["est_dims"], e["est_weight"]), ((200.0, 100.0, 100.0), 123.0, True, False))

    def test_neither_uses_group_dims(self):
        e = ee.estimate_pack(self.t, "10", "Other", "999", None, None)                       # інший бренд -> група категорії
        self.assertEqual((e["dims"], e["weight"], e["rule"]), ((200.0, 100.0, 100.0), 400.0, "cat"))

    def test_leaf_fallback_and_none(self):
        self.assertEqual(ee.estimate_pack(self.t, "77", "Other", "782", None, None)["rule"], "leaf")
        self.assertIsNone(ee.estimate_pack(self.t, "77", "Other", "000", None, None))
        self.assertIsNone(ee.estimate_pack({}, "10", "Kinsmart", "782", None, None))

    def test_out_of_range_rejected(self):
        e = ee.estimate_pack(self.t, "10", "Kinsmart", "782", (2900.0, 2900.0, 2900.0), None)           # щільність × гігантський обʼєм
        self.assertEqual(e["weight"], 400.0)                                                           # обмежено 95-м процентилем ваги групи (факти групи — 400 г)
        self.assertIsNone(ee.estimate_pack({"cat": {"10": {"dens": 1e9, "dims_mm": [10, 10, 10], "wcap": 1e9}}}, "10", "x", "782", (1000.0, 1000.0, 1000.0), None))   # без обмеження — поза межами


class TestClassifyIntegration(unittest.TestCase):
    def setUp(self):
        self.d = mk_dicts()
        self.d.attr_sets = {"782": {"title": "Моделі", "attrs": []}}
        self.d.estimates = ee.build_table(facts(9))

    def run_one(self, item, ru=None):
        return g.classify(item, ru, self.d, COST, date(2026, 12, 26))

    def test_missing_weight_estimated_and_flagged(self):
        why, rec = self.run_one(mk_item(description="Іграшка.<br/><b>Бренд:</b> Kinsmart<br/><b>Країна виробник:</b> Китай"))
        self.assertEqual(why, "ok")
        self.assertEqual(rec["estimated"], {"dims": False, "weight": True, "country": False, "rule": "cv", "age": False, "age_class": False, "color": False, "gender": False})
        self.assertEqual(rec["dims"], (160.0, 80.0, 70.0))
        self.assertEqual(rec["weight"], round(0.2 * 160 * 80 * 70 / 1000.0, 1))

    def test_missing_dims_and_weight_estimated(self):
        why, rec = self.run_one(mk_item(params=[], description="Іграшка.<br/><b>Країна виробник:</b> Китай"))
        self.assertEqual(why, "ok")
        self.assertEqual((rec["estimated"]["dims"], rec["estimated"]["weight"]), (True, True))
        self.assertEqual(rec["dims"], (200.0, 100.0, 100.0))

    def test_facts_are_not_estimated(self):
        why, rec = self.run_one(mk_item())
        self.assertEqual(why, "ok")
        self.assertEqual(rec["estimated"], {"dims": False, "weight": False, "country": False, "rule": "", "age": False, "age_class": False, "color": False, "gender": False})

    def test_no_group_no_estimate(self):
        self.d.estimates = {}
        self.assertEqual(self.run_one(mk_item(params=[], description="Іграшка"))[0], "no_dimensions")
        self.assertEqual(self.run_one(mk_item(description="Іграшка.<br/><b>Країна виробник:</b> Китай"))[0], "no_weight")

    def test_country_from_unanimous_brand(self):
        self.d.estimates["country_by_vendor"] = {"kinsmart": "Китай"}
        it = mk_item(country="", description="Іграшка.<br/><b>Бренд:</b> Kinsmart<br/><b>Вага з упаковкою:</b> 150 г")
        why, rec = self.run_one(it)
        self.assertEqual(why, "ok")
        self.assertTrue(rec["estimated"]["country"])
        self.assertEqual(rec["country"], ("chn", "Китай"))
        self.d.estimates["country_by_vendor"] = {}
        self.assertEqual(self.run_one(it)[0], "no_country")

    def test_banned_country_estimate_blocked(self):
        self.d.estimates["country_by_vendor"] = {"kinsmart": "Росія"}
        it = mk_item(country="", description="Іграшка.<br/><b>Вага з упаковкою:</b> 150 г")
        self.assertEqual(self.run_one(it)[0], "banned_country")

    def test_report_counters(self):
        items = {"100": mk_item(description="Іграшка.<br/><b>Країна виробник:</b> Китай"), "101": mk_item(id="101")}
        _x, _u, rep = g.build_feed_ex(items, {}, self.d, COST, today=date(2026, 12, 26))
        self.assertEqual(rep["offers"], 2)
        self.assertEqual(rep["estimated"], {"estimated_any": 1, "estimated_dims": 0, "estimated_weight": 1, "estimated_country": 0, "estimated_age": 0, "estimated_age_class": 0, "estimated_color": 0, "estimated_gender": 0})


class TestColorOptionsMerge(unittest.TestCase):
    def test_capped_list_gets_same_attribute_options_from_other_leaves(self):
        d = mk_dicts()
        d._merged_opts = {}
        d.attr_opts = {("A", "78"): [["x%d" % i, "екзотичний %d" % i, ""] for i in range(g._OPTS_CAP)],
                       ("B", "78"): [["c1", "червоний", "красный"], ["x1", "екзотичний 1", ""]]}
        merged = d.merged_opts("78", d.attr_opts[("A", "78")])
        self.assertEqual(len(merged), g._OPTS_CAP + 1)
        self.assertEqual(merged[-1], ["c1", "червоний", "красный"])
        self.assertIs(d.merged_opts("78", d.attr_opts[("A", "78")]), merged)       # кеш

    def test_fill_required_attrs_uses_merged_colour(self):
        d = mk_dicts()
        d._merged_opts = {}
        d.attr_sets = {"782": {"title": "Моделі", "attrs": [{"code": "78", "title": "Колір виробника", "type": "multiselect", "sys": False, "req": True}]}}
        d.attr_opts = {("782", "78"): [["x%d" % i, "екзотичний %d" % i, ""] for i in range(g._OPTS_CAP)],
                       ("B", "78"): [["c1", "червоний", "красный"]]}
        out, miss = g.fill_required_attrs("782", mk_item(name="Самоскид (червоний)"), {}, d)
        self.assertIsNone(miss)
        self.assertEqual(out[0][2], "c1")


if __name__ == "__main__":
    unittest.main()


class TestVerifiedMatches(unittest.TestCase):
    """Верифіковані вручну збіги -> рівень confirmed у market; map.json має пріоритет; стара знімок -> ігнор; підлога лишається."""

    def _file(self, matches, updated="2026-12-20"):
        import tempfile, json as _j
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        _j.dump({"_meta": {"updated": updated}, "matches": matches}, f)
        f.close()
        return f.name

    def test_adds_confirmed_and_keeps_existing(self):
        fn = self._file({"1": {"card": "MP1", "competitor_price": 200.0}, "2": {"card": "MP2", "competitor_price": 300.0},
                         "3": {"card": "MP3", "competitor_price": 0}, "4": {"card": "x", "competitor_price": "abc"}})
        mk = {"2": {"min_price": 250, "confidence": "likely", "updated": "2026-12-20"},
              "3": {"min_price": 9, "confidence": "low", "updated": "2026-12-20"}}
        m = g.load_verified_matches(fn, mk)
        self.assertEqual(m["1"]["confidence"], "confirmed")
        self.assertEqual(m["1"]["min_price"], 200.0)
        self.assertEqual(m["2"]["min_price"], 250)            # likely з map.json не перезаписано
        self.assertNotIn("4", m)
        self.assertEqual(m["3"]["confidence"], "low")          # нульова ціна не береться
        self.assertEqual(g.ep.competitor_usable(m["1"], date(2026, 12, 26)), 200.0)
        self.assertIsNone(g.ep.competitor_usable(m["1"], date(2027, 1, 20)))   # знімок 20.12 + 21 день -> протух

    def test_price_undercut_and_floor_unchanged(self):
        m = g.load_verified_matches(self._file({"1": {"card": "MP1", "competitor_price": 400.0}, "2": {"card": "MP2", "competitor_price": 50.0}}), {})
        hi = g.ep.decide_price(100.0, "782", g.ep.competitor_usable(m["1"], date(2026, 12, 26)))
        self.assertEqual(hi["category"], "undercut")
        self.assertEqual(hi["price"], 397.0)                   # конкурент −3
        lo = g.ep.decide_price(100.0, "782", g.ep.competitor_usable(m["2"], date(2026, 12, 26)))
        self.assertEqual(lo["category"], "floor")              # −3 нижче підлоги -> підлога, політика не змінена
        self.assertGreater(lo["price"], 103.0)

    def test_missing_file_is_noop(self):
        self.assertEqual(g.load_verified_matches("/no/such/file.json", {"5": {"min_price": 1}}), {"5": {"min_price": 1}})


class TestDimsFromName(unittest.TestCase):
    """Габарит коробки з назви: лише з явною міткою; факт має пріоритет над груповою оцінкою."""

    def test_labelled_box(self):
        f = g.dims_from_name
        self.assertEqual(f("Поїзд на радіокеруванні, в коробці 54х25.5х7 см"), (540.0, 255.0, 70.0))
        self.assertEqual(f("Трамвай кор.64 * 5 * 24"), (640.0, 50.0, 240.0))
        self.assertEqual(f("Конструктор IBLOCK короб. 24*16*6"), (240.0, 160.0, 60.0))
        self.assertEqual(f("Набір у коробці 195x210x20 мм"), (195.0, 210.0, 20.0))
        self.assertEqual(f("Сміттєвоз (в коробці 19,5х40х13,5 см)"), (195.0, 400.0, 135.0))

    def test_unlabelled_or_ambiguous_rejected(self):
        f = g.dims_from_name
        self.assertIsNone(f("Логічна гра (деревʼяна дошка 18х12.5 см, фігурки)"))     # розмір виробу, не коробки
        self.assertIsNone(f("Блокнот в подар.коробочці з ручкою 195x210х20mm"))        # «коробочці» — не мітка
        self.assertIsNone(f("Машинка в коробці 150х210х20"))                            # без одиниці й >120 — неоднозначно
        self.assertIsNone(f("в коробці 5х5"))                                           # лише два числа
        self.assertIsNone(f(""))
        self.assertIsNone(f(None))
        self.assertIsNone(f("в коробці 0х5х5 см"))                                      # нуль поза межами

    def test_name_fact_beats_estimate_in_classify(self):
        d = mk_dicts()
        d.estimates = {"cat": {"10": {"n": 20, "dens": 0.2, "dims_mm": [300.0, 200.0, 100.0], "wcap": 5000.0}}}
        it = mk_item(name='Машинка "Тест" в коробці 10х10х10 см', params=[], description=DESC_UA.split('<br/><br/>')[0])
        # вага з опису (DESC_UA) може бути; важливо: габарит із назви, не медіанний 300×200×100
        why, rec = g.classify(it, None, d, COST, date(2026, 12, 26))
        self.assertEqual(why, "ok")
        self.assertEqual(rec["dims"], (100.0, 100.0, 100.0))
        self.assertTrue(rec["dims_from_name"])
        self.assertFalse(rec["estimated"]["dims"])

    def test_prefix_words_and_mixed_layout_units(self):
        f = g.dims_from_name
        for bad in ("Корзина 40х30х20 см", "Корона 30х20х10 см", "Король лев 30х20х10", "Корпус 20*10*5", "Корм 3х4х5"):
            self.assertIsNone(f(bad), bad)                                              # слова-однокорінні — не мітка коробки
        self.assertEqual(f("кор. 100х50х20 mм"), (100.0, 50.0, 20.0))                   # латиниця+кирилиця = мм (не ×10)
        self.assertEqual(f("кор. 10х5х2 cм"), (100.0, 50.0, 20.0))
        self.assertEqual(f("Поїзд у коробці 30х10х8"), (300.0, 100.0, 80.0))

    def test_ru_name_fallback_and_report_counter(self):
        d = mk_dicts()
        d.estimates = {"cat": {"10": {"n": 20, "dens": 0.2, "dims_mm": [300.0, 200.0, 100.0], "wcap": 5000.0}}}
        it = mk_item(name="Машинка Тест", params=[], description=DESC_UA.split("<br/><br/>")[0])
        ru_item = {"id": "100", "name": "Машинка в коробке 10х10х10 см"}
        self.assertEqual(g.dims_from_name(ru_item["name"]), (100.0, 100.0, 100.0))      # «коробке» (рос. форма в назві Toysi) — теж мітка
        ru_item["name"] = "Машинка кор. 10х10х10 см"
        why, rec = g.classify(it, ru_item, d, COST, date(2026, 12, 26))
        self.assertEqual(rec["dims"] if why == "ok" else why, (100.0, 100.0, 100.0))
        self.assertTrue(rec["dims_from_name"])


class TestMusicAndPhotoPromote(unittest.TestCase):
    OPTS = [["dea1", "без музичного супроводу", "без"], ["82e7", "з музичним супроводом", "з"]]

    def test_music_pick(self):
        f = g._pick_music
        self.assertEqual(f(self.OPTS, "Піаніно озвучене, грає мелодії")[0][0], "82e7")
        self.assertEqual(f(self.OPTS, "Телефон батар.муз.світ.")[0][0], "82e7")
        self.assertEqual(f(self.OPTS, "Співає пісні, інтерактивна")[0][0], "82e7")
        self.assertEqual(f(self.OPTS, "Конструктор 100 деталей")[0][0], "dea1")
        self.assertEqual(f(self.OPTS, "Машинка без звуку")[0][0], "dea1")
        self.assertIsNone(f([["x", "інше", "x"]], "звук"))
        # хибні «з» за аудитом #3029: назви ігор/персонажів і слова в іншому значенні
        for bad in ("Спрункі Таннер. Персонаж музичної гри Incredibox Sprunki", "Плюш My Melody Мелоді 30 см",
                    "Еспресо-Сеньйора завжди грає різні театральні ролі", "Колекція: Мелодійні сни, Соната блакитного місяця",
                    "любить плавати, співати, грати у бейсбол", "Кролик, який виграє у всіх конкурсах"):
            self.assertEqual(f(self.OPTS, bad)[0][0], "dea1", bad)
        # справжні «з»
        self.assertEqual(f(self.OPTS, "Мʼяка іграшка Лев Бася музичний 35см", "Мʼяка іграшка Лев Бася музичний 35см")[0][0], "82e7")   # «музичний» у назві
        self.assertEqual(f(self.OPTS, "Санта: кнопка з нотою, працює на батарейках")[0][0], "82e7")
        self.assertEqual(f(self.OPTS, "Скарбничка, дракончик починає співати веселу пісеньку")[0][0], "82e7")
        self.assertEqual(f(self.OPTS, "УКР мова, пісні, вірші, рухає головою")[0][0], "82e7")

    def test_music_attr_in_fill_required(self):
        d = mk_dicts()
        d.attr_sets["782"] = {"title": "Моделі", "attrs": [{"code": "11485", "title": "Музичний супровід", "type": "select", "sys": False, "req": True}]}
        d.attr_opts = {("782", "11485"): self.OPTS}
        out, miss = g.fill_required_attrs("782", mk_item(name="Машинка зі звуком"), {}, d)
        self.assertIsNone(miss)
        self.assertEqual(out[0][2], "82e7")
        out, miss = g.fill_required_attrs("782", mk_item(name="Машинка", description="Проста машинка."), {}, d)
        self.assertEqual(out[0][2], "dea1")

    def test_first_suitable_photo_becomes_main(self):
        d = mk_dicts()
        d.market = {}
        cat = {"100": {**mk_item(), "pictures": ["https://toysi.ua/p/enl_100.jpg", "https://toysi.ua/p/enl_100b.jpg", "https://toysi.ua/p/enl_100c.jpg"]},
               "101": {**mk_item(id="101"), "pictures": ["https://toysi.ua/p/enl_101.jpg", "https://toysi.ua/p/enl_101b.jpg"]}}

        def checker(urls):
            res = {}
            for u in urls:
                res[u] = False if (u.endswith("/100.jpg") or u.endswith("/101.jpg") or u.endswith("/101b.jpg")) else (True if u.endswith("/100c.jpg") else None)
            return res
        x, _u, rep = g.build_feed_ex(cat, {}, d, COST, today=date(2026, 12, 26), photo_checker=checker)
        self.assertEqual(rep["offers"], 1)                                     # 100 врятовано фото c; 101 — придатного нема
        self.assertEqual(rep["photo_promoted"], 1)
        self.assertEqual(rep["reasons"].get("photo_too_small"), 1)
        i = x.index("<picture>")
        self.assertTrue(x[i:i + 60].startswith("<picture>https://toysi.ua/p/100c.jpg"))   # головне — придатне
        self.assertNotIn("https://toysi.ua/p/100.jpg", x)                       # замале головне прибрано


class TestSoftToyAttrs(unittest.TestCase):
    SIZES = [["a", "до 20 см", ""], ["b", "від 21 до 30 см", ""], ["c", "від 31 до 50 см", ""], ["d", "від 51 до 100 см", ""], ["e", "від 100 см і більше", ""]]

    def test_height_only_from_explicit_fact(self):
        f = g._toy_height_cm
        self.assertEqual(f("Мʼяка іграшка Лев Бася 35см", ""), 35.0)
        self.assertEqual(f("Іграшка Зайчик 22,5 см", ""), 22.5)
        self.assertIsNone(f("Мʼяка іграшка Мишка", ""))                                # нема числа
        self.assertIsNone(f("Набір 20 см та 30 см", ""))                                # два різні числа — не вгадуємо
        self.assertEqual(f("Мʼяка іграшка Мишка", "Висота іграшки: 40 см, вага 300 г"), 40.0)   # з опису лише з «висота»
        self.assertIsNone(f("Мʼяка іграшка Мишка", "довжина шарфа 40 см"))
        self.assertIsNone(f("Іграшка 1 см", ""))                                        # поза межами 3–150

    def test_size_class(self):
        f = g._pick_size_class
        self.assertEqual(f(self.SIZES, 18)[0][0], "a")
        self.assertEqual(f(self.SIZES, 20)[0][0], "a")
        self.assertEqual(f(self.SIZES, 30)[0][0], "b")
        self.assertEqual(f(self.SIZES, 35)[0][0], "c")
        self.assertEqual(f(self.SIZES, 75)[0][0], "d")
        self.assertEqual(f(self.SIZES, 120)[0][0], "e")

    def test_fill_height_size_and_base_colour_to_manufacturer(self):
        d = mk_dicts()
        d.attr_sets["775"] = {"title": "Мʼякі", "attrs": [
            {"code": "110", "title": "Висота", "type": "float", "sys": False, "req": True},
            {"code": "2263", "title": "Габарити", "type": "select", "sys": False, "req": True},
            {"code": "12097", "title": "Базовий колір", "type": "multiselect", "sys": False, "req": True},
            {"code": "78", "title": "Колір виробника", "type": "multiselect", "sys": False, "req": True}]}
        d.attr_opts = {("775", "2263"): self.SIZES,
                       ("775", "12097"): [["w1", "рожевий", ""], ["w2", "білий", ""]],
                       ("775", "78"): [["m1", "рожевий", ""], ["m2", "білий", ""], ["m3", "чорний", ""]]}
        it = mk_item(name="Мʼяка іграшка Зайка 35 см", description="Мʼяка іграшка.")
        out, miss = g.fill_required_attrs("775", it, {}, d, fills={"12097": "w1"})
        self.assertIsNone(miss)
        got = {a[0]: a for a in out}
        self.assertEqual(got["110"][3], "35")
        self.assertEqual(got["2263"][2], "c")
        self.assertEqual(got["12097"][2], "w1")
        self.assertEqual(got["78"][3], "рожевий")                                       # 78 виведено з обраного базового кольору
        # без висоти — не вигадуємо
        it2 = mk_item(name="Мʼяка іграшка Зайка", description="Мʼяка іграшка.")
        out2, miss2 = g.fill_required_attrs("775", it2, {}, d, fills={"12097": "w1"})
        self.assertEqual(miss2, "missing_attr:110")
        # інший листок: висота не береться з назви
        d.attr_sets["999"] = {"title": "Інше", "attrs": [{"code": "110", "title": "Висота", "type": "float", "sys": False, "req": True}]}
        self.assertEqual(g.fill_required_attrs("999", it, {}, d)[1], "missing_attr:110")

    def test_height_rejects_box_chain_range_and_length(self):
        f = g._toy_height_cm
        for bad in ("Лялька в коробці 24*6*33 см", "Фігурка (25 х 30 см)", "Іграшка 7-8 см", "Іграшка 15-16 см", "Іграшка довжина 50 см",
                    "Одяг для ляльки Baby Born (43 см)", "Крісло (44х78х56 см)", "Гілка 200 см", "Підставка 5 см"):
            self.assertIsNone(f(bad, ""), bad)
        self.assertIsNone(f("Фігурка", "Висота PODS (блоку) - 4,5 см"))
        self.assertIsNone(f("Фігурка", "висота будиночка – 15,8 см"))
        self.assertEqual(f("Лялька Софі 33 см", ""), 33.0)
        self.assertEqual(f("Фігурка", "Висота ляльки 30 см"), 30.0)

    def test_size_class_boundaries(self):
        f = g._pick_size_class
        for h, want in ((20.9, "a"), (21, "b"), (30.5, "b"), (31, "c"), (50, "c"), (51, "d"), (100, "d"), (100.5, "d"), (101, "e")):
            self.assertEqual(f(self.SIZES, h)[0][0], want, h)

    def test_manufacturer_colour_follows_base_colour_over_prefix_match(self):
        d = mk_dicts()
        d.attr_sets["775"] = {"title": "Мʼякі", "attrs": [
            {"code": "12097", "title": "Базовий колір", "type": "multiselect", "sys": False, "req": True},
            {"code": "78", "title": "Колір виробника", "type": "multiselect", "sys": False, "req": True}]}
        d.attr_opts = {("775", "12097"): [["w1", "коричневий", ""], ["w2", "білий", ""]],
                       ("775", "78"): [["m0", "коричневий, корида, кориця", ""], ["m1", "коричневий", ""], ["m2", "білий", ""]]}
        it = mk_item(name="Мʼяка іграшка Корівка", description="Мʼяка іграшка.")
        out, miss = g.fill_required_attrs("775", it, {}, d, fills={"12097": "w1"})
        self.assertIsNone(miss)
        self.assertEqual({a[0]: a[3] for a in out}["78"], "коричневий")                 # а не «корінь/корида…»

    def test_height_audit2_cases(self):
        f = g._toy_height_cm
        self.assertIsNone(f("Фігурка", "Розмір 60 см у висоту та 90 см у ширину"))
        self.assertIsNone(f("Фігурка", "розміри пакування: довжина 19, ширина 23, висота 27 см"))
        self.assertIsNone(f("Набір одягу для ляльки Baby Born з аксесуарами в наборі, комплект (43 см)", ""))
        self.assertIsNone(f("Фігурка", "підходить для ляльок висотою 43 см"))
        self.assertIsNone(f("Іграшка 20 см х 30 см", ""))
        self.assertEqual(f("Кінь на липучках 22см", ""), 22.0)               # «х» в кінці слова — не ланцюжок

    def test_manufacturer_colour_from_text_via_base_dictionary(self):
        d = mk_dicts()
        d.attr_sets["775"] = {"title": "Мʼякі", "attrs": [
            {"code": "12097", "title": "Базовий колір", "type": "multiselect", "sys": False, "req": True},
            {"code": "78", "title": "Колір виробника", "type": "multiselect", "sys": False, "req": True}]}
        d.attr_opts = {("775", "12097"): [["w1", "коричневий", ""], ["w2", "чорний", ""]],
                       ("775", "78"): [["m0", "коричневий, корида, кориця", ""], ["m1", "коричневий", ""], ["m2", "чорний, чорнильний", ""], ["m3", "чорний", ""]]}
        it = mk_item(name="Мʼяка іграшка Ведмедик коричневий", description="Мʼяка іграшка.")
        out, miss = g.fill_required_attrs("775", it, {}, d)
        self.assertEqual({a[0]: a[3] for a in out}.get("78"), "коричневий")

    def test_height_audit3_cases(self):
        f = g._toy_height_cm
        self.assertIsNone(f("Фігурка", "підходить для ляльок BABY born висотою 43 см."))
        self.assertIsNone(f("Одяг для ляльки (43 см)", ""))
        self.assertIsNone(f("Набір одягу Baby Born 43 см", ""))
        self.assertIsNone(f("Іграшка 15 см х 20 см", ""))
        self.assertEqual(f('Лялька "Русалочка" з аксесуарами 29 см', ""), 29.0)
        self.assertEqual(f("Фігурка", "Одягнена в гарне вбрання. Висота іграшки 16 см"), 16.0)
        self.assertEqual(f("Фігурка", "Велика лялечка висотою 27 см"), 27.0)


class TestClassAgeAndNeutralGender(unittest.TestCase):
    AGE = [["a1", "від народження", ""], ["a3", "від 3 років", ""], ["a5", "від 5 років", ""], ["a6", "від 6 років", ""]]

    def _dicts(self, leaf, attrs, opts):
        d = mk_dicts()
        d.attr_sets[leaf] = {"title": "T", "attrs": [{"code": c, "title": ti, "type": ty, "sys": False, "req": True} for c, ti, ty in attrs]}
        d.attr_opts = {(leaf, c): o for c, o in opts.items()}
        return d

    def test_class_age_only_for_listed_classes_and_no_baby_hints(self):
        f = g._class_age_years
        self.assertEqual(f("862", "Набір для рукоділля Зайчик", "Створіть іграшку"), 3)
        self.assertEqual(f("776", "Пазл 100 елементів", ""), 3)
        for code in ("775", "773", "768", "777", "779", "778", "771", "780", "231", "3393"):
            self.assertIsNone(f(code, "Іграшка", ""), code)                       # змішані класи — не ставимо
        for txt in ("Конструктор для малюків", "підходить від 18 місяців", "для найменших", "від народження", "0+", "Іграшка 1+", "для дітей від 1 року", "Baby puzzle"):
            self.assertIsNone(f("772", txt, ""), txt)

    def test_age_fact_beats_class_and_class_fills_else(self):
        d = self._dicts("862", [("2289", "Вік дитини", "multiselect")], {"2289": self.AGE})
        out, miss = g.fill_required_attrs("862", mk_item(name="Набір для рукоділля від 5 років", description=""), {}, d)
        self.assertIsNone(miss)
        self.assertEqual(out[0][3], "від 5 років")                                 # факт
        out, miss = g.fill_required_attrs("862", mk_item(name="Набір для рукоділля Зайчик", description="Створіть іграшку."), {}, d)
        self.assertEqual(out[0][3], "від 3 років")                                 # клас, ніколи молодше 3
        out, miss = g.fill_required_attrs("862", mk_item(name="Набір для рукоділля для малюків", description=""), {}, d)
        self.assertEqual(miss, "missing_attr:2289")                                # натяк на малюків — не ставимо
        d2 = self._dicts("775", [("2289", "Вік дитини", "multiselect")], {"2289": self.AGE})
        out, miss = g.fill_required_attrs("775", mk_item(name="Мʼяка іграшка Зайка", description=""), {}, d2)
        self.assertEqual(miss, "missing_attr:2289")                                # змішаний клас

    def test_class_age_never_below_three(self):
        for code, n in g._CLASS_MIN_AGE.items():
            self.assertGreaterEqual(n, 3, code)

    def test_neutral_gender_both_options_only_without_signs(self):
        gender = [["g", "для дівчаток", ""], ["b", "для хлопчиків", ""]]
        d = self._dicts("231", [("2469", "Стать", "multiselect")], {"2469": gender})
        out, miss = g.fill_required_attrs("231", mk_item(name="Книга Казки на ніч", description="Збірка казок."), {}, d)
        self.assertIsNone(miss)
        self.assertEqual(out[0][2], "g,b")
        out, miss = g.fill_required_attrs("231", mk_item(name="Книга для дівчаток Казки", description=""), {}, d)
        self.assertEqual(out[0][2], "g")                                           # пряме слово — лише одна стать
        out, miss = g.fill_required_attrs("231", mk_item(name="Книга для хлопчиків Машини", description=""), {}, d)
        self.assertEqual(out[0][2], "b")
        d6 = self._dicts("6611", [("2469", "Стать", "multiselect")], {"2469": gender + [["m", "для чоловіків", ""], ["w", "для жінок", ""]]})
        out, miss = g.fill_required_attrs("6611", mk_item(name="Костюм Вампір", description=""), {}, d6)
        self.assertEqual(miss, "missing_attr:2469")                                # клас не нейтральний
        self.assertTrue(ea.gender_explicit("Набір для хлопчиків"))
        self.assertFalse(ea.gender_explicit("Лялька Барбі"))

    def test_audit_expert_fills_beat_class_age_and_gender(self):
        d = self._dicts("8717", [("2289", "Вік дитини", "multiselect"), ("2469", "Стать", "multiselect")],
                        {"2289": self.AGE, "2469": [["g", "для дівчаток", ""], ["b", "для хлопчиків", ""]]})
        it = mk_item(name="Розмальовка Зайчик", description="Розмальовка.")
        out, miss = g.fill_required_attrs("8717", it, {}, d)                     # без fills — клас/нейтральна стать
        self.assertEqual({a[0]: a[2] for a in out}, {"2289": "a3", "2469": "g,b"})
        out, miss = g.fill_required_attrs("8717", it, {}, d, fills={"2289": "a6", "2469": "b"})   # експерт сильніший за клас
        self.assertIsNone(miss)
        self.assertEqual({a[0]: a[2] for a in out}, {"2289": "a6", "2469": "b"})

    def test_audit_age_option_chosen_by_years_not_months(self):
        opts = [["m3", "від 3 місяців", ""], ["y3", "від 3 років", ""], ["y5", "від 5 років", ""]]
        d = self._dicts("862", [("2289", "Вік дитини", "multiselect")], {"2289": opts})
        out, miss = g.fill_required_attrs("862", mk_item(name="Набір для рукоділля", description=""), {}, d)
        self.assertEqual(out[0][2], "y3")                                          # не «від 3 місяців»
        out, miss = g.fill_required_attrs("862", mk_item(name="Набір для рукоділля від 5 років", description=""), {}, d)
        self.assertEqual(out[0][2], "y5")

    def test_audit_baby_hints_block_class_age_and_signs_block_neutral_gender(self):
        f = g._class_age_years
        for txt in ("Моя перша мозаїка", "Набір Перші кроки", "Пазли Maxi 30 ел", "Конструктор Великі блоки", "Пазл 2-3 елемента", "для дітей до 3 років"):
            self.assertIsNone(f("860", txt, ""), txt)
        gender = [["g", "для дівчаток", ""], ["b", "для хлопчиків", ""]]
        for txt in ("Розмальовка Тачки", "Розмальовка Феї", "Дівчача вечірка", "Хлопчачий мікс", "Fashion Girls", "Поні та друзі", "Пірати"):
            self.assertIsNone(ea.pick_gender_neutral(gender, txt), txt)
        self.assertEqual(len(ea.pick_gender_neutral(gender, "Розмальовка Казки")), 2)

    def test_audit_counters_distinguish_fact_expert_class(self):
        AGE = [["a3", "від 3 років", ""], ["a5", "від 5 років", ""]]
        GENDER = [["g", "для дівчаток", ""], ["b", "для хлопчиків", ""]]

        def run(name, fills=None, desc=""):
            d = mk_dicts()
            d.attr_sets = {"782": {"title": "Моделі", "attrs": [{"code": "2289", "title": "Вік дитини", "type": "multiselect", "sys": False, "req": True},
                                                              {"code": "2469", "title": "Стать", "type": "multiselect", "sys": False, "req": True}]}}
            d.attr_opts = {("782", "2289"): AGE, ("782", "2469"): GENDER}
            d.estimates = ee.build_table(facts(9))
            if fills:
                d.fills = {"100": fills}
            g._CLASS_MIN_AGE["782"] = 3
            g._NEUTRAL_GENDER_LEAVES.add("782")
            try:
                return g.classify(mk_item(name=name, description=desc or "Іграшка."), None, d, COST, date(2026, 12, 26))
            finally:
                g._CLASS_MIN_AGE.pop("782", None)
                g._NEUTRAL_GENDER_LEAVES.discard("782")

        why, rec = run("Модель Зайчик від 5 років для хлопчиків")                 # прямий факт віку й статі
        self.assertEqual(why, "ok"); self.assertEqual((rec["estimated"]["age"], rec["estimated"]["age_class"], rec["estimated"]["gender"]), (False, False, False))
        why, rec = run("Модель Зайчик")                                                              # клас + нейтральна стать
        self.assertEqual(why, "ok"); self.assertEqual((rec["estimated"]["age"], rec["estimated"]["age_class"], rec["estimated"]["gender"]), (True, True, True))
        why, rec = run("Модель Зайчик", fills={"2289": "a5", "2469": "b"})                           # експерт: не факт, але й не клас
        self.assertEqual(why, "ok"); self.assertEqual((rec["estimated"]["age"], rec["estimated"]["age_class"], rec["estimated"]["gender"]), (True, False, True))


class TestMulticolour78(unittest.TestCase):
    OPTS = [["c1", "білий", ""], ["c2", "червоний", ""], ["mc", "різнокольоровий", ""]]

    def kind(self, code, name, specs=None, free=""):
        return g._multicolour_kind(code, name, free, specs or {})

    def test_class_plasticine_sets_only_in_858_862(self):
        self.assertEqual(self.kind("858", 'Набір для творчості з повітряним пластиліном "ЛіпиКазки" (ЗАЙЧИК)'), "class")
        self.assertEqual(self.kind("858", 'Набір для ліплення "MIMI ТІСТО Капібара" (укр)'), "class")
        self.assertIsNone(self.kind("775", "Пластилін набір"))                                  # інші листки — не чіпаємо

    def test_single_colour_classes_and_accessories_not_set(self):
        for n in ("Глина самозастигаюча Kite Creative, теракотова, 500 гр", 'Набір для кінетичного піску "Magic Sand"',
                  "Слайм Strateg 100 г", "Сортер + дошка для пластиліну Тварини", "Набір аксесуарів для ліплення",
                  "Пластилін червоний 200 г", "Зроби свій брелок Worry Stones з повітряним пластиліном", "Набір інструментів для ліплення (Малиновий)", "Набір для шиття Хрюша"):
            self.assertIsNone(self.kind("858", n), n)

    def test_explicit_single_colour_in_specs_blocks(self):
        self.assertIsNone(self.kind("858", "Набір пластиліну", {"color": "Синій"}))
        self.assertEqual(self.kind("858", "Набір пластиліну", {"color": "різнокольоровий"}), "fact")

    def test_fact_words(self):
        for n in ("Пластилін 18 кол. 360г", 'Набір "UDO" 36 кольорів по 6г', "Рухомі очі, 20мм, кольорові", "Помпони різнокольорові"):
            self.assertEqual(self.kind("862", n), "fact", n)
        self.assertIsNone(self.kind("862", "Помпони 1 колір 15 шт"))
        self.assertIsNone(self.kind("858", "Пластилін одноколірний 300 г"))
        self.assertIsNone(self.kind("858", "Пластилін прямокутний 1 колір"))
        self.assertEqual(self.kind("862", "Набір для творчості", free="Склад: 12 кольорів фетру"), "fact")          # факт у вільному тексті опису
        self.assertIsNone(self.kind("862", "Набір для творчості", free="Склад: фетр"))

    def test_option_picked_and_expert_beats_class(self):
        d = mk_dicts()
        d.attr_sets = {"858": {"title": "Ліплення", "attrs": [{"code": "78", "title": "Колір виробника", "type": "multiselect", "sys": False, "req": True}]}}
        d.attr_opts = {("858", "78"): self.OPTS}
        it = mk_item(name='Набір з повітряним пластиліном "Квіти"')
        out, miss = g.fill_required_attrs("858", it, {}, d)
        self.assertIsNone(miss); self.assertEqual(out[0][2], "mc")
        out, miss = g.fill_required_attrs("858", it, {}, d, fills={"78": "c2"})
        self.assertEqual(out[0][2], "c2")                                                       # експерт сильніший за клас
        out, miss = g.fill_required_attrs("858", mk_item(name="Глина самозастигаюча"), {}, d)
        self.assertEqual(miss, "missing_attr:78")

    def test_counter_class_only(self):
        d = mk_dicts()
        d.attr_sets = {"782": {"title": "Моделі", "attrs": [{"code": "78", "title": "Колір виробника", "type": "multiselect", "sys": False, "req": True}]}}
        d.attr_opts = {("782", "78"): self.OPTS}
        d.estimates = ee.build_table(facts(9))
        g._MULTICOLOUR_LEAVES.add("782")
        try:
            why, rec = g.classify(mk_item(name='Набір з пластиліном "Квіти"'), None, d, COST, date(2026, 12, 26))
            self.assertEqual(why, "ok"); self.assertTrue(rec["estimated"]["color"])
            why, rec = g.classify(mk_item(name="Набір з пластиліном 12 кольорів"), None, d, COST, date(2026, 12, 26))
            self.assertEqual(why, "ok"); self.assertFalse(rec["estimated"]["color"])          # факт, не клас
        finally:
            g._MULTICOLOUR_LEAVES.discard("782")

    def test_report_counts_class_only_through_build_feed_ex(self):
        d = mk_dicts()
        d.attr_sets = {"782": {"title": "Моделі", "attrs": [{"code": "78", "title": "Колір виробника", "type": "multiselect", "sys": False, "req": True}]}}
        d.attr_opts = {("782", "78"): self.OPTS}
        d.estimates = ee.build_table(facts(9))
        g._MULTICOLOUR_LEAVES.add("782")
        try:
            items = {"100": mk_item(name='Набір з пластиліном "Квіти"'), "101": mk_item(id="101", name="Набір з пластиліном 12 кольорів")}
            _x, _u, rep = g.build_feed_ex(items, {}, d, COST, today=date(2026, 12, 26))
            self.assertEqual(rep["offers"], 2)
            self.assertEqual(rep["estimated"]["estimated_color"], 1)                      # лише клас; факт не рахуємо
            d.fills = {"100": {"78": "mc"}}                                               # експерт обрав саме «різнокольоровий»: уже не клас
            _x, _u, rep = g.build_feed_ex(items, {}, d, COST, today=date(2026, 12, 26))
            self.assertEqual(rep["estimated"]["estimated_color"], 0)
        finally:
            g._MULTICOLOUR_LEAVES.discard("782")
