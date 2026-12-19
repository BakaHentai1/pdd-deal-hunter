"""Разбор состава/характеристик и отзывов со страницы товара + вывод «подходит / не подходит, потому что…»."""
import re

from .quality import parse_count

PARAM_KEYS = {
    "材质": "материал", "面料": "ткань", "成分": "состав", "成分含量": "состав", "主面料": "основная ткань",
    "面料成分": "состав ткани", "填充物": "наполнитель", "含绒量": "доля пуха", "充绒量": "вес пуха",
    "鞋面材质": "верх обуви", "内里材质": "подкладка", "鞋底材质": "подошва", "鞋垫材质": "стелька",
    "帮面材质": "верх", "适用季节": "сезон", "季节": "сезон", "功能": "функции", "风格": "стиль",
    "闭合方式": "застёжка", "鞋头款式": "носок", "跟高": "высота каблука", "鞋跟高度": "высота каблука",
    "产地": "страна производства", "品牌": "бренд", "型号": "модель", "货号": "артикул", "重量": "вес",
    "净含量": "объём/вес", "容量": "объём", "功率": "мощность", "电压": "напряжение", "尺寸": "размер",
    "尺码": "размеры", "适用人群": "для кого", "适用对象": "для кого", "保质期": "срок годности",
    "电池容量": "ёмкость батареи", "续航": "автономность", "防水等级": "защита от воды",
}

POS = {
    "舒服": "удобные", "舒适": "удобные", "轻便": "лёгкие", "轻": "лёгкие", "保暖": "тёплые", "暖和": "тёплые",
    "防滑": "не скользят", "透气": "дышащие", "质量好": "хорошее качество", "质量很好": "хорошее качество",
    "质量不错": "хорошее качество", "做工好": "аккуратно сшиты", "做工精细": "аккуратно сшиты", "做工不错": "аккуратно сшиты",
    "正品": "оригинал", "性价比高": "выгодная цена", "物美价廉": "выгодная цена", "好看": "красивые",
    "漂亮": "красивые", "合脚": "хорошо сидят", "尺码标准": "размер соответствует", "大小合适": "размер соответствует",
    "物流快": "быстрая доставка", "发货快": "быстрая доставка", "结实": "прочные", "耐磨": "износостойкие",
    "软": "мягкие", "柔软": "мягкие", "效果好": "работает хорошо", "好用": "удобно пользоваться",
    "无异味": "без запаха", "没有异味": "без запаха", "回购": "покупают повторно",
}
NEG = {
    "开胶": "отклеивается подошва", "臭": "неприятный запах", "异味": "неприятный запах", "有味": "неприятный запах",
    "偏小": "маломерят", "偏大": "большемерят", "尺码不准": "размер не соответствует", "掉色": "линяет",
    "色差": "цвет отличается от фото", "起球": "появляются катышки", "质量差": "плохое качество",
    "质量不好": "плохое качество", "质量一般": "качество среднее", "磨脚": "натирают", "硌脚": "давит на ногу",
    "太硬": "жёсткие", "很硬": "жёсткие", "薄": "тонкие", "不保暖": "не греют", "漏水": "пропускают воду",
    "进水": "пропускают воду", "假货": "подделка", "假的": "подделка", "做工差": "плохой пошив", "做工粗糙": "плохой пошив",
    "线头": "торчат нитки", "退货": "возвраты", "物流慢": "долгая доставка", "发货慢": "долгая доставка",
    "坏了": "ломается", "不耐用": "недолговечные", "断了": "ломается", "掉毛": "лезет ворс", "缩水": "садятся после стирки",
    "不值": "не стоит денег", "差评": "негативные отзывы", "失望": "разочарование", "不透气": "не дышат",
}
SERIOUS = {"подделка", "отклеивается подошва", "плохое качество", "ломается", "пропускают воду", "неприятный запах"}

TAG_RE = re.compile(r"^([\u4e00-\u9fff]{2,10})\s*[(（]?\s*(\d+(?:\.\d+)?[万wW]?\+?)\s*[)）]?$")


def extract_params(texts):
    """Пары «характеристика → значение»."""
    out = {}
    for i, t in enumerate(texts):
        for k, ru in PARAM_KEYS.items():
            if t.startswith(k) and ru not in out:
                rest = t[len(k):].lstrip(":： ")
                if rest:
                    out[ru] = rest[:60]
                elif i + 1 < len(texts) and len(texts[i + 1]) <= 60 and texts[i + 1] not in PARAM_KEYS:
                    out[ru] = texts[i + 1]
                break
    return out


