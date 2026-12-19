"""Обход разделов, анализ, уведомления, планировщик и управление через Telegram."""
import json
import logging
import os
import urllib.parse
import random
import threading
import time
from datetime import datetime

from . import config as config_mod
from . import extract, ui
from .db import DB
from .device import Device, DeviceError
from .telegram import Telegram

log = logging.getLogger("pdd.monitor")


class NeedUser(Exception):
    """Капча / логин / проверка безопасности — нужна помощь человека."""


def fmt_price(v):
    return "—" if v is None else (f"¥{v:.2f}".rstrip("0").rstrip("."))


def fmt_product(p, head=""):
    lines = [head + p["title"]] if head else [p["title"]]
    pr = f"Итог: {fmt_price(p['final_price'])}"
    if p.get("original_price"):
        pr += f"  (было {fmt_price(p['original_price'])}, −{p.get('discount_percent', 0)}%)"
    lines.append(pr)
    if p.get("coupon_price"):
        lines.append(f"Цена после купона (券后): {fmt_price(p['coupon_price'])}")
    if p.get("promos"):
        lines.append("Условия: " + ", ".join(p["promos"]))
    if p.get("brand"):
        lines.append(f"Бренд: {p['brand']}")
    if p.get("sold"):
        lines.append(p["sold"])
    lines.append(f"Где: {p.get('section', '')} — найти по названию")
    return "\n".join(lines)


