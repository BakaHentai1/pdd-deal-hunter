"""Оценка качества товара и магазина: отсекаем «барахло», оставляем сильные магазины и бренды.

Оценка 0–100 складывается из сигналов:
  * карточка в ленте: продажи (已拼/已售), отзывы, бренд 【…】, значки 品牌/旗舰店/百亿补贴/政府补贴;
  * страница товара: название магазина, тип (旗舰店/官方/专卖店), продажи магазина, оценки
    «高于同行/低于同行», процент хороших отзывов, подписчики, купоны на странице.
"""
import re

from . import extract

_NUM = r"(\d+(?:\.\d+)?)"
COUNT_RE = re.compile(_NUM + r"\s*(万|千|w|W|k|K)?\+?")

STRONG_BADGES = ["品牌", "旗舰店", "官方", "百亿补贴", "政府补贴", "国家补贴", "品牌授权", "正品", "黑标",
                 "大牌", "品牌好货", "官方补贴", "源头工厂", "金牌店铺", "品质"]
SERVICE_BADGES = ["退货包运费", "极速退款", "假一赔十", "坏了包退", "7天无理由", "七天无理由"]
SHOP_TYPES = [("官方旗舰店", 30), ("旗舰店", 26), ("官方", 22), ("品牌店", 18), ("专卖店", 16), ("专营店", 10),
              ("品牌", 10)]
BAD_SIGNS = ["低于同行", "差评较多", "高退货", "售后差"]


def parse_count(text):
    """«2.1万» → 21000, «3.2万+» → 32000, «8512» → 8512."""
    m = COUNT_RE.search(text.replace(",", ""))
    if not m:
        return 0
    v = float(m.group(1))
    unit = m.group(2) or ""
    if unit in ("万", "w", "W"):
        v *= 10000
    elif unit in ("千", "k", "K"):
        v *= 1000
    return int(v)


def _after(texts, keys):
    """Число в тексте, содержащем одно из ключевых слов (например «已拼2.1万件»)."""
    best = 0
    for t in texts:
        for k in keys:
            if k in t:
                rest = t[t.index(k) + len(k):]
                best = max(best, parse_count(rest) or parse_count(t))
    return best


def card_signals(p):
    t = p.get("texts", [])
    joined = " ".join(t)
    return {
        "sold_n": _after(t, ["已拼", "已售", "已抢", "人付款", "人已买", "销量"]),
        "reviews_n": _after(t, ["好评", "评价"]),
        "badges": sorted({b for b in STRONG_BADGES + SERVICE_BADGES if b in joined}),
    }


def _sold_points(n, big=False):
    steps = [(1_000_000, 30), (100_000, 25), (10_000, 18), (1_000, 10), (100, 4)] if big else \
            [(100_000, 30), (10_000, 22), (1_000, 12), (100, 5)]
    for lim, pts in steps:
        if n >= lim:
            return pts
    return 0


def card_score(p):
    s = card_signals(p)
    score = _sold_points(s["sold_n"])
    if s["reviews_n"] >= 1000:
        score += 10
    elif s["reviews_n"] >= 100:
        score += 5
    if p.get("brand"):
        score += 20
    score += min(25, 12 * sum(1 for b in s["badges"] if b in STRONG_BADGES))
    score += min(6, 3 * sum(1 for b in s["badges"] if b in SERVICE_BADGES))
    return min(100, score), s


# ---------- страница товара / магазина ----------
SHOP_NAME_RE = re.compile(r"([^\s|，,]{2,30}?(?:官方旗舰店|旗舰店|专卖店|专营店|官方店|品牌店|旗舰|店铺|商行|工厂店|的店|店))")
SHOP_LABELS = ["该商品所属店铺", "所属店铺", "进店逛逛", "进店", "全部商品", "店铺推荐", "关注店铺"]
RATE_RE = re.compile(r"(描述|物流|服务|质量|商品)[^\d高低]{0,6}(\d\.\d)?\s*(高于同行|低于同行|持平)?")
GOOD_RATE_RE = re.compile(r"好评率\s*" + _NUM + r"\s*%|" + _NUM + r"\s*%\s*好评")


