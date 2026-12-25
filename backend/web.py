"""HTTP API для Mini App + раздача статики (docs/)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import unquote

from aiohttp import web

from .auth import InitDataError, validate_init_data
from .broadcast import BroadcastManager
from .config import Settings
from .services import GiveawayService, ServiceError
from .telegram import TelegramClient

log = logging.getLogger(__name__)

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

MAX_BROADCAST_LENGTH = 4096


class ApiError(Exception):
    def __init__(self, message: str, code: str = "bad_request", status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


@dataclass
class AuthContext:
    user: dict[str, Any]
    start_param: str | None
    via_dev: bool = False


def _json(payload: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, dumps=lambda obj: json.dumps(obj, ensure_ascii=False))


def _ok(**data: Any) -> web.Response:
    return _json({"ok": True, **data})


def _err(message: str, code: str, status: int) -> web.Response:
    return _json({"ok": False, "error": message, "code": code}, status=status)


def _as_int(value: Any, field: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ApiError(f"Поле «{field}» должно быть числом", code="bad_request") from exc


async def _read_json(request: web.Request) -> dict[str, Any]:
    if not request.can_read_body:
        return {}
    try:
        data = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise ApiError("Некорректный JSON в запросе", code="bad_json") from exc
    if not isinstance(data, dict):
        raise ApiError("Ожидался JSON-объект", code="bad_json")
    return data


def create_app(
    settings: Settings,
    service: GiveawayService,
    broadcast: BroadcastManager,
    *,
    docs_dir: Path | None = None,
) -> web.Application:
    docs_path = docs_dir if docs_dir is not None else settings.docs_dir

    # ── middleware ──────────────────────────────────────────────────────────

    def cors_headers(request: web.Request) -> dict[str, str]:
        origin = request.headers.get("Origin", "")
        allowed = settings.frontend_origins
        if "*" in allowed:
            allow_origin = "*"
        elif origin and origin.rstrip("/") in allowed:
            allow_origin = origin
        else:
            allow_origin = ""
        headers: dict[str, str] = {}
        if allow_origin:
            headers["Access-Control-Allow-Origin"] = allow_origin
            headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
            headers["Access-Control-Allow-Headers"] = (
                "Content-Type, X-Telegram-Init-Data, X-Dev-User, X-Dev-Start-Param"
            )
            headers["Access-Control-Max-Age"] = "86400"
            if allow_origin != "*":
                headers["Vary"] = "Origin"
        return headers

    @web.middleware
    async def error_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
        try:
            return await handler(request)
        except ApiError as exc:
            return _err(exc.message, exc.code, exc.status)
        except ServiceError as exc:
            return _err(exc.message, exc.code, exc.status)
        except web.HTTPException as exc:
            if request.path.startswith("/api/"):
                return _err(exc.reason or "Ошибка запроса", "http_error", exc.status)
            raise
        except Exception:  # noqa: BLE001
            log.exception("Необработанная ошибка на %s %s", request.method, request.path)
            return _err("Внутренняя ошибка сервера. Попробуйте ещё раз.", "internal", 500)

    @web.middleware
    async def cors_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
        if request.method == "OPTIONS":
            response: web.StreamResponse = web.Response(status=204)
        else:
            response = await handler(request)
        for key, value in cors_headers(request).items():
            response.headers[key] = value
        return response

    # ── авторизация ─────────────────────────────────────────────────────────

    async def authenticate_request(request: web.Request) -> AuthContext:
        header = (request.headers.get("X-Telegram-Init-Data") or "").strip()
        if header:
            try:
                parsed = validate_init_data(
                    header,
                    settings.bot_token,
                    max_age_seconds=settings.init_data_max_age_seconds,
                )
            except InitDataError as exc:
                raise ApiError(str(exc), code="invalid_init_data", status=401) from exc
            return AuthContext(user=parsed["user"], start_param=parsed.get("start_param"))

        if settings.dev_mode:
            raw_dev = request.headers.get("X-Dev-User")
            if raw_dev:
                try:
                    dev_user = json.loads(unquote(raw_dev))
                    if not isinstance(dev_user, dict) or not isinstance(dev_user.get("id"), int):
                        raise ValueError("bad dev user")
                except Exception as exc:  # noqa: BLE001
                    raise ApiError("Некорректный демо-пользователь", code="bad_dev_user", status=400) from exc
                return AuthContext(
                    user=dev_user,
                    start_param=request.headers.get("X-Dev-Start-Param") or None,
                    via_dev=True,
                )

        raise ApiError("Откройте приложение через Telegram", code="auth_required", status=401)

    async def require_admin(request: web.Request) -> AuthContext:
        ctx = await authenticate_request(request)
        if not service.is_admin(int(ctx.user["id"])):
            raise ApiError("Доступ только для администраторов", code="forbidden", status=403)
        return ctx

    async def state_for(ctx: AuthContext) -> dict[str, Any]:
        try:
            return await service.get_state(int(ctx.user["id"]))
        except ServiceError as exc:
            if exc.code != "not_found":
                raise
            # База могла быть пересоздана, пока приложение открыто — создаём профиль заново.
            return await service.authenticate_user(ctx.user, ctx.start_param)

    # ── публичные обработчики ───────────────────────────────────────────────

    async def health(request: web.Request) -> web.Response:
        return _ok(
            service="bear-giveaway",
            bot_username=service.bot_username,
            app_short_name=settings.app_short_name,
            demo_mode=settings.dev_mode,
        )

    async def api_auth(request: web.Request) -> web.Response:
        ctx = await authenticate_request(request)
        state = await service.authenticate_user(ctx.user, ctx.start_param)
        return _ok(state=state)

    async def api_state(request: web.Request) -> web.Response:
        ctx = await authenticate_request(request)
        return _ok(state=await state_for(ctx))

    async def api_check(request: web.Request) -> web.Response:
        ctx = await authenticate_request(request)
        user_id = int(ctx.user["id"])
        try:
            result = await service.check_subscriptions(user_id)
        except ServiceError as exc:
            if exc.code != "not_found":
                raise
            await service.authenticate_user(ctx.user, ctx.start_param)
            result = await service.check_subscriptions(user_id)
        # В конверте ответа всегда ok=true (запрос выполнен успешно), а результат
        # проверки подписки передаём в поле passed — иначе проваленная проверка
        # выглядела бы как ошибка API.
        payload = dict(result)
        passed = bool(payload.pop("ok", False))
        return _ok(passed=passed, **payload)

    async def ensure_profile(ctx: AuthContext) -> None:
        try:
            await service.get_state(int(ctx.user["id"]))
        except ServiceError as exc:
            if exc.code != "not_found":
                raise
            await service.authenticate_user(ctx.user, ctx.start_param)

    # ── оплата участия ──────────────────────────────────────────────────────

    async def payment_stars(request: web.Request) -> web.Response:
        ctx = await authenticate_request(request)
        await ensure_profile(ctx)
        result = await service.create_stars_invoice(int(ctx.user["id"]))
        return _ok(**result)

    async def payment_cryptobot(request: web.Request) -> web.Response:
        ctx = await authenticate_request(request)
        await ensure_profile(ctx)
        result = await service.create_cryptobot_invoice(int(ctx.user["id"]))
        return _ok(**result)

    async def payment_cryptobot_check(request: web.Request) -> web.Response:
        ctx = await authenticate_request(request)
        await ensure_profile(ctx)
        result = await service.check_cryptobot_payments(int(ctx.user["id"]))
        return _ok(**result)

    async def payment_dev_confirm(request: web.Request) -> web.Response:
        if not settings.dev_mode:
            raise ApiError("Доступно только в демо-режиме", code="not_found", status=404)
        ctx = await authenticate_request(request)
        await ensure_profile(ctx)
        result = await service.dev_confirm_payment(int(ctx.user["id"]))
        return _ok(**result)

    # ── админка ─────────────────────────────────────────────────────────────

    async def admin_settings(request: web.Request) -> web.Response:
        await require_admin(request)
        return _ok(settings=await service.admin_get_settings())

    async def admin_update_settings(request: web.Request) -> web.Response:
        await require_admin(request)
        data = await _read_json(request)
        fields: dict[str, Any] = {}
        for key in ("required_referrals", "payments_enabled", "price_stars", "price_gram"):
            if key in data:
                fields[key] = data[key]
        payload = await service.admin_update_settings(**fields)
        message = payload.pop("message", "Настройки сохранены")
        return _ok(settings=payload, message=message)

    async def admin_bears(request: web.Request) -> web.Response:
        await require_admin(request)
        return _ok(**await service.admin_get_bears())

    async def admin_issue(request: web.Request) -> web.Response:
        ctx = await require_admin(request)
        data = await _read_json(request)
        target_id = _as_int(data.get("user_id"), "user_id")
        result = await service.admin_issue_bear(target_id, int(ctx.user["id"]))
        return _ok(**result)

    async def admin_revoke(request: web.Request) -> web.Response:
        await require_admin(request)
        data = await _read_json(request)
        target_id = _as_int(data.get("user_id"), "user_id")
        result = await service.admin_revoke_bear(target_id)
        return _ok(**result)

    async def admin_chats(request: web.Request) -> web.Response:
        await require_admin(request)
        return _ok(**await service.admin_list_chats())

    async def admin_add_chat(request: web.Request) -> web.Response:
        ctx = await require_admin(request)
        data = await _read_json(request)
        raw_chat = data.get("chat")
        if not isinstance(raw_chat, str):
            raise ApiError("Укажите @username или ID канала/чата", code="chat_required")
        invite_link = data.get("invite_link") if isinstance(data.get("invite_link"), str) else None
        title = data.get("title") if isinstance(data.get("title"), str) else None
        result = await service.admin_add_chat(
            raw_chat,
            invite_link=invite_link,
            title=title,
            admin_id=int(ctx.user["id"]),
        )
        return _ok(**result)

    async def admin_remove_chat(request: web.Request) -> web.Response:
        await require_admin(request)
        try:
            chat_pk = int(request.match_info["chat_pk"])
        except (KeyError, ValueError) as exc:
            raise ApiError("Некорректный ID канала", code="bad_request") from exc
        return _ok(**await service.admin_remove_chat(chat_pk))

    async def admin_stats(request: web.Request) -> web.Response:
        await require_admin(request)
        return _ok(stats=await service.admin_stats())

    async def admin_admins(request: web.Request) -> web.Response:
        ctx = await require_admin(request)
        return _ok(**await service.admin_list_admins(int(ctx.user["id"])))

    async def admin_add_admin(request: web.Request) -> web.Response:
        ctx = await require_admin(request)
        data = await _read_json(request)
        raw = data.get("user")
        if raw is None:
            raw = data.get("user_id")
        if raw is None or not str(raw).strip():
            raise ApiError("Укажите Telegram ID или @username нового администратора", code="admin_required")
        if isinstance(raw, bool) or not isinstance(raw, (str, int)):
            raise ApiError("Укажите Telegram ID или @username нового администратора", code="bad_admin_ref")
        result = await service.admin_add_admin(str(raw), int(ctx.user["id"]))
        return _ok(**result)

    async def admin_remove_admin(request: web.Request) -> web.Response:
        ctx = await require_admin(request)
        try:
            target_id = int(request.match_info["user_id"])
        except (KeyError, ValueError) as exc:
            raise ApiError("Некорректный ID администратора", code="bad_request") from exc
        result = await service.admin_remove_admin(target_id, int(ctx.user["id"]))
        return _ok(**result)

    async def admin_broadcast_start(request: web.Request) -> web.Response:
        await require_admin(request)
        data = await _read_json(request)
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError("Введите текст сообщения", code="empty_text")
        text = text.strip()
        if len(text) > MAX_BROADCAST_LENGTH:
            raise ApiError(f"Сообщение длиннее {MAX_BROADCAST_LENGTH} символов", code="text_too_long")
        job, started = await broadcast.start(text)
        return _ok(job=job, started=started, message=None if started else "Рассылка уже идёт")

    async def admin_broadcast_current(request: web.Request) -> web.Response:
        await require_admin(request)
        return _ok(job=broadcast.current())

    async def admin_broadcast_job(request: web.Request) -> web.Response:
        await require_admin(request)
        job = broadcast.get_job(request.match_info.get("job_id", ""))
        if job is None:
            raise ApiError("Рассылка не найдена", code="not_found", status=404)
        return _ok(job=job)

    # ── статика ─────────────────────────────────────────────────────────────

    async def index(request: web.Request) -> web.StreamResponse:
        index_file = docs_path / "index.html"
        if index_file.is_file():
            response = web.FileResponse(index_file)
            response.headers["Cache-Control"] = "no-cache"
            return response
        return _json(
            {
                "ok": True,
                "service": "bear-giveaway",
                "message": "API работает. Mini App не найден в docs/ — укажите WEB-адрес в docs/js/config.js.",
            }
        )

    async def favicon(request: web.Request) -> web.StreamResponse:
        icon = docs_path / "assets" / "favicon.svg"
        if icon.is_file():
            return web.FileResponse(icon)
        raise web.HTTPNotFound()

    app = web.Application(middlewares=[cors_middleware, error_middleware], client_max_size=1024 * 1024)

    app.router.add_get("/api/health", health)
    app.router.add_post("/api/auth", api_auth)
    app.router.add_get("/api/state", api_state)
    app.router.add_post("/api/check", api_check)

    app.router.add_post("/api/payment/stars", payment_stars)
    app.router.add_post("/api/payment/cryptobot", payment_cryptobot)
    app.router.add_post("/api/payment/cryptobot/check", payment_cryptobot_check)
    app.router.add_post("/api/payment/dev-confirm", payment_dev_confirm)

    app.router.add_get("/api/admin/settings", admin_settings)
    app.router.add_post("/api/admin/settings", admin_update_settings)
    app.router.add_get("/api/admin/bears", admin_bears)
    app.router.add_post("/api/admin/bears/issue", admin_issue)
    app.router.add_post("/api/admin/bears/revoke", admin_revoke)
    app.router.add_get("/api/admin/chats", admin_chats)
    app.router.add_post("/api/admin/chats", admin_add_chat)
    app.router.add_delete("/api/admin/chats/{chat_pk}", admin_remove_chat)
    app.router.add_get("/api/admin/stats", admin_stats)
    app.router.add_get("/api/admin/admins", admin_admins)
    app.router.add_post("/api/admin/admins", admin_add_admin)
    app.router.add_delete("/api/admin/admins/{user_id}", admin_remove_admin)
    app.router.add_post("/api/admin/broadcast", admin_broadcast_start)
    app.router.add_get("/api/admin/broadcast/current", admin_broadcast_current)
    app.router.add_get("/api/admin/broadcast/{job_id}", admin_broadcast_job)

    app.router.add_get("/", index)
    app.router.add_get("/favicon.ico", favicon)
    for prefix in ("assets", "css", "js"):
        directory = docs_path / prefix
        if directory.is_dir():
            app.router.add_static(f"/{prefix}/", directory, name=prefix, append_version=False)

    return app
