"""Bot middleware: foydalanuvchini ro'yxatga olish, bloklanganlarni to'xtatish, loglash."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, Update

from app.db import repo

log = logging.getLogger("app.bot")


class UserMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        tg_user = data.get("event_from_user")
        if tg_user is None or tg_user.is_bot:
            return await handler(event, data)
        # dp.update ga ulanganda event — Update; ichidagi xabar/callback bilan ishlaymiz
        inner = (event.message or event.callback_query) if isinstance(event, Update) else event
        try:
            user = await asyncio.to_thread(
                repo.upsert_telegram_user, tg_user.id, tg_user.username, tg_user.full_name, tg_user.language_code
            )
        except Exception:
            log.exception("Foydalanuvchini saqlab bo'lmadi: %s", tg_user.id)
            user = None
        if user is not None and user.is_banned:
            if isinstance(inner, CallbackQuery):
                await inner.answer("⛔ Siz bloklangansiz.", show_alert=True)
            elif isinstance(inner, Message):
                await inner.answer("⛔ Siz bloklangansiz.")
            return None
        data["db_user"] = user
        if isinstance(inner, Message):
            log.info("msg from=%s: %s", tg_user.id, (inner.text or inner.caption or f"<{inner.content_type}>")[:200])
        elif isinstance(inner, CallbackQuery):
            log.info("callback from=%s: %s", tg_user.id, inner.data)
        return await handler(event, data)
