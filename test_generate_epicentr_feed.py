"""Тести generate_epicentr_feed: відсів, обов'язкові поля, ціна, валідний XML (без мережі й без файлів словників)."""
import os
import unittest

import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

import generate_epicentr_feed as g


DESC_UA = ('Іграшка тест.<br/><br/><b>Бренд:</b> Kinsmart<br/><b>Матеріал:</b> Метал<br/>'
           '<b>Вага з упаковкою:</b> 150 г<br/><b>Габарити в упаковці:</b> 16 x 8 x 7 см<br/><b>Країна виробник:</b> Китай')
DESC_RU = ('Игрушка тест.<br/><br/><b>Бренд:</b> Kinsmart<br/><b>Материал:</b> Металл<br/>'
           '<b>Вес в упаковке:</b> 150 г<br/><b>Cтрана производитель:</b> Китай')


def mk_dicts():
    d = g.Dicts.__new__(g.Dicts)
    d.brand = {"kinsmart": ("b1", "Kinsmart"), "mic": ("b2", "MIC")}
    d.country = {"китай": ("chn", "Китай"), "україна": ("ukr", "Україна")}
    d.measure_pcs = ("measure_pcs", "шт.")
    d.attr_sets = {}
    d.market = {}
    d.category_map = {"10": {"name": "Моделі", "code": "782", "conf": "high", "weapon": False},
                      "11": {"name": "Щось", "code": "777", "conf": "low", "weapon": False}}
    d.leaf_title = {"782": "Масштабні моделі"}
    return d


def mk_item(**kw):
    it = {"id": "100", "name": 'Машинка "Тест" <1>', "vendor": "Kinsmart", "stock": 5, "category_id": "10",
          "category_name": "Металеві моделі", "pictures": ["https://toysi.ua/p/enl_100.jpg"], "price": "100",
          "country": "Китай", "barcode": "", "description": DESC_UA,
          "params": [("Довжина в упаковці (см)", "16"), ("Ширина в упаковці (см)", "8"), ("Висота в упаковці (см)", "7")]}
    it.update(kw)
    return it


COST = lambda it: 100.0
RU = {"100": {"id": "100", "name": 'Машинка "Тест" ру', "description": DESC_RU}}


_ENV_OLD = os.environ.get("EPICENTR_INVENT")


def setUpModule():
    os.environ["EPICENTR_INVENT"] = "0"  # ці тести — про факти й оцінки без запасних значень (рішення власника 27.12.2026: їх тести див. test_epicentr_invent.py)


def tearDownModule():
    if _ENV_OLD is None:
        os.environ.pop("EPICENTR_INVENT", None)
    else:
        os.environ["EPICENTR_INVENT"] = _ENV_OLD


class TestClassify(unittest.TestCase):
    def setUp(self):
        self.d = mk_dicts()

    def run_one(self, item, ru=RU, cost=COST):
        return g.classify(item, ru.get(item["id"]), self.d, cost, date(2026, 12, 14))

    def test_ok(self):
        why, rec = self.run_one(mk_item())
        self.assertEqual(why, "ok")
        self.assertEqual(rec["dims"], (160.0, 80.0, 70.0))
        self.assertEqual(rec["weight"], 150.0)
        self.assertEqual(rec["pics"], ["https://toysi.ua/p/100.jpg"])   # Toysi повного розміру (без enl_)
        self.assertEqual(rec["country"], ("chn", "Китай"))

    def test_reasons(self):
        cases = [
            (dict(stock=1), "not_sellable_stock"),
            (dict(stock=0), "not_sellable_stock"),
            (dict(vendor=""), "no_vendor"),
            (dict(vendor="LEGO"), "stop_brand"),
            (dict(vendor="L.O.L"), "stop_brand"),
            (dict(vendor="L.O.L. Surprise!"), "stop_brand"),
            (dict(vendor="LEGO® Duplo"), "stop_brand"),
            (dict(vendor="Trefl", name="Пазл LOL Glitter"), "stop_brand"),
            (dict(name="Набір пістонів для дитячої зброї"), "pyrotechnics"),
            (dict(name="Хлопавка святкова"), "pyrotechnics"),
            (dict(vendor="Невідомий"), "brand_not_in_epicentr"),
            (dict(category_id="999"), "category_unmapped"),
            (dict(category_id="11"), "category_low_confidence"),
            (dict(id="200", pictures=[]), "no_picture"),
            (dict(id="200", pictures=["http://x/1.jpg"]), "no_picture"),
            (dict(country="Росія", description=DESC_UA.replace("Китай", "Росія")), "banned_country"),
            (dict(country="Білорусь", description="x"), "banned_country"),
            (dict(country="Марс", description="x"), "country_not_in_epicentr"),
            (dict(id="a b"), "bad_offer_id"),
            (dict(id="x" * 65), "bad_offer_id"),
        ]
        for kw, want in cases:
            with self.subTest(kw=kw):
                self.assertEqual(self.run_one(mk_item(**kw), ru={})[0], want)

    def test_no_country_anywhere(self):
        it = mk_item(country="", description="Просто текст")
        self.assertEqual(self.run_one(it, ru={})[0], "no_country")

    def test_country_from_ru_block_when_ua_missing(self):
        it = mk_item(country="", description="Просто текст")
        why, rec = self.run_one(it)                                       # RU-опис має «Cтрана производитель: Китай»
        self.assertEqual(why, "ok")
        self.assertEqual(rec["country"][0], "chn")

    def test_dims_and_weight_required(self):
        self.assertEqual(self.run_one(mk_item(params=[], description=DESC_UA.replace("<b>Габарити в упаковці:</b> 16 x 8 x 7 см<br/>", "")), ru={})[0], "no_dimensions")
        self.assertEqual(self.run_one(mk_item(description=DESC_UA.replace("<b>Вага з упаковкою:</b> 150 г<br/>", "")), ru={})[0], "no_weight")

    def test_dims_from_description_when_no_params(self):
        why, rec = self.run_one(mk_item(params=[]), ru={})
        self.assertEqual((why, rec["dims"]), ("ok", (160.0, 80.0, 70.0)))

    def test_weight_nopack_used_only_as_last_resort(self):
        desc = DESC_UA.replace("Вага з упаковкою", "Вага без упаковки")
        why, rec = self.run_one(mk_item(description=desc), ru={})
        self.assertEqual((why, rec["weight"]), ("ok", 150.0))
        # якщо в RU є вага з упаковкою — вона важливіша за «без упаковки» з UA
        ru = {"100": {"id": "100", "name": "n", "description": "t<br/><br/><b>Вес в упаковке:</b> 200 г"}}
        why, rec = self.run_one(mk_item(description=desc), ru=ru)
        self.assertEqual(rec["weight"], 200.0)

    def test_cost_guards(self):
        self.assertEqual(self.run_one(mk_item(), cost=lambda it: 0.0)[0], "bad_cost")
        self.assertEqual(self.run_one(mk_item(), cost=lambda it: 19.99)[0], "bad_cost")
        def boom(it): raise ValueError("x")
        self.assertEqual(self.run_one(mk_item(), cost=boom)[0], "bad_cost")

    def test_price_uses_market_competitor_minus_3(self):
        self.d.market = {"100": {"min_price": 300, "confidence": "confirmed", "updated": "2026-12-12"}}
        why, rec = self.run_one(mk_item())
        self.assertEqual(rec["price"]["price"], 297.0)
        self.assertEqual(rec["price"]["category"], "undercut")

    def test_stale_market_falls_back_to_no_competitor(self):
        self.d.market = {"100": {"min_price": 300, "confidence": "confirmed", "updated": "2026-10-01"}}
        why, rec = self.run_one(mk_item())
        self.assertEqual(rec["price"]["category"], "no_competitor")

    def test_no_crosstalk_with_other_marketplaces(self):
        # ціна Епіцентру не залежить від жодного «prom/rozetka» поля товару
        a = self.run_one(mk_item())[1]["price"]["price"]
        b = self.run_one(mk_item(prom_price=1.0, rozetka_price=1.0, site_price=1.0))[1]["price"]["price"]
        self.assertEqual(a, b)


