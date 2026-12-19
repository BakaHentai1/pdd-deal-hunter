import os
import unittest

from pdd import extract, ui

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def load(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return ui.parse(f.read())


class TestExtract(unittest.TestCase):
    def test_products(self):
        ps = {p["title"]: p for p in extract.extract_products(load("home.xml"), "home")}
        self.assertEqual(len(ps), 2, ps.keys())
        a = ps["便携钢针锭子杆专用工具"]
        self.assertEqual(a["final_price"], 6.01)
        self.assertEqual(a["coupon_price"], 6.01)
        b = ps["冬季加绒加厚劳保手套"]
        self.assertEqual(b["final_price"], 24.51)
        self.assertEqual(b["original_price"], 39.9)
        self.assertIn("满20减3", b["promos"])
        self.assertEqual(b["discount_percent"], 39)

    def test_find_text_climbs_to_clickable(self):
        nodes = load("home.xml")
        n = ui.find_text(nodes, "限时秒杀")
        self.assertTrue(n.clickable)
        self.assertEqual(n.center, (135, 420))

    def test_guard(self):
        xml = '<hierarchy><node text="请完成安全验证" bounds="[0,0][10,10]"/></hierarchy>'
        self.assertEqual(extract.guard_check(ui.parse(xml))[0], "captcha")
        self.assertIsNone(extract.guard_check(load("home.xml")))

    def test_coupons(self):
        xml = ('<hierarchy><node bounds="[0,0][1080,300]" clickable="true">'
               '<node text="¥" bounds="[0,0][10,10]"/><node text="5" bounds="[10,0][20,10]"/>'
               '<node text="满50元可用减5" bounds="[0,20][300,40]"/><node text="店铺券" bounds="[0,40][100,60]"/>'
               '<node text="2026.12.31前有效" bounds="[0,60][300,80]"/></node></hierarchy>')
        cs = extract.extract_coupons(ui.parse(xml))
        self.assertEqual(len(cs), 1)
        self.assertEqual(cs[0]["amount"], 5)
        self.assertEqual(cs[0]["min_order"], 50)
        self.assertEqual(cs[0]["scope"], "shop")


class TestSafety(unittest.TestCase):
    def test_forbidden(self):
        from pdd.device import Device, DeviceError
        d = Device({"rish_path": "/nonexistent", "package": "x"})
        with self.assertRaises(DeviceError):
            d.tap_text("立即购买", nodes=[])


@unittest.skipUnless(os.path.exists(os.path.join(FIX, "real_home.xml")), "нет реального дампа (не храним в репо)")
class TestRealDump(unittest.TestCase):
    def test_real_home(self):
        ps = extract.extract_products(load("real_home.xml"))
        titles = [p["title"] for p in ps]
        self.assertEqual(len(ps), 2, titles)
        self.assertTrue(any(t.startswith("2024户外春秋新款美式休闲亨利") for t in titles), titles)
        self.assertEqual(sorted(p["final_price"] for p in ps), [10.91, 32.83])


if __name__ == "__main__":
    unittest.main()
