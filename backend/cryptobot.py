"""Клиент Crypto Pay API (@CryptoBot) для оплаты участия в GRAM (TON)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp

log = logging.getLogger(__name__)

CRYPTOBOT_API_BASE = "https://pay.crypt.bot/api"


class CryptoBotError(Exception):
    """Ошибка Crypto Pay API или сети."""

    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class CryptoBotClient:
    """Небольшая обёртка над методами createInvoice и getInvoices."""

    def __init__(
        self,
        token: str,
        session: aiohttp.ClientSession | None = None,
        *,
        api_base: str = CRYPTOBOT_API_BASE,
        request_timeout: float = 25.0,
    ) -> None:
        self.token = (token or "").strip()
        self._session = session
        self._api_base = api_base.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=request_timeout)

    async def _call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        if not self.token:
            raise CryptoBotError("Не задан CRYPTOBOT_TOKEN")
        url = f"{self._api_base}/{method}"
        payload = {k: v for k, v in (params or {}).items() if v is not None}
        headers = {"Crypto-Pay-API-Token": self.token, "Accept": "application/json"}

        own_session = self._session is None
        session = self._session or aiohttp.ClientSession()
        try:
            async with session.post(url, json=payload, headers=headers, timeout=self._timeout) as resp:
                status = resp.status
                try:
                    data = await resp.json(content_type=None)
                except Exception:  # noqa: BLE001
                    data = None
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise CryptoBotError(f"Сетевая ошибка CryptoBot: {type(exc).__name__}") from exc
        finally:
            if own_session:
                await session.close()

        if not isinstance(data, dict):
            raise CryptoBotError(f"CryptoBot вернул некорректный ответ (HTTP {status})", code=status)
        if data.get("ok") is not True:
            error = data.get("error") or {}
            if isinstance(error, dict):
                description = str(error.get("name") or error.get("code") or "ошибка")
            else:
                description = str(error)
            raise CryptoBotError(f"CryptoBot: {description}", code=status)
        return data.get("result")

    async def create_invoice(
        self,
        *,
        asset: str,
        amount: str,
        description: str,
        payload: str,
        expires_in: int | None = None,
        allow_comments: bool = False,
        allow_anonymous: bool = True,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "currency_type": "crypto",
            "asset": asset,
            "amount": amount,
            "description": description[:1024],
            "payload": payload[:4096],
            "allow_comments": allow_comments,
            "allow_anonymous": allow_anonymous,
        }
        # expires_in в Crypto Pay API необязателен и не везде поддерживается —
        # передаём только если явно задан.
        if expires_in:
            params["expires_in"] = int(expires_in)
        result = await self._call("createInvoice", params)
        if not isinstance(result, dict):
            raise CryptoBotError("CryptoBot не вернул счёт")
        return result

    async def get_invoices(
        self,
        *,
        invoice_ids: list[int] | None = None,
        status: str | None = None,
        count: int | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if invoice_ids:
            params["invoice_ids"] = ",".join(str(int(i)) for i in invoice_ids)
        if status:
            params["status"] = status
        if count:
            params["count"] = int(count)
        result = await self._call("getInvoices", params)
        if isinstance(result, dict):
            items = result.get("items") or []
            return [item for item in items if isinstance(item, dict)]
        if isinstance(result, list):
            return [item for item in result if isinstance(item, dict)]
        return []

    async def get_me(self) -> dict[str, Any]:
        result = await self._call("getMe")
        return result if isinstance(result, dict) else {}


class InMemoryCryptoBotClient:
    """Поддельный CryptoBot для DEV_MODE и unit-тестов (без обращения к сети)."""

    def __init__(self, *, asset: str = "TON") -> None:
        self.asset = asset
        self.invoices: dict[int, dict[str, Any]] = {}
        self._next_id = 900001

    async def create_invoice(
        self,
        *,
        asset: str,
        amount: str,
        description: str,
        payload: str,
        expires_in: int | None = None,
        allow_comments: bool = False,
        allow_anonymous: bool = True,
    ) -> dict[str, Any]:
        invoice_id = self._next_id
        self._next_id += 1
        hash_part = f"IVdemo{invoice_id}"
        invoice: dict[str, Any] = {
            "invoice_id": invoice_id,
            "hash": hash_part,
            "currency_type": "crypto",
            "asset": asset,
            "amount": str(amount),
            "description": description,
            "payload": payload,
            "status": "active",
            "bot_invoice_url": f"https://t.me/CryptoBot?start={hash_part}",
            "mini_app_invoice_url": f"https://t.me/CryptoBot/app?startapp=invoice-{hash_part}&mode=compact",
            "pay_url": f"https://t.me/CryptoBot?start={hash_part}",
        }
        self.invoices[invoice_id] = invoice
        return dict(invoice)

    async def get_invoices(
        self,
        *,
        invoice_ids: list[int] | None = None,
        status: str | None = None,
        count: int | None = None,
    ) -> list[dict[str, Any]]:
        ids = set(int(i) for i in invoice_ids) if invoice_ids else set(self.invoices)
        items = [dict(self.invoices[i]) for i in sorted(ids) if i in self.invoices]
        if status:
            items = [item for item in items if item.get("status") == status]
        if count:
            items = items[: int(count)]
        return items

    async def get_me(self) -> dict[str, Any]:
        return {"app_id": 0, "name": "Demo CryptoBot"}
