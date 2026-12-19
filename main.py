#!/usr/bin/env python3
"""Pinduoduo Deal Hunter — точка входа.

  python main.py probe            открыть Pinduoduo, снять экран, показать товары и цены
  python main.py explore          показать кнопки текущего экрана (для изучения интерфейса)
  python main.py tap 限时秒杀      нажать кнопку по тексту и показать новый экран
  python main.py back             назад
  python main.py scroll           прокрутить вниз
  python main.py health           состояние телефона
  python main.py scan [раздел]    один полный обход (или один раздел) с сохранением в базу
  python main.py run              мониторинг по расписанию + Telegram-панель
  python main.py stop             остановить запущенный мониторинг
  python main.py settoken ТОКЕН   сохранить токен Telegram-бота
  python main.py deals | coupons  показать сохранённое в базе
"""
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from pdd import config, extract, ui
from pdd.device import Device, DeviceError


def setup_logging(cfg):
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(os.path.join(cfg["data_dir"], "pdd.log"), maxBytes=1_000_000, backupCount=3,
                             encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(sh)


def show_screen(dev, limit=25):
    _, nodes = dev.dump()
    g = extract.guard_check(nodes)
    if g:
        print(f"!!! На экране {g[0]} («{g[1]}») — нужна твоя помощь")
    products = extract.extract_products(nodes)
    print(f"\nТоваров на экране: {len(products)}")
    for p in products[:limit]:
        extra = []
        if p["coupon_price"]:
            extra.append(f"券后 ¥{p['coupon_price']}")
        if p["original_price"]:
            extra.append(f"было ¥{p['original_price']}")
        if p["promos"]:
            extra.append(",".join(p["promos"][:4]))
        print(f"  ¥{p['final_price']:<8} {p['title'][:30]}  {' | '.join(extra)}")
    coupons = extract.extract_coupons(nodes)
    if coupons:
        print(f"\nКупоноподобных блоков: {len(coupons)}")
        for c in coupons[:8]:
            print(f"  {c['amount']} от {c['min_order']}  {c['text'][:50]}")
    return nodes


def main():
    cfg = config.load()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "probe"
    args = sys.argv[2:]
    dev = Device(cfg)

    if cmd == "probe":
        print("1) Доступ:", dev.whoami())
        print("2) Экран:", dev.screen_size(), "| состояние:", dev.health())
        print("3) Запускаю Pinduoduo…")
        print("   (не переключайся в другие приложения ~30 сек)")
        dev.launch()
        print("   На экране: Pinduoduo ✅")
        print("4) Читаю экран…")
        nodes = show_screen(dev)
        total = {}
        for i in range(2):
            print(f"\n5.{i + 1}) Прокручиваю ленту…")
            dev.scroll()
            _, more = dev.dump()
            for p in extract.extract_products(more):
                total[p["key"]] = p
        print(f"После прокрутки ещё товаров: {len(total)}")
        for p in list(total.values())[:15]:
            print(f"  ¥{p['final_price']:<8} {p['title'][:30]}  {','.join(p['promos'][:3])}")
        print("\nРазделы/кнопки:")
        labels = [lab for lab, _ in ui.clickable_labels(nodes) if len(lab) <= 12][:30]
        print("  " + "  ·  ".join(labels))
        print("\nПРОВЕРКА ПРОЙДЕНА ✅" if nodes else "\nНичего не прочитано ❌")
    elif cmd == "explore":
        _, nodes = dev.dump()
        for lab, (x, y) in ui.clickable_labels(nodes):
            print(f"{x:>5},{y:<5} {lab[:60]}")
    elif cmd == "tap":
        ok = dev.tap_text(" ".join(args))
        print("нажал" if ok else "не нашёл такую кнопку")
        if ok:
            import time
            time.sleep(2)
            show_screen(dev)
    elif cmd == "back":
        dev.back()
        show_screen(dev)
    elif cmd == "scroll":
        dev.scroll()
        show_screen(dev)
    elif cmd == "shot":
        print(dev.screenshot())
    elif cmd == "health":
        print(dev.health())
    elif cmd in ("scan", "run"):
        setup_logging(cfg)
        from pdd.monitor import Monitor
        m = Monitor(cfg)
        if cmd == "scan":
            print(m.scan(args[0] if args else None))
            print("\n=== Лучшие находки ===")
            print(m.command("/deals"))
            print("\n=== Купоны ===")
            print(m.command("/coupons"))
        else:
            import fcntl
            lockf = open(os.path.join(cfg["data_dir"], "run.lock"), "w")
            try:
                fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                print("Мониторинг уже запущен. Перезапуск: ./start.sh")
                return
            lock = os.path.join(cfg["data_dir"], "run.pid")
            open(lock, "w").write(str(os.getpid()))
            try:
                m.loop()
            finally:
                if os.path.exists(lock):
                    os.remove(lock)
    elif cmd in ("deals", "coupons"):
        from pdd.monitor import Monitor
        print(Monitor(cfg).command("/" + cmd))
    elif cmd == "settoken":
        token = (args[0] if args else "").strip()
        from pdd.telegram import Telegram
        try:
            me = Telegram(token, "")._call("getMe", {}, timeout=20)["result"]
        except Exception as e:
            print(f"❌ Токен не подходит ({e}). Возьми настоящий токен у @BotFather, вида 123456789:AAE...")
            sys.exit(1)
        config.save_value("tg_token", token)
        # остановить уже запущенный мониторинг, чтобы он перезапустился с новым токеном
        lock = os.path.join(cfg["data_dir"], "run.pid")
        if os.path.exists(lock):
            try:
                os.kill(int(open(lock).read()), 15)
                os.remove(lock)
                print("Старый запуск остановлен.")
            except (OSError, ValueError):
                pass
        print(f"✅ Бот @{me.get('username')} подключён. Напиши ему /start после запуска.")
    elif cmd == "stop":
        open(os.path.join(cfg["data_dir"], "STOP"), "w").close()
        print("Сигнал остановки отправлен (сработает после текущего шага/ожидания; Telegram /stop — сразу)")
    else:
        print(__doc__)


if __name__ == "__main__":
    try:
        main()
    except DeviceError as e:
        print("ОШИБКА:", e)
        sys.exit(1)
    except KeyboardInterrupt:
        pass
