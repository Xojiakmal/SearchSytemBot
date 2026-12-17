"""Worker'dan Telegram'ga xabar yuborish (oddiy Bot API HTTP so'rovlari orqali, sinxron).

Worker'lar aiogram'siz ishlaydi: holat xabarini tahrirlaydi, tayyor videoni yuboradi.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)


class TelegramError(Exception):
    def __init__(self, description: str, code: int | None = None):
        super().__init__(description)
        self.description = description
        self.code = code


class TelegramNotifier:
    def __init__(self, token: str | None = None, api_base: str | None = None):
        s = get_settings()
        self.token = token or s.bot_token
        self.api_base = (api_base or s.telegram_api_base).rstrip("/")
        self._client = httpx.Client(timeout=httpx.Timeout(30, write=600, read=600))

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _call(self, method: str, data: dict[str, Any] | None = None, files: dict | None = None, retries: int = 3) -> Any:
        if not self.token:
            raise TelegramError("BOT_TOKEN sozlanmagan")
        url = f"{self.api_base}/bot{self.token}/{method}"
        payload = {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in (data or {}).items() if v is not None}
        for attempt in range(retries):
            try:
                if files:
                    # Fayl yuborishda har urinishda faylni qayta ochish kerak
                    opened = {k: (name, open(path, "rb"), mime) for k, (name, path, mime) in files.items()}
                    try:
                        r = self._client.post(url, data=payload, files=opened)
                    finally:
                        for _, fh, _ in opened.values():
                            fh.close()
                else:
                    r = self._client.post(url, data=payload)
                body = r.json()
            except (httpx.HTTPError, ValueError) as e:
                if attempt == retries - 1:
                    raise TelegramError(f"network: {e}") from e
                time.sleep(2 * (attempt + 1))
                continue
            if body.get("ok"):
                return body.get("result")
            code = body.get("error_code")
            desc = body.get("description", "")
            if code == 429:
                wait = int((body.get("parameters") or {}).get("retry_after", 3))
                time.sleep(min(wait, 30))
                continue
            raise TelegramError(desc, code)
        raise TelegramError("retries exhausted")

    # --------------------------------------------------------------
    def send_message(self, chat_id: int, text: str, reply_markup: dict | None = None,
                     reply_to: int | None = None) -> int | None:
        res = self._call("sendMessage", {
            "chat_id": chat_id, "text": text, "parse_mode": "HTML", "reply_markup": reply_markup,
            "link_preview_options": {"is_disabled": True},
            "reply_parameters": {"message_id": reply_to, "allow_sending_without_reply": True} if reply_to else None,
        })
        return (res or {}).get("message_id")

    def edit_message(self, chat_id: int, message_id: int, text: str, reply_markup: dict | None = None) -> bool:
        try:
            self._call("editMessageText", {
                "chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": "HTML",
                "reply_markup": reply_markup, "link_preview_options": {"is_disabled": True},
            }, retries=2)
            return True
        except TelegramError as e:
            if "message is not modified" in e.description:
                return True
            log.debug("editMessageText xatosi: %s", e.description)
            return False

    def delete_message(self, chat_id: int, message_id: int) -> None:
        try:
            self._call("deleteMessage", {"chat_id": chat_id, "message_id": message_id}, retries=1)
        except TelegramError:
            pass

    def send_video(self, chat_id: int, path: Path, caption: str, *, reply_markup: dict | None = None,
                   duration: float | None = None, width: int | None = None, height: int | None = None,
                   reply_to: int | None = None) -> str | None:
        """Videoni yuboradi va Telegram file_id qaytaradi."""
        res = self._call("sendVideo", {
            "chat_id": chat_id, "caption": caption[:1024], "parse_mode": "HTML", "reply_markup": reply_markup,
            "supports_streaming": "true", "duration": int(duration) if duration else None,
            "width": width, "height": height,
            "reply_parameters": {"message_id": reply_to, "allow_sending_without_reply": True} if reply_to else None,
        }, files={"video": (path.name, str(path), "video/mp4")}, retries=2)
        video = (res or {}).get("video") or (res or {}).get("document") or {}
        return video.get("file_id")

    def send_cached_video(self, chat_id: int, file_id: str, caption: str, reply_markup: dict | None = None) -> None:
        self._call("sendVideo", {"chat_id": chat_id, "video": file_id, "caption": caption[:1024],
                                 "parse_mode": "HTML", "reply_markup": reply_markup})


_notifier: TelegramNotifier | None = None


def get_notifier() -> TelegramNotifier:
    global _notifier
    if _notifier is None:
        _notifier = TelegramNotifier()
    return _notifier
