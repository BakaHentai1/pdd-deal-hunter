"""Курс юаня к тенге: open.er-api.com (бесплатно, без ключа), кэш на сутки, запасное значение без сети."""
import json
import logging
import time
import urllib.request

log = logging.getLogger("pdd.currency")
FALLBACK_KZT_PER_CNY = 72.0
_rate = {"v": None, "ts": 0}


def kzt_per_cny(db=None, max_age=86400):
    now = time.time()
    if _rate["v"] and now - _rate["ts"] < max_age:
        return _rate["v"]
    if db is not None:
        saved = db.get("kzt_rate")
        if saved and now - saved["ts"] < max_age:
            _rate.update(saved)
            return _rate["v"]
    try:
        with urllib.request.urlopen("https://open.er-api.com/v6/latest/CNY", timeout=10) as r:
            v = float(json.loads(r.read().decode())["rates"]["KZT"])
        _rate.update(v=v, ts=now)
        if db is not None:
            db.set("kzt_rate", {"v": v, "ts": now})
        log.info("курс CNY→KZT: %.2f", v)
        return v
    except Exception as e:
        log.warning("курс не получен (%s), беру запасной", e)
        _rate.update(v=_rate["v"] or FALLBACK_KZT_PER_CNY, ts=now - max_age + 3600)  # повтор через час
        if db is not None and db.get("kzt_rate"):
            return db.get("kzt_rate")["v"]
        return _rate["v"] or FALLBACK_KZT_PER_CNY


def current():
    return _rate["v"] or FALLBACK_KZT_PER_CNY


def kzt(yuan):
    v = round(yuan * current())
    return f"{v:,}".replace(",", " ") + " ₸"
