"""Управление телефоном через rish (Shizuku shell, uid=2000) прямо из Termux.

Все действия — стандартные shell-команды Android: input, monkey, uiautomator, screencap, dumpsys.
Покупки/платежи запрещены: tap_text() отказывается нажимать «опасные» кнопки,
а check_screen_safety() уводит назад с экранов оплаты.
"""
import logging
import os
import random
import re
import subprocess
import time

from . import ui

log = logging.getLogger("pdd.device")

# Кнопки, которые бот НИКОГДА не нажимает (покупка, оплата, аккаунт).
FORBIDDEN_TAPS = [
    "立即购买", "单独购买", "发起拼单", "去拼单", "参与拼单", "立即抢购", "马上抢", "抢购",
    "提交订单", "去支付", "立即支付", "确认支付", "确认付款", "付款", "支付", "下单",
    "加入购物车", "去结算", "结算", "免密支付", "先用后付",
    "设置", "账号", "退出登录", "绑定", "实名", "修改",
]
# Признаки экрана оплаты/оформления — сразу уходим назад.
PAYMENT_SCREEN_MARKERS = ["收银台", "确认订单", "提交订单", "选择支付方式", "支付密码", "微信支付", "支付宝支付"]


class DeviceError(Exception):
    pass


class Device:
    def __init__(self, cfg):
        self.cfg = cfg
        self.rish = cfg["rish_path"]
        self.pkg = cfg["package"]
        self._size = None

    # ---------- низкий уровень ----------
    def sh(self, cmd, timeout=25):
        """Выполнить shell-команду на телефоне через rish. Возвращает stdout."""
        if not os.path.exists(self.rish):
            raise DeviceError(f"rish не найден: {self.rish}")
        try:
            p = subprocess.run(["bash", self.rish, "-c", cmd], capture_output=True,
                               text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise DeviceError(f"таймаут команды: {cmd}")
        out = (p.stdout or "") + (p.stderr or "")
        if "unable to open" in out or "Shizuku" in out and "not running" in out:
            raise DeviceError("Shizuku/rish не отвечает: " + out.strip()[:200])
        return out

    fast = False  # режим поиска по запросу: короче паузы

    def pause(self, a=None, b=None):
        lo, hi = self.cfg["action_delay_fast"] if self.fast else self.cfg["action_delay"]
        if self.fast and a is not None:
            a, b = a / 2, (b or a) / 2
        time.sleep(random.uniform(a if a is not None else lo, b if b is not None else hi))

    # ---------- состояние телефона ----------
    def whoami(self):
        return self.sh("id").strip()

    def screen_size(self):
        if not self._size:
            m = re.findall(r"(\d+)x(\d+)", self.sh("wm size"))
            if not m:
                raise DeviceError("не удалось узнать размер экрана")
            w, h = m[-1]  # Override size, если есть, идёт последним
            self._size = (int(w), int(h))
        return self._size

    def battery(self):
        out = self.sh("dumpsys battery")
        lvl = re.search(r"level:\s*(\d+)", out)
        plugged = re.search(r"(AC|USB|Wireless) powered:\s*true", out)
        return (int(lvl.group(1)) if lvl else -1), bool(plugged)

    def is_screen_on(self):
        out = self.sh("dumpsys power | grep -E 'mWakefulness=|Display Power: state='")
        return "Awake" in out or "state=ON" in out

    def is_locked(self):
        out = self.sh("dumpsys window | grep -E 'mDreamingLockscreen|isKeyguardShowing|mShowingLockscreen|KeyguardShowing'")
        return bool(re.search(r"(mDreamingLockscreen|isKeyguardShowing|mShowingLockscreen|KeyguardShowing)=true", out))

    def wake(self):
        if not self.is_screen_on():
            self.sh("input keyevent KEYCODE_WAKEUP")
            time.sleep(1)

    def foreground(self):
        out = self.sh("dumpsys activity activities | grep -E 'topResumedActivity|mResumedActivity|ResumedActivity:'")
        m = re.search(r"([a-zA-Z0-9_.]+)/[a-zA-Z0-9_.$]+", out)
        if not m:
            out = self.sh("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'")
            m = re.search(r"([a-zA-Z0-9_.]+)/[a-zA-Z0-9_.$]+", out)
        return m.group(1) if m else ""

    def health(self):
        """Сводка для проверки перед обходом — одним вызовом rish."""
        out = self.sh("dumpsys battery | grep -E 'level:|powered:'; "
                      "dumpsys power | grep -E 'mWakefulness=|Display Power: state='; "
                      "dumpsys window | grep -E 'mDreamingLockscreen|isKeyguardShowing|mShowingLockscreen|KeyguardShowing'")
        lvl = re.search(r"level:\s*(\d+)", out)
        return {"battery": int(lvl.group(1)) if lvl else -1,
                "charging": bool(re.search(r"(AC|USB|Wireless) powered:\s*true", out)),
                "screen_on": "Awake" in out or "state=ON" in out,
                "locked": bool(re.search(r"(mDreamingLockscreen|isKeyguardShowing|mShowingLockscreen|KeyguardShowing)=true", out))}

    # ---------- действия ----------
    def _component(self):
        if not getattr(self, "_comp", None):
            out = self.sh(f"cmd package resolve-activity --brief -c android.intent.category.LAUNCHER {self.pkg}")
            m = re.findall(r"^\s*(" + re.escape(self.pkg) + r"/\S+)\s*$", out, re.M)
            self._comp = m[-1] if m else ""
        return self._comp

    def launch(self, tries=3):
        """Вывести Pinduoduo на передний план и убедиться в этом по содержимому экрана."""
        for i in range(tries):
            comp = self._component()
            if comp:
                self.sh(f"am start -n {comp} -a android.intent.action.MAIN -c android.intent.category.LAUNCHER "
                        f"-f 0x10200000")
            else:
                self.sh(f"monkey -p {self.pkg} -c android.intent.category.LAUNCHER 1")
            time.sleep(self.cfg["launch_wait"] if i == 0 else 3)
            if self.in_app():
                return True
            log.info("Pinduoduo ещё не на экране (попытка %d)", i + 1)
        raise DeviceError("не удалось вывести Pinduoduo на экран — не переключай приложения во время работы")

    def in_app(self):
        try:
            _, nodes = self.dump(retries=1)
        except DeviceError:
            return self.foreground() == self.pkg
        return ui.screen_package(nodes) == self.pkg

    def ensure_app(self):
        if not self.in_app():
            log.info("Pinduoduo не на экране — запускаю")
            self.launch()

    def tap(self, x, y):
        self.sh(f"input tap {int(x)} {int(y)}")
        self.pause()

    def back(self, times=1):
        for _ in range(times):
            self.sh("input keyevent KEYCODE_BACK")
            self.pause(0.8, 1.5)

    def home(self):
        self.sh("input keyevent KEYCODE_HOME")

    def scroll(self, direction="down", ratio=0.45, start=0.75):
        w, h = self.screen_size()
        x = w // 2 + random.randint(-40, 40)
        y1, y2 = int(h * start), int(h * max(0.1, start - ratio))
        if direction == "up":
            y1, y2 = y2, y1
        self.sh(f"input swipe {x} {y1} {x} {y2} {random.randint(350, 600)}")
        self.pause()

    def screenshot(self):
        self.sh(f"screencap -p {self.cfg['shot_path']}")
        return self.cfg["shot_path"]

    ANIM_KEYS = ("window_animation_scale", "transition_animation_scale", "animator_duration_scale")

    def anim_off(self):
        """Выключить анимации Android (мешают uiautomator «дождаться тишины»). Вернуть прежние значения."""
        if getattr(self, "_anim_saved", None) is not None:
            return
        out = self.sh("; ".join(f"settings get global {k}" for k in self.ANIM_KEYS))
        vals = [v.strip() for v in out.splitlines() if re.match(r"^\s*(null|[\d.]+)\s*$", v)]
        self._anim_saved = vals[-3:] if len(vals) >= 3 else ["1", "1", "1"]
        self.sh("; ".join(f"settings put global {k} 0" for k in self.ANIM_KEYS))
        log.info("анимации выключены (было %s)", self._anim_saved)

    def anim_restore(self):
        saved = getattr(self, "_anim_saved", None)
        if saved is None:
            return
        cmds = [f"settings put global {k} {v if v != 'null' else 1}" for k, v in zip(self.ANIM_KEYS, saved)]
        self.sh("; ".join(cmds))
        self._anim_saved = None
        log.info("анимации восстановлены")

    def dump(self, retries=2):
        """Снять иерархию UI. Возвращает (xml_text, nodes)."""
        path = self.cfg["dump_path"]
        last = ""
        for i in range(retries):
            if i == 1 and self.cfg.get("auto_disable_animations", True):
                self.anim_off()
            flag = " --compressed" if i == 2 else ""
            last = self.sh(f"rm -f {path}; uiautomator dump{flag} {path}", timeout=20)
            try:
                with open(path, encoding="utf-8") as f:
                    xml = f.read()
                if "<hierarchy" in xml:
                    return xml, ui.parse(xml)
            except FileNotFoundError:
                pass
            except PermissionError:
                raise DeviceError("Termux не может читать /sdcard — выполни termux-setup-storage")
            time.sleep(1)
        raise DeviceError("экран не читается (идёт анимация/таймер?): " + (last.strip()[-200:] or "пустой ответ"))

    def tap_text(self, text, nodes=None, exact=False):
        """Нажать на элемент с текстом. Отказывается нажимать запрещённые кнопки."""
        for bad in FORBIDDEN_TAPS:
            if bad in text:
                raise DeviceError(f"запрещено нажимать «{text}» (защита от покупок/изменений)")
        if nodes is None:
            _, nodes = self.dump()
        node = ui.find_text(nodes, text, exact=exact)
        if not node:
            return False
        if any(bad in node.label for bad in FORBIDDEN_TAPS):
            raise DeviceError(f"элемент «{node.label}» похож на покупку — не нажимаю")
        self.tap(*node.center)
        return True

    def check_screen_safety(self, nodes):
        """Если оказались на оформлении/оплате — немедленно назад."""
        texts = " ".join(n.label for n in nodes)
        if any(m in texts for m in PAYMENT_SCREEN_MARKERS):
            log.warning("Экран оплаты/оформления обнаружен — ухожу назад")
            self.back(2)
            return False
        return True
