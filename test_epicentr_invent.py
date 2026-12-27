"""Тести epicentr_invent: запасні значення обов'язкових характеристик і країна (рішення власника 27.12.2026) — і запобіжники до них."""
import os
import unittest
from datetime import date
from unittest import mock

import epicentr_invent as ei
import generate_epicentr_feed as g
from test_generate_epicentr_feed import COST, DESC_UA, mk_dicts, mk_item

ON = {"EPICENTR_INVENT": "1"}
OFF = {"EPICENTR_INVENT": "0"}

AGE_OPTS = [["m6", "від 6 місяців", ""], ["y1", "від 1 року", ""], ["y3", "від 3 років", ""], ["y5", "від 5 років", ""],
            ["y6", "від 6 років", ""], ["y10", "від 10 років", ""]]


class TestFlag(unittest.TestCase):
    def test_default_on_and_env_off(self):
        env = {k: v for k, v in os.environ.items() if k != "EPICENTR_INVENT"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertTrue(ei.enabled())
        for off in ("0", "false", "OFF", "no"):
            with mock.patch.dict(os.environ, {"EPICENTR_INVENT": off}):
                self.assertFalse(ei.enabled(), off)
        with mock.patch.dict(os.environ, ON):
            self.assertTrue(ei.enabled())


class TestAgeSafeguard(unittest.TestCase):                                   # запобіжник 3а
    def test_never_below_three_years(self):
        got = ei.pick_age(AGE_OPTS, "Іграшка", None)
        self.assertEqual(got, [("y3", "від 3 років")])                         # не «від 6 місяців», не «від 1 року»

    def test_not_below_explicit_age_in_card(self):
        self.assertEqual(ei.pick_age(AGE_OPTS, "Іграшка", 5), [("y5", "від 5 років")])
        self.assertEqual(ei.pick_age(AGE_OPTS, "Іграшка", 7), [("y10", "від 10 років")])      # найближча не нижча за явний
        self.assertIsNone(ei.pick_age(AGE_OPTS, "Іграшка", 12))                               # нема опції ≥ явного віку — не вигадуємо

    def test_hazard_raises_age(self):
        for txt in ("Набір з дрібними деталями", "Іграшка з магнітами", "гострі краї"):
            with self.subTest(txt=txt):
                self.assertEqual(ei.pick_age(AGE_OPTS, txt, None), [("y6", "від 6 років")])

    def test_hazard_never_lowers_explicit(self):
        self.assertEqual(ei.pick_age(AGE_OPTS, "дрібні деталі", 10), [("y10", "від 10 років")])

    def test_plus_format_for_recommendations(self):
        opts = [["a", "0+", ""], ["b", "3+", ""], ["c", "6+", ""], ["d", "8-10", ""]]
        self.assertEqual(ei.pick_age(opts, "x", None), [("b", "3+")])
        self.assertEqual(ei.pick_age(opts, "x", 5), [("c", "6+")])

    def test_months_options_never_chosen(self):
        self.assertIsNone(ei.pick_age([["m", "від 6 місяців", ""], ["n", "від народження", ""]], "x", None))


class TestNeverInvented(unittest.TestCase):                                  # запобіжник 3б
    TABLE = {"mode": {"L": {"1": {"v": "o1", "n": 50, "k": 40}}}, "num": {"L": {"1": {"med": 10.0, "n": 50}}}}

    def test_never_titles(self):
        for title in ("Сертифікат відповідності", "Екологічно чисте", "Гіпоалергенно", "Безпека", "Медичні властивості", "Харчовий сорт",
                      "Рік видання", "Кількість деталей", "Кількість отворів для бульбашок", "Об'єм", "Джерело живлення", "Світлові ефекти",
                      "Палітурка", "Жанр", "Автор", "Вага", "Персонаж", "Натуральний склад"):
            with self.subTest(title=title):
                self.assertTrue(ei.title_is_never(title))
                self.assertIsNone(ei.pick_select([["o1", "інше", ""], ["o2", "x", ""]], title, "1", "L", "текст", self.TABLE, False, False))
                self.assertIsNone(ei.pick_number(title, "1", "L", self.TABLE))

    def test_yes_no_attributes_not_invented(self):
        for opts in ([["a", "так", ""], ["b", "ні", ""]], [["a", "є", ""], ["b", "немає", ""]]):
            self.assertIsNone(ei.pick_select(opts, "Музичний супровід", "1", "L", "x", self.TABLE, False, False))

    def test_neutral_option_for_generic_attribute(self):
        got = ei.pick_select([["o1", "тварини", ""], ["o9", "Інше", ""]], "Тип", "7", "L", "x", {}, False, False)
        self.assertEqual(got, ([("o9", "Інше")], "neutral"))

    def test_multicolour_only_for_colour_without_specific_colour(self):
        opts = [["c1", "жовтий", ""], ["c2", "різнокольоровий", ""]]
        self.assertEqual(ei.pick_select(opts, "Базовий колір", "12097", "L", "x", {}, True, False)[0], [("c2", "різнокольоровий")])
        self.assertIsNone(ei.pick_select(opts, "Базовий колір", "12097", "L", "x", {}, True, True))          # у тексті конкретний колір
        self.assertIsNone(ei.pick_select(opts, "Тип", "7", "L", "x", {}, False, False))                       # не колір — «різнокольоровий» не підходить

    def test_mode_used_only_with_enough_facts_and_generic_titles(self):
        t = {"mode": {"L": {"7": {"v": "o1", "n": 30, "k": 20}}}}
        self.assertEqual(ei.pick_select([["o1", "тварини", ""], ["o2", "x", ""]], "Тип", "7", "L", "x", t, False, False)[1], "mode")
        self.assertIsNone(ei.pick_select([["o1", "тварини", ""]], "Тип", "7", "OTHER", "x", t, False, False))   # інший листок — нема опори
        self.assertIsNone(ei.pick_select([["o1", "кругла", ""]], "Форма", "7", "L", "x", t, False, False))      # форма — специфіка товару, лише нейтральне
        for title in ("Розмір", "Зріст", "Стать", "Мова", "Орієнтація", "Рівень складності", "Тип установки"):    # не з білого списку: мода суперечила б назві/вигадувала специфіку
            self.assertIsNone(ei.pick_select([["o1", "40x50", ""]], title, "7", "L", "x", t, False, False), title)
        weak = {"mode": {"L": {"7": {"v": "o1", "n": 40, "k": 12}}}}                                              # частка 0.3 < MIN_MODE_SHARE
        self.assertIsNone(ei.pick_select([["o1", "тварини", ""]], "Тип", "7", "L", "x", weak, False, False))
        self.assertIsNone(ei.pick_select([["o1", "жовтий", ""]], "Колір виробника", "7", "L", "x", t, False, False))   # конкретний колір не вгадуємо

    def test_material_never_against_text(self):
        t = {"mode": {"L": {"52": {"v": "wood", "n": 30, "k": 20}}}}
        opts = [["wood", "дерево", ""], ["pl", "пластик", ""]]
        self.assertIsNone(ei.pick_select(opts, "Матеріал", "52", "L", "Іграшка з міцного пластику", t, False, False))   # у тексті пластик — «дерево» не ставимо
        self.assertEqual(ei.pick_select(opts, "Матеріал", "52", "L", "Іграшка", t, False, False)[0], [("wood", "дерево")])   # тексту нема — мода дозволена
        opts2 = opts + [["x", "інше", ""]]
        self.assertEqual(ei.pick_select(opts2, "Матеріал", "52", "L", "Іграшка з міцного пластику", t, False, False)[0], [("x", "інше")])

    def test_material_families(self):
        self.assertEqual(ei.material_families("пластикова машинка"), {"plastic"})
        self.assertEqual(ei.material_families("дерев'яний конструктор з картону"), {"wood", "paper"})
        self.assertEqual(ei.material_families("іграшка"), set())

    def test_age_category_children_unless_adult_hint(self):
        opts = [["c", "діти", ""], ["a", "дорослі", ""]]
        self.assertEqual(ei.pick_select(opts, "Вікова категорія", "4018", "L", "Пазли логічні Пори року", {}, True, False), ([("c", "діти")], "logic"))
        self.assertIsNone(ei.pick_select(opts, "Вікова категорія", "4018", "L", "Пазл 1000 елементів для дорослих", {}, True, False))
        self.assertIsNone(ei.pick_select(opts, "Вікова категорія", "4018", "L", "Пазл 18+", {}, True, False))

    def test_numbers_only_linear_sizes(self):
        t = {"num": {"L": {"110": {"med": 25.0, "n": 40}, "9": {"med": 3.0, "n": 40}}}}
        self.assertEqual(ei.pick_number("Висота", "110", "L", t), (25.0, "median"))
        self.assertIsNone(ei.pick_number("Висота", "110", "OTHER", t))
        self.assertIsNone(ei.pick_number("Кількість елементів", "9", "L", t))

    def test_text_size_only_from_name(self):
        self.assertEqual(ei.pick_text("Розмір", "Мозаїка 12 см")[0], "12 см")
        self.assertIsNone(ei.pick_text("Розмір", "Мозаїка"))
        self.assertIsNone(ei.pick_text("Опис", "Мозаїка 12 см"))


class TestTableBuild(unittest.TestCase):
    def test_mode_needs_min_facts_and_median(self):
        recs = [{"leaf": "L", "attrs": [("7", "Тип", "o1", "тварини")]} for _ in range(ei.MIN_MODE)]
        recs += [{"leaf": "L", "attrs": [("7", "Тип", "o2", "інше")]}]
        recs += [{"leaf": "S", "attrs": [("7", "Тип", "o1", "тварини")]} for _ in range(ei.MIN_MODE - 1)]
        recs += [{"leaf": "L", "attrs": [("110", "Висота", None, str(10 + i))]} for i in range(ei.MIN_MODE)]
        t = ei.build_table(recs)
        self.assertEqual(t["mode"]["L"]["7"]["v"], "o1")
        self.assertNotIn("S", t["mode"])                                      # мало фактів — опори нема
        self.assertEqual(t["num"]["L"]["110"]["med"], 14.0)


class TestCountryDefault(unittest.TestCase):
    def test_china_when_no_facts(self):
        with mock.patch.dict(os.environ, ON):
            self.assertEqual(ei.country_default({}, "Невідомий"), "Китай")
            self.assertEqual(ei.country_default({"mic": ["Китай", "Україна"]}, "MIC"), "Китай")        # змішані факти, що містять Китай

    def test_not_against_known_facts(self):
        with mock.patch.dict(os.environ, ON):
            self.assertIsNone(ei.country_default({"ранок": ["Україна"]}, "Ранок"))                 # факти бренду без Китаю — не вигадуємо
            self.assertIsNone(ei.country_default({"trefl": ["Польща", "Україна"]}, "Trefl"))

    def test_off_flag(self):
        with mock.patch.dict(os.environ, OFF):
            self.assertIsNone(ei.country_default({}, "Невідомий"))


class TestClassifyIntegration(unittest.TestCase):
    def setUp(self):
        self.d = mk_dicts()
        self.d.attr_sets = {"782": {"title": "Моделі", "attrs": [
            {"code": "2289", "title": "Вік дитини", "type": "multiselect", "sys": False, "req": True},
            {"code": "7", "title": "Тип", "type": "select", "sys": False, "req": True},
            {"code": "110", "title": "Висота", "type": "float", "sys": False, "req": True},
            {"code": "999", "title": "Рік видання", "type": "select", "sys": False, "req": True}]}}
        self.d.attr_opts = {("782", "2289"): [["a1", "від 1 року", ""], ["a3", "від 3 років", ""], ["a5", "від 5 років", ""]],
                            ("782", "7"): [["t1", "тварини", ""], ["t9", "інше", ""]],
                            ("782", "999"): [["y1", "2020", ""], ["y2", "2021", ""]]}
        self.d.invent_table = {"num": {"782": {"110": {"med": 18.0, "n": 40}}}}
        self.d.attr_sets["782"]["attrs"].pop()            # рік видання прибираємо там, де перевіряємо ok; окремий тест нижче
        self.d.vendor_countries = {}

    def run_one(self, item, **kw):
        return g.classify(item, None, self.d, COST, date(2026, 12, 27))

    def test_invented_values_logged_and_valid(self):
        with mock.patch.dict(os.environ, ON):
            why, rec = self.run_one(mk_item(description=DESC_UA))
        self.assertEqual(why, "ok")
        got = {a[0]: (a[2], a[3]) for a in rec["attrs"]}
        self.assertEqual(got["2289"], ("a3", "від 3 років"))                  # не «від 1 року»
        self.assertEqual(got["7"], ("t9", "інше"))
        self.assertEqual(got["110"], (None, "18"))
        self.assertEqual({(ac, m) for ac, _v, m in rec["invented"]}, {("2289", "age_min"), ("7", "neutral"), ("110", "median")})

    def test_rollback_flag_restores_blocking(self):
        with mock.patch.dict(os.environ, OFF):
            why, rec = self.run_one(mk_item(description=DESC_UA))
        self.assertEqual(why, "missing_attr:2289")
        self.assertIsNone(rec)

    def test_facts_are_not_replaced(self):
        with mock.patch.dict(os.environ, ON):
            why, rec = self.run_one(mk_item(description=DESC_UA + "<br/><b>Вік:</b> 5 років"))
        self.assertEqual(why, "ok")
        self.assertEqual({a[0]: a[2] for a in rec["attrs"]}["2289"], "a5")
        self.assertNotIn("2289", {x[0] for x in rec["invented"]})

    def test_age_never_lowered_below_explicit_when_option_missing(self):
        with mock.patch.dict(os.environ, ON):
            why, _ = self.run_one(mk_item(description=DESC_UA + "<br/><b>Вік:</b> 9 років"))
        self.assertEqual(why, "missing_attr:2289")                           # опції «від 9 років» нема, нижчу не ставимо

    def test_never_themes_stay_blocked(self):
        self.d.attr_sets["782"]["attrs"].append({"code": "999", "title": "Рік видання", "type": "select", "sys": False, "req": True})
        with mock.patch.dict(os.environ, ON):
            why, _ = self.run_one(mk_item(description=DESC_UA))
        self.assertEqual(why, "missing_attr:999")

    def test_country_default_china_and_marked(self):
        d = mk_item(description=DESC_UA.replace("<b>Країна виробник:</b> Китай", ""), country="")
        with mock.patch.dict(os.environ, ON):
            why, rec = self.run_one(d)
        self.assertEqual(why, "ok")
        self.assertEqual(rec["country"], ("chn", "Китай"))
        self.assertTrue(rec["country_default"])

    def test_explicit_country_not_overwritten(self):
        with mock.patch.dict(os.environ, ON):
            why, rec = self.run_one(mk_item(country="Україна", description=DESC_UA.replace("Китай", "Україна")))
        self.assertEqual(rec["country"], ("ukr", "Україна"))
        self.assertFalse(rec["country_default"])

    def test_country_default_blocked_by_facts_without_china(self):
        self.d.vendor_countries = {"kinsmart": ["Україна"]}
        d = mk_item(description=DESC_UA.replace("<b>Країна виробник:</b> Китай", ""), country="")
        with mock.patch.dict(os.environ, ON):
            why, _ = self.run_one(d)
        self.assertEqual(why, "no_country")

    def test_country_rollback(self):
        d = mk_item(description=DESC_UA.replace("<b>Країна виробник:</b> Китай", ""), country="")
        with mock.patch.dict(os.environ, OFF):
            why, _ = self.run_one(d)
        self.assertEqual(why, "no_country")

    def test_report_counts_invented_separately(self):
        with mock.patch.dict(os.environ, ON):
            xml, upd, rep = g.build_feed_ex({"100": mk_item(description=DESC_UA)}, {}, self.d, COST, today=date(2026, 12, 27))
        inv = rep["invented"]
        self.assertTrue(inv["enabled"])
        self.assertEqual((inv["offers"], inv["values"]), (1, 3))
        self.assertEqual(inv["by_method"], {"age_min": 1, "neutral": 1, "median": 1})
        self.assertEqual(rep["offers"], 1)
        with mock.patch.dict(os.environ, OFF):
            xml, upd, rep = g.build_feed_ex({"100": mk_item(description=DESC_UA)}, {}, self.d, COST, today=date(2026, 12, 27))
        self.assertEqual(rep["offers"], 0)
        self.assertFalse(rep["invented"]["enabled"])


if __name__ == "__main__":
    unittest.main()