class TestRequiredAttrs(unittest.TestCase):
    def setUp(self):
        self.d = mk_dicts()
        self.d.attr_sets = {"782": {"title": "Моделі", "attrs": [
            {"code": "width", "title": "Ширина", "type": "float", "sys": True, "req": True},
            {"code": "2289", "title": "Вік дитини", "type": "multiselect", "sys": False, "req": True},
            {"code": "78", "title": "Колір виробника", "type": "multiselect", "sys": False, "req": True},
            {"code": "12097", "title": "Базовий колір", "type": "multiselect", "sys": False, "req": True},
            {"code": "2481", "title": "Матеріал", "type": "multiselect", "sys": False, "req": True},
            {"code": "999", "title": "Не потрібне", "type": "text", "sys": False, "req": False}]}}
        self.d.attr_opts = {("782", "2289"): [["a3", "від 3 років", "от 3 лет"], ["a5", "від 5 років", "от 5 лет"]],
                            ("782", "78"): [["c1", "жовтий", "желтый"], ["c2", "мульті", "мульти"]],
                            ("782", "12097"): [["b1", "жовтий", "желтый"], ["b9", "різнокольоровий", "разноцветный"]],
                            ("782", "2481"): [["m1", "метал", "металл"], ["m2", "пластик", "пластик"]]}
        self.desc = DESC_UA + "<br/><b>Вік:</b> 3 роки<br/><b>Колір:</b> Жовтий"

    def run_one(self, item):
        return g.classify(item, None, self.d, COST, date(2026, 12, 14))

    def test_all_filled_from_description(self):
        why, rec = self.run_one(mk_item(description=self.desc))
        self.assertEqual(why, "ok")
        self.assertEqual({a[0]: a[2] for a in rec["attrs"]}, {"2289": "a3", "78": "c1", "12097": "b1", "2481": "m1"})

    def test_missing_age_blocks_item(self):
        why, _ = self.run_one(mk_item(description=DESC_UA + "<br/><b>Колір:</b> Жовтий"))
        self.assertEqual(why, "missing_attr:2289")

    def test_age_from_name_only_with_explicit_from(self):
        d2 = DESC_UA + "<br/><b>Колір:</b> Жовтий"
        self.assertEqual(self.run_one(mk_item(name="Машинка від 5 років", description=d2))[0], "ok")
        self.assertEqual(self.run_one(mk_item(name="Машинка 3+", description=d2))[0], "ok")
        self.assertEqual(self.run_one(mk_item(name="Машинка 2000 року випуску", description=d2))[0], "missing_attr:2289")

    def test_age_not_in_dictionary_blocks(self):
        why, _ = self.run_one(mk_item(description=DESC_UA + "<br/><b>Вік:</b> 9 років<br/><b>Колір:</b> Жовтий"))
        self.assertEqual(why, "missing_attr:2289")

    def test_color_without_exact_option_blocks(self):
        why, _ = self.run_one(mk_item(description=DESC_UA + "<br/><b>Вік:</b> 3 роки<br/><b>Колір:</b> Бірюзовий"))
        self.assertEqual(why, "missing_attr:78")

    def test_multicolor_maps_to_base_only(self):
        self.d.attr_opts[("782", "78")] = [["c2", "різнокольоровий", "x"]]
        why, rec = self.run_one(mk_item(description=DESC_UA + "<br/><b>Вік:</b> 3 роки<br/><b>Колір:</b> Різнобарвний"))
        self.assertEqual(why, "ok")
        self.assertEqual({a[0]: a[2] for a in rec["attrs"]}["12097"], "b9")

    def test_unsupported_required_attribute_blocks(self):
        self.d.attr_sets["782"]["attrs"].append({"code": "2292", "title": "Стать дитини", "type": "select", "sys": False, "req": True})
        why, _ = self.run_one(mk_item(description=self.desc))
        self.assertEqual(why, "missing_attr:2292")

    def test_clearance_excluded(self):
        self.assertEqual(self.run_one(mk_item(name="Уцінка Машинка", description=self.desc))[0], "clearance")
        self.assertEqual(self.run_one(mk_item(category_name="Уцінка", description=self.desc))[0], "clearance")

    def test_xml_contains_attr_params(self):
        xml, rep = g.build_feed({"100": mk_item(description=self.desc)}, {}, self.d, COST, today=date(2026, 12, 14))
        o = ET.fromstring(xml).find("offers/offer")
        p = {x.get("paramcode"): x for x in o.findall("param")}
        self.assertEqual(p["2289"].get("valuecode"), "a3")
        self.assertEqual(p["2289"].text, "від 3 років")
        self.assertEqual(rep["offers"], 1)


