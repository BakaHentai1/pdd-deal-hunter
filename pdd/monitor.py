"""Обход разделов, анализ, уведомления, планировщик и управление через Telegram."""
import json
import logging
import re
import os
import urllib.parse
import random
import threading
import time
from datetime import datetime

from . import export as exp, cargo, similar, config as config_mod
from . import coupons as cpn
from . import currency, extract, quality, review, ru, translate, ui
from .db import DB
from .device import Device, DeviceError
from .telegram import Telegram

log = logging.getLogger("pdd.monitor")


class Cancelled(Exception):
    """Задачу отменили (пауза) или вышло время."""


class NeedUser(Exception):
    """Капча / логин / проверка безопасности — нужна помощь человека."""


def fmt_price(v, tenge=True):
    if v is None:
        return "—"
    y = f"¥{v:.2f}".rstrip("0").rstrip(".")
    return f"{y} (≈{currency.kzt(v)})" if tenge and v else y


CARGO = {"rate": None, "min_kg": 0.0}  # ₸ за кг карго до Казахстана (/cargo)


def fmt_cargo(p):
    """«🚚 с доставкой ≈ 21 500 ₸ (≈1.2 кг)» — если задан тариф карго."""
    if not CARGO["rate"] or not p.get("final_price"):
        return ""
    ship, kg = cargo.cost_kzt(p["title"], CARGO["rate"], CARGO["min_kg"])
    total = round(p["final_price"] * currency.current()) + ship
    return f"🚚 с доставкой ≈ {total:,} ₸ (≈{kg:g} кг × {CARGO['rate']:g} ₸)".replace(",", " ")


def item_buttons(shown):
    """Под выдачей: «🔎 N» — изучить, «⚖️ N» — сравнить этот товар у разных продавцов."""
    ins = [{"text": f"🔎 {i}", "callback_data": f"inspect:{p['key']}"} for i, p in enumerate(shown, 1)]
    cmp_ = [{"text": f"⚖️ {i}", "callback_data": f"compare:{p['key']}"} for i, p in enumerate(shown, 1)]
    return {"inline_keyboard": [ins[i:i + 4] for i in range(0, len(ins), 4)] + [cmp_[i:i + 4] for i in range(0, len(cmp_), 4)]}


def goods_link(gid):
    return f"https://mobile.yangkeduo.com/goods.html?goods_id={gid}"


def find_hint(title):
    """Как найти товар руками: китайское название (его можно скопировать) — русское Pinduoduo не поймёт."""
    return f"Найти в Pinduoduo (нажми — скопируется): {{{{{search_key(title)}}}}}"


def search_key(title):
    """Начало китайского названия без 【бренда】 — этого хватает, чтобы поиск PDD нашёл товар."""
    t = re.sub(r"^【[^】]*】", "", title).strip()
    return t[:24]


def fmt_product(p, head=""):
    title_ru = ru.tr1(p["title"])
    lines = [head + title_ru]
    pr = f"Цена: {fmt_price(p['final_price'])}"
    if p.get("original_price") and p.get("discount_percent"):
        pr += f", было {fmt_price(p['original_price'], False)} (−{p['discount_percent']}%)"
    lines.append(pr)
    if fmt_cargo(p):
        lines.append(fmt_cargo(p))
    if p.get("coupon_price"):
        lines.append("🎟 Цена уже с купоном — возьми купон на странице товара (красная кнопка [[领券]])")
    promos = [ru.promo_ru(x) for x in p.get("promos") or [] if x not in ("券", "优惠券", "领券")]
    if promos:
        lines.append("Акции: " + ", ".join(dict.fromkeys(promos)))
    if p.get("brand"):
        b = p["brand"]
        b_ru = b if not re.search(r"[\u4e00-\u9fff]", b) else ru.tr1(b)
        lines.append(f"Бренд: {b_ru}")
    if p.get("quality") is not None:
        q = f"Оценка качества: {p['quality']}/100"
        if p.get("shop"):
            q += f"\nМагазин: {ru.tr1(p['shop'])}"
            if p.get("shop_type"):
                q += f" — {ru.shop_type_ru(p['shop_type'])}"
        if p.get("quality_note"):
            q += f"\n🏪 {p['quality_note']}"
        lines.append(q)
    if p.get("page_coupons"):
        lines.append("Купоны магазина: " + "; ".join(
            f"{fmt_price(c['amount'], False)}" + (" без минимальной суммы" if c["min_order"] == 0 else
                                                  (f" от {fmt_price(c['min_order'], False)}" if c["min_order"] else ""))
            for c in p["page_coupons"][:4]))
    sold = ru.sold_ru(p.get("sold"))
    if sold:
        lines.append(sold.capitalize())
    gid = p.get("goods_id")
    if gid:
        lines.append(f"🔗 {goods_link(gid)}")
    lines.append(find_hint(p["title"]))
    return "\n".join(lines)


def fmt_deep(p, minq):
    """Подробный разбор по кнопке «Изучить» — только по-русски."""
    a = p.get("analysis") or {}
    d = p.get("detail_info") or {}
    out = [fmt_product(p, "🔬 Подробный разбор\n"), ""]
    out.append(review.verdict_text(a, d, p.get("quality") or 0, minq))
    dt = p.get("defect") or ""
    if dt:
        out += ["", dt]
    et = exp.text(p.get("export"))
    if et:
        out += ["", et]
    params = a.get("params") or {}
    if params:
        vals = ru.translate(list(params.values()))
        out.append("")
        out.append("Состав и характеристики:")
        for (k, _), v in zip(params.items(), vals):
            out.append(f"• {k}: {v}")
    if a.get("total"):
        out.append(f"\nВсего отзывов: {a['total']:,}".replace(",", " "))
    if a.get("snippets"):
        sn = ru.translate(a["snippets"][:3])
        out.append("Примеры отзывов:")
        for t in sn:
            out.append(f"— {t[:160]}")
    out.append("\nНайти в Pinduoduo — скопируй и вставь в поиск приложения:")
    out.append("[[" + p["title"][:30] + "]]")
    return "\n".join(out)


