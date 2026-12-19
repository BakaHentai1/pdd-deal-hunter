"""Минимальный клиент Telegram Bot API на urllib (без внешних библиотек)."""
import json
import logging
import urllib.parse
import urllib.request

log = logging.getLogger("pdd.tg")


class Telegram:
    def __init__(self, token, chat_id):
        self.token = token
        self.chat_id = str(chat_id) if chat_id else ""
        self.offset = None

    @property
    def enabled(self):
        return bool(self.token)

    def _call(self, method, params, timeout=40):
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        data = urllib.parse.urlencode(params).encode()
        with urllib.request.urlopen(url, data=data, timeout=timeout) as r:
            return json.loads(r.read().decode())

    keyboard = None  # JSON reply_markup, задаётся монитором

    def send(self, text, chat_id=None):
        if not self.enabled:
            print(text)
            return
        cid = chat_id or self.chat_id
        if not cid:
            log.warning("tg_chat_id не задан — напиши боту /start")
            print(text)
            return
        for i in range(0, len(text), 3900):
            try:
                params = {"chat_id": cid, "text": text[i:i + 3900], "disable_web_page_preview": "true"}
                if self.keyboard:
                    params["reply_markup"] = self.keyboard
                self._call("sendMessage", params)
            except Exception as e:  # сеть — не повод падать мониторингу
                log.error("Telegram send error: %s", e)

    def updates(self, timeout=25):
        params = {"timeout": timeout}
        if self.offset:
            params["offset"] = self.offset
        try:
            res = self._call("getUpdates", params, timeout=timeout + 10)
        except Exception as e:
            log.debug("getUpdates: %s", e)
            return []
        out = []
        for u in res.get("result", []):
            self.offset = u["update_id"] + 1
            msg = u.get("message") or u.get("edited_message")
            if msg and msg.get("text"):
                out.append((str(msg["chat"]["id"]), msg["text"].strip()))
        return out