class TestFeedXml(unittest.TestCase):
    def test_valid_xml_and_content(self):
        d = mk_dicts()
        cat = {"100": mk_item(name='Машинка "Тест" & <b>', description=DESC_UA + "]]>")}
        xml, rep = g.build_feed(cat, RU, d, COST, today=date(2026, 12, 14))
        root = ET.fromstring(xml)                                           # парситься
        offs = root.find("offers").findall("offer")
        self.assertEqual(len(offs), 1)
        o = offs[0]
        self.assertEqual(o.get("id"), "100")
        self.assertEqual(o.get("available"), "true")
        self.assertEqual(o.find("availability").text, "in_stock")
        self.assertEqual(o.find("category").get("code"), "782")
        self.assertEqual(o.find("attribute_set").get("code"), "782")
        names = {n.get("lang"): n.text for n in o.findall("name")}
        self.assertIn("&", names["ua"])
        self.assertEqual(set(names), {"ua", "ru"})
        params = {p.get("paramcode"): p for p in o.findall("param")}
        for k in ("measure", "ratio", "country_of_origin", "brand", "width", "height", "length", "weight"):
            self.assertIn(k, params)
        self.assertEqual(params["weight"].text, "150")
        self.assertEqual(params["length"].text, "160")
        self.assertEqual(params["brand"].get("valuecode"), "b1")
        self.assertEqual(rep["offers"], 1)
        self.assertEqual(rep["reasons"], {"ok": 1})

    def test_name_cut_to_150(self):
        d = mk_dicts()
        cat = {"100": mk_item(name="слово " * 60)}
        xml, _ = g.build_feed(cat, {}, d, COST, today=date(2026, 12, 14))
        n = ET.fromstring(xml).find("offers/offer/name")
        self.assertLessEqual(len(n.text), 150)

    def test_ru_missing_omits_ru_tags(self):
        d = mk_dicts()
        xml, _ = g.build_feed({"100": mk_item()}, {}, d, COST, today=date(2026, 12, 14))
        o = ET.fromstring(xml).find("offers/offer")
        self.assertEqual([n.get("lang") for n in o.findall("name")], ["ua"])
        self.assertEqual([n.get("lang") for n in o.findall("description")], ["ua"])

    def test_limit_and_empty(self):
        d = mk_dicts()
        cat = {str(i): mk_item(id=str(i)) for i in range(5)}
        _, rep = g.build_feed(cat, {}, d, COST, limit=2, today=date(2026, 12, 14))
        self.assertEqual(rep["offers"], 2)
        xml, rep = g.build_feed({}, {}, d, COST)
        self.assertEqual(rep["offers"], 0)


class TestHelpers(unittest.TestCase):
    def test_stop_brand_forms(self):
        for b in ("LEGO", "lego", "Lego ", "L-E-G-O".replace("-", ""), "Hotpoint-Ariston", "hotpoint ariston"):
            self.assertTrue(g.is_stop_brand(b), b)
        self.assertFalse(g.is_stop_brand("MIC"))
        self.assertFalse(g.is_stop_brand(""))

    def test_banned_country(self):
        for c in ("Росія", "россия", "РФ", "Білорусь", "Belarus", "Іран"):
            self.assertTrue(g.is_banned_country(c), c)
        for c in ("Китай", "Україна", "Польща", "", None):
            self.assertFalse(g.is_banned_country(c), c)

    def test_cdata_escape(self):
        self.assertEqual(g._cdata("a]]>b"), "<![CDATA[a]]]]><![CDATA[>b]]>")

    def test_picture_urls(self):
        it = {"id": "5", "pictures": ["https://toysi.ua/p/enl_5.jpg", "https://toysi.ua/p/5.jpg", "http://x/y.jpg", "", None]}
        self.assertEqual(g.picture_urls(it), ["https://toysi.ua/p/5.jpg"])    # enl_ знято, дубль і не-https відкинуто
        many = {"id": "6", "pictures": [f"https://toysi.ua/p/enl_{i}.jpg" for i in range(9)]}
        self.assertEqual(len(g.picture_urls(many)), g.MAX_PHOTOS)
        self.assertEqual(g.picture_urls(many)[0], "https://toysi.ua/p/0.jpg")  # головне — перше


