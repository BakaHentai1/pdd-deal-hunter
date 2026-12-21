"""Похожие товары: один и тот же товар у разных продавцов (по сходству китайских названий)."""
import re
import statistics

FILLER = set("款新男女士式加厚透气夏季冬季秋季春季的")


def _grams(title):
    t = re.sub(r"【[^】]*】", "", title)
    t = "".join(ch for ch in t if "\u4e00" <= ch <= "\u9fff" or ch.isalnum())
    return {t[i:i + 2] for i in range(len(t) - 1)} - {a + b for a in FILLER for b in FILLER}


def sim(a, b):
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


def cluster(products, threshold=0.5):
    """Сгруппировать одинаковые товары. Возвращает список групп (первый — лучший по качеству)."""
    groups = []
    for p in sorted(products, key=lambda x: -(x.get("quality") or 0)):
        for g in groups:
            if sim(g[0]["title"], p["title"]) >= threshold:
                g.append(p)
                break
        else:
            groups.append([p])
    return groups


def too_cheap(products, ratio=0.4):
    """Ключи товаров, цена которых меньше ratio от медианы похожих — частый признак подделки/обмана."""
    prices = [p["final_price"] for p in products if p.get("final_price")]
    if len(prices) < 5:
        return set()
    med = statistics.median(prices)
    return {p["key"] for p in products if p.get("final_price") and p["final_price"] < med * ratio}