class Scanner:
    found_so_far = {}

    def __init__(self, cfg, db, tg):
        self.cfg, self.db, self.tg = cfg, db, tg
        self.dev = Device(cfg)
        self.details_left = cfg["max_details_per_scan"]

    # ---------- навигация ----------
    cancel = False
    deadline = None

    def check(self):
        if self.cancel:
            raise Cancelled("остановлено паузой")
        if self.deadline and time.time() > self.deadline:
            raise Cancelled("вышло время")

    def snapshot(self):
        self.check()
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
    # ---------- оценка качества ----------
    def rate_page(self, page_products, inspect=True):
        """Посчитать оценку по карточке; для лучших кандидатов зайти внутрь и оценить магазин."""
        cfg = self.cfg
        for p in page_products:
            p["card_score"], p["signals"] = quality.card_score(p)
            p["quality"] = p["card_score"]
            cached = self.db.product(p["key"])
            if cached and cached.get("detail_ts") and time.time() - cached["detail_ts"] < cfg["detail_cache_hours"] * 3600:
                p.update(quality=cached["quality"], shop=cached["shop"], shop_type=cached["shop_type"],
                         quality_note=cached["quality_note"], goods_id=cached.get("goods_id") or "", cached=True)
        if not inspect or not cfg.get("inspect_details", True):
            return
        cands = [p for p in page_products if not p.get("cached")
                 and p["card_score"] >= cfg["min_quality"] - 25
                 and (p.get("discount_percent") or p.get("coupon_price") or p.get("promos"))]
        cands.sort(key=lambda p: (p["card_score"], p.get("discount_percent") or 0), reverse=True)
        for p in cands[:cfg["details_per_page"]]:
            if self.details_left <= 0:
                return
            self.details_left -= 1
            try:
                self.inspect(p)
            except NeedUser:
                raise
            except Exception as e:
                log.warning("карточка «%s»: %s", p["title"][:20], e)
                self.recover_to_list(p)

    def inspect(self, p):
        """Открыть товар, прочитать магазин/отзывы/купоны, вернуться назад. Ничего не нажимает кроме карточки."""
        self.dev.tap(*p["tap"])
        time.sleep(1.5 if self.dev.fast else 2.5)
        nodes = self.snapshot()
        texts = " ".join(n.label for n in nodes)
        if not any(k in texts for k in ("发起拼单", "单独购买", "进店", "商品评价", "店铺", "拼单")):
            log.info("после нажатия открылась не карточка товара — назад")
            self.recover_to_list(p)
            return
        all_nodes = list(nodes)
        # сохраняем последнюю карточку целиком — для настройки разбора (/dumps в Telegram)
        self.save_dump("detail1")
        p["goods_id"] = self.goods_id()
        try:
            for i in range(self.cfg.get("detail_screens", 3)):  # характеристики, отзывы, магазин — ниже
                self.dev.scroll(ratio=0.65)
                all_nodes += self.snapshot()
                self.save_dump(f"detail{i + 2}")
            if not self.deadline or self.deadline - time.time() > 25:
                special = any(sg in p["title"] for _, _, _, signs in exp.SPECIAL for sg in signs)
                all_nodes += self.read_reviews(all_nodes, screens=4 if special else 1)
        except Cancelled as e:
            log.info("разбор прерван (%s) — отдаю то, что успел прочитать", e)
            p["partial"] = str(e)
        d = quality.extract_detail(all_nodes)
        all_texts = [n.label for n in all_nodes if n.label]
        p["analysis"] = review.analyze(all_texts, p["title"])
        p["export"] = exp.check(all_texts, p["title"])
        p["defect"] = exp.defect_text(p["title"], all_texts)
        p["detail_info"] = d
        ds = quality.detail_score(d)
        p["quality"] = quality.combined(p["card_score"], ds)
        p["shop"], p["shop_type"] = d["shop"], d["shop_type"]
        note = []
        note.append(f"на рынке {ru.years_ru(d['age'])}" if d.get("age") is not None else "срок на рынке: не указан")
        note.append(f"продаж магазина {d['shop_sold_n']:,}".replace(",", " ") if d["shop_sold_n"]
                    else "продажи магазина: не указаны")
        if d["shop_type"]:
            note.append(ru.shop_type_ru(d["shop_type"]))
        if d["good_rate"] is not None:
            note.append(f"хороших отзывов {d['good_rate']:g}%")
        if d["higher"] or d["lower"]:
            note.append(f"выше рынка {d['higher']}, ниже {d['lower']}")
        p["quality_note"] = ", ".join(note)
        p["page_coupons"] = d["coupons"]
        p["detail"] = True
        self.db.upsert_shop(d, ds)
        log.info("карточка «%s»: магазин %s, оценка %s", p["title"][:20], d["shop"] or "?", p["quality"])
        self.recover_to_list(p)

    def read_reviews(self, seen_nodes, screens=1):
        """Открыть список отзывов (商品评价 / 查看全部评价), прочитать screens экранов, вернуться."""
        nodes = self.snapshot()
        target = None
        for key in ("查看全部评价", "全部评价", "商品评价", "条评价"):
            target = ui.find_text(nodes, key)
            if target:
                break
        if not target:
            return []
        self.dev.tap(*target.center)
        time.sleep(1.5)
        got = []
        try:
            got += self.snapshot()
            self.save_dump("reviews1")
            for i in range(screens - 1):  # уценка/распродажа: отзывы решают — читаем больше
                if self.deadline and self.deadline - time.time() < 12:
                    break
                self.dev.scroll(ratio=0.7, start=0.85)
                got += self.snapshot()
                self.save_dump(f"reviews{i + 2}")
        finally:
            self.dev.back()
            time.sleep(1)
        return got

    def save_dump(self, name):
        import shutil
        try:
            shutil.copy(self.cfg["dump_path"], os.path.join(self.cfg["data_dir"], f"pdd_{name}.xml"))
        except OSError as e:
            log.debug("save_dump: %s", e)

    def goods_id(self):
        """ID товара из текущей активности (если приложение его отдаёт) — для ссылки на повторное открытие."""
        try:
            out = self.dev.sh("dumpsys activity top | grep -oE 'goods_id[=%3D\":]+[0-9]{6,}' | head -3")
        except Exception:
            return ""
        import re as _re
        m = _re.search(r"(\d{6,})", out)
        return m.group(1) if m else ""

    def is_goods_page(self, nodes):
        texts = " ".join(n.label for n in nodes)
        return any(k in texts for k in ("发起拼单", "单独购买", "进店", "商品评价", "拼单"))

    def open_goods(self, gid):
        """Открыть карточку по goods_id ссылкой приложения."""
        self.dev.ensure_app()
        self.dev.sh(f"am start -a android.intent.action.VIEW -p {self.cfg['package']} "
                    f"-d 'pinduoduo://com.xunmeng.pinduoduo/goods.html?goods_id={gid}'")
        time.sleep(3)
        return self.is_goods_page(self.snapshot())

    def open_key(self, key, screens=3):
        """Найти карточку в текущей выдаче и нажать на неё; карточку оставляем открытой."""
        for _ in range(screens + 1):
            for p in extract.extract_products(self.snapshot(), ""):
                if p["key"] == key:
                    self.dev.tap(*p["tap"])
                    time.sleep(2.5)
                    nodes = self.snapshot()
                    if self.is_goods_page(nodes):
                        return True, self.goods_id()
                    return False, ""
            self.dev.scroll("down", 0.6)
        return False, ""

    def recover_to_list(self, p):
        """Вернуться из карточки к списку (с обработкой окна «точно уйти?»)."""
        saved, self.deadline, cancel, self.cancel = self.deadline, None, self.cancel, False
        try:
            self._recover_to_list(p)
        finally:
            self.deadline, self.cancel = saved, cancel

    def _recover_to_list(self, p):
        for _ in range(3):
            self.dev.back()
            nodes = self.snapshot()
            if ui.find_text(nodes, p["title"][:8]) or not any(
                    k in " ".join(n.label for n in nodes) for k in ("发起拼单", "单独购买", "进店")):
                return
            for leave in ("残忍离开", "狠心离开", "确定离开", "放弃", "暂不"):
                n = ui.find_text(nodes, leave)
                if n:
                    self.dev.tap(*n.center)
                    return

    def scan_section(self, sec):
        nodes = self.open_path(sec.get("path", []))
        products, coupons = [], []
        for page in range(sec.get("pages", 2)):
            found_c = cpn.parse_screen_text(" ".join(n.label for n in nodes if n.label))
            if found_c:
                mine = cpn.dedupe(self.db.get("my_coupons", []) + found_c)
                self.db.set("my_coupons", mine)
            if sec.get("kind") == "coupons":
                coupons += extract.extract_coupons(nodes, sec["title"])
            else:
                page_products = extract.extract_products(nodes, sec["title"])
                self.rate_page(page_products)
                products += page_products
            if page + 1 < sec.get("pages", 2):
                self.dev.scroll()
                nodes = self.snapshot()
        products = list({p["key"]: p for p in products}.values())
        log.info("Раздел %s: товаров %d, купонов %d", sec["name"], len(products), len(coupons))
        return products, coupons

    # ---------- полный обход ----------
    def run_once(self, only=None):
        rid = self.db.run_start()
        self.details_left = self.cfg["max_details_per_scan"]
        total_p = total_c = 0
        errors = []
        try:
            self.preflight()
            for sec in self.cfg["sections"]:
                if only and sec["name"] != only:
                    continue
                try:
                    products, coupons = self.scan_section(sec)
                except (NeedUser, Cancelled):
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
        except (NeedUser, Cancelled) as e:
            self.db.run_finish(rid, "need_user" if isinstance(e, NeedUser) else "cancelled", total_p, total_c, str(e))
            raise
        except Exception as e:
            self.db.run_finish(rid, "error", total_p, total_c, str(e))
            raise
        finally:
            try:
                self.dev.anim_restore()
            except Exception:
                log.exception("не удалось вернуть анимации")

    def search(self, keyword, pages=2, inspect=True, depth=None, sort=True):
        """Поиск товара в приложении через ссылку pinduoduo://.
        depth — сколько товаров собрать (листает выдачу, пока не наберёт или выдача не кончится)."""
        self.dev.ensure_app()
        q = urllib.parse.quote(keyword)
        self.dev.sh(f"am start -a android.intent.action.VIEW -p {self.cfg['package']} "
                    f"-d 'pinduoduo://com.xunmeng.pinduoduo/search_result.html?search_key={q}'")
        time.sleep(2.5)
        nodes = self.snapshot()
        if sort and self.cfg.get("search_sort_sales", True):
            tab = ui.find_text(nodes, "销量", exact=True)
            if tab:  # сортировка по продажам — сверху самые продаваемые
                self.dev.tap(*tab.center)
                time.sleep(1.5)
                nodes = self.snapshot()
        found, stale, screens = {}, 0, 0
        self.found_so_far = found
        max_screens = (depth // 2 + 5) if depth else pages
        while True:
            page_products = extract.extract_products(nodes, f"Поиск: {keyword}")
            if not depth:
                self.rate_page(page_products, inspect=inspect)
            new = [p for p in page_products if p["key"] not in found]
            for p in new:
                found[p["key"]] = p
            stale = 0 if new else stale + 1
            screens += 1
            if (depth and len(found) >= depth) or screens >= max_screens or stale >= 2:
                break
            # длинный свайп: меньше повторов между экранами → меньше дампов (самая медленная часть)
            self.dev.scroll(ratio=self.cfg.get("search_scroll", 0.7), start=0.85)
            nodes = self.snapshot()
        products = list(found.values())
        if depth:
            self.rate_page(products, inspect=False)
        self.search_screens = screens
        log.info("Поиск «%s»: товаров %d за %d экранов", keyword, len(products), screens)
        if inspect and not depth:
            self.dev.back()
        return products

    def inspect_keys(self, keys, screens=3, direction="up"):
        """Пройти выдачу (обычно обратно вверх) и открыть карточки нужных товаров."""
        found = {}
        for _ in range(screens + 1):
            nodes = self.snapshot()
            for p in extract.extract_products(nodes, ""):
                if p["key"] in keys and p["key"] not in found and self.details_left > 0:
                    self.details_left -= 1
                    p["card_score"], p["signals"] = quality.card_score(p)
                    try:
                        self.inspect(p)
                        if p.get("detail"):
                            found[p["key"]] = p
                    except NeedUser:
                        raise
                    except Exception as e:
                        log.warning("карточка: %s", e)
                        self.recover_to_list(p)
            if len(found) == len(keys) or self.details_left <= 0:
                break
            self.dev.scroll(direction, 0.6)
        self.dev.back()
        return found

    def preflight(self):
        h = self.dev.health()
        if 0 <= h["battery"] < self.cfg["min_battery"] and not h["charging"]:
            raise DeviceError(f"батарея {h['battery']}% — пропускаю обход")
        if not h["screen_on"]:
            self.dev.wake()
            h["locked"] = self.dev.is_locked()
        if h["locked"]:
            raise NeedUser("телефон заблокирован — разблокируй экран")
        currency.kzt_per_cny(self.db)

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
        minq = cfg["min_quality"]
        for p in products:
            prev = self.db.upsert_product(p)
            if p.get("quality") is not None:
                self.db.set_quality(p["key"], p["quality"], p.get("shop", ""), p.get("shop_type", ""),
                                    p.get("quality_note", ""), detail=bool(p.get("detail")),
                                    goods_id=p.get("goods_id", ""))
            if cfg.get("quality_filter", True) and (p.get("quality") or 0) < minq:
                continue  # барахло — молчим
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
        ru.DB = self.db
        self.tg = Telegram(cfg["tg_token"], cfg["tg_chat_id"])
        if cfg.get("russian", True):
            self.tg.transform = ru.russify
        self.scanner = Scanner(cfg, self.db, self.tg)
        self.stop_file = os.path.join(cfg["data_dir"], "STOP")
        self.wake = threading.Event()
        self.lock = threading.Lock()
        self._qlock = threading.Lock()
        self._queue = 0
        self.fail_streak = 0
        self.search_cache = {}  # китайский запрос → (время, товары): повторный поиск мгновенно
        CARGO.update(self.db.get("cargo", {}) or {})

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
        if self.paused:
            return "⏸ Бот на паузе — нажми ▶️ Вкл"
        self.scanner.cancel = False
        with self.lock:
            self.scanner.cancel = False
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
            except Cancelled as e:
                return f"обход прерван: {e}"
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
            self.tg.skip_backlog()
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
                owner = chat == self.tg.chat_id
                if not owner and chat not in self.guests():
                    name = self.tg.names.get(chat, "")
                    self.tg.send(f"🔒 Это личный бот. Твой ID: {chat}. Попроси владельца дать доступ.", chat)
                    if self.db.should_notify(f"askaccess:{chat}", 0):
                        self.tg.send(f"👤 {name or 'Кто-то'} (ID {chat}) хочет пользоваться ботом.\n"
                                     f"Разрешить: /allow {chat}")
                    continue
                try:
                    reply = self.command(text, chat=chat, owner=owner)
                    if reply:
                        self.tg.send(reply, chat)
                except Exception as e:
                    self.tg.send(f"ошибка: {e}", chat)

    # ---------- доступ для других людей ----------
    def guests(self):
        return {str(g) for g in self.db.get("guests", [])}

    def queue_note(self):
        """Телефон один: запросы выполняются по очереди."""
        with self._qlock:
            n = self._queue
        return f"\n⏳ Перед тобой в очереди: {n}" if n else ""

    def run_queued(self, fn, chat):
        if self.paused:
            self.tg.send("⏸ Бот на паузе. Нажми ▶️ Вкл и повтори запрос.", chat)
            return
        with self._qlock:
            self._queue += 1
        try:
            res = fn()
        finally:
            with self._qlock:
                self._queue -= 1
        if res:
            self.tg.send(res, chat)

    def product_search(self, query, top=6, chat=None, fit=None):
        """«хочу кроссовки» → поиск в Pinduoduo → фильтр качества → топ предложений."""
        modes = exp.special_modes(query)
        zh, unknown = translate.to_chinese(exp.strip_special(query) if modes else query, self.cfg.get("dictionary"))
        if modes:  # 微瑕 / 清仓 + товар
            zh = " ".join(z for _, z, _ in modes) + " " + zh
        if unknown:  # слов нет в словаре — переводим через Google, чтобы не терять уточнения
            extra = ru.to_zh(unknown)
            if extra:
                zh = (zh + "".join(extra)).strip()
                unknown = [] if len(extra) == len(unknown) else unknown
        if not zh:
            return (f"Не понял, что искать: {' '.join(unknown)}. Напиши по-китайски или проще, "
                    "например «кроссовки мужские», или /search 运动鞋")
        with self.lock:
            sc = self.scanner
            sc.dev.fast = True
            sc.cancel = False
            sc.deadline = time.time() + self.cfg.get("search_timeout", 150)
            products = []
            cached = self.search_cache.get(zh)
            try:
                if cached and time.time() - cached[0] < self.cfg.get("search_cache_minutes", 30) * 60:
                    products = cached[1]  # тот же запрос недавно — телефон не трогаем
                else:
                    sc.preflight()
                    # поверхностный отбор по выдаче: продажи, бренд/旗舰店, значки, цена. Карточки не открываем.
                    products = sc.search(zh, inspect=False, depth=int(self.db.get("depth", self.cfg["search_depth"])))
                    sc.dev.back()
                    sc.process(products, [])
                    self.search_cache[zh] = (time.time(), products)
            except NeedUser as e:
                self.set_paused(True, str(e))
                return f"⛔ Нужна твоя помощь: {e}. Реши на телефоне и нажми ▶️ Вкл"
            except Cancelled as e:
                if not sc.found_so_far:
                    return f"⏹ Поиск прерван: {e}"
                products = list(sc.found_so_far.values())
                self.tg.send(f"⏱ Поиск прерван ({e}), показываю что успел найти", chat)
            except DeviceError as e:
                return f"⚠️ Телефон не ответил: {e}"
            finally:
                sc.deadline = None
                sc.dev.fast = False
                try:
                    sc.dev.anim_restore()
                except Exception:
                    pass
        if not products:
            return f"По запросу «{zh}» ничего не прочитал. Возможно, поиск по ссылке не сработал — пришли скрин телефона."
        if fit:
            text, shown = self.fit_report(products, fit, f"🔎 «{query}» под твои купоны")
        else:
            text, shown = self.search_report(query, zh, unknown, products, top=self.cfg.get("search_top", 8))
        if shown and self.tg.enabled:
            self.tg.send(text, chat, markup=item_buttons(shown))
            return None
        return text

    def deep_inspect(self, key):
        """Кнопка «🔎 Изучить»: найти товар заново, открыть карточку и магазин, прислать разбор."""
        prod = self.db.product(key)
        if not prod:
            return "Не нашёл этот товар в базе"
        with self.lock:
            sc = self.scanner
            sc.dev.fast = True
            sc.details_left = 1
            sc.cancel = False
            sc.deadline = time.time() + self.cfg.get("inspect_timeout", 90)
            try:
                sc.preflight()
                sc.search(prod["title"][:30], pages=1, inspect=False, sort=False)
                found = sc.inspect_keys({key}, screens=2, direction="down")
            except NeedUser as e:
                self.set_paused(True, str(e))
                return f"⛔ Нужна твоя помощь: {e}"
            except Cancelled as e:
                return f"⏹ Разбор прерван: {e}. Товар не успел открыться."
            except DeviceError as e:
                return f"⚠️ Телефон не ответил: {e}"
            finally:
                sc.deadline = None
                sc.dev.fast = False
                try:
                    sc.dev.anim_restore()
                except Exception:
                    pass
            if key not in found:
                return f"Не смог открыть «{prod['title'][:30]}». Попробуй ещё раз позже или пришли /dumps."
            p = found[key]
            p["section"] = prod["section"]
            sc.process([p], [])
        minq = self.cfg["min_quality"]
        res = fmt_deep(p, minq)
        if p.get("partial"):
            res = f"⏱ Частичный разбор ({p['partial']}): успел прочитать не всё.\n" + res
        return res

    def compare(self, key, chat=None):
        """Кнопка «⚖️»: найти тот же товар у других продавцов и сравнить цену и надёжность."""
        prod = self.db.product(key)
        if not prod:
            return "Не нашёл этот товар в базе"
        prod["final_price"] = prod.get("final_price") or prod.get("last_price")
        q = search_key(prod["title"])
        with self.lock:
            sc = self.scanner
            sc.dev.fast = True
            sc.cancel = False
            sc.deadline = time.time() + self.cfg.get("search_timeout", 150)
            try:
                cached = self.search_cache.get("cmp:" + q)
                if cached and time.time() - cached[0] < 1800:
                    products = cached[1]
                else:
                    sc.preflight()
                    products = sc.search(q, inspect=False, sort=False, depth=30)
                    sc.dev.back()
                    sc.process(products, [])
                    self.search_cache["cmp:" + q] = (time.time(), products)
            except NeedUser as e:
                self.set_paused(True, str(e))
                return f"⛔ Нужна твоя помощь: {e}"
            except Cancelled as e:
                products = list(sc.found_so_far.values())
                if not products:
                    return f"⏹ Сравнение прервано: {e}"
            except DeviceError as e:
                return f"⚠️ Телефон не ответил: {e}"
            finally:
                sc.deadline = None
                sc.dev.fast = False
                try:
                    sc.dev.anim_restore()
                except Exception:
                    pass
        same = [p for p in products if p["key"] != key and similar.sim(p["title"], prod["title"]) >= 0.4]
        same.append(dict(prod, this=True))
        cheap = similar.too_cheap(products)
        minq = self.cfg["min_quality"]
        same.sort(key=lambda p: p.get("final_price") or 1e9)
        reliable = [p for p in same if (p.get("quality") or 0) >= minq and p["key"] not in cheap]
        best = min(reliable, key=lambda p: p["final_price"]) if reliable else None
        lines = [f"⚖️ «{ru.tr1(prod['title'])[:60]}»",
                 f"Нашёл продавцов: {len(same)}. Сначала дешёвые.", ""]
        titles = ru.translate([p["title"] for p in same[:10]])
        for i, p in enumerate(same[:10], 1):
            mark = "👉 " if p.get("this") else ""
            tag = ("⭐ лучший выбор: дёшево и надёжно" if best is not None and p["key"] == best["key"] else
                   "⚠️ подозрительно дёшево" if p["key"] in cheap else
                   "🗑 ненадёжный продавец" if (p.get("quality") or 0) < minq else "")
            lines.append(f"{i}. {mark}{titles[i - 1][:70]}\n{fmt_price(p['final_price'])} · {p.get('quality')}/100"
                         + (f" · {ru.sold_ru(p.get('sold'))}" if ru.sold_ru(p.get("sold")) else "")
                         + (f"\n{tag}" if tag else "")
                         + (f"\n{fmt_cargo(p)}" if fmt_cargo(p) else "")
                         + f"\n📋 {{{{{search_key(p['title'])}}}}}")
            lines.append("")
        if len(same) == 1:
            lines.append("Других продавцов этого товара в выдаче не нашёл.")
        elif best is not None and not best.get("this") and prod.get("final_price"):
            diff = prod["final_price"] - best["final_price"]
            if diff > 0:
                lines.append(f"Выгоднее на ¥{diff:g} (≈{currency.kzt(diff)}) у продавца с ⭐.")
        shown = [p for p in same[:10] if not p.get("this")][:8]
        if shown and self.tg.enabled:
            self.tg.send("\n".join(lines), chat, markup=item_buttons(shown))
            return None
        return "\n".join(lines)

    def open_on_phone(self, key):
        """Кнопка «📱 Открыть»: найти товар в приложении и оставить его карточку открытой. Больше ничего не нажимает."""
        prod = self.db.product(key)
        if not prod:
            return "Не нашёл этот товар в базе"
        hint = find_hint(prod["title"])
        with self.lock:
            sc = self.scanner
            sc.dev.fast = True
            sc.cancel = False
            sc.deadline = time.time() + 60
            try:
                sc.preflight()
                gid = prod.get("goods_id") or ""
                if gid:
                    ok = sc.open_goods(gid)
                else:
                    sc.search(prod["title"][:30], pages=1, inspect=False, sort=False)
                    ok, gid = sc.open_key(key)
            except NeedUser as e:
                self.set_paused(True, str(e))
                return f"⛔ Нужна твоя помощь: {e}"
            except (Cancelled, DeviceError) as e:
                return f"Не успел открыть ({e}).\n\n{hint}"
            finally:
                sc.deadline = None
                sc.dev.fast = False
                try:
                    sc.dev.anim_restore()
                except Exception:
                    pass
        if not ok:
            return f"Не нашёл карточку в выдаче.\n\n{hint}"
        if gid:
            self.db.set_goods_id(key, gid)
        return ("✅ Открыл товар в Pinduoduo — переключись в приложение.\n\n" + hint
                + (f"\n\nСсылка (переслать/открыть позже): {goods_link(gid)}" if gid else ""))

    def fit_report(self, products, coupons, head, per_coupon=4):
        """Подобрать товары под каждый купон: цена в «выгодном» диапазоне, качество не ниже порога."""
        minq = self.cfg["min_quality"]
        good = [p for p in products if (p.get("quality") or 0) >= minq and p.get("final_price")]
        lines, shown, used = [head, ""], [], set()
        for c in cpn.dedupe(coupons):
            lo, hi = cpn.range_for(c)
            sweet = cpn.sweet_spot(c)
            cands = []
            for p in good:
                price = p["final_price"]
                if lo <= price <= hi and p["key"] not in used:
                    sv = cpn.saving(price, c)
                    if sv > 0:
                        cands.append((price - sv, -(p.get("quality") or 0), p, sv))
            cands.sort(key=lambda x: (x[0], x[1]))
            lines.append(f"🎟 Купон {cpn.name(c)} — выгоднее всего на товар около {fmt_price(sweet)}")
            if not cands:
                lines.append(f"   Подходящих хороших товаров в диапазоне ¥{lo:g}–¥{hi:g} пока нет.")
                lines.append("")
                continue
            for final, _, p, sv in cands[:per_coupon]:
                used.add(p["key"])
                shown.append(p)
                lines.append(f"{len(shown)}. {p['title'][:70]}\n   {fmt_price(p['final_price'], False)} → с купоном "
                             f"{fmt_price(final)} (экономия ¥{sv:g}) · качество {p.get('quality')}/100")
            lines.append("")
        if not shown:
            lines.append("Под твои купоны в базе ничего нет. Поищи конкретное: /fit носки, /fit зарядка, /fit кроссовки")
        else:
            lines.append("Купон применится при оформлении, если он у тебя активирован ([[个人中心]] → [[优惠券]]).")
            lines.append("Нажми «🔎 Изучить N», чтобы проверить товар и магазин.")
        return "\n".join(lines), shown[:12]

    def send_with_inspect(self, text, shown, chat):
        if shown and self.tg.enabled:
            self.tg.send(text, chat, markup=item_buttons(shown))
            return None
        return text

    def search_report(self, query, zh, unknown, products, top=8, prelim=True):
        minq = self.cfg["min_quality"]
        brand_zh, brand_typed = translate.brand_in(query)
        head = f"🔎 «{query}»"
        pool = products
        if brand_zh:
            # только товары этого бренда
            pool = [p for p in products if brand_zh.lower() in (p["title"] + " " + (p.get("brand") or "")).lower()]
            head += f"\nБренд {brand_typed}: оставил только его товары ({len(pool)} из {len(products)})"
        # обязательные признаки из запроса: «без пальцев», «летние», «мужские»… — без них товар не показываем
        for label, syns in translate.attrs_in(query):
            keep = [p for p in pool if translate.matches(p["title"], syns)]
            head += f"\nТолько «{label}»: отбросил {len(pool) - len(keep)} неподходящих"
            pool = keep
        modes = exp.special_modes(query)
        for label, _, signs in modes:
            keep = [p for p in pool if any(sg in p["title"] + " ".join(p.get("texts", [])) for sg in signs)]
            head += (f"\n🏷 Режим «{label}»: подходят {len(keep)} из {len(pool)}. Бренд у таких часто не пишут. "
                     "Главное — отзывы: сверху товары, где их больше. Жми 🔎 — бот прочитает 4 экрана отзывов и найдёт жалобы на дефект.")
            pool = keep
        if modes:
            minq = max(20, minq - 15)  # нет бренда — не повод считать мусором
            for p in pool:
                p["reviews_n"] = quality.card_signals(p)["reviews_n"]
        export_mode = exp.is_export_query(query)
        if export_mode:
            # экспорт: только карточки, где он заявлен; у таких магазинов редко бренд, порог мягче
            pool = [p for p in pool if exp.card_flag(p)]
            minq = max(20, minq - 15)
            head += (f"\n📦 Экспорт заявлен в {len(pool)} из {len(products)} карточек. Это только слова продавца: "
                     "проверку (живые фото, бирка, состав, отзывы) делает «Изучить».")
        cheap = similar.too_cheap(pool)
        for p in pool:  # подозрительно дешёвые (в 2,5 раза дешевле медианы) — штраф
            p["suspicious"] = p["key"] in cheap
        good = [p for p in pool if (p.get("quality") or 0) - (20 if p["suspicious"] else 0) >= minq]
        junk = len(pool) - len(good)

        def official(p):
            j = " ".join(p.get("texts", [])) + " " + (p.get("shop") or "")
            return any(k in j for k in ("官方旗舰店", "旗舰店", "官方", "品牌"))

        if brand_zh:  # сначала официальные магазины, потом по размеру скидки
            def rank(p):
                return (official(p), p.get("discount_percent") or 0, bool(p.get("coupon_price")), p.get("quality") or 0)
        else:
            def rank(p):  # качество важнее, затем выгода; для экспорта — «实拍» (живые фото) в названии
                if modes:  # уценка/распродажа: сначала товары с отзывами — без них дефект не проверить
                    return (min(p.get("reviews_n") or 0, 5000) ** 0.5) * 2 + (p.get("quality") or 0)
                return (p.get("quality") or 0) + 1.2 * (p.get("discount_percent") or 0) \
                    + (8 if p.get("coupon_price") else 0) + (5 if p.get("page_coupons") else 0) \
                    + (15 if export_mode and "实拍" in p["title"] else 0)
        good.sort(key=rank, reverse=True)
        # один и тот же товар у разных продавцов — показываем один раз, остальных сводкой
        groups = similar.cluster(good)
        order = {p["key"]: i for i, p in enumerate(good)}
        groups.sort(key=lambda g: min(order[p["key"]] for p in g))
        good = []
        for g in groups:
            g.sort(key=lambda p: order[p["key"]])
            g[0]["twins"] = g[1:]
            good.append(g[0])
        dup = sum(len(x["twins"]) for x in good)
        head += f"\nПросмотрено {len(products)}, мусор отсеян: {junk}" + (f", повторы склеены: {dup}" if dup else "")
        if unknown:
            head += f"\nНе перевёл: {' '.join(unknown)}"
        if brand_zh and not pool:
            return head + "\n\nТоваров этого бренда в выдаче не нашёл. Попробуй другой запрос.", []
        if export_mode and not pool:
            return head + "\n\nВ выдаче нет карточек с пометкой экспорта (外贸/出口/尾单). Попробуй другое название товара.", []
        if not pool:
            return head + "\n\nПодходящих товаров в выдаче нет. Попробуй сказать иначе или /depth 100, чтобы смотреть больше.", []
        if not good:
            return head + f"\n\nНичего не прошло фильтр качества ({minq}). Мягче: /quality 40", []
        lines = [head, ""]
        titles_ru = ru.translate([p["title"] for p in good[:top]])
        for i, p in enumerate(good[:top], 1):
            if prelim:
                lines.append(f"{i}. {'🏛 ' if official(p) else ''}{titles_ru[i - 1][:90]}\n"
                             f"{fmt_price(p['final_price'])} · {p.get('quality')}/100"
                             + (f" · −{p['discount_percent']}% (было {fmt_price(p['original_price'], False)})"
                                if p.get("discount_percent") else "")
                             + (" · есть купон" if p.get("coupon_price") else "")
                             + (f"\n{ru.sold_ru(p['sold'])}" if ru.sold_ru(p.get("sold")) else "")
                             + (f"\n{fmt_cargo(p)}" if fmt_cargo(p) else "")
                             + ("\n⚠️ подозрительно дёшево по сравнению с похожими" if p.get("suspicious") else "")
                             + ((f"\n💬 отзывов: {p['reviews_n']:,}".replace(",", " ") if p["reviews_n"] else
                                 "\n⚠️ отзывов нет — дефект не проверить, лучше не брать") if "reviews_n" in p else "")
                             + (f"\n👥 ещё {len(p['twins'])} продавц. этого товара: "
                                f"¥{min(t['final_price'] for t in p['twins']):g}–¥{max(t['final_price'] for t in p['twins']):g}"
                                if p.get("twins") else "")
                             + (f"\n🏪 {p['quality_note']}" if p.get("quality_note") else "")
                             + (f"\n🔗 {goods_link(p['goods_id'])}" if p.get("goods_id") else
                                f"\n📋 {{{{{search_key(p['title'])}}}}}"))
            else:
                lines.append(fmt_product(p, f"{i}. {quality.verdict(p['quality'], minq)}\n"))
            lines.append("")
        if brand_zh and not any(official(p) for p in good[:top]):
            lines.append("🏛 Официальный магазин по карточкам не виден. Нажми «Изучить», бот проверит магазин внутри.")
        lines.append(COUPON_SHORT)
        lines.append("📋 — нажми на китайское название, оно скопируется; вставь в поиск Pinduoduo.\n"
                     "«🔎 N» — изучить товар: магазин (сколько лет на рынке, сколько продал), состав, отзывы, прямая ссылка 🔗.\n"
                     "«⚖️ N» — сравнить этот товар у разных продавцов: где дешевле и надёжнее.")
        return "\n".join(lines), good[:top]

    def command(self, text, chat=None, owner=True):
        text = BUTTONS.get(text.strip(), text)
        parts = text.split()
        if not parts:
            return HELP
        if text.startswith("cb:inspect:"):
            key = text.split(":", 2)[2]
            note = self.queue_note()
            threading.Thread(target=self.run_queued, args=(lambda: self.deep_inspect(key), chat), daemon=True).start()
            return "🔬 Открываю товар: состав, отзывы, магазин… ~1–1,5 мин" + note
        if text.startswith("cb:compare:"):
            key = text.split(":", 2)[2]
            note = self.queue_note()
            threading.Thread(target=self.run_queued, args=(lambda: self.compare(key, chat), chat), daemon=True).start()
            return "⚖️ Ищу этот товар у других продавцов… ~1 мин" + note
        if text.startswith("cb:open:"):
            key = text.split(":", 2)[2]
            prod = self.db.product(key)
            if not prod:
                return "Не нашёл этот товар в базе"
            if not owner:  # у гостя телефон бота не его — даём название для поиска и ссылку, если есть
                gid = prod.get("goods_id")
                return find_hint(prod["title"]) + (f"\n\nИли по ссылке: {goods_link(gid)}" if gid else "")
            note = self.queue_note()
            threading.Thread(target=self.run_queued, args=(lambda: self.open_on_phone(key), chat), daemon=True).start()
            return "📱 Открываю товар в Pinduoduo на телефоне… ~20–40 сек" + note
        if text.startswith("cb:"):
            return None
        if not text.startswith("/"):
            # свободный текст = поиск товара
            note = self.queue_note()
            threading.Thread(target=self.run_queued, args=(lambda: self.product_search(text, chat=chat), chat),
                             daemon=True).start()
            zh, _ = translate.to_chinese(text, self.cfg.get("dictionary"))
            d = self.db.get("depth", self.cfg["search_depth"])
            return f"🔎 Ищу, просмотрю ~{d} товаров по продажам… ответ через ~1 мин" + note
        cmd = parts[0].lower().split("@")[0]
        args = parts[1:]
        if not owner and cmd not in GUEST_COMMANDS:
            return "Эта команда только для владельца. Тебе доступно: поиск текстом, «Изучить», /deals, /coupons, /howto, /help"
        if cmd == "/allow":
            if not args:
                return "Как: /allow ID (ID пользователь видит, когда пишет боту)"
            g = sorted(self.guests() | {args[0]})
            self.db.set("guests", g)
            self.tg.send("✅ Владелец дал тебе доступ. Напиши, что ищешь, например «кроссовки Camel». /help — что умею", args[0])
            return f"Доступ выдан: {args[0]}. Сейчас доступ у: {', '.join(g)}"
        if cmd == "/deny":
            g = sorted(self.guests() - {args[0]}) if args else sorted(self.guests())
            self.db.set("guests", g)
            return f"Доступ закрыт. Остались: {', '.join(g) or 'никого'}"
        if cmd == "/users":
            g = sorted(self.guests())
            return "Доступ есть у:\n" + "\n".join(f"• {x} {self.tg.names.get(x, '')}" for x in g) if g else \
                "Кроме тебя — ни у кого. Дать доступ: /allow ID"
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
        if cmd in ("/pause", "/off", "/cancel"):
            self.scanner.cancel = True  # прервать текущий поиск/разбор/обход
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
        if cmd == "/log":
            path = os.path.join(self.cfg["data_dir"], "pdd.log")
            try:
                with open(path, encoding="utf-8") as f:
                    tail = f.readlines()[-30:]
            except OSError:
                return "Лога пока нет"
            return "".join(tail)[-3800:]
        if cmd == "/dumps":
            import glob
            files = sorted(glob.glob(os.path.join(self.cfg["data_dir"], "pdd_*.xml")))
            if not files:
                return "Снимков пока нет — сначала поиск или обход"
            for f in files:
                self.tg.send_file(f, os.path.basename(f))
            return f"Отправил {len(files)} файл(ов). Перешли их Claude."
        if cmd in ("/coupon", "/howto", "/kupon"):
            return COUPON_HOWTO
        if cmd in ("/mycoupons", "/купоны"):
            if args:
                parsed = cpn.parse_user(" ".join(args))
                if not parsed:
                    return "Не понял. Пример: /mycoupons 99% 10, 50% 10, 5% 100, ¥5 от 50"
                self.db.set("my_coupons", cpn.dedupe(parsed))
            mine = self.db.get("my_coupons", [])
            if not mine:
                return ("Твоих купонов я пока не знаю. Впиши их так:\n/mycoupons 99% 10, 50% 10, 5% 100\n"
                        "(99% — скидка, 10 — «скидка до ¥10»). Или бот сам найдёт их при обходе.")
            return ("Твои купоны:\n" + "\n".join("• " + cpn.name(c) + f" — лучше всего на товар ~{fmt_price(cpn.sweet_spot(c))}"
                                                  for c in mine) + "\n\nПодобрать товары: /fit или /fit кроссовки")
        if cmd == "/fit":
            mine = self.db.get("my_coupons", [])
            if not mine:
                return self.command("/mycoupons", chat=chat, owner=owner)
            if args:
                q = " ".join(args)
                note = self.queue_note()
                threading.Thread(target=self.run_queued,
                                 args=(lambda: self.product_search(q, chat=chat, fit=mine), chat), daemon=True).start()
                return f"🔎 Ищу «{q}» и считаю цену с твоими купонами… ~1 мин" + note
            text, shown = self.fit_report(self.db.recent(7), mine, "🎟 Товары из базы под твои купоны (за 7 дней)")
            return self.send_with_inspect(text, shown, chat)
        if cmd == "/cargo":
            if args:
                try:
                    rate = float(args[0].replace(",", "."))
                    mkg = float(args[1].replace(",", ".")) if len(args) > 1 else 0.0
                except ValueError:
                    return "Формат: /cargo 2500 — тариф ₸ за кг; /cargo 2500 1 — с минимальным весом 1 кг; /cargo 0 — выключить"
                CARGO.update(rate=rate or None, min_kg=mkg)
                self.db.set("cargo", dict(CARGO))
            if not CARGO["rate"]:
                return ("🚚 Доставка карго не учитывается. Задай тариф своего карго: /cargo 2500 (₸ за кг), "
                        "можно с минимальным весом: /cargo 2500 1")
            return (f"🚚 Карго: {CARGO['rate']:g} ₸/кг" + (f", минимум {CARGO['min_kg']:g} кг" if CARGO["min_kg"] else "")
                    + ".\nВес бот прикидывает по типу товара (кроссовки ≈1,2 кг, куртка ≈1 кг, перчатки ≈0,15 кг). "
                      "Выключить: /cargo 0")
        if cmd == "/depth":
            if args:
                v = max(10, min(200, int(args[0])))
                self.db.set("depth", v)
            d = self.db.get("depth", self.cfg["search_depth"])
            return (f"Глубина поиска: {d} товаров. Примерно {max(1, d // 40)}–{max(2, d // 25)} мин на запрос.\n"
                    "Изменить: /depth 100 (от 10 до 200)")
        if cmd == "/search":
            if not args:
                return "Напиши что ищешь: /search кроссовки мужские, или просто «хочу куртку»"
            return self.command(" ".join(args), chat=chat, owner=owner)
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
            minq = self.cfg["min_quality"] if self.cfg.get("quality_filter", True) else 0
            rows = self.db.best_deals(min_quality=minq)
            out = []
            for r in rows:
                line = f"{r['title'][:45]}\n{fmt_price(r['last_price'])}"
                if r["disc"] > 0:
                    line += f" (было {fmt_price(r['original_price'])}, −{round(r['disc'])}%)"
                if r["coupon_price"]:
                    line += " · купон"
                q = r.get("quality")
                line += f"\n{quality.verdict(q or 0, self.cfg['min_quality'])} {q if q is not None else '?'}/100"
                if r.get("shop"):
                    line += f" · {r['shop']}"
                if r.get("quality_note"):
                    line += f" ({r['quality_note']})"
                out.append(line)
            junk = self.db.junk_count(self.cfg["min_quality"])
            tail = f"\n\n🗑 Отсеяно как мусор: {junk}" if junk else ""
            return ("\n\n".join(out) or "Пока нет товаров, прошедших фильтр качества") + tail
        if cmd == "/shops":
            rows = self.db.shops(worst=bool(args and args[0] in ("bad", "worst", "плохие")))
            return "\n".join(f"{quality.verdict(r['score'], self.cfg['min_quality'])[:1]} {r['name']} — {r['score']}/100"
                             + (f", {r['shop_type']}" if r['shop_type'] else "")
                             + (f", продаж {r['sold_n']:,}".replace(",", " ") if r['sold_n'] else "")
                             + (f", отзывы {r['good_rate']:g}%" if r['good_rate'] else "")
                             for r in rows) or "Магазинов пока нет: бот заходит в карточки во время обхода"
        if cmd == "/quality":
            if args:
                v = max(0, min(100, int(args[0])))
                self.cfg["min_quality"] = v
                config_mod.save_value("min_quality", v)
            return (f"Порог качества: {self.cfg['min_quality']}/100. Ниже — мусор, уведомлений нет.\n"
                    "Оценка: продажи и отзывы, бренд, 旗舰店/官方, 百亿补贴/政府补贴, рейтинг магазина «高于同行».\n"
                    "Изменить: /quality 60")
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


COUPON_HOWTO = ("🎟 Как получить цену с купоном:\n"
                "1. Открой товар в Pinduoduo (название для поиска бот присылает в разборе).\n"
                "2. Рядом с ценой найди красную кнопку [[领券]] или [[立即领取]] (значит «взять купон») и нажми.\n"
                "3. Оформляй заказ как обычно — купон применится сам, цена станет той, что прислал бот.\n"
                "Свои купоны: вкладка «личный кабинет» [[个人中心]] → «купоны» [[优惠券]].")
COUPON_SHORT = "🎟 «есть купон» = цена уже с купоном; на странице товара нажми [[领券]]. Подробно: /howto"

HELP = """Панель управления Pinduoduo-ботом

🔎 Просто напиши, что ищешь: «хочу кроссовки», «зимняя куртка мужская», «xiaomi наушники»
или по-китайски: «运动鞋». Бот найдёт в Pinduoduo, отсеет мусор и пришлёт лучшие магазины и цены.

Кнопки внизу или команды:
/status — состояние, телефон, последние обходы
/scan — обойти сейчас (/scan flash — один раздел)
/on — включить мониторинг, /off — пауза
/deals — лучшие находки
/coupons — купоны
/howto — как воспользоваться купоном
/mycoupons — мои купоны (вписать: /mycoupons 99% 10, 50% 10, 5% 100)
/fit [что ищу] — подобрать товары под мои купоны
/search запрос — то же, что написать запрос текстом
/watch слово [цена] — следить за товаром (без аргументов — список)
/unwatch слово — перестать следить
/find слово — найти товар в базе
/brand [имя] — бренды/производители и их товары
/shops — лучшие магазины (/shops bad — худшие)
/quality [N] — порог отсева мусора (0–100)
/history слово — история цен
/depth N — сколько товаров просматривать при поиске (по умолчанию 60)
/cargo 2500 — тариф карго ₸/кг: бот покажет цену с доставкой (/cargo 0 — выключить)
/log — последние строки журнала (если что-то зависло)
/dumps — прислать снимки экранов товара (для настройки)
/interval N — обход раз в N минут (мин. 10)
/allow ID, /deny ID, /users — доступ для других людей
/shutdown — выключить программу

Бот ничего не покупает и не оплачивает."""

GUEST_COMMANDS = {"/fit", "/mycoupons", "/start", "/help", "/deals", "/coupons", "/howto", "/coupon", "/kupon", "/search", "/find",
                  "/history", "/brand", "/shops"}

KEYBOARD = [["📊 Статус", "🔍 Обойти сейчас"], ["🔥 Скидки", "🎟 Купоны"],
            ["🎟 Под мои купоны", "👀 Наблюдение"], ["🏷 Бренды"], ["🏪 Магазины", "⚙️ Фильтр"], ["▶️ Вкл", "⏸ Пауза"], ["❓ Помощь"]]
BUTTONS = {"📊 Статус": "/status", "🔍 Обойти сейчас": "/scan", "🔥 Скидки": "/deals", "🎟 Купоны": "/coupons",
           "👀 Наблюдение": "/watch", "🏷 Бренды": "/brand", "🎟 Под мои купоны": "/fit", "🏪 Магазины": "/shops", "⚙️ Фильтр": "/quality", "❓ Помощь": "/help", "▶️ Вкл": "/on", "⏸ Пауза": "/off"}
