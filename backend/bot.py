"""Long-polling раннер Telegram-бота."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .services import GiveawayService
from .telegram import (
    TelegramConflict,
    TelegramError,
    TelegramForbidden,
    TelegramNetworkError,
    TelegramServerError,
)

log = logging.getLogger(__name__)

ALLOWED_UPDATES = [
    "message",
    "my_chat_member",
    "chat_member",
    "chat_join_request",
    "pre_checkout_query",
]


class BotRunner:
    def __init__(self, service: GiveawayService) -> None:
        self.service = service
        self.tg = service.tg

    async def setup(self) -> None:
        # Polling не работает, если установлен webhook.
        try:
            await self.tg.delete_webhook(drop_pending_updates=False)
        except TelegramError as exc:
            log.warning("deleteWebhook: %s", exc)
        try:
            await self.tg.set_my_commands(
                [
                    {"command": "start", "description": "🧸 Открыть раздачу"},
                    {"command": "help", "description": "Как участвовать"},
                ]
            )
        except TelegramError as exc:
            log.warning("setMyCommands: %s", exc)

    async def handle_update(self, update: dict[str, Any]) -> None:
        try:
            if "message" in update:
                message = update["message"] or {}
                if message.get("successful_payment"):
                    await self.service.handle_successful_payment(message)
                else:
                    text = str(message.get("text") or "")
                    if text.startswith("/start") or text.startswith("/help"):
                        await self.service.handle_bot_start(message)
            elif "pre_checkout_query" in update:
                await self.service.handle_pre_checkout_query(update["pre_checkout_query"] or {})
            elif "my_chat_member" in update:
                await self.service.handle_my_chat_member_update(update["my_chat_member"] or {})
            elif "chat_member" in update:
                await self.service.handle_chat_member_update(update["chat_member"] or {})
            elif "chat_join_request" in update:
                await self.service.handle_join_request(update["chat_join_request"] or {})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Ошибка обработки update_id=%s", update.get("update_id"))

    async def run_polling(self) -> None:
        offset: int | None = None
        backoff = 1.0
        log.info("Бот запущен в режиме long polling")
        while True:
            try:
                updates = await self.tg.get_updates(
                    offset=offset,
                    timeout=25,
                    allowed_updates=ALLOWED_UPDATES,
                )
                backoff = 1.0
                for update in updates or []:
                    offset = int(update["update_id"]) + 1
                    await self.handle_update(update)
            except asyncio.CancelledError:
                log.info("Polling остановлен")
                raise
            except TelegramConflict as exc:
                log.error("getUpdates: конфликт (409). Возможно, запущен второй экземпляр бота или установлен webhook: %s", exc.description)
                await asyncio.sleep(10)
            except TelegramForbidden as exc:
                log.critical("Telegram отклонил запросы (проверьте BOT_TOKEN): %s", exc.description)
                await asyncio.sleep(30)
            except (TelegramNetworkError, TelegramServerError) as exc:
                log.warning("Сеть/сервер Telegram: %s. Повтор через %.0f с", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
            except TelegramError as exc:
                log.warning("Ошибка Telegram в polling: %s", exc)
                await asyncio.sleep(3)
            except Exception:  # noqa: BLE001
                log.exception("Неожиданная ошибка polling")
                await asyncio.sleep(5)
