"""Тест білого списку полів публікації цін Епіцентру (без мережі й git)."""
import unittest

import epicentr_market_publish as mp


class TestSanitize(unittest.TestCase):
    def test_only_whitelisted_fields(self):
        raw = {"1": {"min_price": 100, "cost": 50, "margin_pct": 30, "sellers": ["a"], "confidence": "likely", "updated": "2026-12-20"},
               "2": {"cost": 5}, "3": "x", "4": {"min_price": 7, "cards": 1}}
        out = mp.sanitize(raw)
        self.assertEqual(set(out), {"1", "4"})
        self.assertEqual(set(out["1"]), {"min_price", "sellers", "confidence", "updated"})   # cost/margin_pct відкинуто
        self.assertEqual(out["4"], {"min_price": 7, "cards": 1})

    def test_non_dict(self):
        self.assertEqual(mp.sanitize([1, 2]), {})
        self.assertEqual(mp.sanitize(None), {})


if __name__ == "__main__":
    unittest.main()