class TestExpertFills(unittest.TestCase):
    """Експертні значення обов'язкових атрибутів (epicentr_attr_fill.json): лише коли явного значення нема; кожен код — з довідника категорії."""
    def setUp(self):
        self.d = mk_dicts()
        self.d.attr_sets = {"782": {"title": "Моделі", "attrs": [
            {"code": "2289", "title": "Вік дитини", "type": "multiselect", "sys": False, "req": True},
            {"code": "2271", "title": "Кількість деталей", "type": "float", "sys": False, "req": True},
            {"code": "4845", "title": "Кількість гравців", "type": "select", "sys": False, "req": True}]}}
        self.d.attr_opts = {("782", "2289"): [["a3", "від 3 років", "x"], ["a5", "від 5 років", "x"]],
                            ("782", "4845"): [["p1", "для одного", "x"], ["p2", "для двох", "x"]]}
        self.item = {"id": "1", "name": "Гра", "description": ""}

    def call(self, fills):
        return g.fill_required_attrs("782", self.item, {}, self.d, fills=fills)

    def test_no_fills_missing(self):
        self.assertEqual(self.call(None)[1], "missing_attr:2289")

    def test_expert_fills_all(self):
        out, miss = self.call({"2289": "a5", "2271": 500, "4845": "p2", "src": "expert"})
        self.assertIsNone(miss)
        self.assertEqual(out, [("2289", "Вік дитини", "a5", "від 5 років"), ("2271", "Кількість деталей", None, "500"), ("4845", "Кількість гравців", "p2", "для двох")])

    def test_unknown_code_or_bad_number_ignored(self):
        self.assertEqual(self.call({"2289": "zzz", "2271": 5, "4845": "p1"})[1], "missing_attr:2289")
        self.assertEqual(self.call({"2289": "a3", "2271": "abc", "4845": "p1"})[1], "missing_attr:2271")
        self.assertEqual(self.call({"2289": "a3", "2271": -4, "4845": "p1"})[1], "missing_attr:2271")
        self.assertEqual(self.call({"2289": "a3", "2271": float("nan"), "4845": "p1"})[1], "missing_attr:2271")

    def test_select_takes_single_value(self):
        self.assertEqual(self.call({"2289": "a3", "2271": 5, "4845": ["p1", "p2"]})[1], "missing_attr:4845")

    def test_multiselect_list_and_collect_mode(self):
        out, _ = self.call({"2289": ["a3", "a5"], "2271": 5, "4845": "p1"})
        self.assertEqual(out[0][2:], ("a3,a5", "від 3 років, від 5 років"))
        miss = []
        g.fill_required_attrs("782", self.item, {}, self.d, missing_out=miss)
        self.assertEqual([a["code"] for a in miss], ["2289", "2271", "4845"])

    def test_age_ti_form_and_big_number_format(self):
        self.assertEqual(g._age_years({"name": "Гра"}, {}, "Для дітей віком від 5-ти років"), 5)
        self.assertEqual(g._age_years({"name": "Гра"}, {}, "Для дітей віком від 5-х років"), 5)
        out, _ = self.call({"2289": "a3", "2271": 1234567, "4845": "p1"})
        self.assertEqual(out[1][3], "1234567")

    def test_numeric_param_rendered_without_valuecode(self):
        rec = {"item": {"id": "1", "name": "Гра", "barcode": ""}, "ru_item": None, "cat": {"code": "782", "name": "Моделі"}, "pics": ["https://x/1.jpg"], "cost": 50.0,
               "brand": ("b1", "Kinsmart"), "country": ("chn", "Китай"), "dims": (100.0, 100.0, 100.0), "weight": 100.0,
               "price": {"price": 120.0, "category": "no_competitor"}, "attrs": [("2271", "Кількість деталей", None, "500")], "ua_specs": {}, "ru_specs": {}}
        x = g.render_offer(rec, self.d)
        self.assertIn('<param paramcode="2271" name="Кількість деталей"><![CDATA[500]]></param>', x)


class TestCategoryRulesAndGates(unittest.TestCase):
    def setUp(self):
        self.d = mk_dicts()
        self.d.attr_sets = {"775": {"title": "М'які іграшки", "attrs": []}}

    def test_plush_name_overrides_toysi_category(self):
        cat, why = g.category_for(mk_item(name="М’яка іграшка Котик 20 см"), self.d)
        self.assertIsNone(why)
        self.assertEqual(cat["code"], "775")

    def test_plush_rule_needs_dictionary(self):
        self.d.attr_sets = {}
        self.assertEqual(g.category_for(mk_item(name="Мʼяка іграшка Котик"), self.d), (None, "category_no_dictionary"))

    def test_pacifier_excluded(self):
        self.assertEqual(g.category_for(mk_item(name="Латексна пустушка, 6+"), self.d)[1], "category_no_dictionary")

    def test_plain_item_uses_map(self):
        cat, why = g.category_for(mk_item(), self.d)
        self.assertEqual((cat["code"], why), ("782", None))

    def test_expert_cat_fill_overrides_low_confidence_only(self):
        self.d.attr_sets["777"] = {"title": "Дитячі ігрові набори", "attrs": []}
        self.d.attr_sets["858"] = {"title": "Дитяче ліплення", "attrs": []}
        low = mk_item(category_id="11")                                     # категорія conf=low: без експертного листка не йде
        self.assertEqual(g.category_for(low, self.d), (None, "category_low_confidence"))
        self.d.cat_fill = {"100": "858"}
        cat, why = g.category_for(low, self.d)
        self.assertEqual((cat["code"], cat["name"], cat["conf"], why), ("858", "Дитяче ліплення", "high", None))
        self.d.cat_fill = {"100": "9999"}                                    # листка нема у словнику -> не йде
        self.assertEqual(g.category_for(low, self.d), (None, "category_low_confidence"))
        self.d.cat_fill = {"100": "858"}                                     # високовпевнена категорія: експертний файл її не змінює
        self.assertEqual(g.category_for(mk_item(), self.d)[0]["code"], "782")
        self.d.cat_fill = {"100": "858"}
        self.assertEqual(g.category_for(mk_item(id="101", category_id="11"), self.d), (None, "category_low_confidence"))

    def run_one(self, item):
        return g.classify(item, None, self.d, COST, date(2026, 12, 14))[0]

    def test_adult_weapon_uno_gates(self):
        self.assertEqual(self.run_one(mk_item(name='Настільна гра "Хто я" 18+ (укр)')), "adult_18plus")
        self.assertEqual(self.run_one(mk_item(name="Пістолет з кульками 6 мм")), "weapon_replica")
        self.assertEqual(self.run_one(mk_item(name="Карти UNO")), "trademark_uno")
        self.assertEqual(self.run_one(mk_item(name="Водний пістолет")), "ok")

    def test_clearance_by_category_id(self):
        self.assertEqual(self.run_one(mk_item(category_id="51995")), "clearance")


