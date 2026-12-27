"""Тести epicentr_invent: запасні значення обов'язкових характеристик і країна (рішення власника 27.12.2026) — і запобіжники до них."""
import contextlib
import io
import os
import unittest
from datetime import date
from unittest import mock
import xml.etree.ElementTree as ET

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

    def test_any_age_marker_blocks_invented_age(self):                       # аудит #3039, К1: невпізнана форма віку в тексті — не вигадуємо «від 3 років»
        for txt in ("Вік: 8+", "Подарунок дітям 8-12 років", "для хлопчика від 8 років", "підліткам 14+", "для дітей 10 років і старше",
                    "Рекомендовано для діток до 3 років", "від 3-х років", "6 міс.", "Брязкальце", "Прорізувач для малюка", "для немовлят",
                    "Для дорослих 18+"):
            with self.subTest(txt=txt):
                self.assertTrue(ei.has_age_marker(txt))
                self.assertIsNone(ei.pick_age(AGE_OPTS, "Іграшка " + txt, None))
        for txt in ("Іграшка", "Набір 12 предметів", "Машинка 1:32", "Розмір 15 см"):
            with self.subTest(txt=txt):
                self.assertFalse(ei.has_age_marker(txt))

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
        """аудит #3039, С6: усі форми так/ні (і з доданою нейтральною опцією, і multiselect) — ніколи не вигадуються."""
        forms = [["так", "ні"], ["Так", "Ні"], ["є", "немає"], ["ні", "так"], ["наявний", "відсутній"], ["присутній", "відсутній"],
                 ["так", "ні", "інше"], ["так", "ні", "не вказано"], ["є", "немає", "універсальний"], ["yes", "no"], ["так", "ні", "різнокольоровий"]]
        for form in forms:
            opts = [[f"o{i}", t, ""] for i, t in enumerate(form)]
            for multi in (False, True):
                for title in ("Музичний супровід", "Тип", "Базовий колір", "Матеріал", "Таймер"):
                    with self.subTest(form=form, multi=multi, title=title):
                        self.assertIsNone(ei.pick_select(opts, title, "1", "L", "x", self.TABLE, multi, False))

    def test_neutral_option_for_generic_attribute(self):
        got = ei.pick_select([["o1", "тварини", ""], ["o9", "Інше", ""]], "Тип", "7", "L", "x", {}, False, False)
        self.assertEqual(got, ([("o9", "Інше")], "neutral"))

    def test_multicolour_only_for_colour_without_specific_colour(self):
        opts = [["c1", "жовтий", ""], ["c2", "різнокольоровий", ""]]
        self.assertEqual(ei.pick_select(opts, "Базовий колір", "12097", "L", "x", {}, True, False)[0], [("c2", "різнокольоровий")])
        self.assertIsNone(ei.pick_select(opts, "Базовий колір", "12097", "L", "x", {}, True, True))          # у тексті конкретний колір
        self.assertIsNone(ei.pick_select(opts, "Тип", "7", "L", "x", {}, False, False))                       # не колір — «різнокольоровий» не підходить

    def test_mode_used_only_with_enough_facts_and_generic_titles(self):
        t = {"mode": {"L": {"7": {"v": "o1", "n": 30, "k": 27}}}}
        self.assertEqual(ei.pick_select([["o1", "тварини", ""], ["o2", "x", ""]], "Тип", "7", "L", "x", t, False, False)[1], "mode")
        self.assertIsNone(ei.pick_select([["o1", "тварини", ""]], "Тип", "7", "OTHER", "x", t, False, False))   # інший листок — нема опори
        self.assertIsNone(ei.pick_select([["o1", "кругла", ""]], "Форма", "7", "L", "x", t, False, False))      # форма — специфіка товару, лише нейтральне
        for title in ("Розмір", "Зріст", "Стать", "Мова", "Орієнтація", "Рівень складності", "Тип установки"):    # не з білого списку: мода суперечила б назві/вигадувала специфіку
            self.assertIsNone(ei.pick_select([["o1", "40x50", ""]], title, "7", "L", "x", t, False, False), title)
        weak = {"mode": {"L": {"7": {"v": "o1", "n": 40, "k": 12}}}}                                              # частка 0.3 < MIN_MODE_SHARE
        self.assertIsNone(ei.pick_select([["o1", "тварини", ""]], "Тип", "7", "L", "x", weak, False, False))
        self.assertIsNone(ei.pick_select([["o1", "жовтий", ""]], "Колір виробника", "7", "L", "x", t, False, False))   # конкретний колір не вгадуємо

    def test_material_mode_not_for_baby_and_soft(self):                      # аудит #3039, С1
        t = {"mode": {"L": {"52": {"v": "pl", "n": 30, "k": 25}}}}
        opts = [["pl", "пластик", ""], ["tx", "текстиль", ""]]
        for txt in ("Прорізувач для малюка", "Брязкальце", "М'яка іграшка", "Мʼяка іграшка Зайчик", "Текстильна лялька", "Іграшки для малюків", "Плюшевий ведмідь"):
            with self.subTest(txt=txt):
                self.assertIsNone(ei.pick_select(opts, "Матеріал", "52", "L", txt, t, False, False))
        self.assertEqual(ei.pick_select(opts, "Матеріал", "52", "L", "Конструктор", t, False, False)[1], "mode")

    def test_type_mode_needs_share_080(self):                                # аудит #3039, С2
        opts = [["o1", "тварини", ""]]
        mid = {"mode": {"L": {"7": {"v": "o1", "n": 100, "k": 79}}}}
        high = {"mode": {"L": {"7": {"v": "o1", "n": 100, "k": 80}}}}
        self.assertIsNone(ei.pick_select(opts, "Тип", "7", "L", "x", mid, False, False))
        self.assertEqual(ei.pick_select(opts, "Тип", "7", "L", "x", high, False, False)[1], "mode")

    def test_colour_words_detected(self):                                    # аудит #3039, С4
        for txt in ("Крила БУЗКОВИЙ спідниця", "ліловий", "Рюкзак бірюзовий", "хакі", "золота корона", "коричневий ведмідь", "срібло"):
            with self.subTest(txt=txt):
                self.assertTrue(ei.has_colour_word(txt))
        for txt in ("Іграшка", "Набір з 3 предметів", "Лялька Барбі"):
            self.assertFalse(ei.has_colour_word(txt))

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
        self.assertIsNone(ei.pick_number("Висота", "110", "L", t, "М'яка іграшка 28 см"))                 # аудит #3039, С3: у тексті вже є розмір із «см/мм»
        self.assertIsNone(ei.pick_number("Висота", "110", "L", t, "Фігурка 120 мм"))
        self.assertEqual(ei.pick_number("Висота", "110", "L", t, "Фігурка без розмірів"), (25.0, "median"))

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
            self.assertEqual(ei.country_default({}, "Невідомий"), ("Китай", "no_facts"))
            self.assertEqual(ei.country_default({"mic": {"Китай": 90, "Україна": 5}}, "MIC"), ("Китай", "facts"))    # мода за фактами: Китай найчастіший

    def test_not_against_known_facts(self):
        with mock.patch.dict(os.environ, ON):
            self.assertEqual(ei.country_default({"ранок": {"Україна": 40}}, "Ранок"), ("Україна", "facts"))   # факти без Китаю — країна за фактами, не Китай
            self.assertEqual(ei.country_default({"strateg": {"Україна": 30, "Китай": 14}}, "Strateg"), ("Україна", "facts"))   # мода
            self.assertEqual(ei.country_default({"trefl": {"Польща": 7, "Україна": 7}}, "Trefl"), (None, ""))     # нічия без Китаю — не вигадуємо
            self.assertEqual(ei.country_default({"x": {"Польща": 5, "Китай": 5}}, "X"), ("Китай", "facts"))      # нічия з Китаєм — Китай
            self.assertEqual(ei.country_default(None, "Будь-який"), (None, ""))                                 # факти не пораховано — ніякого запасу

    def test_off_flag(self):
        with mock.patch.dict(os.environ, OFF):
            self.assertEqual(ei.country_default({}, "Невідомий"), (None, ""))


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
        self.assertEqual(rec["country_default"], "no_facts")

    def test_explicit_country_not_overwritten(self):
        with mock.patch.dict(os.environ, ON):
            why, rec = self.run_one(mk_item(country="Україна", description=DESC_UA.replace("Китай", "Україна")))
        self.assertEqual(rec["country"], ("ukr", "Україна"))
        self.assertEqual(rec["country_default"], "")

    def test_country_from_brand_facts_not_china(self):
        self.d.vendor_countries = {"kinsmart": {"Україна": 3, "Китай": 1}}
        d = mk_item(description=DESC_UA.replace("<b>Країна виробник:</b> Китай", ""), country="")
        with mock.patch.dict(os.environ, ON):
            why, rec = self.run_one(d)
        self.assertEqual(why, "ok")
        self.assertEqual((rec["country"], rec["country_default"]), (("ukr", "Україна"), "facts"))

    def test_build_feed_ex_computes_brand_facts_guard(self):
        """аудит #3039, С5: build_feed_ex сам рахує факти країн за брендами з каталогу; без цього бренд з фактами «Україна» отримав би Китай."""
        self.d.vendor_countries = None
        others = {str(200 + i): mk_item(id=str(200 + i), name=f"Інша {i}", country="Україна",
                                        description=DESC_UA.replace("Китай", "Україна")) for i in range(3)}
        mine = mk_item(description=DESC_UA.replace("<b>Країна виробник:</b> Китай", ""), country="")
        with mock.patch.dict(os.environ, ON):
            xml, upd, rep = g.build_feed_ex({"100": mine, **others}, {}, self.d, COST, today=date(2026, 12, 27))
        o = [x for x in ET.fromstring(xml).findall("offers/offer") if x.get("id") == "100"][0]
        self.assertEqual([p.text for p in o.findall("param") if p.get("paramcode") == "country_of_origin"], ["Україна"])
        inv = rep["invented"]
        self.assertEqual((inv["country_default_from_facts"], inv["country_default_china_no_facts"]), (1, 0))

    def test_country_default_needs_computed_facts(self):
        self.d.vendor_countries = None
        d = mk_item(description=DESC_UA.replace("<b>Країна виробник:</b> Китай", ""), country="")
        with mock.patch.dict(os.environ, ON):
            why, _ = self.run_one(d)
        self.assertEqual(why, "no_country")                      # не build_feed_ex: ніякого запасу «Китай для всіх»

    def test_age_marker_forms_not_invented_end_to_end(self):
        for tail in ("<b>Вік:</b> 8+", "Дітям 8-12 років.", "Для хлопчика від 8 років.", "Підліткам 14+.", "Дітям 10 років і старше.",
                     "Рекомендовано для діток до 3 років.", "Подарунок хлопчику чи дівчинці від 8 років, приємним доповненням до колекції"):
            with self.subTest(tail=tail):
                with mock.patch.dict(os.environ, ON):
                    why, _ = self.run_one(mk_item(description=DESC_UA + "<br/>" + tail))
                self.assertEqual(why, "missing_attr:2289")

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


