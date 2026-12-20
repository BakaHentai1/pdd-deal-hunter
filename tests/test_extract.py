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


class TestQuality(unittest.TestCase):
    def test_counts(self):
        from pdd.quality import parse_count
        self.assertEqual(parse_count("本店已拼2.1万件"), 21000)
        self.assertEqual(parse_count("8512"), 8512)

    def test_card_and_detail(self):
        from pdd import quality
        good = {"texts": ["【小米】无线吸尘器", "百亿补贴", "已拼10万+件"], "brand": "小米"}
        junk = {"texts": ["便宜手机壳批发", "已拼12件"], "brand": ""}
        self.assertGreater(quality.card_score(good)[0], 45)
        self.assertLess(quality.card_score(junk)[0], 20)
        xml = ('<hierarchy><node bounds="[0,0][1080,2000]">'
               '<node text="小米官方旗舰店" bounds="[0,0][500,50]"/><node text="店铺已拼1200万件" bounds="[0,50][500,90]"/>'
               '<node text="描述相符 高于同行" bounds="[0,90][500,120]"/><node text="服务态度 高于同行" bounds="[0,120][500,150]"/>'
               '<node text="好评率99%" bounds="[0,150][500,180]"/><node text="粉丝52万" bounds="[0,180][500,210]"/><node text="开店9年" bounds="[0,210][500,240]"/>'
               '<node text="发起拼单" bounds="[0,1900][500,2000]"/></node></hierarchy>')
        d = quality.extract_detail(ui.parse(xml))
        self.assertEqual(d["shop"], "小米官方旗舰店")
        self.assertEqual(d["shop_type"], "官方旗舰店")
        self.assertEqual(d["shop_sold_n"], 12000000)
        self.assertEqual(d["higher"], 2)
        self.assertEqual(d["good_rate"], 99)
        self.assertEqual(d["age"], 9)
        self.assertGreaterEqual(quality.detail_score(d), 80)


class TestReview(unittest.TestCase):
    def test_analyze_and_verdict(self):
        from pdd import review
        t = ["鞋面材质：网布", "穿着舒适(2345)", "开胶(12)", "商品评价(3.5万+)", "鞋子很舒服，质量很好，就是有点偏小建议大一码"]
        a = review.analyze(t)
        self.assertEqual(a["params"]["верх обуви"], "网布")
        self.assertIn("удобные", a["pros"])
        self.assertIn("отклеивается подошва", a["cons"])
        self.assertEqual(a["total"], 35000)
        v = review.verdict_text(a, {"shop_type": "官方旗舰店", "shop": "x"}, 70, 50)
        self.assertTrue(v.startswith(("✅", "⚠️")))

    def test_ru_promos(self):
        from pdd import ru
        self.assertEqual(ru.promo_ru("满20减3"), "−¥3 при заказе от ¥20")
        self.assertEqual(ru.sold_ru("券后¥232本店已拼23.7万+件"), "продано 237 000 шт.")


if __name__ == "__main__":
    unittest.main()
