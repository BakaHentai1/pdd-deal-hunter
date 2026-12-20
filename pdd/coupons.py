"""Мои купоны и подбор товаров под них.

Типы купонов:
  * процентный: «99% до ¥10» — скидка pct% от цены, но не больше cap;
  * фиксированный: «¥5 от ¥50» — скидка amount при заказе от min_order (0 = без порога).
"""
import re

PCT_RE = re.compile(r"(\d{1,2})\s*%\s*(?:off|OFF)?\s*(?:[xх×]\s*\d+)?[^\d¥￥]{0,16}[¥￥]\s*(\d+(?:\.\d+)?)")
FIX_RE = re.compile(r"[¥￥]\s*(\d+(?:\.\d+)?)\s*(?:от|满)\s*[¥￥]?\s*(\d+(?:\.\d+)?)")
FIX_FREE_RE = re.compile(r"[¥￥]\s*(\d+(?:\.\d+)?)\s*(?:без порога|无门槛|free)")


def parse_user(text):
    """«99% 10, 50% 10, 50% 10, 5% 100, ¥5 от 50» → список купонов."""
    out = []
    t = text.replace(",", " ").replace(";", " ")
    for m in re.finditer(r"(\d{1,2})\s*%\s*(?:до)?\s*[¥￥]?\s*(\d+(?:\.\d+)?)", t):
        out.append({"type": "pct", "pct": int(m.group(1)), "cap": float(m.group(2))})
    for m in FIX_RE.finditer(t):
        out.append({"type": "fix", "amount": float(m.group(1)), "min_order": float(m.group(2))})
    for m in FIX_FREE_RE.finditer(t):
        out.append({"type": "fix", "amount": float(m.group(1)), "min_order": 0.0})
    return out


def parse_screen_text(joined):
    """Процентные купоны со страницы (например «99% OFF Скидка до¥10»)."""
    return [{"type": "pct", "pct": int(m.group(1)), "cap": float(m.group(2))} for m in PCT_RE.finditer(joined)]


def saving(price, c):
    if c["type"] == "pct":
        return round(min(price * c["pct"] / 100, c["cap"]), 2)
    return c["amount"] if price >= c["min_order"] and price > c["amount"] else 0.0


def best(price, coupons):
    best_c, best_s = None, 0.0
    for c in coupons:
        s = saving(price, c)
        if s > best_s:
            best_c, best_s = c, s
    return best_c, best_s


def sweet_spot(c):
    """Цена, при которой купон даёт максимум и при этом наибольший % выгоды."""
    if c["type"] == "pct":
        return round(c["cap"] * 100 / c["pct"], 2)
    return c["min_order"] or c["amount"] * 2


def name(c):
    if c["type"] == "pct":
        return f"{c['pct']}% (до ¥{c['cap']:g})"
    return f"¥{c['amount']:g}" + (f" от ¥{c['min_order']:g}" if c["min_order"] else " без порога")


def range_for(c):
    """Диапазон цен, где купон выгоден: от 60% до 130% «идеальной» цены."""
    s = sweet_spot(c)
    if c["type"] == "fix":
        return c["min_order"] or 0, (c["min_order"] or c["amount"] * 4) * 1.5
    return round(s * 0.6, 2), round(s * 1.3, 2)


def dedupe(coupons):
    seen, out = set(), []
    for c in coupons:
        k = tuple(sorted(c.items()))
        if k not in seen:
            seen.add(k)
            out.append(c)
    return out
