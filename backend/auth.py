"""Проверка подлинности initData Telegram Mini App."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from typing import Any
from urllib.parse import parse_qsl

REF_PATTERN = re.compile(r"^ref_(\d{1,20})$")


class InitDataError(Exception):
    """initData отсутствует, повреждён, подделан или просрочен."""


def parse_referrer_id(start_param: str | None) -> int | None:
    """Достаёт Telegram ID пригласившего из startapp-параметра `ref_<id>`."""
    if not start_param:
        return None
    match = REF_PATTERN.match(start_param.strip())
    if not match:
        return None
    try:
        value = int(match.group(1))
    except ValueError:
        return None
    return value if value > 0 else None


def validate_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age_seconds: int = 86_400,
    now: float | None = None,
) -> dict[str, Any]:
    """Проверяет подпись initData и возвращает разобранные поля.

    Алгоритм из документации Telegram:
      secret_key = HMAC_SHA256(key="WebAppData", msg=bot_token)
      hash       = HMAC_SHA256(key=secret_key, msg=data_check_string)
    где data_check_string — все поля, кроме hash, отсортированные по ключу.
    """
    if not init_data or not isinstance(init_data, str):
        raise InitDataError("Пустые данные Telegram")

    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    except ValueError as exc:
        raise InitDataError("Некорректные данные Telegram") from exc

    data: dict[str, str] = {}
    for key, value in pairs:
        data[key] = value

    received_hash = data.pop("hash", "")
    if not received_hash:
        raise InitDataError("В данных Telegram нет подписи")

    data_check_string = "\n".join(f"{key}={data[key]}" for key in sorted(data))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calculated = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        raise InitDataError("Подпись Telegram не совпадает")

    current = time.time() if now is None else now
    try:
        auth_date = int(data.get("auth_date", "0"))
    except ValueError as exc:
        raise InitDataError("Некорректная дата авторизации") from exc
    if auth_date <= 0:
        raise InitDataError("В данных Telegram нет даты авторизации")
    if max_age_seconds > 0:
        if current - auth_date > max_age_seconds:
            raise InitDataError("Сессия Telegram устарела — переоткройте приложение")
        if auth_date - current > 300:
            raise InitDataError("Некорректная дата авторизации")

    raw_user = data.get("user")
    if not raw_user:
        raise InitDataError("В данных Telegram нет пользователя")
    try:
        user = json.loads(raw_user)
    except (TypeError, ValueError) as exc:
        raise InitDataError("Некорректные данные пользователя") from exc
    if not isinstance(user, dict) or not isinstance(user.get("id"), int) or user.get("id") <= 0:
        raise InitDataError("Некорректный идентификатор пользователя")

    return {
        "user": user,
        "auth_date": auth_date,
        "query_id": data.get("query_id"),
        "start_param": data.get("start_param") or data.get("startapp") or None,
        "chat_type": data.get("chat_type"),
        "chat_instance": data.get("chat_instance"),
        "raw": data,
    }


def build_init_data(user: dict[str, Any], bot_token: str, *, auth_date: int | None = None, **extra: str) -> str:
    """Собирает подписанную строку initData. Нужна для тестов и локальной отладки."""
    from urllib.parse import urlencode

    fields: dict[str, str] = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(user, separators=(",", ":"), ensure_ascii=False),
    }
    for key, value in extra.items():
        if value is not None:
            fields[key] = str(value)

    data_check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode(fields)
