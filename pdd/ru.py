"""Всё на русском: словарь частых терминов Pinduoduo + перевод названий через Google Translate (без ключа).

Переводы кэшируются в базе, поэтому одно и то же название переводится один раз.
Если сети нет — показываем словарный перевод, а остальное оставляем как есть.
"""
import json
import logging
import re
import urllib.parse
import urllib.request

log = logging.getLogger("pdd.ru")

_NUM = r"(\d+(?:\.\d+)?)"

# Значки и условия, которые встречаются на карточках
GLOSSARY = {
    "百亿补贴": "субсидия платформы", "政府补贴": "госсубсидия", "国家补贴": "госсубсидия",
    "官方补贴": "субсидия платформы", "无门槛": "без минимальной суммы", "优惠券": "купон", "店铺券": "купон магазина",
    "平台券": "купон платформы", "领券": "взять купон", "券": "купон", "包邮": "бесплатная доставка",
    "秒杀": "флеш-распродажа", "限时": "ограничено по времени", "新人": "для новых покупателей",
    "特价": "спеццена", "先用后付": "оплата после получения", "退货包运费": "бесплатный возврат",
    "极速退款": "быстрый возврат денег", "假一赔十": "за подделку вернут в 10 раз больше",
    "7天无理由": "возврат 7 дней без причины", "七天无理由": "возврат 7 дней без причины",
    "坏了包退": "вернут, если сломается", "品牌": "бренд", "官方": "официальный", "正品": "оригинал",
    "品牌授权": "авторизованный продавец бренда", "黑标": "проверенный бренд", "大牌": "известный бренд",
    "源头工厂": "напрямую с фабрики", "金牌店铺": "золотой магазин", "品质": "качество",
    "官方旗舰店": "официальный флагманский магазин", "旗舰店": "флагманский магазин бренда",
    "专卖店": "фирменный магазин", "专营店": "мультибрендовый магазин", "品牌店": "магазин бренда",
    "直降": "прямое снижение цены", "多件": "скидка за несколько штук",
}


def promo_ru(p):
    """«满20减3» → «−¥3 при заказе от ¥20» и т. п."""
    m = re.fullmatch(r"满" + _NUM + r"减" + _NUM, p)
    if m:
        return f"−¥{m.group(2)} при заказе от ¥{m.group(1)}"
    m = re.fullmatch(r"立减" + _NUM + r"元?", p)
    if m:
        return f"сразу −¥{m.group(1)}"
    m = re.fullmatch(_NUM + r"折", p)
    if m:
        v = float(m.group(1))
        return f"скидка {round(100 - v * 10)}%" if v <= 10 else p
    m = re.fullmatch(r"买(\d+)送(\d+)", p)
    if m:
        return f"купи {m.group(1)}, получи {m.group(2)} в подарок"
    m = re.fullmatch(r"直降" + _NUM, p)
    if m:
        return f"цена снижена на ¥{m.group(1)}"
    return GLOSSARY.get(p, p)


def sold_ru(s):
    from .quality import parse_count
    if not s:
        return ""
    m = re.search(r"(已拼|已售|已抢|好评|评价|回头客|人付款|人已买)", s)
    n = parse_count(s[m.end():]) if m else parse_count(s)
    if not n and m:
        n = parse_count(s[:m.start()][-12:])
    if not n:
        return ""
    num = f"{n:,}".replace(",", " ")
    if "好评" in s or "评价" in s:
        return f"{num} отзывов"
    if "回头客" in s:
        return f"{num} повторных покупателей"
    return f"продано {num} шт."


def shop_type_ru(t):
    return GLOSSARY.get(t, t)


# ---------- машинный перевод ----------
_cache = {}
DB = None  # монитор подставляет базу для кэша переводов


def _gtx(texts):
    q = "\n".join(t.replace("\n", " ") for t in texts)
    url = ("https://translate.googleapis.com/translate_a/single?client=gtx&sl=zh-CN&tl=ru&dt=t&q="
           + urllib.parse.quote(q))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
    out = "".join(seg[0] for seg in data[0] if seg and seg[0])
    lines = out.split("\n")
    return lines if len(lines) == len(texts) else None