AGE_RE = re.compile(r"(?:开店|店龄|入驻|已开店|开店时间)\D{0,4}?(\d{1,2})\s*年|(\d{1,2})\s*年(?:老店|店铺|品牌店)")
SINCE_RE = re.compile(r"(?:开店|入驻|成立)(?:时间|于)?\D{0,3}((?:19|20)\d\d)\s*年?")


def shop_age(joined, year=None):
    """Сколько лет магазин на рынке (по «开店X年», «X年老店», «开店时间2015年»). None — не нашли."""
    m = AGE_RE.search(joined)
    if m:
        return int(m.group(1) or m.group(2))
    m = SINCE_RE.search(joined)
    if m:
        import time as _t
        return max(0, (year or _t.localtime().tm_year) - int(m.group(1)))
    return None


def extract_detail(nodes):
    """Разобрать страницу товара (или магазина)."""
    texts = [n.label for n in nodes if n.label]
    joined = " ".join(texts)
    shop = ""
    for i, t in enumerate(texts):
        if any(lbl in t for lbl in SHOP_LABELS):
            continue
        m = SHOP_NAME_RE.search(t)
        if m and len(m.group(1)) <= 30 and "进店" not in m.group(1):
            shop = m.group(1)
            break
    if not shop:
        # «该商品所属店铺» — это подпись, имя магазина идёт следующим текстом
        for i, t in enumerate(texts):
            if any(lbl in t for lbl in SHOP_LABELS):
                for nxt in texts[i + 1:i + 4]:
                    if 2 <= len(nxt) <= 30 and not any(l in nxt for l in SHOP_LABELS) and not re.search(r"\d", nxt[:2]):
                        shop = nxt
                        break
                break
    shop_type, type_pts = "", 0
    for k, pts in SHOP_TYPES:
        if k in shop or (k in joined and k in ("官方旗舰店", "旗舰店")):
            shop_type, type_pts = k, pts
            break
    shop_sold = _after(texts, ["店铺已拼", "已拼", "总销量", "已售"])
    followers = _after(texts, ["粉丝", "关注"])
    higher = joined.count("高于同行")
    lower = joined.count("低于同行")
    gr = GOOD_RATE_RE.search(joined)
    good_rate = float(gr.group(1) or gr.group(2)) if gr else None
    reviews = _after(texts, ["商品评价", "评价(", "评价", "条评价"])
    coupons = extract.extract_coupons(nodes, "товар")
    return {
        "shop": shop, "shop_type": shop_type, "type_pts": type_pts, "shop_sold_n": shop_sold,
        "followers_n": followers, "higher": higher, "lower": lower, "good_rate": good_rate,
        "reviews_n": reviews, "coupons": coupons, "age": shop_age(joined),
        "badges": sorted({b for b in STRONG_BADGES + SERVICE_BADGES if b in joined}),
        "bad": sorted({b for b in BAD_SIGNS if b in joined}),
    }


def age_points(age):
    if age is None:
        return 0
    return 30 if age >= 8 else 24 if age >= 5 else 16 if age >= 3 else 6 if age >= 1 else -15


def shop_sales_points(n):
    for lim, pts in [(1_000_000, 40), (100_000, 32), (10_000, 20), (1_000, 8)]:
        if n >= lim:
            return pts
    return -10 if n else 0


def detail_score(d):
    """Главное — сколько магазин на рынке и сколько он продал; остальное — поправки."""
    score = age_points(d.get("age")) + shop_sales_points(d["shop_sold_n"])
    score += min(12, d["type_pts"] // 2)
    score += min(8, 3 * d["higher"]) - 8 * d["lower"]
    if d["good_rate"] is not None:
        score += 6 if d["good_rate"] >= 98 else (2 if d["good_rate"] >= 95 else (-20 if d["good_rate"] < 90 else 0))
    if d["followers_n"] >= 100_000:
        score += 4
    if d["reviews_n"] >= 1000:
        score += 4
    score += min(10, 5 * sum(1 for b in d["badges"] if b in STRONG_BADGES))
    score -= 15 * len(d["bad"])
    return max(0, min(100, score))


def combined(card, detail=None):
    """Итог: если заходили в карточку — опираемся на неё сильнее."""
    if detail is None:
        return card
    return round(0.35 * card + 0.65 * detail)


def verdict(score, minimum):
    if score >= max(70, minimum + 15):
        return "✅ сильный магазин"
    if score >= minimum:
        return "🟡 приемлемо"
    return "🗑 мусор"