class TestHoldAndUpdate(unittest.TestCase):
    def test_hold_marks_out_of_stock(self):
        d = mk_dicts()
        xml, upd, rep = g.build_feed_ex({"100": mk_item()}, RU, d, COST, today=date(2026, 12, 14), hold=True)
        o = ET.fromstring(xml).find("offers/offer")
        self.assertEqual(o.get("available"), "false")
        self.assertEqual(o.find("availability").text, "out_of_stock")
        u = ET.fromstring(upd).find("offers/offer")
        self.assertEqual((u.get("id"), u.get("available"), u.find("availability").text), ("100", "false", "out_of_stock"))
        self.assertTrue(rep["hold"])

    def test_update_feed_is_short_and_matches_prices(self):
        d = mk_dicts()
        xml, upd, _ = g.build_feed_ex({"100": mk_item()}, RU, d, COST, today=date(2026, 12, 14))
        full = ET.fromstring(xml).find("offers/offer")
        u = ET.fromstring(upd).find("offers/offer")
        self.assertEqual(u.get("id"), full.get("id"))                         # offer id = Артикул
        self.assertEqual(u.find("price").text, full.find("price").text)
        self.assertEqual({c.tag for c in u}, {"price", "availability"})       # лише ціна й наявність
        self.assertEqual(u.get("available"), "true")


class TestPricingPolicy(unittest.TestCase):
    """Політики «нижче підлоги» / «без конкурента» (epicentr_pricing.FLOOR_BELOW_COMPETITOR / NO_COMPETITOR)."""

    def setUp(self):
        import epicentr_pricing as ep
        self.ep = ep
        self.d = mk_dicts()
        self._saved = (ep.FLOOR_BELOW_COMPETITOR, ep.NO_COMPETITOR)
        self.today = date(2026, 12, 20)

    def tearDown(self):
        self.ep.FLOOR_BELOW_COMPETITOR, self.ep.NO_COMPETITOR = self._saved

    def run_one(self, market):
        self.d.market = market
        return g.classify(mk_item(), None, self.d, COST, self.today)

    def test_below_floor_skipped_by_default(self):
        # собівартість 100, конкурент 110 -> кандидат 107 < підлоги (≈103+комісія) -> category floor -> не викладаємо
        why, _ = self.run_one({"100": {"min_price": 110, "confidence": "confirmed", "updated": "2026-12-20"}})
        self.assertEqual(why, "below_floor")

    def test_below_floor_listed_when_policy_list(self):
        self.ep.FLOOR_BELOW_COMPETITOR = "list"
        why, rec = self.run_one({"100": {"min_price": 110, "confidence": "confirmed", "updated": "2026-12-20"}})
        self.assertEqual(why, "ok")
        self.assertEqual(rec["price"]["category"], "floor")

    def test_undercut_listed(self):
        why, rec = self.run_one({"100": {"min_price": 400, "confidence": "confirmed", "updated": "2026-12-20"}})
        self.assertEqual((why, rec["price"]["price"]), ("ok", 397.0))

    def test_no_competitor_formula_and_skip(self):
        why, rec = self.run_one({})
        self.assertEqual((why, rec["price"]["category"]), ("ok", "no_competitor"))
        self.ep.NO_COMPETITOR = "skip"
        self.assertEqual(self.run_one({})[0], "no_competitor")

    def test_stale_market_data_is_no_competitor(self):
        why, rec = self.run_one({"100": {"min_price": 400, "confidence": "confirmed", "updated": "2026-11-01"}})
        self.assertEqual(rec["price"]["category"], "no_competitor")


class TestLoadMarket(unittest.TestCase):
    def test_remote_then_cache(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "c.json"
            resp = mock.Mock()
            resp.raise_for_status = lambda: None
            resp.json = lambda: {"1": {"min_price": 5}}
            with mock.patch("requests.get", return_value=resp):
                self.assertEqual(g.load_market([td], url="http://x", cache=cache), {"1": {"min_price": 5}})
            self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), {"1": {"min_price": 5}})
            with mock.patch("requests.get", side_effect=OSError("down")):                # мережа лягла -> кеш
                self.assertEqual(g.load_market([td], url="http://x", cache=cache), {"1": {"min_price": 5}})

    def test_local_file_wins(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "epicentr_market_price.json").write_text(json.dumps({"7": {"min_price": 1}}), encoding="utf-8")
            self.assertEqual(g.load_market([td], url="http://must-not-be-called", cache=Path(td) / "c.json"), {"7": {"min_price": 1}})

    def test_gz_dictionary(self):
        import gzip
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "leaf_paths.json.gz").write_bytes(gzip.compress('[["A > B", "5", false]]'.encode("utf-8")))
            self.assertEqual(g.load_dict_json("leaf_paths.json", None, [td]), [["A > B", "5", False]])
            self.assertIsNone(g.load_dict_json("нема.json", None, [td]))


