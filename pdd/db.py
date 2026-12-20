"""SQLite: товары, история цен, купоны, список наблюдения, отправленные уведомления, журнал."""
import json
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    key TEXT PRIMARY KEY, title TEXT, section TEXT,
    first_seen REAL, last_seen REAL,
    last_price REAL, min_price REAL, max_price REAL,
    original_price REAL, coupon_price REAL, promos TEXT, sold TEXT
);
CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, ts REAL,
    price REAL, final_price REAL, original_price REAL, coupon_price REAL, promos TEXT, section TEXT
);
CREATE INDEX IF NOT EXISTS ph_key ON price_history(key, ts);
CREATE TABLE IF NOT EXISTS coupons (
    key TEXT PRIMARY KEY, section TEXT, amount REAL, min_order REAL, valid TEXT, scope TEXT,
    text TEXT, first_seen REAL, last_seen REAL
);
CREATE TABLE IF NOT EXISTS watchlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT, keyword TEXT UNIQUE, max_price REAL, added REAL
);
CREATE TABLE IF NOT EXISTS notified (
    nkey TEXT PRIMARY KEY, value REAL, ts REAL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, started REAL, finished REAL, status TEXT,
    products INTEGER, coupons INTEGER, note TEXT
);
CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT);
"""


class DB:
    def __init__(self, data_dir):
        self.path = os.path.join(data_dir, "pdd.sqlite")
        self.con = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)
        cols = {r["name"] for r in self.con.execute("PRAGMA table_info(products)")}
        for col, typ in (("brand", "TEXT DEFAULT ''"), ("quality", "INTEGER"), ("shop", "TEXT DEFAULT ''"),
                         ("shop_type", "TEXT DEFAULT ''"), ("detail_ts", "REAL"), ("quality_note", "TEXT DEFAULT ''"),
                         ("goods_id", "TEXT DEFAULT ''")):
            if col not in cols:
                self.con.execute(f"ALTER TABLE products ADD COLUMN {col} {typ}")
        self.con.execute("""CREATE TABLE IF NOT EXISTS shops (
            name TEXT PRIMARY KEY, shop_type TEXT, score INTEGER, sold_n INTEGER, followers_n INTEGER,
            good_rate REAL, higher INTEGER, lower INTEGER, badges TEXT, products INTEGER DEFAULT 0, checked REAL)""")
        self.con.commit()

    # ---------- товары ----------
    def upsert_product(self, p):
        """Сохранить наблюдение. Возвращает предыдущую запись (или None)."""
        now = time.time()
        prev = self.con.execute("SELECT * FROM products WHERE key=?", (p["key"],)).fetchone()
        fp = p["final_price"]
        promos = json.dumps(p["promos"], ensure_ascii=False)
        if prev:
            self.con.execute(
                "UPDATE products SET last_seen=?, last_price=?, min_price=MIN(min_price, ?), "
                "max_price=MAX(max_price, ?), original_price=COALESCE(?, original_price), coupon_price=?, "
                "promos=?, sold=?, section=?, brand=COALESCE(NULLIF(?, ''), brand) WHERE key=?",
                (now, fp, fp, fp, p["original_price"], p["coupon_price"], promos, p["sold"], p["section"],
                 p.get("brand", ""), p["key"]))
        else:
            self.con.execute(
                "INSERT INTO products(key, title, section, first_seen, last_seen, last_price, min_price, max_price, "
                "original_price, coupon_price, promos, sold, brand) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (p["key"], p["title"], p["section"], now, now, fp, fp, fp,
                 p["original_price"], p["coupon_price"], promos, p["sold"], p.get("brand", "")))
        last = self.con.execute("SELECT final_price FROM price_history WHERE key=? ORDER BY ts DESC LIMIT 1",
                                (p["key"],)).fetchone()
        if not last or last["final_price"] != fp:
            self.con.execute(
                "INSERT INTO price_history(key, ts, price, final_price, original_price, coupon_price, promos, section) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (p["key"], now, p["price"], fp, p["original_price"], p["coupon_price"], promos, p["section"]))
        self.con.commit()
        return dict(prev) if prev else None

    def history(self, key, limit=30):
        return [dict(r) for r in self.con.execute(
            "SELECT * FROM price_history WHERE key=? ORDER BY ts DESC LIMIT ?", (key, limit))]

    def find_products(self, word, limit=20):
        return [dict(r) for r in self.con.execute(
            "SELECT * FROM products WHERE title LIKE ? ORDER BY last_seen DESC LIMIT ?", (f"%{word}%", limit))]

    def set_goods_id(self, key, gid):
        self.con.execute("UPDATE products SET goods_id=? WHERE key=?", (gid, key))
        self.con.commit()

    def set_quality(self, key, quality, shop="", shop_type="", note="", detail=False, goods_id=""):
        if detail:
            self.con.execute("UPDATE products SET quality=?, shop=?, shop_type=?, quality_note=?, detail_ts=?, "
                             "goods_id=COALESCE(NULLIF(?, ''), goods_id) WHERE key=?",
                             (quality, shop, shop_type, note, time.time(), goods_id, key))
        else:
            self.con.execute("UPDATE products SET quality=? WHERE key=? AND detail_ts IS NULL", (quality, key))
        self.con.commit()

    def product(self, key):
        r = self.con.execute("SELECT * FROM products WHERE key=?", (key,)).fetchone()
        return dict(r) if r else None

    def upsert_shop(self, d, score):
        if not d.get("shop"):
            return
        self.con.execute(
            "INSERT INTO shops(name, shop_type, score, sold_n, followers_n, good_rate, higher, lower, badges, products, checked) "
            "VALUES (?,?,?,?,?,?,?,?,?,1,?) ON CONFLICT(name) DO UPDATE SET shop_type=excluded.shop_type, "
            "score=excluded.score, sold_n=MAX(sold_n, excluded.sold_n), followers_n=MAX(followers_n, excluded.followers_n), "
            "good_rate=COALESCE(excluded.good_rate, good_rate), higher=excluded.higher, lower=excluded.lower, "
            "badges=excluded.badges, products=products+1, checked=excluded.checked",
            (d["shop"], d["shop_type"], score, d["shop_sold_n"], d["followers_n"], d["good_rate"], d["higher"],
             d["lower"], json.dumps(d["badges"], ensure_ascii=False), time.time()))
        self.con.commit()

    def shops(self, limit=20, worst=False):
        order = "ASC" if worst else "DESC"
        return [dict(r) for r in self.con.execute(f"SELECT * FROM shops ORDER BY score {order} LIMIT ?", (limit,))]

    def recent(self, days=7, limit=1000):
        rows = [dict(r) for r in self.con.execute(
            "SELECT * FROM products WHERE last_seen > ? ORDER BY last_seen DESC LIMIT ?",
            (time.time() - days * 86400, limit))]
        for r in rows:
            r["final_price"] = r["last_price"]
        return rows

    def by_brand(self, word, limit=20):
        return [dict(r) for r in self.con.execute(
            "SELECT * FROM products WHERE brand LIKE ? OR title LIKE ? ORDER BY last_price ASC LIMIT ?",
            (f"%{word}%", f"%{word}%", limit))]

    def brands(self, limit=30):
        return [dict(r) for r in self.con.execute(
            "SELECT brand, COUNT(*) n, MIN(last_price) mn FROM products WHERE brand != '' "
            "GROUP BY brand ORDER BY n DESC LIMIT ?", (limit,))]

    def best_deals(self, limit=15, since_hours=48, min_quality=0):
        return [dict(r) for r in self.con.execute(
            "SELECT *, CASE WHEN original_price>0 THEN 100.0*(1-last_price/original_price) ELSE 0 END AS disc "
            "FROM products WHERE last_seen > ? AND COALESCE(quality, 0) >= ? "
            "ORDER BY (COALESCE(quality,0) + 1.5*disc + CASE WHEN coupon_price IS NOT NULL THEN 10 ELSE 0 END) DESC "
            "LIMIT ?", (time.time() - since_hours * 3600, min_quality, limit))]

    def junk_count(self, min_quality, since_hours=48):
        return self.con.execute("SELECT COUNT(*) FROM products WHERE last_seen > ? AND COALESCE(quality,0) < ?",
                                (time.time() - since_hours * 3600, min_quality)).fetchone()[0]

    # ---------- купоны ----------
    def upsert_coupon(self, c):
        now = time.time()
        prev = self.con.execute("SELECT key FROM coupons WHERE key=?", (c["key"],)).fetchone()
        if prev:
            self.con.execute("UPDATE coupons SET last_seen=? WHERE key=?", (now, c["key"]))
        else:
            self.con.execute("INSERT INTO coupons VALUES (?,?,?,?,?,?,?,?,?)",
                             (c["key"], c["section"], c["amount"], c["min_order"], c["valid"], c["scope"],
                              c["text"], now, now))
        self.con.commit()
        return prev is None

    def coupons(self, since_hours=72, limit=30):
        return [dict(r) for r in self.con.execute(
            "SELECT * FROM coupons WHERE last_seen > ? ORDER BY amount DESC LIMIT ?",
            (time.time() - since_hours * 3600, limit))]

    # ---------- наблюдение ----------
    def watch_add(self, keyword, max_price=None):
        self.con.execute("INSERT OR REPLACE INTO watchlist(keyword, max_price, added) VALUES (?,?,?)",
                         (keyword, max_price, time.time()))
        self.con.commit()

    def watch_remove(self, keyword):
        self.con.execute("DELETE FROM watchlist WHERE keyword=?", (keyword,))
        self.con.commit()

    def watchlist(self):
        return [dict(r) for r in self.con.execute("SELECT * FROM watchlist ORDER BY id")]

    # ---------- антидубли ----------
    def should_notify(self, nkey, value):
        """True, если по этому ключу ещё не уведомляли или новое значение лучше (ниже) прежнего."""
        r = self.con.execute("SELECT value FROM notified WHERE nkey=?", (nkey,)).fetchone()
        if r is not None and (value is None or r["value"] is None or value >= r["value"]):
            return False
        self.con.execute("INSERT OR REPLACE INTO notified VALUES (?,?,?)", (nkey, value, time.time()))
        self.con.commit()
        return True

    # ---------- прогоны и состояние ----------
    def run_start(self):
        cur = self.con.execute("INSERT INTO runs(started, status) VALUES (?, 'running')", (time.time(),))
        self.con.commit()
        return cur.lastrowid

    def run_finish(self, rid, status, products=0, coupons=0, note=""):
        self.con.execute("UPDATE runs SET finished=?, status=?, products=?, coupons=?, note=? WHERE id=?",
                         (time.time(), status, products, coupons, note, rid))
        self.con.commit()

    def last_runs(self, n=5):
        return [dict(r) for r in self.con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (n,))]

    def get(self, k, default=None):
        r = self.con.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else default

    def set(self, k, v):
        self.con.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (k, json.dumps(v, ensure_ascii=False)))
        self.con.commit()