class Scanner:
    def __init__(self, cfg, db, tg):
        self.cfg, self.db, self.tg = cfg, db, tg
        self.dev = Device(cfg)

    # ---------- навигация ----------
    def snapshot(self):
        _, nodes = self.dev.dump()
        g = extract.guard_check(nodes)
        if g:
            self.dev.screenshot()
            raise NeedUser(f"{g[0]}: «{g[1]}»")
        if not self.dev.check_screen_safety(nodes):
            _, nodes = self.dev.dump()
        return nodes

    def go_home(self):
        self.dev.ensure_app()
        for _ in range(4):
            nodes = self.snapshot()
            if ui.find_text(nodes, "首页", exact=True) and ui.find_text(nodes, "限时秒杀"):
                home = ui.find_text(nodes, "首页", exact=True)
                self.dev.tap(*home.center)
                return self.snapshot()
            self.dev.back()
            if not self.dev.in_app():
                self.dev.launch()
        nodes = self.snapshot()
        home = ui.find_text(nodes, "首页", exact=True)
        if home:
            self.dev.tap(*home.center)
            return self.snapshot()
        return nodes

    def open_path(self, path):
        nodes = self.go_home()
        for i, step in enumerate(path):
            if not self.dev.tap_text(step, nodes):
                if i == 0:
                    # главная могла быть прокручена — вернуться наверх и поискать ещё раз
                    self.dev.scroll("up", 0.6)
                    self.dev.scroll("up", 0.6)
                    nodes = self.snapshot()
                    if self.dev.tap_text(step, nodes):
                        time.sleep(1.5)
                        nodes = self.snapshot()
                        continue
                raise DeviceError(f"кнопка «{step}» не найдена")
            time.sleep(1.5)
            nodes = self.snapshot()
        return nodes

    # ---------- один раздел ----------
    def scan_section(self, sec):
        nodes = self.open_path(sec.get("path", []))
        products, coupons = [], []
        for page in range(sec.get("pages", 2)):
            if sec.get("kind") == "coupons":
                coupons += extract.extract_coupons(nodes, sec["title"])
            else:
                products += extract.extract_products(nodes, sec["title"])
            if page + 1 < sec.get("pages", 2):
                self.dev.scroll()
                nodes = self.snapshot()
        log.info("Раздел %s: товаров %d, купонов %d", sec["name"], len(products), len(coupons))
        return products, coupons

    # ---------- полный обход ----------
    def run_once(self, only=None):
        rid = self.db.run_start()
        total_p = total_c = 0
        errors = []
        try:
            self.preflight()
            for sec in self.cfg["sections"]:
                if only and sec["name"] != only:
                    continue
                try:
                    products, coupons = self.scan_section(sec)
                except NeedUser:
                    raise
                except DeviceError as e:
                    log.error("раздел %s: %s", sec["name"], e)
                    errors.append(f"{sec['name']}: {e}")
                    self.recover()
                    continue
                except Exception as e:
                    log.exception("ошибка в разделе %s", sec["name"])
                    errors.append(f"{sec['name']}: {e}")
                    self.recover()
                    continue
                total_p += len(products)
                total_c += len(coupons)
                self.process(products, coupons)
                self.dev.pause(2, 5)
            if not only and self.cfg.get("watch_search", True):
                for w in self.db.watchlist():
                    try:
                        products = self.search(w["keyword"])
                        total_p += len(products)
                        self.process(products, [])
                    except NeedUser:
                        raise
                    except Exception as e:
                        log.error("поиск «%s»: %s", w["keyword"], e)
                        errors.append(f"поиск {w['keyword']}: {e}")
                        self.recover()
                    self.dev.pause(2, 5)
            status = "ok" if not errors else "partial"
            self.db.run_finish(rid, status, total_p, total_c, "; ".join(errors))
            return status, total_p, total_c, errors
        except NeedUser as e:
            self.db.run_finish(rid, "need_user", total_p, total_c, str(e))
            raise
        except Exception as e:
            self.db.run_finish(rid, "error", total_p, total_c, str(e))
            raise
        finally:
            try:
                self.dev.anim_restore()
            except Exception:
                log.exception("не удалось вернуть анимации")

    def search(self, keyword, pages=2):
        """Поиск товара в приложении через ссылку pinduoduo:// (русский/китайский текст без клавиатуры)."""
        self.dev.ensure_app()
        q = urllib.parse.quote(keyword)
        self.dev.sh(f"am start -a android.intent.action.VIEW -p {self.cfg['package']} "
                    f"-d 'pinduoduo://com.xunmeng.pinduoduo/search_result.html?search_key={q}'")
        time.sleep(4)
        nodes = self.snapshot()
        products = []
        for page in range(pages):
            products += extract.extract_products(nodes, f"Поиск: {keyword}")
            if page + 1 < pages:
                self.dev.scroll()
                nodes = self.snapshot()
        log.info("Поиск «%s»: товаров %d", keyword, len(products))
        self.dev.back()
        return products

    def preflight(self):
        lvl, charging = self.dev.battery()
        if 0 <= lvl < self.cfg["min_battery"] and not charging:
            raise DeviceError(f"батарея {lvl}% — пропускаю обход")
        self.dev.wake()
        if self.dev.is_locked():
            raise NeedUser("телефон заблокирован — разблокируй экран")

    def recover(self):
        try:
            self.dev.back(3)
            if not self.dev.in_app():
                self.dev.launch()
        except Exception:
            log.exception("recover")

    # ---------- анализ и уведомления ----------
    def process(self, products, coupons):
        cfg = self.cfg
        watch = self.db.watchlist()
        for p in products:
            prev = self.db.upsert_product(p)
            fp = p["final_price"]
            # 1) снижение цены относительно прошлого наблюдения
            if prev and prev["last_price"] and fp < prev["last_price"] * (1 - cfg["price_drop_percent"] / 100):
                if self.db.should_notify("drop:" + p["key"], fp):
                    self.tg.send(fmt_product(p, f"📉 Цена снизилась: {fmt_price(prev['last_price'])} → {fmt_price(fp)}\n"))
            # 2) крупная скидка
            orig = p["original_price"] or (prev and prev["max_price"])
            if orig and orig > fp and (1 - fp / orig) * 100 >= cfg["big_discount_percent"]:
                if not p["original_price"]:
                    p["original_price"] = orig
                    p["discount_percent"] = round((1 - fp / orig) * 100)
                if self.db.should_notify("big:" + p["key"], fp):
                    self.tg.send(fmt_product(p, f"🔥 Скидка {round((1 - fp / orig) * 100)}%\n"))
            # 3) комбинации (купон + акция)
            if cfg["notify_combos"] and p["coupon_price"] and len(p["promos"]) >= 2:
                if self.db.should_notify("combo:" + p["key"], fp):
                    self.tg.send(fmt_product(p, "🧩 Комбинация скидок\n"))
            # 4) список наблюдения
            for w in watch:
                if w["keyword"] in p["title"] and (w["max_price"] is None or fp <= w["max_price"]):
                    if self.db.should_notify(f"watch:{w['keyword']}:{p['key']}", fp):
                        lim = f" (порог {fmt_price(w['max_price'])})" if w["max_price"] else ""
                        self.tg.send(fmt_product(p, f"👀 «{w['keyword']}»{lim}\n"))
        for c in coupons:
            new = self.db.upsert_coupon(c)
            if new and cfg["notify_new_coupons"]:
                thr = "без порога" if c["min_order"] == 0 else (f"от {fmt_price(c['min_order'])}" if c["min_order"] else "")
                self.tg.send(f"🎟 Новый купон: {fmt_price(c['amount'])} {thr}\n{c['valid']}\n{c['text'][:200]}")


