"""Тести epicentr_attrs: підбір значень довідника за назвою/описом (чисті функції, без файлів і мережі)."""
import unittest

import epicentr_attrs as ea


class TestMatchOptions(unittest.TestCase):
    OPTS = [["1", "м'які пазли", "x"], ["2", "пазли", "x"], ["3", "магнітні пазли", "x"], ["4", "пазли-мозаїки", "x"]]

    def test_most_specific_wins(self):
        self.assertEqual(ea.match_options(self.OPTS, "Магнітні пазли 20 ел", False), [("3", "магнітні пазли")])
        self.assertEqual(ea.match_options(self.OPTS, "Пазли 500 елементів", False), [("2", "пазли")])

    def test_case_endings_and_apostrophes(self):
        self.assertEqual(ea.match_options(self.OPTS, "М’які пазл для малюків", False), [("1", "м'які пазли")])
        self.assertEqual(ea.match_options([["a", "українська", "x"]], "Книга українською мовою", False), [("a", "українська")])

    def test_ambiguity_between_codes_is_none(self):
        opts = [["1", "червоний", "x"], ["2", "синій", "x"]]
        self.assertIsNone(ea.match_options(opts, "Червоно-синій червоний синій", False))   # однакова конкретність, різні коди

    def test_multiselect_skips_nested_match(self):
        opts = [["1", "кіт", "x"], ["2", "тварини", "x"], ["3", "тварини кіт", "x"]]
        got = ea.match_options(opts, "тварини кіт гра", True)
        self.assertEqual([c for c, _ in got], ["3"])                    # «тварини»/«кіт» вкладені у «тварини кіт»

    def test_no_match_and_empty(self):
        self.assertIsNone(ea.match_options(self.OPTS, "Зовсім інше", False))
        self.assertIsNone(ea.match_options(self.OPTS, "", False))

    def test_short_words_need_exact(self):
        self.assertIsNone(ea.match_options([["1", "кіт", "x"]], "кітка", False))


class TestGender(unittest.TestCase):
    OPTS = [["b", "для хлопчика", "x"], ["g", "для дівчинки", "x"], ["u", "унісекс", "x"]]

    def test_explicit(self):
        self.assertEqual(ea.pick_gender(self.OPTS, "Набір для хлопчиків")[0][0], "b")
        self.assertEqual(ea.pick_gender(self.OPTS, "Іграшка для дівчаток")[0][0], "g")

    def test_both_or_neutral_is_unisex(self):
        self.assertEqual(ea.pick_gender(self.OPTS, "Для хлопчиків і дівчаток")[0][0], "u")
        self.assertEqual(ea.pick_gender(self.OPTS, "Пазл 500 елементів")[0][0], "u")

    def test_doll_kind_is_girl(self):
        self.assertEqual(ea.pick_gender(self.OPTS, "Лялька Барбі")[0][0], "g")

    def test_option_missing(self):
        self.assertIsNone(ea.pick_gender([["x", "інше", "x"]], "для хлопчика"))


class TestLanguage(unittest.TestCase):
    OPTS = [["u", "українська", "x"], ["e", "англійська", "x"]]

    def test_by_name_or_ukrainian_letters(self):
        self.assertEqual(ea.pick_language(self.OPTS, "Книга англійською")[0][0], "e")
        self.assertEqual(ea.pick_language(self.OPTS, "Казки про їжачка")[0][0], "u")
        self.assertIsNone(ea.pick_language(self.OPTS, "Book"))


if __name__ == "__main__":
    unittest.main()