def _mymemory(texts):
    out = []
    for t in texts:
        url = ("https://api.mymemory.translated.net/get?langpair=zh-CN|ru&q=" + urllib.parse.quote(t[:450]))
        with urllib.request.urlopen(url, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        out.append((data.get("responseData") or {}).get("translatedText") or t)
    return out


def translate(texts, db=None):
    """Перевести список строк. Возвращает список той же длины (при ошибке — исходные строки)."""
    db = db if db is not None else DB
    res = list(texts)
    todo = []
    for i, t in enumerate(texts):
        if not t or not re.search(r"[\u4e00-\u9fff]", t):
            continue
        if t in GLOSSARY:
            res[i] = GLOSSARY[t]
            continue
        if t in _cache:
            res[i] = _cache[t]
            continue
        if db is not None:
            hit = db.get("tr:" + t)
            if hit:
                _cache[t] = res[i] = hit
                continue
        todo.append(i)
    # пачками по ~1500 символов
    batch, size = [], 0
    for i in todo + [None]:
        if i is not None and size + len(texts[i]) < 1500:
            batch.append(i)
            size += len(texts[i]) + 1
            continue
        if batch:
            try:
                try:
                    tr = _gtx([texts[j] for j in batch])
                    if tr is None:  # строки склеились — переводим по одной
                        tr = [(_gtx([texts[j]]) or [texts[j]])[0] for j in batch]
                except Exception as e:
                    log.info("Google-перевод недоступен (%s), пробую MyMemory", e)
                    tr = _mymemory([texts[j] for j in batch])
                for j, v in zip(batch, tr):
                    v = v.strip() or texts[j]
                    _cache[texts[j]] = res[j] = v
                    if db is not None:
                        db.set("tr:" + texts[j], v)
            except Exception as e:
                log.warning("перевод не удался: %s", e)
                return res
        batch, size = ([i], len(texts[i])) if i is not None else ([], 0)
    return res


def tr1(text, db=None):
    return translate([text], db)[0]


# ---------- перевод всего исходящего текста ----------
KEEP_RE = re.compile(r"\[\[(.+?)\]\]")
CJK_RUN = re.compile(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef【】A-Za-z0-9 .+%×*/\-]+")


# {{текст}} — показать как есть моноширинным (в Telegram нажатие копирует)
COPY_RE = re.compile(r"\{\{(.+?)\}\}")


def russify(text):
    """Перевести все китайские куски сообщения на русский.
    [[中文]] — оставить как есть (показывается в скобках: нужно, чтобы найти кнопку/товар в приложении)."""
    text = COPY_RE.sub(lambda m: "\u27ea" + m.group(1) + "\u27eb", text or "")
    if not re.search(r"[\u4e00-\u9fff]", re.sub("\u27ea.*?\u27eb", "", text)):
        return KEEP_RE.sub(r"(\1)", text)
    kept = []

    def hold(m):
        kept.append(m.group(1))
        return f"\u2060{len(kept) - 1}\u2060"
    t = KEEP_RE.sub(hold, text)
    copies = []

    def hold_copy(m):
        copies.append(m.group(0))
        return f"\u2061{len(copies) - 1}\u2061"
    t = re.sub("\u27ea.*?\u27eb", hold_copy, t)
    segs = list(dict.fromkeys(m.group(0).strip(" .-/") for m in CJK_RUN.finditer(t)
                              if re.search(r"[\u4e00-\u9fff]", m.group(0))))
    mapping = {}
    need = []
    for z in segs:
        if promo_ru(z) != z:  # условия вида 满20减3 — своим словарём
            mapping[z] = promo_ru(z)
        else:
            need.append(z)
    if need:
        mapping.update(zip(need, translate(need)))

    def sub(m):
        raw = m.group(0)
        core = raw.strip(" .-/")
        if core in mapping:
            return raw.replace(core, mapping[core])
        return raw
    t = CJK_RUN.sub(sub, t)
    t = re.sub("\u2061(\\d+)\u2061", lambda m: copies[int(m.group(1))], t)
    return re.sub("\u2060(\\d+)\u2060", lambda m: f"({kept[int(m.group(1))]})", t)


def years_ru(n):
    if n == 0:
        return "меньше года"
    w = "год" if n % 10 == 1 and n % 100 != 11 else "года" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "лет"
    return f"{n} {w}"


def to_zh(words):
    """Русские слова → китайский (Google), с кэшем в базе. Для слов, которых нет в словаре."""
    out = []
    for w in words:
        key = "trzh:" + w
        if DB is not None:
            c = DB.get(key)
            if c:
                out.append(c)
                continue
        try:
            url = ("https://translate.googleapis.com/translate_a/single?client=gtx&sl=ru&tl=zh-CN&dt=t&q="
                   + urllib.parse.quote(w))
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read().decode("utf-8"))
            zh = "".join(seg[0] for seg in data[0] if seg and seg[0]).strip()
        except Exception:
            zh = ""
        if zh and re.search(r"[\u4e00-\u9fff]", zh):
            if DB is not None:
                DB.set(key, zh)
            out.append(zh)
    return out