class TestAuditFixes(unittest.TestCase):
    def test_nonfinite_competitor_ignored(self):
        import epicentr_pricing as ep
        for bad in (float("nan"), float("inf"), "nan"):
            self.assertIsNone(ep.competitor_usable({"min_price": bad, "confidence": "confirmed", "updated": "2026-12-20"}, date(2026, 12, 21)))
        self.assertIsNone(ep.competitor_usable({"min_price": 10, "confidence": "confirmed", "updated": "2027-01-30"}, date(2026, 12, 21)))

    def test_control_chars_removed_from_xml(self):
        d = mk_dicts()
        why, rec = g.classify(mk_item(name="Машинка\x0b\x01 Тест"), RU.get("100"), d, COST, date(2026, 12, 20))
        self.assertEqual(why, "ok")
        xml = g.render_offer(rec, d)
        ET.fromstring("<r>" + xml + "</r>")                    # валідний XML




class TestTextPhotoWeapon(unittest.TestCase):
    def test_name_rules(self):
        import epicentr_text as et
        n = et.normalize_name("НАБІР ПІСОЧНИЙ, 6 ПРЕДМЕТІВ (ЧЕРВОНИЙ) Акція!", "ТехноК", "261974")
        self.assertEqual(n, "Набір пісочний ТехноК 6 предметів Червоний (261974)")
        self.assertEqual(et.normalize_name("Килимок 60 x 60 x 5см", "Tigres", "1"), "Килимок Tigres 60х60х5 см (1)")
        self.assertEqual(et.normalize_name("", "X", "1"), "")                   # порожня назва -> classify відсіє як no_name
        long = et.normalize_name("слово " * 60, "Бренд", "12345", "ua")
        self.assertLessEqual(len(long), 150)
        self.assertTrue(long.endswith("(12345)"))
        self.assertNotIn("www", et.normalize_name("Іграшка www.toy.ua сайт", "", "1"))

    def test_empty_name_rejected(self):
        d = mk_dicts()
        why, _ = g.classify(mk_item(name="Акція!"), RU.get("100"), d, COST, date(2026, 12, 20))
        self.assertEqual(why, "no_name")

    def test_description_rules(self):
        import epicentr_text as et
        txt = "Чудова іграшка! Доставка по Україні Новою поштою. Дзвоніть +380 50 123 45 67. Для дітей від 3 років www.shop.ua"
        paras = et.clean_description_text(txt, "Іграшка")
        joined = " ".join(paras)
        self.assertNotIn("!", joined)
        self.assertNotIn("оставк", joined)
        self.assertNotIn("380", joined)
        self.assertNotIn("shop.ua", joined)
        long = "Речення номер один про іграшку. " * 120
        out = et.clean_description_text(long, "x")
        self.assertLessEqual(sum(len(p) for p in out), 1000)
        self.assertTrue(all(p.endswith(".") for p in out))                    # обрізано по межі речення

    def test_description_has_no_spec_list(self):
        h = g.build_description("Іграшка", DESC_UA, {"material": "Пластик", "color": "Червоний"}, "ua")
        self.assertNotIn("<ul>", h)
        self.assertTrue(h.startswith("<p>"))

    def test_image_size_parsers(self):
        import struct
        png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 800, 600) + b"x" * 10
        self.assertEqual(g._image_size(png), (800, 600))
        jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", 500, 700) + b"\x03" + b"\x00" * 12
        self.assertEqual(g._image_size(jpg), (700, 500))
        self.assertTrue(g.photo_size_ok_dims(600, 500))                       # дефолт 600×500 (xmlfayl)
        self.assertFalse(g.photo_size_ok_dims(500, 500))
        self.assertFalse(g.photo_size_ok_dims(499, 800))
        self.assertFalse(g.photo_size_ok_dims(1000, 400))
        saved = (g.MIN_PHOTO_LONG, g.MIN_PHOTO_SHORT)
        try:
            g.MIN_PHOTO_LONG, g.MIN_PHOTO_SHORT = g._parse_min("500x500")     # послаблений режим
            self.assertTrue(g.photo_size_ok_dims(500, 500))
            self.assertFalse(g.photo_size_ok_dims(499, 800))
        finally:
            g.MIN_PHOTO_LONG, g.MIN_PHOTO_SHORT = saved

    def test_photo_checker_filters_small_keeps_unknown(self):
        d = mk_dicts()
        d.market = {}
        cat = {"100": {**mk_item(), "id": "100", "pictures": ["https://toysi.ua/p/enl_100.jpg", "https://toysi.ua/p/enl_100b.jpg"]},
               "101": {**mk_item(id="101"), "pictures": ["https://toysi.ua/p/enl_101.jpg"]},
               "102": {**mk_item(id="102"), "pictures": ["https://toysi.ua/p/enl_102.jpg"]}}
        seen = []

        def checker(urls):
            seen.extend(urls)
            return {u: (False if u.endswith("/100b.jpg") or u.endswith("/101.jpg") else None) for u in urls}
        x, _u, rep = g.build_feed_ex(cat, {}, d, COST, today=date(2026, 12, 20), photo_checker=checker)
        self.assertEqual(rep["offers"], 2)                                    # 101: головне замале → відсів; 100, 102 лишились
        self.assertEqual(rep["reasons"].get("photo_too_small"), 1)
        self.assertEqual(rep["photo_unchecked"], 2)
        self.assertIn("https://toysi.ua/p/100.jpg", seen)                     # перевірено повнорозмірний URL, не enl_
        self.assertNotIn("100b.jpg", x)                                       # зайве замале фото прибрано з offer

    def test_weapon_hold(self):
        d = mk_dicts()
        d.category_map["99147"] = {"name": "Мечі, ножі та шаблі", "code": "766", "conf": "high", "weapon": True}
        d.category_map["51"] = {"name": "Автомати і пістолети", "code": "766", "conf": "high", "weapon": True}
        d.attr_sets["766"] = {"title": "Дитяча зброя", "attrs": []}
        self.assertEqual(g.classify(mk_item(category_id="99147"), RU.get("100"), d, COST, date(2026, 12, 20))[0], "weapon_category_pending")
        self.assertEqual(g.is_weapon_hold(mk_item(category_id="51", name="Меч лицаря"), d.category_map["51"]), True)    # за назвою в 766
        self.assertEqual(g.is_weapon_hold(mk_item(category_id="51", name="Бластер на поролонових патронах"), d.category_map["51"]), False)
        self.assertEqual(g.is_weapon_hold(mk_item(category_id="10", name="Меч"), {"code": "782", "weapon": False}), False)

    def test_audit_fixes_names_and_descriptions(self):
        import epicentr_text as et
        # бренд не вставляється між словом-уточнювачем і числом
        self.assertEqual(et.normalize_name("Водний пістолет розмір 22 см", "MIC", "1"), "Водний пістолет MIC розмір 22 см (1)")
        self.assertEqual(et.normalize_name("Гірлянда обʼємна з 6 персонажами", "MIC", "2"), "Гірлянда обʼємна з 6 персонажами MIC (2)")
        # бренд уже є в іншому написанні — не дублюємо
        self.assertEqual(et.normalize_name("Біговел Best Trike", "BestTrike", "3"), "Біговел Best Trike (3)")
        # опис іграшкового телефона не втрачає речення, службові — так
        out = et.clean_description_text("Набір включає каску, лом і пластиковий телефон. Оплата при отриманні. Зверніть увагу на контакт з водою.", "x")
        joined = " ".join(out)
        self.assertIn("пластиковий телефон", joined)
        self.assertIn("контакт з водою", joined)
        self.assertNotIn("Оплата при отриманні", joined)
        # артикули не вважаються телефонами
        self.assertIn("K25-1180", " ".join(et.clean_description_text("Рюкзак Kite K25-1180 900 мл для школи.", "x")))

    def test_cold_weapon_regex_edges(self):
        cat = {"code": "766", "weapon": False}
        self.assertFalse(g.is_weapon_hold({"category_id": "1", "name": "Бластер дальність більше ніж 20 м"}, cat))
        self.assertTrue(g.is_weapon_hold({"category_id": "1", "name": "Набір ножів іграшкових"}, cat))
        self.assertFalse(g.is_weapon_hold({"category_id": "1", "name": "Список персонажів"}, cat))

    def test_new_stop_brands(self):
        for b in ("Krups", "La Pavoni", "Smeg", "Ventolux", "LOL", "JVTOY", "Lepin"):
            self.assertTrue(g.is_stop_brand(b), b)

    def test_offer_id_alnum_only(self):
        d = mk_dicts()
        self.assertEqual(g.classify(mk_item(id="12_3"), RU.get("100"), d, COST, date(2026, 12, 20))[0], "bad_offer_id")