class TestSurvivedMutations(unittest.TestCase):
    """Наскрізні тести на мутації, що вижили в аудиті #3039: явний вік через фід, висота з «см» у назві, колір в описі, поріг 0.5 для білого списку."""

    def setUp(self):
        self.d = mk_dicts()
        self.d.attr_sets = {"782": {"title": "Моделі", "attrs": [
            {"code": "2289", "title": "Вік дитини", "type": "multiselect", "sys": False, "req": True},
            {"code": "110", "title": "Висота", "type": "float", "sys": False, "req": True},
            {"code": "12097", "title": "Базовий колір", "type": "multiselect", "sys": False, "req": True}]}}
        self.d.attr_opts = {("782", "2289"): [["a3", "від 3 років", ""], ["a5", "від 5 років", ""], ["a8", "від 8 років", ""]],
                            ("782", "12097"): [["c1", "рожевий", ""], ["c9", "різнокольоровий", ""]]}
        self.d.invent_table = {"num": {"782": {"110": {"med": 18.0, "n": 40}}}}
        self.d.vendor_countries = {}

    def run_one(self, item):
        return g.classify(item, None, self.d, COST, date(2026, 12, 27))

    def attrs(self, rec):
        return {a[0]: (a[2], a[3]) for a in rec["attrs"]}

    def test_explicit_age_through_feed_wins_over_default(self):
        """Явний вік «від 4 років» є в картці, але опції «від 4 років» нема: запасний вік не нижчий за явний -> «від 5 років», а не мінімальні «від 3»."""
        item = mk_item(name="Машинка від 4 років", description=DESC_UA + "<br/><b>Колір:</b> Рожевий")
        with mock.patch.dict(os.environ, ON):
            xml, upd, rep = g.build_feed_ex({"100": item}, {}, self.d, COST, today=date(2026, 12, 27))
        o = ET.fromstring(xml).find("offers/offer")
        p = {x.get("paramcode"): x for x in o.findall("param")}
        self.assertEqual(p["2289"].get("valuecode"), "a5")
        self.assertEqual(rep["invented"]["by_method"].get("age_min"), 1)

    def test_height_not_invented_when_name_has_size(self):
        for name in ("Фігурка 28 см", "Фігурка 120 мм"):
            with self.subTest(name=name):
                with mock.patch.dict(os.environ, ON):
                    why, _ = self.run_one(mk_item(name=name, description=DESC_UA + "<br/><b>Вік:</b> 3 роки<br/><b>Колір:</b> Рожевий"))
                self.assertEqual(why, "missing_attr:110")
        with mock.patch.dict(os.environ, ON):
            why, rec = self.run_one(mk_item(name="Фігурка", description=DESC_UA + "<br/><b>Вік:</b> 3 роки<br/><b>Колір:</b> Рожевий"))
        self.assertEqual((why, self.attrs(rec)["110"]), ("ok", (None, "18")))

    def test_colour_in_description_blocks_multicolour(self):
        desc = DESC_UA + "<br/><b>Вік:</b> 3 роки"
        with mock.patch.dict(os.environ, ON):
            why, rec = self.run_one(mk_item(name="Фігурка 5 різновидів", description=desc.replace("Іграшка тест.", "Іграшка тест. Приємного бузкового відтінку.") + "<br/><b>Колір:</b> Бузковий"))
        self.assertEqual(why, "missing_attr:12097")                              # колір є в тексті, довідник його не має — «різнокольоровий» не ставимо
        with mock.patch.dict(os.environ, ON):
            why, rec = self.run_one(mk_item(name="Фігурка", description=desc.replace("Іграшка тест.", "Іграшка тест. Милий бузковий дракон.")))
        self.assertEqual(why, "missing_attr:12097")                              # колір лише в описі (не в блоці характеристик)
        with mock.patch.dict(os.environ, ON):
            why, rec = self.run_one(mk_item(name="Фігурка", description=desc))
        self.assertEqual((why, self.attrs(rec)["12097"][0]), ("ok", "c9"))       # кольору в тексті нема — різнокольоровий

    def test_vendor_countries_normalized(self):
        cat = {"1": {"vendor": "Brand", "country": "Украина", "description": ""}, "2": {"vendor": "Brand", "country": "Україна", "description": ""},
               "3": {"vendor": "Brand", "country": "Польша", "description": ""}}
        norm = {"украина": "Україна", "україна": "Україна", "польша": "Польща"}
        got = ei.vendor_countries_of(cat, {}, lambda _d: {}, norm=lambda c: norm.get(c.lower()))
        self.assertEqual(got, {"brand": {"Україна": 2, "Польща": 1}})
        self.assertEqual(ei.vendor_countries_of(cat, {}, lambda _d: {}), {"brand": {"Украина": 1, "Україна": 1, "Польша": 1}})

    def test_mode_threshold_half_for_whitelist(self):
        for title in ("Матеріал", "Призначення", "Для кого", "Полотно"):
            for k, want in ((49, None), (50, "mode")):
                with self.subTest(title=title, k=k):
                    t = {"mode": {"L": {"7": {"v": "o1", "n": 100, "k": k}}}}
                    got = ei.pick_select([["o1", "щось", ""]], title, "7", "L", "x", t, False, False)
                    self.assertEqual(got and got[1], want)


