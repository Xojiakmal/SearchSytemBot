"""Telegram botni ishga tushirish:  python -m app.bot.main"""

from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, ErrorEvent, LinkPreviewOptions

from app.bot.handlers import router
from app.bot.middleware import UserMiddleware
from app.config import get_settings
from app.db.session import init_db
from app.logging_setup import setup_logging

log = logging.getLogger("app.bot")

COMMANDS = [
    BotCommand(command="start", description="Botni boshlash"),
    BotCommand(command="catalog", description="Yo'nalishlar katalogi"),
    BotCommand(command="search", description="Mavzu bo'yicha qidirish"),
    BotCommand(command="myclips", description="Mening fayllarim"),
    BotCommand(command="help", description="Yordam"),
]


def make_storage():
    s = get_settings()
    try:
        import redis

        redis.Redis.from_url(s.redis_url, socket_connect_timeout=2).ping()
        from aiogram.fsm.storage.redis import RedisStorage

        log.info("FSM holati Redis'da saqlanadi")
        return RedisStorage.from_url(s.redis_url)
    except Exception:
        log.warning("Redis mavjud emas — FSM holati xotirada saqlanadi")
        return MemoryStorage()


async def main() -> None:
    setup_logging("bot")
    s = get_settings()
    if not s.bot_token:
        # 0 kodi bilan chiqamiz: docker'da `restart: on-failure` bot'ni cheksiz qayta ishga tushirmaydi
        log.error("BOT_TOKEN sozlanmagan (.env faylga qo'shing) — bot ishga tushirilmadi")
        sys.exit(0)
    init_db()

    session = None
    if s.telegram_api_base.rstrip("/") != "https://api.telegram.org":
        session = AiohttpSession(api=TelegramAPIServer.from_base(s.telegram_api_base.rstrip("/")))
    bot = Bot(
        token=s.bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview=LinkPreviewOptions(is_disabled=True)),
    )
    dp = Dispatcher(storage=make_storage())
    dp.update.outer_middleware(UserMiddleware())
    dp.include_router(router)

    @dp.errors()
    async def on_error(event: ErrorEvent):
        log.exception("Bot handler xatosi: %s", event.exception, exc_info=event.exception)
        upd = event.update
        msg = upd.message or (upd.callback_query.message if upd.callback_query else None)
        if msg is not None:
            try:
                await msg.answer("⚠️ Kutilmagan xatolik yuz berdi. Birozdan keyin qayta urinib ko'ring.")
            except Exception:
                pass
        return True

    try:
        me = await bot.get_me()
        await bot.set_my_commands(COMMANDS)
    except TelegramUnauthorizedError:
        # Token noto'g'ri — qayta urinishdan foyda yo'q: 0 kodi bilan chiqamiz (docker qayta ishga tushirmaydi)
        log.error("BOT_TOKEN noto'g'ri: Telegram uni rad etdi (401). @BotFather'dan olingan tokenni tekshiring.")
        await bot.session.close()
        sys.exit(0)
    except TelegramNetworkError as e:
        # Tarmoq vaqtincha yo'q — nol bo'lmagan kod: docker `on-failure` bilan qayta urinadi
        log.error("Telegram API'ga ulanib bo'lmadi (%s): %s", s.telegram_api_base, e)
        await bot.session.close()
        sys.exit(1)
    log.info("Bot ishga tushdi: @%s", me.username)
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
