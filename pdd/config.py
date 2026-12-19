"""Настройки. Значения по умолчанию перекрываются файлом config.json в корне проекта."""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")

DEFAULTS = {
    # Как достучаться до shell-доступа телефона (Shizuku / rish)
    "rish_path": "~/rish",
    "package": "com.xunmeng.pinduoduo",
    # Куда uiautomator кладёт XML (Termux должен иметь доступ: termux-setup-storage)
    "dump_path": "/sdcard/Download/pdd_dump.xml",
    "shot_path": "/sdcard/Download/pdd_shot.png",
    "data_dir": os.path.join(ROOT, "data"),

    # Щадящий режим
    "interval_minutes": 60,          # как часто запускать полный обход
    "interval_jitter_minutes": 10,   # случайный разброс, чтобы не быть роботом-по-часам
    "action_delay": [1.5, 3.5],      # пауза между действиями, сек (случайно в диапазоне)
    "action_delay_fast": [0.5, 1.0], # то же при поиске по запросу
    "launch_wait": 6,                # ждать после запуска приложения, сек
    "quiet_hours": [1, 8],           # [с, до) часы, когда не сканировать; [] чтобы выключить
    "min_battery": 20,               # ниже этого и без зарядки — пропуск

    # Пороги уведомлений
    "big_discount_percent": 50,      # «крупная скидка» от известной прежней цены
    "price_drop_percent": 10,        # снижение цены относительно прошлого раза
    "notify_new_coupons": True,
    "notify_combos": True,

    # Качество (отсев барахла)
    "min_quality": 50,               # ниже — «мусор»: не уведомляем и не показываем в /deals
    "quality_filter": True,          # False — уведомлять обо всём
    "inspect_details": True,         # заходить в карточку товара, чтобы оценить магазин
    "max_details_per_scan": 8,       # щадящий лимит заходов в карточки за один обход
    "details_per_page": 2,
    "detail_cache_hours": 72,
    "search_pages": 2,               # сколько экранов читать при поиске слов из /watch во время обхода
    "search_depth": 60,              # сколько товаров собрать при поиске по запросу (/depth)
    "search_sort_sales": True,       # включать сортировку выдачи по продажам (销量)
    "search_details": 3,             # сколько карточек открыть при поиске по запросу
    "dictionary": {},                # свои переводы: {"асикс": "亚瑟士"}        # повторно в ту же карточку не ходим это время

    # Telegram
    "tg_token": "",
    "tg_chat_id": "",

    # Сценарии обхода. path — тексты кнопок, на которые нажать по очереди от главной.
    # kind: products | coupons. pages — сколько экранов прокрутить.
    "sections": [
        {"name": "home", "title": "Главная (рекомендации)", "path": [], "pages": 2, "kind": "products"},
        {"name": "flash", "title": "限时秒杀 — ограниченные акции", "path": ["限时秒杀"], "pages": 3, "kind": "products"},
        {"name": "nine", "title": "9块9特卖 — ежедневные скидки", "path": ["9块9特卖"], "pages": 3, "kind": "products"},
        {"name": "subsidy", "title": "政府补贴 — субсидии", "path": ["政府补贴"], "pages": 3, "kind": "products"},
        {"name": "coupon_center", "title": "点我领券 — купоны платформы", "path": ["点我领券"], "pages": 2, "kind": "coupons"},
        {"name": "my_coupons", "title": "Мои купоны", "path": ["个人中心", "优惠券"], "pages": 2, "kind": "coupons"},
    ],
}


def load():
    cfg = json.loads(json.dumps(DEFAULTS))
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    cfg["rish_path"] = os.path.expanduser(cfg["rish_path"])
    os.makedirs(cfg["data_dir"], exist_ok=True)
    return cfg


def save_value(key, value):
    """Записать одну настройку в config.json (используется командами бота)."""
    data = {}
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
    data[key] = value
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