class TestBannedCountryAndNormalization(unittest.TestCase):
    """Аудит #3042: запасна країна проходить ту саму перевірку заборонених країн; нормалізація країн наскрізно через build_feed_ex."""

    def setUp(self):
        self.d = mk_dicts()
        self.d.attr_sets = {"782": {"title": "Моделі", "attrs": []}}
        self.d.country["украина"] = ("ukr", "Україна")
        self.d.country["іран"] = ("irn", "Іран")                              # Іран є в довіднику Епіцентру, але заборонений політикою
        self.d.vendor_countries = None

    def feed(self, items):
        self.d.vendor_countries = None                                       # факти країн build_feed_ex кешує в Dicts на один прогін — кожен прогін тесту рахує свої
        with mock.patch.dict(os.environ, ON):
            return g.build_feed_ex(items, {}, self.d, COST, today=date(2026, 12, 27))

    def mine(self, vendor):
        return mk_item(vendor=vendor, description=DESC_UA.replace("<b>Країна виробник:</b> Китай", "").replace("Kinsmart", vendor), country="")

    def facts(self, vendor, country, n):
        return {str(300 + i): mk_item(id=str(300 + i), vendor=vendor, name=f"Факт {vendor} {i}", country=country,
                                      description=DESC_UA.replace("Китай", country).replace("Kinsmart", vendor)) for i in range(n)}

    def test_banned_fact_leader_country_not_set(self):
        for vendor, country in (("Golden Gun", "Іран"), ("Fancy", "Білорусь"), ("Genio Kids", "Білорусь")):
            with self.subTest(vendor=vendor):
                self.d.brand[g._compact_brand(vendor)] = ("b1", vendor)       # бренд є в довіднику, інакше відсів раніше на бренді
                items = {"100": self.mine(vendor), **self.facts(vendor, country, 3)}
                xml, upd, rep = self.feed(items)
                self.assertNotIn('id="100"', xml)
                self.assertGreaterEqual(rep["reasons"].get("banned_country", 0), 1)
                self.assertEqual(rep["invented"]["country_default_offers"], 0)

    def test_non_banned_leader_still_set(self):
        self.d.brand[g._compact_brand("Okbrand")] = ("b2", "Okbrand")
        xml, upd, rep = self.feed({"100": self.mine("Okbrand"), **self.facts("Okbrand", "Україна", 3)})
        self.assertIn('id="100"', xml)
        self.assertEqual(rep["invented"]["country_default_from_facts"], 1)

    def test_country_normalization_end_to_end(self):
        """«Украина» ×2 + «Україна» ×2 проти «Китай» ×3: з нормалізацією лідер Україна (4), без неї Китай (3) — мутація lambda c: c має падати."""
        self.d.brand[g._compact_brand("Normbrand")] = ("b3", "Normbrand")
        items = {"100": self.mine("Normbrand"), **self.facts("Normbrand", "Украина", 2)}
        more = self.facts("Normbrand", "Україна", 2)
        china = self.facts("Normbrand", "Китай", 3)
        for k, (grp, base) in enumerate(((more, 400), (china, 500))):
            for i, it in enumerate(grp.values()):
                it = dict(it, id=str(base + i), name=f"Факт N {base + i}")
                items[it["id"]] = it
        xml, upd, rep = self.feed(items)
        o = [x for x in ET.fromstring(xml).findall("offers/offer") if x.get("id") == "100"][0]
        self.assertEqual([p.text for p in o.findall("param") if p.get("paramcode") == "country_of_origin"], ["Україна"])

    def test_build_restores_env_flag(self):
        import pickle
        import tempfile
        seen = []
        for before in ("1", None):
            with tempfile.TemporaryDirectory() as tmp:
                pk = os.path.join(tmp, "c.pkl")
                pickle.dump(({"1": {"id": "1"}}, {}), open(pk, "wb"))
                env = {k: v for k, v in os.environ.items() if k != "EPICENTR_INVENT"}
                if before is not None:
                    env["EPICENTR_INVENT"] = before
                with mock.patch.dict(os.environ, env, clear=True), \
                        mock.patch.object(g, "Dicts", lambda: object()), \
                        mock.patch.object(g, "classify", lambda *a, **k: (seen.append(os.environ.get("EPICENTR_INVENT")) or ("no_name", None))):
                    with contextlib.redirect_stdout(io.StringIO()):
                        ei.main(["build", "--cat-pickle", pk, "--out", os.path.join(tmp, "o.json")])
                    self.assertEqual(os.environ.get("EPICENTR_INVENT"), before)
        self.assertEqual(seen, ["0", "0"])                                    # під час побудови запасні значення вимкнено


if __name__ == "__main__":
    unittest.main()
