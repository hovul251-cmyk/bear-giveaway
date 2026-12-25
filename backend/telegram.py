"""Минимальный асинхронный клиент Telegram Bot API (без сторонних фреймворков)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote

import aiohttp

log = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org"
ACTIVE_MEMBER_STATUSES = {"creator", "administrator", "member"}


class TelegramError(Exception):
    def __init__(
        self,
        method: str,
        description: str = "",
        *,
        code: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(f"Telegram {method}: {description or code or 'error'}")
        self.method = method
        self.description = description or ""
        self.code = code
        self.retry_after = retry_after


class TelegramForbidden(TelegramError):
    pass


class TelegramBadRequest(TelegramError):
    pass


class TelegramNotFound(TelegramBadRequest):
    pass


class TelegramConflict(TelegramError):
    pass


class TelegramNetworkError(TelegramError):
    pass


class TelegramServerError(TelegramError):
    pass


def is_member_subscribed(member: dict[str, Any]) -> bool:
    """Считается ли участник подписанным по объекту ChatMember."""
    status = (member or {}).get("status")
    if status in ACTIVE_MEMBER_STATUSES:
        return True
    if status == "restricted":
        return bool(member.get("is_member"))
    return False


def is_blocked_error(exc: Exception) -> bool:
    text = (getattr(exc, "description", "") or str(exc)).lower()
    return "blocked by the user" in text or "user is deactivated" in text


def is_not_participant_error(exc: Exception) -> bool:
    """Ошибки getChatMember, которые означают «пользователь не состоит в чате»."""
    if not isinstance(exc, TelegramBadRequest) or isinstance(exc, TelegramForbidden):
        return False
    text = exc.description.lower()
    needles = (
        "user not found",
        "member not found",
        "participant",
        "user_not_participant",
        "not a member",
        "user not participant",
    )
    return any(n in text for n in needles)


class TelegramClient:
    """Обёртка над нужными методами Bot API.

    Все вызовы идут через один aiohttp.ClientSession и ограничиваются семафором,
    чтобы не упираться в лимиты Telegram при массовых проверках.
    """

    def __init__(
        self,
        token: str,
        session: aiohttp.ClientSession,
        *,
        api_base: str = API_BASE,
        concurrency: int = 16,
        request_timeout: float = 40.0,
    ) -> None:
        self._token = token
        self._session = session
        self._api_base = api_base.rstrip("/")
        self._semaphore = asyncio.Semaphore(max(1, concurrency))
        self._timeout = aiohttp.ClientTimeout(total=request_timeout)
        self.bot_id: int | None = None
        self.username: str = ""

    def _url(self, method: str) -> str:
        return f"{self._api_base}/bot{self._token}/{method}"

    async def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        _attempt: int = 0,
    ) -> Any:
        payload = {k: v for k, v in (params or {}).items() if v is not None}
        request_timeout = aiohttp.ClientTimeout(total=timeout) if timeout else self._timeout

        async with self._semaphore:
            try:
                async with self._session.post(self._url(method), json=payload, timeout=request_timeout) as resp:
                    status = resp.status
                    try:
                        data = await resp.json(content_type=None)
                    except Exception:
                        data = None
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                if _attempt < 1 and method not in {"getUpdates"}:
                    await asyncio.sleep(0.8)
                    return await self.call(method, params, timeout=timeout, _attempt=_attempt + 1)
                raise TelegramNetworkError(method, f"сетевая ошибка: {type(exc).__name__}") from exc

        if isinstance(data, dict) and data.get("ok") is True:
            return data.get("result")

        error_code = None
        description = ""
        retry_after = None
        if isinstance(data, dict):
            error_code = data.get("error_code")
            description = str(data.get("description") or "")
            parameters = data.get("parameters") or {}
            if isinstance(parameters, dict):
                retry_after = parameters.get("retry_after")
        if error_code is None:
            error_code = status

        if error_code == 429:
            wait = int(retry_after or 1) + 1
            if _attempt < 4:
                log.warning("Telegram %s: flood control, ждём %s с", method, wait)
                await asyncio.sleep(wait)
                return await self.call(method, params, timeout=timeout, _attempt=_attempt + 1)
        if isinstance(error_code, int) and error_code >= 500:
            if _attempt < 2:
                await asyncio.sleep(1.2 * (_attempt + 1))
                return await self.call(method, params, timeout=timeout, _attempt=_attempt + 1)
            raise TelegramServerError(method, description, code=error_code, retry_after=retry_after)

        exc_cls: type[TelegramError] = TelegramError
        if error_code == 400:
            exc_cls = TelegramNotFound if "not found" in description.lower() else TelegramBadRequest
        elif error_code == 401:
            exc_cls = TelegramForbidden
        elif error_code == 403:
            exc_cls = TelegramForbidden
        elif error_code == 409:
            exc_cls = TelegramConflict
        raise exc_cls(method, description, code=error_code, retry_after=retry_after)

    # ── методы Bot API ──────────────────────────────────────────────────────

    async def get_me(self) -> dict[str, Any]:
        me = await self.call("getMe")
        self.bot_id = int(me["id"])
        self.username = str(me.get("username") or "")
        return me

    async def delete_webhook(self, *, drop_pending_updates: bool = False) -> bool:
        return bool(await self.call("deleteWebhook", {"drop_pending_updates": drop_pending_updates}))

    async def set_my_commands(self, commands: list[dict[str, str]]) -> bool:
        return bool(await self.call("setMyCommands", {"commands": commands}))

    async def get_updates(
        self,
        *,
        offset: int | None = None,
        timeout: int = 25,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        return await self.call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": timeout,
                "allowed_updates": allowed_updates,
            },
            timeout=timeout + 15,
        )

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        link_preview_options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self.call(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": text,
                "disable_web_page_preview": True if link_preview_options is None else None,
                "link_preview_options": link_preview_options,
                "reply_markup": reply_markup,
            },
        )

    async def send_chat_action(self, chat_id: int, action: str = "typing") -> bool:
        return bool(await self.call("sendChatAction", {"chat_id": chat_id, "action": action}))

    async def get_chat(self, chat_id: int | str) -> dict[str, Any]:
        return await self.call("getChat", {"chat_id": chat_id})

    async def get_chat_member(self, chat_id: int | str, user_id: int) -> dict[str, Any]:
        return await self.call("getChatMember", {"chat_id": chat_id, "user_id": user_id})

    async def create_invoice_link(
        self,
        *,
        title: str,
        description: str,
        payload: str,
        currency: str,
        prices: list[dict[str, Any]],
        provider_token: str = "",
    ) -> str:
        result = await self.call(
            "createInvoiceLink",
            {
                "title": title[:32],
                "description": description[:255],
                "payload": payload[:128],
                "provider_token": provider_token,
                "currency": currency,
                "prices": prices,
            },
        )
        return str(result or "")

    async def answer_pre_checkout_query(
        self, pre_checkout_query_id: str, *, ok: bool, error_message: str | None = None
    ) -> bool:
        return bool(
            await self.call(
                "answerPreCheckoutQuery",
                {
                    "pre_checkout_query_id": pre_checkout_query_id,
                    "ok": ok,
                    "error_message": None if ok else (error_message or "Оплата недоступна")[:200],
                },
            )
        )


class InMemoryTelegramClient:
    """Поддельный клиент для DEV_MODE, unit-тестов и локального превью.

    Не обращается к сети. Подписки можно настраивать в тестах через `members`.
    """

    def __init__(self, *, bot_id: int = 5_000_000_000, username: str = "demo_bear_bot") -> None:
        self.bot_id = bot_id
        self.username = username
        self.sent_messages: list[dict[str, Any]] = []
        self.chat_actions: list[tuple[int, str]] = []
        # (chat_id, user_id) -> ChatMember; отсутствующие считаются подписанными.
        self.members: dict[tuple[int, int], dict[str, Any]] = {}
        self.chats: dict[int, dict[str, Any]] = {}
        self._next_chat_id = -1_001_000_000_000
        # Если задано — новые пользователи считаются НЕ подписанными на чаты.
        self.default_subscribed = True
        self.blocked_users: set[int] = set()
        self.commands: list[dict[str, str]] = []
        self.invoices: list[dict[str, Any]] = []
        self.pre_checkout_answers: list[dict[str, Any]] = []

    # ── служебные методы для тестов ───────────────────────────────────────

    def set_member(self, chat_id: int, user_id: int, status: str, *, is_member: bool | None = None) -> None:
        member: dict[str, Any] = {"status": status, "user": {"id": user_id}}
        if is_member is not None:
            member["is_member"] = is_member
        self.members[(chat_id, user_id)] = member

    def messages_to(self, user_id: int) -> list[dict[str, Any]]:
        return [m for m in self.sent_messages if m["chat_id"] == user_id]

    # ── интерфейс TelegramClient ────────────────────────────────────────────

    async def get_me(self) -> dict[str, Any]:
        return {"id": self.bot_id, "is_bot": True, "username": self.username, "first_name": "Demo Bear"}

    async def delete_webhook(self, *, drop_pending_updates: bool = False) -> bool:
        return True

    async def set_my_commands(self, commands: list[dict[str, str]]) -> bool:
        self.commands = commands
        return True

    async def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        link_preview_options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if chat_id in self.blocked_users:
            raise TelegramForbidden("sendMessage", "Forbidden: bot was blocked by the user", code=403)
        msg = {"chat_id": chat_id, "text": text, "reply_markup": reply_markup}
        self.sent_messages.append(msg)
        return {"message_id": len(self.sent_messages), "chat": {"id": chat_id}}

    async def send_chat_action(self, chat_id: int, action: str = "typing") -> bool:
        if chat_id in self.blocked_users:
            raise TelegramForbidden("sendChatAction", "Forbidden: bot was blocked by the user", code=403)
        self.chat_actions.append((chat_id, action))
        return True

    async def get_chat(self, chat_id: int | str) -> dict[str, Any]:
        if isinstance(chat_id, int) or (isinstance(chat_id, str) and chat_id.lstrip("-").isdigit()):
            numeric = int(chat_id)
            if numeric in self.chats:
                return dict(self.chats[numeric])
            if numeric > 0:
                raise TelegramBadRequest("getChat", "Bad Request: chat not found", code=400)
            chat = {"id": numeric, "type": "supergroup", "title": f"Чат {abs(numeric) % 10000}"}
            self.chats[numeric] = chat
            return dict(chat)

        raw = str(chat_id).strip()
        if raw.startswith("@"):
            raw = raw[1:]
        if not raw or not all(c.isalnum() or c == "_" for c in raw):
            raise TelegramBadRequest("getChat", "Bad Request: chat not found", code=400)
        # Стабильный отрицательный ID для @username (crc32, одинаковый между запусками).
        import zlib

        numeric = -1_001_000_000_000 - (zlib.crc32(raw.encode("utf-8")) % 1_000_000)
        chat = {
            "id": numeric,
            "type": "channel",
            "title": raw.replace("_", " ").title(),
            "username": raw,
        }
        self.chats.setdefault(numeric, chat)
        return dict(chat)

    async def get_chat_member(self, chat_id: int | str, user_id: int) -> dict[str, Any]:
        if isinstance(chat_id, str) and not chat_id.lstrip("-").isdigit():
            chat = await self.get_chat(chat_id)
            chat_id = int(chat["id"])
        cid = int(chat_id)
        if user_id == self.bot_id:
            return {"status": "administrator", "user": {"id": user_id}}
        if (cid, user_id) in self.members:
            return dict(self.members[(cid, user_id)])
        if user_id in self.blocked_users:
            # Для проверки блокировки используется send_chat_action, сюда не попадём.
            pass
        if self.default_subscribed:
            return {"status": "member", "user": {"id": user_id}}
        raise TelegramBadRequest("getChatMember", "Bad Request: user not found", code=400)

    async def create_invoice_link(
        self,
        *,
        title: str,
        description: str,
        payload: str,
        currency: str,
        prices: list[dict[str, Any]],
        provider_token: str = "",
    ) -> str:
        number = len(self.invoices) + 1
        invoice = {
            "title": title,
            "description": description,
            "payload": payload,
            "currency": currency,
            "prices": prices,
            "provider_token": provider_token,
            "url": f"https://t.me/{self.username}?invoice={number}",
        }
        self.invoices.append(invoice)
        return invoice["url"]

    async def answer_pre_checkout_query(
        self, pre_checkout_query_id: str, *, ok: bool, error_message: str | None = None
    ) -> bool:
        self.pre_checkout_answers.append(
            {"id": pre_checkout_query_id, "ok": ok, "error_message": error_message}
        )
        return True

    # Заглушка для getUpdates (в DEV_MODE поллинг не запускается).
    async def get_updates(self, **_: Any) -> list[dict[str, Any]]:
        return []
