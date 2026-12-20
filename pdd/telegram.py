"""Минимальный клиент Telegram Bot API на urllib (без внешних библиотек)."""
import json
import re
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
    names = {}       # chat_id → имя пользователя (для запросов доступа)
    transform = None  # функция, через которую проходит весь исходящий текст (перевод на русский)

    @staticmethod
    def code_entities(chunk):
        """Убрать метки ⟪…⟫ и вернуть (текст, entities code). Смещения в UTF-16, как требует Telegram."""
        out, ents, pos = [], [], 0
        for part in re.split("(\u27ea.*?\u27eb)", chunk):
            if part.startswith("\u27ea") and part.endswith("\u27eb"):
                inner = part[1:-1]
                n = len(inner.encode("utf-16-le")) // 2
                ents.append({"type": "code", "offset": pos, "length": n})
                out.append(inner)
                pos += n
            else:
                part = part.replace("\u27ea", "").replace("\u27eb", "")
                out.append(part)
                pos += len(part.encode("utf-16-le")) // 2
        return "".join(out), ents

    def send(self, text, chat_id=None, markup=None):
        if self.transform:
            try:
                text = self.transform(text)
            except Exception as e:
                log.warning("перевод сообщения: %s", e)
        if not self.enabled:
            print(self.code_entities(text)[0])
            return
        cid = chat_id or self.chat_id
        if not cid:
            log.warning("tg_chat_id не задан — напиши боту /start")
            print(text)
            return
        for i in range(0, len(text), 3900):
            try:
                body, ents = self.code_entities(text[i:i + 3900])
                params = {"chat_id": cid, "text": body, "disable_web_page_preview": "true"}
                if ents:
                    params["entities"] = json.dumps(ents)
                last = i + 3900 >= len(text)
                if markup and last:
                    params["reply_markup"] = json.dumps(markup, ensure_ascii=False)
                elif self.keyboard:
                    params["reply_markup"] = self.keyboard
                self._call("sendMessage", params)
            except Exception as e:  # сеть — не повод падать мониторингу
                log.error("Telegram send error: %s", e)

    def send_file(self, path, caption="", chat_id=None):
        """Отправить файл документом (multipart без внешних библиотек)."""
        import os
        import uuid
        cid = chat_id or self.chat_id
        if not (self.enabled and cid):
            return False
        boundary = uuid.uuid4().hex
        with open(path, "rb") as f:
            data = f.read()
        parts = []
        for k, v in (("chat_id", cid), ("caption", caption)):  # подпись файла не переводим
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
        parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; "
                      f"filename=\"{os.path.basename(path)}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode())
        body = b"".join(parts) + data + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{self.token}/sendDocument", data=body,
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode()).get("ok", False)
        except Exception as e:
            log.error("sendDocument: %s", e)
            return False

    def skip_backlog(self):
        """Пропустить старые нажатия/сообщения, накопившиеся пока бот был выключен."""
        try:
            res = self._call("getUpdates", {"offset": -1, "timeout": 0}, timeout=15)
            if res.get("result"):
                self.offset = res["result"][-1]["update_id"] + 1
                self._call("getUpdates", {"offset": self.offset, "timeout": 0}, timeout=15)
        except Exception as e:
            log.debug("skip_backlog: %s", e)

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
                frm = msg.get("from") or {}
                self.names[str(msg["chat"]["id"])] = ("@" + frm["username"]) if frm.get("username") else \
                    (frm.get("first_name") or "")
                out.append((str(msg["chat"]["id"]), msg["text"].strip()))
            cb = u.get("callback_query")
            if cb and cb.get("message"):
                try:
                    self._call("answerCallbackQuery", {"callback_query_id": cb["id"], "text": "Принято"}, timeout=10)
                except Exception:
                    pass
                out.append((str(cb["message"]["chat"]["id"]), "cb:" + (cb.get("data") or "")))
        return out