class Monitor:
    """Планировщик + Telegram-панель. Запуск: python main.py run"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.db = DB(cfg["data_dir"])
        self.tg = Telegram(cfg["tg_token"], cfg["tg_chat_id"])
        self.scanner = Scanner(cfg, self.db, self.tg)
        self.stop_file = os.path.join(cfg["data_dir"], "STOP")
        self.wake = threading.Event()
        self.lock = threading.Lock()
        self.fail_streak = 0

    # ---------- состояние ----------
    @property
    def paused(self):
        return self.db.get("paused", False)

    def set_paused(self, v, reason=""):
        self.db.set("paused", v)
        self.db.set("pause_reason", reason)

    def stopped(self):
        return os.path.exists(self.stop_file)

    def in_quiet_hours(self):
        q = self.cfg.get("quiet_hours") or []
        if len(q) != 2:
            return False
        h = datetime.now().hour
        a, b = q
        return (a <= h < b) if a < b else (h >= a or h < b)

    # ---------- цикл ----------
    def scan(self, only=None):
        with self.lock:
            try:
                st, np_, nc, errs = self.scanner.run_once(only)
                self.fail_streak = 0
                msg = f"Обход завершён: товаров {np_}, купонов {nc}" + (f"\nОшибки: {'; '.join(errs)}" if errs else "")
                log.info(msg)
                return msg
            except NeedUser as e:
                self.set_paused(True, str(e))
                self.tg.send(f"⛔ Нужна твоя помощь: {e}\nОткрой телефон, реши вопрос вручную, потом пришли /resume")
                return f"пауза: {e}"
            except Exception as e:
                self.fail_streak += 1
                log.exception("обход упал")
                if self.fail_streak in (3, 10):
                    self.tg.send(f"⚠️ Обход падает {self.fail_streak} раз подряд: {e}")
                return f"ошибка: {e}"

    def next_delay(self):
        base = float(self.db.get("interval_minutes", self.cfg["interval_minutes"]))
        jit = float(self.cfg["interval_jitter_minutes"])
        # после ошибок — увеличиваем паузу (но не больше 4 часов)
        k = min(2 ** self.fail_streak, 4) if self.fail_streak else 1
        return max(5, min(base * k + random.uniform(-jit, jit), 240)) * 60

    def loop(self):
        if os.path.exists(self.stop_file):
            os.remove(self.stop_file)
        # При перезапуске НЕ обходим сразу: ждём запланированное время (или /scan в Telegram)
        due = self.db.get("next_run")
        if not due or due < time.time():
            due = time.time() + self.next_delay()
            self.db.set("next_run", due)
        log.info("следующий обход в %s", datetime.fromtimestamp(due).strftime("%H:%M"))
        if self.tg.enabled:
            threading.Thread(target=self.bot_loop, daemon=True).start()
            nr = self.db.get("next_run")
            when = f" Следующий обход в {datetime.fromtimestamp(nr):%H:%M}." if nr and nr > time.time() else ""
            self.tg.send("▶️ Мониторинг Pinduoduo запущен." + when + " /scan — обойти сейчас, /help — команды")
        while not self.stopped():
            while time.time() < due and not self.stopped():
                self.wake.wait(timeout=10)
                if self.wake.is_set():
                    self.wake.clear()
                    due = self.db.get("next_run", due)  # могли поменять интервал
            if self.stopped():
                break
            if self.paused:
                log.info("на паузе: %s", self.db.get("pause_reason"))
                due = time.time() + 300
                continue
            if self.in_quiet_hours():
                log.info("тихие часы — пропуск")
            else:
                log.info(self.scan())
            due = time.time() + self.next_delay()
            self.db.set("next_run", due)
        self.tg.send("⏹ Мониторинг остановлен")

    # ---------- Telegram-панель ----------
    def bot_loop(self):
        self.tg.keyboard = json.dumps({"keyboard": [[b for b in row] for row in KEYBOARD],
                                       "resize_keyboard": True}, ensure_ascii=False)
        while not self.stopped():
            for chat, text in self.tg.updates():
                if not self.tg.chat_id:
                    # первый, кто написал /start, становится владельцем
                    self.tg.chat_id = chat
                    config_mod.save_value("tg_chat_id", chat)
                if chat != self.tg.chat_id:
                    continue
                try:
                    self.tg.send(self.command(text) or "ок", chat)
                except Exception as e:
                    self.tg.send(f"ошибка: {e}", chat)

    def command(self, text):
        text = BUTTONS.get(text.strip(), text)
        parts = text.split()
        if not parts:
            return HELP
        cmd = parts[0].lower().split("@")[0]
        args = parts[1:]
        if cmd in ("/start", "/help"):
            return HELP
        if cmd == "/status":
            return self.status_text()
        if cmd == "/scan":
            def manual():
                self.tg.send(self.scan(args[0] if args else None))
                self.db.set("next_run", time.time() + self.next_delay())
                self.wake.set()
            threading.Thread(target=manual, daemon=True).start()
            return "🔍 Запускаю обход…"
        if cmd in ("/pause", "/off"):
            self.set_paused(True, "вручную")
            return "⏸ Пауза"
        if cmd in ("/resume", "/on"):
            self.set_paused(False)
            self.wake.set()
            return "▶️ Продолжаю"
        if cmd in ("/stop", "/shutdown"):
            open(self.stop_file, "w").close()
            self.wake.set()
            return "Выключаю программу. Снова запустить: ./start.sh в Termux. (Просто паузу даёт /off)"
        if cmd == "/brand":
            if not args:
                rows = self.db.brands()
                return ("Бренды в базе:\n" + "\n".join(f"• {r['brand']} — {r['n']} шт, от {fmt_price(r['mn'])}" for r in rows)
                        if rows else "Брендов пока нет") + \
                    "\n\n/brand имя — товары бренда\n/watch имя [цена] — искать бренд в приложении при каждом обходе"
            word = " ".join(args)
            rows = self.db.by_brand(word)
            out = "\n\n".join(f"{r['title'][:60]}\n{fmt_price(r['last_price'])} (мин {fmt_price(r['min_price'])})"
                               for r in rows) or "в базе пока нет"
            return out + f"\n\nЧтобы искать «{word}» в приложении при каждом обходе: /watch {word} [макс_цена]"
        if cmd == "/find":
            rows = self.db.find_products(" ".join(args), 10)
            return "\n\n".join(f"{r['title'][:60]}\n{fmt_price(r['last_price'])} (мин {fmt_price(r['min_price'])}) — {r['section']}"
                                for r in rows) or "в базе не нашёл"
        if cmd == "/interval":
            if not args:
                return f"Интервал: {self.db.get('interval_minutes', self.cfg['interval_minutes'])} мин"
            self.db.set("interval_minutes", max(10, int(args[0])))
            self.db.set("next_run", time.time() + max(10, int(args[0])) * 60)
            self.wake.set()
            return f"Интервал: {max(10, int(args[0]))} мин"
        if cmd == "/deals":
            rows = self.db.best_deals()
            return "\n\n".join(f"{r['title'][:40]}\n{fmt_price(r['last_price'])}"
                               + (f" (было {fmt_price(r['original_price'])}, −{round(r['disc'])}%)" if r['disc'] > 0 else "")
                               for r in rows) or "пока пусто"
        if cmd == "/coupons":
            rows = self.db.coupons()
            return "\n\n".join(f"{fmt_price(r['amount'])} от {fmt_price(r['min_order'])} {r['valid']}\n{r['text'][:80]}"
                               for r in rows) or "купонов пока нет"
        if cmd == "/watch":
            if not args:
                rows = self.db.watchlist()
                return ("\n".join(f"• {r['keyword']} ≤ {fmt_price(r['max_price'])}" for r in rows) or "список пуст") + \
                    "\n\nДобавить: /watch название [макс_цена], напр. /watch 吸尘器 300\n" \
                    "Китайское слово можно скопировать из /deals или из приложения."
            price = None
            if len(args) > 1:
                try:
                    price = float(args[-1])
                    args = args[:-1]
                except ValueError:
                    pass
            self.db.watch_add(" ".join(args), price)
            return f"Слежу за «{' '.join(args)}»" + (f" ≤ ¥{price}" if price else "")
        if cmd == "/unwatch":
            self.db.watch_remove(" ".join(args))
            return "Убрал"
        if cmd == "/history":
            rows = self.db.find_products(" ".join(args), 3)
            if not rows:
                return "не нашёл"
            out = []
            for r in rows:
                h = self.db.history(r["key"], 10)
                out.append(r["title"][:50] + "\n" + "\n".join(
                    f"{datetime.fromtimestamp(x['ts']):%d.%m %H:%M}  {fmt_price(x['final_price'])}" for x in h))
            return "\n\n".join(out)
        return "Не понял. /help"

    def status_text(self):
        runs = self.db.last_runs(3)
        nr = self.db.get("next_run")
        s = [("⏸ Пауза: " + str(self.db.get("pause_reason"))) if self.paused else "▶️ Работает",
             f"Интервал: {self.db.get('interval_minutes', self.cfg['interval_minutes'])} мин"]
        if nr:
            s.append(f"Следующий обход: {datetime.fromtimestamp(nr):%H:%M}")
        try:
            h = self.scanner.dev.health()
            s.append(f"Телефон: батарея {h['battery']}%{' ⚡' if h['charging'] else ''}, "
                     f"экран {'вкл' if h['screen_on'] else 'выкл'}{', заблокирован' if h['locked'] else ''}")
        except Exception as e:
            s.append(f"Телефон: нет связи ({e})")
        for r in runs:
            s.append(f"{datetime.fromtimestamp(r['started']):%d.%m %H:%M} {r['status']} "
                     f"т:{r['products'] or 0} к:{r['coupons'] or 0} {r['note'] or ''}"[:150])
        return "\n".join(s)


HELP = """Панель управления Pinduoduo-ботом

Кнопки внизу или команды:
/status — состояние, телефон, последние обходы
/scan — обойти сейчас (/scan flash — один раздел)
/on — включить мониторинг, /off — пауза
/deals — лучшие находки
/coupons — купоны
/watch слово [цена] — следить за товаром (без аргументов — список)
/unwatch слово — перестать следить
/find слово — найти товар в базе
/brand [имя] — бренды/производители и их товары
/history слово — история цен
/interval N — обход раз в N минут (мин. 10)
/shutdown — выключить программу

Бот ничего не покупает и не оплачивает."""

KEYBOARD = [["📊 Статус", "🔍 Обойти сейчас"], ["🔥 Скидки", "🎟 Купоны"],
            ["👀 Наблюдение", "🏷 Бренды"], ["▶️ Вкл", "⏸ Пауза"], ["❓ Помощь"]]
BUTTONS = {"📊 Статус": "/status", "🔍 Обойти сейчас": "/scan", "🔥 Скидки": "/deals", "🎟 Купоны": "/coupons",
           "👀 Наблюдение": "/watch", "🏷 Бренды": "/brand", "❓ Помощь": "/help", "▶️ Вкл": "/on", "⏸ Пауза": "/off"}
