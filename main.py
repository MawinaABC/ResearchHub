from __future__ import annotations

import asyncio
import hashlib
import logging
import sys

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import BotCommand
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

from bot.config import Settings, load_settings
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


async def _health_handler(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok", "service": "researchhub-bot"})


async def _start_health_server(port: int) -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/", _health_handler)
    app.router.add_get("/health", _health_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=port)
    await site.start()
    return runner


def _build_webhook_app(
    bot: Bot,
    dp: Dispatcher,
    settings: Settings,
    state_store: BotStateStore,
    aggregator: ResearchAggregator,
    http_session: aiohttp.ClientSession,
    logger: logging.Logger,
) -> web.Application:
    assert settings.webhook_base_url is not None
    secret = settings.webhook_secret or hashlib.sha256(
        settings.telegram_bot_token.encode("utf-8")
    ).hexdigest()[:32]
    webhook_path = "/webhook"
    webhook_url = f"{settings.webhook_base_url}{webhook_path}"

    dp.workflow_data.update(
        settings=settings,
        state_store=state_store,
        aggregator=aggregator,
        http_session=http_session,
    )

    async def _on_startup(bot: Bot) -> None:
        await setup_bot_commands(bot)
        for attempt in range(2):
            try:
                await bot.set_webhook(
                    url=webhook_url,
                    secret_token=secret,
                    drop_pending_updates=True,
                )
                break
            except TelegramRetryAfter as exc:
                if attempt == 0:
                    await asyncio.sleep(exc.retry_after + 0.5)
                else:
                    raise
        logger.info("Webhook установлен: %s", webhook_url)

    dp.startup.register(_on_startup)

    app = web.Application()
    app.router.add_get("/", _health_handler)
    app.router.add_get("/health", _health_handler)
    SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=secret,
    ).register(app, path=webhook_path)
    setup_application(app, dp, bot=bot)
    return app


async def _run_webhook_mode(
    bot: Bot,
    dp: Dispatcher,
    settings: Settings,
    state_store: BotStateStore,
    aggregator: ResearchAggregator,
    http_session: aiohttp.ClientSession,
    logger: logging.Logger,
) -> None:
    port = settings.port or 8080
    app = _build_webhook_app(
        bot, dp, settings, state_store, aggregator, http_session, logger
    )
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=port)
    await site.start()
    logger.info("ResearchHub запущен в webhook-режиме на 0.0.0.0:%s", port)

    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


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
        if settings.webhook_base_url:
            try:
                await _run_webhook_mode(
                    bot, dp, settings, state_store, aggregator, http_session, logger
                )
            finally:
                await bot.session.close()
            return

        health_runner: web.AppRunner | None = None
        if settings.port is not None:
            health_runner = await _start_health_server(settings.port)
            logger.info("Healthcheck HTTP-сервер запущен на 0.0.0.0:%s", settings.port)

        await setup_bot_commands(bot)
        await bot.delete_webhook(drop_pending_updates=True)
        logger.info("Бот запущен в режиме polling! Ожидание сообщений...")
        try:
            await dp.start_polling(
                bot,
                settings=settings,
                state_store=state_store,
                aggregator=aggregator,
                http_session=http_session,
            )
        finally:
            if health_runner is not None:
                await health_runner.cleanup()
            await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
