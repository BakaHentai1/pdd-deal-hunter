import tempfile
import unittest

from pdd import config
from pdd.monitor import Monitor


class TestPanel(unittest.TestCase):
    def setUp(self):
        cfg = config.load()
        cfg["data_dir"] = tempfile.mkdtemp()
        cfg["tg_token"] = ""
        self.m = Monitor(cfg)

    def test_watch_flow(self):
        self.assertIn("吸尘器", self.m.command("/watch 吸尘器 300"))
        self.assertIn("≤ ¥300", self.m.command("👀 Наблюдение"))
        self.m.command("/unwatch 吸尘器")
        self.assertIn("список пуст", self.m.command("/watch"))

    def test_pause_resume_interval(self):
        self.m.command("⏸ Пауза")
        self.assertTrue(self.m.paused)
        self.m.command("/on")
        self.assertFalse(self.m.paused)
        self.assertIn("30", self.m.command("/interval 30"))
        self.assertIn("10", self.m.command("/interval 1"))

    def test_alerts_and_history(self):
        p = {"key": "k1", "title": "测试商品标题很长", "section": "s", "price": 100.0, "final_price": 100.0,
             "coupon_price": None, "original_price": None, "discount_percent": 0, "promos": [], "sold": "", "quality": 80}
        sent = []
        self.m.scanner.tg.send = lambda t, *a: sent.append(t)
        self.m.scanner.process([p], [])
        p2 = dict(p, final_price=80.0, price=80.0)
        self.m.scanner.process([p2], [])
        self.assertTrue(any("снизилась" in t for t in sent), sent)
        n = len(sent)
        self.m.scanner.process([p2], [])  # повтор — без нового уведомления
        self.assertEqual(len(sent), n)
        self.assertIn("¥80", self.m.command("/history 测试"))

    def test_brand(self):
        p = {"key": "k2", "title": "【小米】无线吸尘器2 Lite家用", "section": "s", "price": 399.0,
             "final_price": 399.0, "coupon_price": None, "original_price": None, "discount_percent": 0,
             "promos": [], "sold": "", "brand": "小米"}
        self.m.scanner.process([p], [])
        self.assertIn("小米 — 1", self.m.command("🏷 Бренды"))
        self.assertIn("吸尘器", self.m.command("/brand 小米"))


    def test_guest_access(self):
        self.m.tg.send = lambda *a, **k: None
        self.assertIn("только для владельца", self.m.command("/scan", chat="42", owner=False))
        self.assertIn("42", self.m.command("/allow 42"))
        self.assertIn("42", self.m.guests())
        self.assertIn("Команды", self.m.command("/help", chat="42", owner=False) + "Команды")
        self.m.command("/deny 42")
        self.assertNotIn("42", self.m.guests())

    def test_open_and_shop_age(self):
        from pdd import quality, translate
        from pdd.monitor import item_buttons
        self.assertEqual(translate.to_chinese("Хочу летние кроссовки")[1], [])
        self.m.scanner.process([{"key": "z", "title": "骆驼男鞋夏季透气运动鞋", "section": "s", "price": 99, "final_price": 99,
                                 "coupon_price": None, "original_price": None, "discount_percent": 0, "promos": [],
                                 "sold": "", "quality": 70}], [])
        hint = self.m.command("cb:open:z", chat="42", owner=False)
        self.assertIn("骆驼男鞋", hint)
        kb = item_buttons([{"key": "z"}])["inline_keyboard"]
        self.assertEqual(kb[0][0]["callback_data"], "inspect:z")
        from pdd import ru
        from pdd.telegram import Telegram
        body, ents = Telegram.code_entities(ru.russify("📋 {{骆驼男鞋}} ok"))
        self.assertEqual(body, "📋 骆驼男鞋 ok")
        self.assertEqual(ents, [{"type": "code", "offset": 3, "length": 4}])
        old = {"type_pts": 30, "shop_sold_n": 500_000, "age": 9, "higher": 0, "lower": 0, "good_rate": None,
               "followers_n": 0, "reviews_n": 0, "badges": [], "bad": []}
        young = dict(old, age=0, shop_sold_n=800)
        self.assertGreater(quality.detail_score(old) - quality.detail_score(young), 50)

    def test_export(self):
        from pdd import export, translate
        self.assertEqual(translate.to_chinese("экспорт кроссовки")[0], "外贸运动鞋")
        mk = lambda k, t, q: {"key": k, "title": t, "texts": [t], "section": "s", "price": 50, "final_price": 50,
                              "coupon_price": None, "original_price": None, "discount_percent": 0, "promos": [], "sold": "",
                              "quality": q}
        text, shown = self.m.search_report("экспорт кроссовки", "外贸运动鞋", [],
                                           [mk("a", "外贸出口尾单男士运动鞋实拍", 40), mk("b", "新款男士运动鞋透气跑步鞋", 80)])
        self.assertEqual([p["key"] for p in shown], ["a"])
        self.assertIn("📦", text)
        good = export.check(["外贸尾单运动鞋", "实拍", "吊牌", "洗标", "有图(120)", "和图片一样"], "外贸尾单运动鞋")
        self.assertTrue(good["verdict"].startswith("✅"))
        bad = export.check(["外贸运动鞋", "不是外贸 质量很差", "和图片不符", "没有吊牌"], "外贸运动鞋")
        self.assertTrue(bad["verdict"].startswith("❌"))
        self.assertIn("Настораживает", export.text(bad))
        self.assertEqual(export.check(["普通运动鞋"], "普通运动鞋")["verdict"], "")

    def test_required_attrs(self):
        from pdd import translate
        self.assertIn("半指", translate.to_chinese("перчатки без пальцев")[0])
        mk = lambda k, t: {"key": k, "title": t, "texts": [t], "section": "s", "price": 50, "final_price": 50,
                           "coupon_price": None, "original_price": None, "discount_percent": 0, "promos": [], "sold": "",
                           "quality": 70}
        text, shown = self.m.search_report("перчатки без пальцев", "手套半指", [],
                                           [mk("a", "战术半指手套男户外骑行"), mk("b", "冬季加绒全指手套保暖")])
        self.assertEqual([p["key"] for p in shown], ["a"])
        self.assertIn("без пальцев", text)
        text, shown = self.m.search_report("перчатки без пальцев", "手套半指", [], [mk("b", "冬季加绒全指手套保暖")])
        self.assertEqual(shown, [])

    def test_cargo_similar(self):
        from pdd import cargo, similar
        self.assertEqual(cargo.weight_of("骆驼男鞋运动鞋"), 1.2)
        self.assertEqual(cargo.weight_of("半指手套"), 0.15)
        self.assertIn("2500", self.m.command("/cargo 2500"))
        mk = lambda k, t, pr, q=70: {"key": k, "title": t, "texts": [t], "section": "s", "price": pr, "final_price": pr,
                                     "coupon_price": None, "original_price": None, "discount_percent": 0, "promos": [],
                                     "sold": "", "quality": q}
        a, b = "骆驼男鞋春季新款透气运动鞋跑步鞋", "骆驼男鞋春季新款透气运动鞋休闲跑步鞋"
        self.assertGreater(similar.sim(a, b), 0.5)
        self.assertLess(similar.sim(a, "冬季加绒全指手套保暖"), 0.2)
        prods = [mk("a", a, 200), mk("b", b, 180), mk("c", "李宁跑步鞋男款缓震", 300), mk("d", "安踏篮球鞋男", 260),
                 mk("e", "特步休闲鞋男", 240), mk("f", "回力帆布鞋男", 20)]
        text, shown = self.m.search_report("кроссовки", "运动鞋", [], prods)
        self.assertIn("повторы склеены: 1", text)
        self.assertIn("🚚 с доставкой", text)
        self.assertIn("f", similar.too_cheap(prods))
        self.m.command("/cargo 0")

    def test_defect_clearance(self):
        from pdd import export
        self.assertEqual(export.special_modes("уценка кроссовки")[0][1], "微瑕")
        self.assertEqual(export.strip_special("уценка кроссовки"), "кроссовки")
        mk = lambda k, t: {"key": k, "title": t, "texts": [t], "section": "s", "price": 50, "final_price": 50,
                           "coupon_price": None, "original_price": None, "discount_percent": 0, "promos": [], "sold": "",
                           "quality": 40}
        text, shown = self.m.search_report("распродажа куртки", "清仓 外套", [],
                                           [mk("a", "清仓断码男士外套冬季"), mk("b", "新款男士外套冬季加厚")])
        self.assertEqual([p["key"] for p in shown], ["a"])
        self.assertIn("распродажа остатков", text)
        self.assertIn("пятна", export.defect_text("微瑕运动鞋", ["鞋子有一点污渍"]))

    def test_fit(self):
        self.m.tg.send = lambda *a, **k: None
        self.assertIn("Впиши", self.m.command("/fit"))
        self.assertIn("99%", self.m.command("/mycoupons 99% 10, 50% 10, 5% 100"))
        mk = lambda k, t, pr: {"key": k, "title": t, "section": "s", "price": pr, "final_price": pr, "coupon_price": None,
                               "original_price": None, "discount_percent": 0, "promos": [], "sold": "", "quality": 70}
        self.m.scanner.process([mk("a", "便宜袜子十双装", 10.5), mk("b", "充电器快充头", 19.9), mk("c", "笔记本电脑", 2100)], [])
        out = self.m.command("/fit")
        self.assertIn("便宜袜子", out)
        self.assertIn("充电器", out)
        self.assertIn("笔记本", out)


class TestBrandExtract(unittest.TestCase):
    def test_brand_of(self):
        from pdd.extract import brand_of
        self.assertEqual(brand_of("【贝德拉】智能动感单车"), "贝德拉")
        self.assertEqual(brand_of("无线吸尘器", ["美的官方旗舰店"]), "美的")
        self.assertEqual(brand_of("无线吸尘器"), "")

class TestTranslate(unittest.TestCase):
    def test_ru_to_zh(self):
        from pdd.translate import to_chinese
        self.assertEqual(to_chinese("Хочу найти себе кроссовки")[0], "运动鞋")
        self.assertEqual(to_chinese("зимняя куртка")[0], "冬季外套")
        self.assertEqual(to_chinese("运动鞋 男")[0], "运动鞋 男")
        self.assertEqual(to_chinese("кроссовки Camel со скидкой")[0], "骆驼 运动鞋")


if __name__ == "__main__":
    unittest.main()