def extract_reviews(texts):
    """Теги отзывов с количеством («穿着舒适(2345)»), процент хороших и тексты отзывов."""
    tags = []
    for t in texts:
        m = TAG_RE.match(t.strip())
        if m and not any(w in m.group(1) for w in ("已拼", "已售", "粉丝", "关注", "店铺")):
            tags.append((m.group(1), parse_count(m.group(2))))
    total = 0
    for t in texts:
        m = re.search(r"(?:商品评价|评价|评论)\s*[(（]?\s*(\d+(?:\.\d+)?[万wW]?\+?)", t)
        if m:
            total = max(total, parse_count(m.group(1)))
    snippets = [t for t in texts if len(re.findall(r"[\u4e00-\u9fff]", t)) >= 12 and not TAG_RE.match(t)]
    return {"tags": tags, "total": total, "snippets": snippets[:12]}


def analyze(texts, title=""):
    """Итог по плюсам/минусам: считаем упоминания в тегах (с весом количества) и в текстах отзывов."""
    rv = extract_reviews(texts)
    pros, cons = {}, {}

    def add(bucket, key, w):
        bucket[key] = bucket.get(key, 0) + w

    for tag, n in rv["tags"]:
        for zh, ru in NEG.items():
            if zh in tag and not tag.startswith(("不" + zh, "没" + zh, "无" + zh)):
                add(cons, ru, max(n, 1))
                break
        else:
            for zh, ru in POS.items():
                if zh in tag:
                    add(pros, ru, max(n, 1))
                    break
    body = [s for s in rv["snippets"] if s != title]
    for s in body:
        for zh, ru in NEG.items():
            if zh in s and ("不" + zh) not in s and ("没" + zh) not in s and ("没有" + zh) not in s and ("无" + zh) not in s:
                add(cons, ru, 1)
        for zh, ru in POS.items():
            if zh in s:
                add(pros, ru, 1)
    return {"params": extract_params(texts), "pros": pros, "cons": cons, "total": rv["total"],
            "tags": rv["tags"], "snippets": body}


def verdict_text(a, d, score, minq):
    """Вывод на русском с обоснованием."""
    why_good, why_bad = [], []
    st = d.get("shop_type")
    if st in ("官方旗舰店", "旗舰店"):
        why_good.append("продаёт официальный магазин бренда")
    elif st in ("专卖店", "品牌店"):
        why_good.append("фирменный магазин")
    elif d.get("shop"):
        why_bad.append("магазин не официальный")
    if d.get("shop_sold_n", 0) >= 100_000:
        why_good.append(f"у магазина {d['shop_sold_n']:,} продаж".replace(",", " "))
    if d.get("good_rate") is not None:
        (why_good if d["good_rate"] >= 97 else why_bad).append(f"хороших отзывов {d['good_rate']:g}%")
    if d.get("higher"):
        why_good.append(f"оценки магазина выше рынка ({d['higher']})")
    if d.get("lower"):
        why_bad.append(f"оценки магазина ниже рынка ({d['lower']})")
    top_pros = sorted(a["pros"].items(), key=lambda x: -x[1])[:4]
    top_cons = sorted(a["cons"].items(), key=lambda x: -x[1])[:4]
    pros_w = sum(a["pros"].values()) or 0
    cons_w = sum(a["cons"].values()) or 0
    serious = [c for c, _ in top_cons if c in SERIOUS]
    if top_pros:
        why_good.append("в отзывах хвалят: " + ", ".join(p for p, _ in top_pros))
    if top_cons:
        why_bad.append("жалуются: " + ", ".join(c for c, _ in top_cons))

    if score < minq or (serious and cons_w > pros_w * 0.3):
        head = "❌ Не подходит"
    elif top_cons and cons_w > pros_w * 0.15:
        head = "⚠️ Подходит с оговорками"
    else:
        head = "✅ Подходит"
    lines = [head]
    if why_good:
        lines.append("Плюсы: " + "; ".join(why_good))
    if why_bad:
        lines.append("Минусы: " + "; ".join(why_bad))
    if not top_pros and not top_cons:
        lines.append("Отзывы на странице не нашёл: вывод только по магазину и продажам.")
    return "\n".join(lines)
