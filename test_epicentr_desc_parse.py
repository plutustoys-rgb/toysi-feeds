"""Тести epicentr_desc_parse: вага/габарити/країна з блоку характеристик опису Toysi (укр. і рос. мітки)."""
import unittest

import epicentr_desc_parse as dp

UA = ('Машинка. Металева, відкриваються двері._<br/><br/><b>Бренд:</b> Kinsmart<br/><b>Упаковка:</b> Коробка<br/>'
      '<b>Колір:</b> Жовтий<br/><b>Вага з упаковкою:</b> 150 г<br/><b>Габарити в упаковці:</b> 16 x 8 x 7 см<br/>'
      '<b>Габарити без упаковки:</b> 16 x 8 x 7 см<br/><b>Країна виробник:</b> Китай<br/><b>Матеріал:</b> Метал<br/>'
      '<b>Комплектація:</b> Машинка')
RU = ('Пластиковый конструктор._<br/><br/><b>Бренд:</b> Технок<br/><b>Цвет:</b> Разноцвет<br/>'
      '<b>Вес в упаковке:</b> 1,2 кг<br/><b>Габариты в упаковке:</b> 20 × 19 × 5 см<br/><b>Cтрана производитель:</b> Украина')


class TestSpecs(unittest.TestCase):
    def test_ua_block(self):
        s = dp.parse_specs(UA)
        self.assertEqual(s["weight_g"], 150.0)
        self.assertEqual(s["weight_kind"], "pack")
        self.assertEqual(s["dims_mm"], (160.0, 80.0, 70.0))
        self.assertEqual(s["country"], "Китай")
        self.assertEqual(s["material"], "Метал")
        self.assertEqual(s["brand"], "Kinsmart")

    def test_ru_labels_and_kg(self):
        s = dp.parse_specs(RU)
        self.assertEqual(s["weight_g"], 1200.0)
        self.assertEqual(s["dims_mm"], (200.0, 190.0, 50.0))
        self.assertEqual(s["country"], "Украина")

    def test_nopack_weight_only_marked(self):
        s = dp.parse_specs('<br/><br/><b>Вага без упаковки:</b> 90 г')
        self.assertEqual(s["weight_g"], 90.0)
        self.assertEqual(s["weight_kind"], "nopack")

    def test_pack_weight_wins_over_nopack(self):
        s = dp.parse_specs('<br/><br/><b>Вага без упаковки:</b> 90 г<br/><b>Вага з упаковкою:</b> 120 г')
        self.assertEqual((s["weight_g"], s["weight_kind"]), (120.0, "pack"))

    def test_garbage_values_rejected(self):
        s = dp.parse_specs('<br/><br/><b>Вага з упаковкою:</b> багато<br/><b>Габарити в упаковці:</b> 16 x 8 см')
        self.assertNotIn("weight_g", s)
        self.assertNotIn("dims_mm", s)

    def test_implausible_weight_and_dims_rejected(self):
        s = dp.parse_specs('<br/><br/><b>Вага з упаковкою:</b> 0 г<br/><b>Габарити в упаковці:</b> 5000 x 8 x 7 см')
        self.assertNotIn("weight_g", s)
        self.assertNotIn("dims_mm", s)

    def test_empty_and_no_tail(self):
        self.assertEqual(dp.parse_specs(""), {})
        self.assertEqual(dp.parse_specs("Просто текст без характеристик"), {})

    def test_dims_mm_unit(self):
        self.assertEqual(dp.parse_dims_mm("160 x 80 x 70 мм"), (160.0, 80.0, 70.0))
        self.assertEqual(dp.parse_dims_mm("10,5 х 15,5 х 10 см"), (105.0, 155.0, 100.0))


class TestFreeText(unittest.TestCase):
    def test_cuts_tail_and_underscore(self):
        t = dp.free_text(UA)
        self.assertEqual(t, "Машинка. Металева, відкриваються двері.")

    def test_no_tail_keeps_text_and_breaks(self):
        self.assertEqual(dp.free_text("Рядок 1<br/>Рядок 2"), "Рядок 1\nРядок 2")


if __name__ == "__main__":
    unittest.main()
