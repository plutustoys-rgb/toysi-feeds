"""Тести epicentr_pricing: правила власника 14.12.2026 (конкурент−3, підлога собівартість+3 %+комісія, без конкурента,
запобіжник «не нижче собівартості»), діапазони комісій, застарілі дані ринку."""
import unittest
from datetime import date

import epicentr_pricing as ep

TBL = {
    "772": {"v": 15.0, "r": [[3000.0, 14.0], [10000.0, 13.0], [50000.0, 12.0]]},
    "777": {"v": 13.0, "r": [[3000.0, 12.0]]},
    "flat": {"v": 8.0, "r": []},
}


class TestCommission(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(ep.commission_rate("772", 100, TBL), 0.15)
        self.assertEqual(ep.commission_rate("772", 2999.99, TBL), 0.15)
        self.assertEqual(ep.commission_rate("772", 3000, TBL), 0.14)
        self.assertEqual(ep.commission_rate("772", 60000, TBL), 0.12)

    def test_unknown_category_default(self):
        self.assertEqual(ep.commission_rate("nope", 500, TBL), ep.DEFAULT_COMMISSION)
        self.assertEqual(ep.commission_rate(None, 500, TBL), ep.DEFAULT_COMMISSION)

    def test_max_commission(self):
        self.assertEqual(ep.max_commission("772", TBL), 0.15)
        self.assertEqual(ep.max_commission("777", TBL), 0.13)
        self.assertEqual(ep.max_commission("nope", TBL), ep.DEFAULT_COMMISSION)


class TestDecide(unittest.TestCase):
    def test_undercut_is_competitor_minus_3(self):
        r = ep.decide_price(100.0, "772", competitor_min=300.0, table=TBL)
        self.assertEqual(r["price"], 297.0)
        self.assertEqual(r["category"], "undercut")
        self.assertGreater(r["margin_pct"], 3.0)

    def test_floor_when_competitor_too_low(self):
        # cost 100: floor = 100*1.03 + candidate*0.15; candidate=107 -> 103+16.05=119.05 > 107 -> floor
        r = ep.decide_price(100.0, "772", competitor_min=110.0, table=TBL)
        self.assertEqual(r["category"], "floor")
        self.assertGreaterEqual(r["price"], 119.05)
        self.assertGreater(r["price"], 110.0 - ep.PRICE_STEP)

    def test_never_below_cost_after_commission(self):
        for cost in (20, 55.5, 100, 999.99, 4000):
            for comp in (None, 1.0, cost, cost * 0.5, cost * 3):
                r = ep.decide_price(float(cost), "772", competitor_min=comp, table=TBL)
                net = r["price"] * (1 - r["commission"])
                self.assertGreaterEqual(net + 1e-9, cost, (cost, comp, r))

    def test_no_competitor_mult_and_margin(self):
        r = ep.decide_price(100.0, "772", None, TBL)
        self.assertEqual(r["category"], "no_competitor")
        self.assertGreaterEqual(r["price"], 175.0)                         # cost × 1,75
        self.assertGreaterEqual(r["price"] * 0.85, 125.0 - 1e-6)           # маржа 25 % при комісії 15 %

    def test_no_competitor_high_commission_floor_dominates(self):
        # 40 % комісія: cost·1,25/(1−0,40) = 2,083·cost > 1,75·cost
        t = {"x": {"v": 40.0, "r": []}}
        r = ep.decide_price(100.0, "x", None, t)
        self.assertGreaterEqual(r["price"], 208.33)

    def test_bad_cost(self):
        for c in (0, -1, None):
            with self.assertRaises(ValueError):
                ep.decide_price(c, "772", None, TBL)

    def test_commission_tier_applies_at_final_price(self):
        r = ep.decide_price(2000.0, "772", competitor_min=4000.0, table=TBL)   # 3997 -> 14 %
        self.assertEqual(r["price"], 3997.0)
        self.assertEqual(r["commission"], 0.14)

    def test_price_ceil_two_decimals(self):
        r = ep.decide_price(33.33, "772", None, TBL)
        self.assertEqual(round(r["price"], 2), r["price"])


class TestCompetitorUsable(unittest.TestCase):
    TODAY = date(2026, 12, 14)

    def e(self, **kw):
        base = {"min_price": 300, "confidence": "confirmed", "updated": "2026-12-12"}
        base.update(kw)
        return base

    def test_ok_and_likely(self):
        self.assertEqual(ep.competitor_usable(self.e(), self.TODAY), 300.0)
        self.assertEqual(ep.competitor_usable(self.e(confidence="likely"), self.TODAY), 300.0)

    def test_unsure_none_stale_rejected(self):
        self.assertIsNone(ep.competitor_usable(self.e(confidence="unsure"), self.TODAY))
        self.assertIsNone(ep.competitor_usable(self.e(min_price=None), self.TODAY))
        self.assertIsNone(ep.competitor_usable(self.e(min_price=0), self.TODAY))
        self.assertIsNone(ep.competitor_usable(None, self.TODAY))
        self.assertIsNone(ep.competitor_usable(self.e(updated="2026-11-01"), self.TODAY))
        self.assertIsNone(ep.competitor_usable(self.e(updated="не дата"), self.TODAY))

    def test_age_boundary(self):
        self.assertEqual(ep.competitor_usable(self.e(updated="2026-11-23"), self.TODAY), 300.0)   # 21 день — ще ок
        self.assertIsNone(ep.competitor_usable(self.e(updated="2026-11-22"), self.TODAY))         # 22 дні — вже ні


class TestRealTable(unittest.TestCase):
    def test_real_file_loaded(self):
        t = ep.load_commissions()
        self.assertIn("772", t)                                  # «Конструктори»
        self.assertEqual(t["772"]["v"], 15.0)
        self.assertEqual(ep.commission_rate("772", 5000), 0.14)
        self.assertEqual(ep.commission_rate("777", 100), 0.13)  # «Дитячі ігрові набори» 13 % (10–13 % за діапазонами)


if __name__ == "__main__":
    unittest.main()
