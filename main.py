from __future__ import annotations

import asyncio
import logging
import sys

import aiohttp
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand

from bot.config import load_settings
from bot.handlers import callbacks, commands, search
from bot.services.aggregator import ResearchAggregator
from bot.state import BotStateStore


async def setup_bot_commands(bot: Bot) -> None:
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Запустить бота и примеры тем"),
            BotCommand(command="filters", description="Гибридные фильтры (год, цитаты, PDF, базы)"),
            BotCommand(command="curate", description="Умная подборка: обзоры + база + тренды"),
            BotCommand(command="reset", description="Сбросить фильтры поиска"),
            BotCommand(command="help", description="Справка и быстрые команды"),
        ]
    )


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )
    logger = logging.getLogger("rtm_bot")

    try:
        settings = load_settings(require_token=True)
    except RuntimeError as exc:
        logger.error("\n%s", exc)
        sys.exit(1)

    bot = Bot(
        token=settings.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    dp = Dispatcher()
    dp.include_router(commands.router)
    dp.include_router(callbacks.router)
    dp.include_router(search.router)

    state_store = BotStateStore()
    aggregator = ResearchAggregator(settings=settings)

    connector = aiohttp.TCPConnector(limit=30, ttl_dns_cache=300)
    async with aiohttp.ClientSession(connector=connector) as http_session:
        await setup_bot_commands(bot)
        await bot.delete_webhook(drop_pending_updates=True)
        logger.info("Бот запущен! Ожидание сообщений...")
        try:
            await dp.start_polling(
                bot,
                settings=settings,
                state_store=state_store,
                aggregator=aggregator,
                http_session=http_session,
            )
        finally:
            await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
