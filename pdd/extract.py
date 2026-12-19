"""Извлечение товаров, цен, купонов и «опасных» экранов (капча/логин) из дерева UI."""
import hashlib
import re

_NUM = r"(\d+(?:\.\d+)?)"
PRICE_IN_TEXT = re.compile(r"[¥￥]\s*" + _NUM)
JUST_NUM = re.compile(r"^" + _NUM + r"$")
CJK = re.compile(r"[\u4e00-\u9fff]")

# Подписи рядом с ценой и что они означают
PRICE_LABELS = {
    "券后": "coupon",     # цена после купона
    "到手价": "final",
    "到手": "final",
    "秒杀价": "flash",
    "拼单价": "group",
    "补贴价": "subsidy",
    "原价": "original",
    "日常价": "original",
    "划线价": "original",
}
PROMO_RE = re.compile(r"(满\d+(?:\.\d+)?减\d+(?:\.\d+)?|立减\d+(?:\.\d+)?元?|\d+(?:\.\d+)?折|无门槛|"
                      r"优惠券|店铺券|平台券|领券|券|百亿补贴|补贴|秒杀|限时|包邮|直降\d*|新人|特价|"
                      r"第二件\S*|多件\S*|买\d+送\d+)")
SOLD_RE = re.compile(r"(已拼|已售|已抢|本店已拼|好评|评价|回头客|人付款|人已买)")
COUPON_RE = re.compile(r"(满" + _NUM + r"(?:元)?(?:可用)?减" + _NUM + r"|满" + _NUM + r"元?可用|无门槛|"
                       r"\d+(?:\.\d+)?元(?:优惠)?券|店铺券|平台券|优惠券)")
VALID_RE = re.compile(r"(\d{4}[./-]\d{1,2}[./-]\d{1,2}|\d{1,2}[./-]\d{1,2}\s*\d{1,2}:\d{2}|"
                      r"\d+天后过期|今日过期|即将过期|有效期[^，,]*|[\d:]+后结束|仅剩[\d:]+)")

# Признаки капчи / авторизации / проверки безопасности
GUARD_MARKERS = {
    "captcha": ["安全验证", "滑动验证", "拖动滑块", "向右滑动", "请完成验证", "图形验证", "验证码", "点击按顺序"],
    "login": ["手机号登录", "微信登录", "登录后", "请先登录", "立即登录", "一键登录", "其他登录方式"],
    "security": ["账号存在风险", "异常", "风险提示", "身份验证", "人脸验证"],
}


def guard_check(nodes):
    """Вернуть (тип, маркер), если на экране капча/логин/проверка, иначе None."""
    texts = [n.label for n in nodes if n.label]
    joined = "\n".join(texts)
    for kind, markers in GUARD_MARKERS.items():
        for m in markers:
            if m in joined:
                # «异常» слишком общее — считаем только если коротких текстов мало (модальное окно)
                if m == "异常" and len(texts) > 40:
                    continue
                return kind, m
    return None


def _prices(texts):
    """Пройти по подписям карточки, вернуть список (значение, метка)."""
    res = []
    label = None
    i = 0
    while i < len(texts):
        t = texts[i]
        for k, v in PRICE_LABELS.items():
            if k in t:
                label = v
        m = PRICE_IN_TEXT.search(t)
        if m:
            res.append((float(m.group(1)), label))
            label = None
        elif t in ("¥", "￥") and i + 1 < len(texts):
            nxt = texts[i + 1]
            n = JUST_NUM.match(nxt.replace(",", ""))
            if n:
                val = n.group(1)
                # цена может быть разбита: «6» «.01»
                if i + 2 < len(texts) and re.match(r"^\.\d+$", texts[i + 2]):
                    val += texts[i + 2]
                    i += 1
                res.append((float(val), label))
                label = None
                i += 1
        i += 1
    return res


# Значки на карточках, которые не являются названием товара
BADGES = {"先用后付", "政府补贴", "百亿补贴", "极速退款", "退货包运费", "官方补贴", "品牌特卖", "限时秒杀",
          "9块9特卖", "新人专享", "今日特价", "官方旗舰店", "品牌旗舰店", "国家补贴", "以旧换新", "假一赔十"}
JUNK = re.compile(r"^\s*\d+x\d+(%3[EeCc]|>)?\s*|%3[EeCc]")


def clean(t):
    return JUNK.sub("", t).strip()