BRAND_ROWS = {   # рядки довідника (код -> показана назва), як у pim_options.json (звірено 27.12.2026)
    "e260ab5ecdcd42daac3794b4c105aa0e": "Mojang", "05302331db354b8b92b6f59817368335": "Osboo",
    "bbe932a0eeed419ba24813b9420ca7f3": "Sheng da hong", "cz1445500250k5a9": "Ideyka",
    "d3093208fb3f49088272e8f93139c04c": "ТОРСІНГ", "f3d52ec913404d838446e4a4e272c4ad": "Сувенір-декор",
    "6df5d01dfcf44515ad5ee1ef023052b7": "Сувенір Декор",
    # найближчі рядки довідника до ВИКЛЮЧЕНИХ vendor-ів: аліас на них діяти не має
    "a6bbf8a64fc4445d94790feae107fb4e": "Bamsic", "3170bf9a4a4f47c5b76acc6269e8e53a": "Play-toy",
    "uzuwjb3gpwt28wwz": "DoDo", "49d35eef3a094f80acc87083c955ecd3": "DoDo Toys",
    "ge1446277076j4i9": "Руді", "3e40b49d0b4e446ba0ac4d8d8201da24": "RUDY",
    "e68227d645024fc4973d171ee2afccb6": "Pi?ata Smashlings", "916d4794a7b54fbcbe8470da998bd9d5": "Дерево",
    "th1445843105y6d3": "Kinder", "xmlid286": "Big",
}
BRAND_EXCLUDED = ["Бамсик", "Bamsik", "Play Toys", "Play-Toys", "Додо", "Руди", "Piñata Smashlings", "Eco Дерево",
                  "Unika", "Еco Дерево", "Kinder Toys", "Big Kids", "Dream Group", "Mila Baby", "Lucky Baby", "Union Group",
                  "Synergy Trading Company", "Insect World", "Baby bath toys", "TOY LAND", "Limo Toys", "LKC", "Ledi"]


ALIAS_EXPECTED_NAME = {   # vendor Toysi -> назва рядка довідника (ua), на який веде аліас
    "MOJANG studios": "Mojang", "Osboo Toys": "Osboo", "SHENG DA HONG TOYS": "Sheng da hong", "Ідейка": "Ideyka",
    "Идейка": "Ideyka", "Торсинг": "ТОРСІНГ", "\u041c.\u0422oys": "MToys", "Shantou Jinxing Plastics": "Shantou Jinxing",
    "Ранок Creative": "Ranok Creative", "Technok Toys": "ТехноК", "Levenya": "Левеня", "Linera": "Лінера",
    "BO HUI TOYS": "Bohui", "HTI Toys": "HTI", "Сувенир-Декор": "Сувенір-декор",
}


