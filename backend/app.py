"""Точка входа: HTTP API Mini App + Telegram-бот (long polling) + фоновые сверки."""

from __future__ import annotations

import asyncio
import logging
import signal
import sys

import aiohttp
from aiohttp import web

from .bot import BotRunner
from .broadcast import BroadcastManager
from .config import Settings
from .cryptobot import CryptoBotClient, InMemoryCryptoBotClient
from .db import create_engine_and_sessionmaker, init_db
from .services import GiveawayService
from .telegram import InMemoryTelegramClient, TelegramClient
from .web import create_app

log = logging.getLogger("bear")


async def reconcile_loop(service: GiveawayService, settings: Settings) -> None:
    interval = settings.reconcile_interval_minutes
    # Первая сверка — сразу после старта: догоняем то, что могли пропустить,
    # пока бесплатный хостинг спал.
    while True:
        try:
            stats = await service.reconcile()
            log.info(
                "Сверка завершена: проверено %s, заблокировали бота %s, снято рефералов %s, потеряно подписок %s, ошибок API %s",
                stats["users_checked"],
                stats["blocked"],
                stats["referrals_invalidated"],
                stats["subscriptions_lost"],
                stats["api_errors"],
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Ошибка фоновой сверки")
        if interval <= 0:
            return
        await asyncio.sleep(interval * 60)


async def run(settings: Settings) -> None:
    engine, sessions = create_engine_and_sessionmaker(settings)
    await init_db(engine)

    http_session: aiohttp.ClientSession | None = None
    try:
        if settings.dev_mode:
            log.warning("DEV_MODE включён: вход без Telegram, Telegram API подменён. НЕ используйте на продакшене!")
            tg: TelegramClient | InMemoryTelegramClient = InMemoryTelegramClient()
            crypto = InMemoryCryptoBotClient(asset=settings.cryptobot_asset or "TON")
            service = GiveawayService(settings, sessions, tg, crypto=crypto)
        else:
            http_session = aiohttp.ClientSession()
            tg = TelegramClient(settings.bot_token, http_session)
            me = await tg.get_me()
            crypto = CryptoBotClient(settings.cryptobot_token, http_session)
            service = GiveawayService(settings, sessions, tg, crypto=crypto)
            service.bot_username = settings.bot_username or tg.username
            log.info("Бот: @%s (id=%s)", service.bot_username, tg.bot_id)
            if not settings.cryptobot_token:
                log.warning("CRYPTOBOT_TOKEN не задан — оплата через CryptoBot будет недоступна (Stars работает).")

        await service.load_admins()

        if not service.all_admin_ids():
            log.warning("ADMIN_IDS не заданы — админ-панель будет недоступна.")
        else:
            log.info("Администраторов: %s (из них через панель: %s)", len(service.all_admin_ids()), len(service.all_admin_ids() - set(settings.admin_ids)))

        broadcast = BroadcastManager(
            sessions,
            tg,
            settings.admin_ids,
            app_link=service.app_link(),
            on_blocked=service.mark_bot_blocked,
            admin_ids_provider=service.all_admin_ids,
        )
        app = create_app(settings, service, broadcast)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, settings.host, settings.port)
        await site.start()
        log.info("HTTP API слушает http://%s:%s", settings.host, settings.port)

        tasks: list[asyncio.Task] = []
        if not settings.dev_mode:
            bot_runner = BotRunner(service)
            await bot_runner.setup()
            tasks.append(asyncio.create_task(bot_runner.run_polling(), name="bot-polling"))
        tasks.append(asyncio.create_task(reconcile_loop(service, settings), name="reconcile"))

        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except (NotImplementedError, RuntimeError):
                pass

        try:
            await stop_event.wait()
        except asyncio.CancelledError:
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await runner.cleanup()
    finally:
        if http_session is not None:
            await http_session.close()
        await engine.dispose()
        log.info("Остановлено")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        settings = Settings.from_env(require_token=True)
    except RuntimeError as exc:
        log.critical("%s", exc)
        sys.exit(1)

    try:
        asyncio.run(run(settings))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