def _title(texts):
    best = ""
    for t in texts:
        t = clean(t)
        if PRICE_IN_TEXT.search(t) or SOLD_RE.search(t) or t in PRICE_LABELS or t in BADGES:
            continue
        if len(CJK.findall(t)) < 6:
            continue
        if PROMO_RE.fullmatch(t):
            continue
        if len(t) > len(best):
            best = t
    return best


BRAND_RE = re.compile(r"^\s*[【\[]([^】\]]{1,20})[】\]]")
SHOP_RE = re.compile(r"(\S{1,15}?)(?:官方旗舰店|旗舰店|专卖店|官方店|专营店)")


def brand_of(title, texts=()):
    """Бренд: 【小米】 в начале названия или «XXX旗舰店» на карточке."""
    m = BRAND_RE.match(title)
    if m:
        return m.group(1).strip()
    for t in texts:
        m = SHOP_RE.search(t)
        if m:
            return m.group(1)
    return ""


def product_key(title):
    return hashlib.sha1(title.encode("utf-8")).hexdigest()[:12]


def _is_card(texts):
    return 2 <= len(texts) <= 30 and bool(_prices(texts)) and bool(_title(texts))


def extract_products(nodes, section=""):
    """Найти карточки товаров: минимальные поддеревья, где есть и название, и цена."""
    cards = []
    for n in nodes:
        if n.area == 0:
            continue
        t = n.texts()
        if not _is_card(t):
            continue
        # минимальность: если у ребёнка тоже карточка — берём ребёнка (он попадётся сам)
        if any(_is_card(c.texts()) for c in n.children):
            continue
        cards.append((n, t))

    out, seen = [], set()
    for n, t in cards:
        title = _title(t)
        prices = _prices(t)
        values = [v for v, _ in prices]
        lab = {}
        for v, l in prices:
            if l and l not in lab:
                lab[l] = v
        original = lab.get("original")
        if original is None and len(values) >= 2 and max(values) > min(values):
            original = max(values)
        current = lab.get("final") or lab.get("coupon") or lab.get("flash") or lab.get("subsidy") \
            or lab.get("group") or min(values)
        list_price = next((v for v, l in prices if l is None), None)
        promos = sorted({m.group(0) for x in t for m in PROMO_RE.finditer(x)})
        sold = next((x for x in t if SOLD_RE.search(x)), "")
        key = product_key(title)
        if key in seen:
            continue
        seen.add(key)
        discount = round((1 - current / original) * 100) if original and original > current else 0
        out.append({
            "key": key,
            "title": title,
            "section": section,
            "price": list_price if list_price is not None else current,
            "final_price": current,
            "coupon_price": lab.get("coupon"),
            "original_price": original,
            "discount_percent": discount,
            "promos": promos,
            "sold": sold,
            "brand": brand_of(title, t),
            "tap": n.center,
            "texts": t,
        })
    return out


def extract_coupons(nodes, section=""):
    """Найти карточки купонов (экраны «мои купоны», «领券中心», купоны магазина)."""
    def single_coupon(n):
        if n is None or n.area == 0:
            return False
        t = n.texts()
        if not (1 <= len(t) <= 12):
            return False
        j = " ".join(t)
        return bool(COUPON_RE.search(j)) and len(re.findall(r"满\d|无门槛", j)) <= 1

    out, seen = [], set()
    for n in nodes:
        # берём самый крупный блок, который ещё описывает ровно один купон
        if not single_coupon(n) or single_coupon(n.parent):
            continue
        t = [clean(x) for x in n.texts()]
        joined = " ".join(x for x in t if x)
        amount = None
        joined_a = re.sub(r"券后价?\s*[¥￥]?\s*\d+(?:\.\d+)?", "", joined)
        m = re.search(r"减" + _NUM, joined_a) or re.search(r"[¥￥]\s*" + _NUM, joined_a) \
            or re.search(_NUM + r"元", joined_a)
        if m:
            amount = float(m.group(1))
        if amount is None:  # заголовки/вкладки экрана купонов, не сам купон
            continue
        thr = re.search(r"满" + _NUM, joined)
        threshold = 0.0 if "无门槛" in joined else (float(thr.group(1)) if thr else None)
        valid = VALID_RE.search(joined)
        scope = "shop" if ("店铺" in joined or "店" in joined) else ("platform" if "平台" in joined or "全场" in joined else "")
        key = hashlib.sha1(joined.encode("utf-8")).hexdigest()[:12]
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "key": key,
            "section": section,
            "amount": amount,
            "min_order": threshold,
            "valid": valid.group(0) if valid else "",
            "scope": scope,
            "text": joined[:300],
        })
    return out