def mk_alias_dicts():
    d = mk_dicts()
    d.brand = {g._compact_brand(nm): (c, nm) for c, nm in BRAND_ROWS.items() if c != "6df5d01dfcf44515ad5ee1ef023052b7"}
    d.brand["kinsmart"] = ("b1", "Kinsmart")
    d.brand_by_code = {c: (c, nm) for c, nm in BRAND_ROWS.items()}
    return d


class TestBrandAlias(unittest.TestCase):
    def test_alias_resolves_to_dictionary_row(self):
        d = mk_alias_dicts()
        for vendor, code in (("MOJANG studios", "e260ab5ecdcd42daac3794b4c105aa0e"),
                             ("mojang STUDIOS", "e260ab5ecdcd42daac3794b4c105aa0e"),
                             ("Osboo Toys", "05302331db354b8b92b6f59817368335"),
                             ("SHENG DA HONG TOYS", "bbe932a0eeed419ba24813b9420ca7f3"),
                             ("Ідейка", "cz1445500250k5a9"), ("Идейка", "cz1445500250k5a9"),
                             ("Торсинг", "d3093208fb3f49088272e8f93139c04c")):
            with self.subTest(vendor=vendor):
                self.assertEqual(g.lookup_brand(d, vendor)[0], code)

    def test_cyrillic_mtoys_alias(self):
        d = mk_alias_dicts()
        d.brand_by_code["a38685ab6a1640aa88108576f5cb1869"] = ("a38685ab6a1640aa88108576f5cb1869", "MToys")
        self.assertEqual(g.lookup_brand(d, "\u041c.\u0422oys")[1], "MToys")     # кирилічні М і Т, як у Toysi
        self.assertIsNone(g.lookup_brand(d, "M.Toys"))                         # латинська назва — не наш vendor, аліасу нема

    def test_souvenir_decor_takes_hyphen_row(self):
        d = mk_alias_dicts()
        self.assertEqual(g.lookup_brand(d, "Сувенир-Декор"), ("f3d52ec913404d838446e4a4e272c4ad", "Сувенір-декор"))

    def test_direct_match_beats_alias(self):
        d = mk_alias_dicts()
        d.brand["osbootoys"] = ("direct", "Osboo Toys")
        self.assertEqual(g.lookup_brand(d, "Osboo Toys"), ("direct", "Osboo Toys"))

    def test_osboo_alias_is_latin_row(self):
        # у довіднику два дублі: 0530… «Osboo» (латиниця) і 5e75ef09… «Оsboo» (перша літера кирилична); аліас — лише на латинський
        self.assertEqual(g.EPICENTR_BRAND_ALIASES["Osboo Toys"], "05302331db354b8b92b6f59817368335")
        self.assertEqual(g.lookup_brand(mk_alias_dicts(), "Osboo Toys")[1], "Osboo")
        self.assertTrue(g.lookup_brand(mk_alias_dicts(), "Osboo Toys")[1].isascii())
        self.assertNotIn("5e75ef09006e442888002b3f2dd1f731", g.EPICENTR_BRAND_ALIASES.values())

    def test_alias_without_row_in_dictionary_is_unmatched(self):
        d = mk_alias_dicts()
        d.brand_by_code.pop("e260ab5ecdcd42daac3794b4c105aa0e")
        self.assertIsNone(g.lookup_brand(d, "MOJANG studios"))

    def test_brand_alias_excluded_stay_unmatched(self):
        d = mk_alias_dicts()
        for vendor in BRAND_EXCLUDED:
            with self.subTest(vendor=vendor):
                self.assertIsNone(g.lookup_brand(d, vendor))
                self.assertNotIn(g._compact_brand(vendor), g._BRAND_ALIAS_BY_COMPACT)

    def test_alias_table_has_no_excluded_and_one_code_per_vendor(self):
        keys = [g._compact_brand(k) for k in g.EPICENTR_BRAND_ALIASES]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(g.EPICENTR_BRAND_ALIASES), 15)
        for vendor in BRAND_EXCLUDED:
            self.assertNotIn(g._compact_brand(vendor), keys)

    def test_classify_uses_alias_and_keeps_excluded_out(self):
        d = mk_alias_dicts()
        why, rec = g.classify(mk_item(vendor="Osboo Toys"), RU.get("100"), d, COST, date(2026, 12, 27))
        self.assertEqual(why, "ok")
        self.assertEqual(rec["brand"], ("05302331db354b8b92b6f59817368335", "Osboo"))
        for vendor in ("Бамсик", "Play Toys", "Piñata Smashlings"):
            with self.subTest(vendor=vendor):
                self.assertEqual(g.classify(mk_item(vendor=vendor), RU.get("100"), d, COST, date(2026, 12, 27))[0],
                                 "brand_not_in_epicentr")

    def test_real_dictionary_every_alias_has_one_row_and_excluded_stay_out(self):
        here = Path(g.__file__).resolve().parent
        if not (here / "epicentr_dict" / "pim_options.json.gz").exists():
            self.skipTest("довідник PIM у репо відсутній")
        d = g.Dicts(dict_dirs=[here / "epicentr_dict"])
        self.assertGreater(len(d.brand_by_code), 1000)            # довідник є, але не прочитався -> тест має падати, не пропускатись
        self.assertEqual(set(ALIAS_EXPECTED_NAME), set(g.EPICENTR_BRAND_ALIASES))
        for vendor, code in g.EPICENTR_BRAND_ALIASES.items():
            with self.subTest(vendor=vendor):
                self.assertIn(code, d.brand_by_code)
                self.assertEqual(g.lookup_brand(d, vendor)[0], code)
                self.assertEqual(d.brand_by_code[code][1], ALIAS_EXPECTED_NAME[vendor])   # назва рядка закріплена окремо від коду
        for vendor in BRAND_EXCLUDED:
            with self.subTest(vendor=vendor):
                self.assertIsNone(g.lookup_brand(d, vendor))


if __name__ == "__main__":
    unittest.main()
