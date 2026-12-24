from __future__ import annotations

import json
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from backend.auth import build_init_data
from backend.broadcast import BroadcastManager
from backend.telegram import TelegramBadRequest, TelegramError, TelegramForbidden
from backend.web import create_app
from conftest import ADMIN_ID, tg_user

TOKEN = "123456:TEST_TOKEN"


# ── вспомогательные штуки ────────────────────────────────────────────────────


def make_docs(tmp_path: Path) -> Path:
    docs = tmp_path / "docs"
    (docs / "assets").mkdir(parents=True, exist_ok=True)
    (docs / "css").mkdir(parents=True, exist_ok=True)
    (docs / "js").mkdir(parents=True, exist_ok=True)
    (docs / "index.html").write_text("<!doctype html><html><body>Мишка</body></html>", encoding="utf-8")
    (docs / "assets" / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    (docs / "css" / "styles.css").write_text("body{color:#000}", encoding="utf-8")
    (docs / "js" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    return docs


def dev_headers(uid: int, *, first_name: str = "Тест", username: str | None = None, start_param: str | None = None) -> dict:
    user = tg_user(uid, first_name=first_name, username=username)
    headers = {"X-Dev-User": quote(json.dumps(user, ensure_ascii=False))}
    if start_param:
        headers["X-Dev-Start-Param"] = start_param
    return headers


def init_headers(uid: int, *, first_name: str = "Тест", username: str | None = None, start_param: str | None = None) -> dict:
    user = tg_user(uid, first_name=first_name, username=username)
    raw = build_init_data(user, TOKEN, start_param=start_param)
    return {"X-Telegram-Init-Data": raw}


@asynccontextmanager
async def build_web(env, settings):
    docs = make_docs(Path(settings.docs_dir).parent)
    broadcast = BroadcastManager(
        env.sessions,
        env.tg,
        settings.admin_ids,
        app_link=env.service.app_link(),
        on_blocked=env.service.mark_bot_blocked,
        delay_seconds=0,
        admin_ids_provider=env.service.all_admin_ids,
    )
    app = create_app(settings, env.service, broadcast, docs_dir=docs)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        yield SimpleNamespace(client=client, broadcast=broadcast, settings=settings, docs=docs)
    finally:
        await client.close()


@pytest_asyncio.fixture
async def web_env(env, tmp_path):
    settings = replace(env.settings, dev_mode=True, docs_dir=tmp_path / "docs")
    async with build_web(env, settings) as web:
        yield web


# ── здоровье, статика, CORS ──────────────────────────────────────────────────


async def test_health_and_static_files(web_env):
    client = web_env.client

    resp = await client.get("/api/health")
    assert resp.status == 200
    data = await resp.json()
    assert data == {
        "ok": True,
        "service": "bear-giveaway",
        "bot_username": "test_bot",
        "app_short_name": "app",
        "demo_mode": True,
    }

    resp = await client.get("/")
    assert resp.status == 200
    assert resp.headers["Cache-Control"] == "no-cache"
    assert "Мишка" in await resp.text()

    resp = await client.get("/css/styles.css")
    assert resp.status == 200
    assert "color" in await resp.text()

    resp = await client.get("/js/app.js")
    assert resp.status == 200

    resp = await client.get("/favicon.ico")
    assert resp.status == 200
    assert "<svg" in await resp.text()

    resp = await client.get("/api/unknown")
    assert resp.status == 404
    data = await resp.json()
    assert data["ok"] is False
    assert data["code"] == "http_error"


async def test_cors_wildcard_and_options(web_env):
    client = web_env.client
    resp = await client.options(
        "/api/auth",
        headers={
            "Origin": "https://example.github.io",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type, X-Telegram-Init-Data",
        },
    )
    assert resp.status == 204
    assert resp.headers["Access-Control-Allow-Origin"] == "*"
    allowed = resp.headers["Access-Control-Allow-Headers"]
    assert "X-Telegram-Init-Data" in allowed
    assert "X-Dev-User" in allowed

    resp = await client.get("/api/health", headers={"Origin": "https://example.github.io"})
    assert resp.headers["Access-Control-Allow-Origin"] == "*"


async def test_cors_explicit_origin_list(env, tmp_path):
    settings = replace(
        env.settings,
        dev_mode=True,
        docs_dir=tmp_path / "docs",
        frontend_origins=frozenset({"https://alice.github.io"}),
    )
    async with build_web(env, settings) as web:
        client = web.client
        resp = await client.get("/api/health", headers={"Origin": "https://alice.github.io"})
        assert resp.headers["Access-Control-Allow-Origin"] == "https://alice.github.io"
        assert resp.headers["Vary"] == "Origin"

        resp = await client.get("/api/health", headers={"Origin": "https://evil.example"})
        assert "Access-Control-Allow-Origin" not in resp.headers


# ── авторизация ──────────────────────────────────────────────────────────────


async def test_auth_required_without_headers(web_env):
    resp = await web_env.client.get("/api/state")
    assert resp.status == 401
    data = await resp.json()
    assert data["ok"] is False
    assert data["code"] == "auth_required"


async def test_bad_dev_user_header(web_env):
    client = web_env.client
    for raw in ("not-json", quote(json.dumps({"first_name": "Без id"})), quote(json.dumps([1, 2, 3]))):
        resp = await client.post("/api/auth", headers={"X-Dev-User": raw})
        assert resp.status == 400
        data = await resp.json()
        assert data["ok"] is False
        assert data["code"] == "bad_dev_user"


async def test_dev_headers_do_not_work_when_dev_mode_off(env, tmp_path):
    settings = replace(env.settings, dev_mode=False, docs_dir=tmp_path / "docs")
    async with build_web(env, settings) as web:
        resp = await web.client.post("/api/auth", headers=dev_headers(5001))
        assert resp.status == 401
        data = await resp.json()
        assert data["code"] == "auth_required"


async def test_signed_init_data_flow_and_referrals(env, tmp_path):
    settings = replace(env.settings, dev_mode=False, docs_dir=tmp_path / "docs")
    async with build_web(env, settings) as web:
        client, tg = web.client, env.tg

        # Админ входит по подписанному initData и добавляет два обязательных чата.
        admin = init_headers(ADMIN_ID, first_name="Админ")
        resp = await client.get("/api/state", headers=admin)
        # Профиля ещё нет — state_for создаёт его сам.
        assert resp.status == 200
        admin_state = (await resp.json())["state"]
        assert admin_state["is_admin"] is True
        assert admin_state["account_ok"] is True

        resp = await client.post("/api/admin/chats", json={"chat": "@chan_one"}, headers=admin)
        assert resp.status == 200
        chat_one = (await resp.json())["chat"]
        assert chat_one["type"] == "channel"
        assert chat_one["link"] == "https://t.me/chan_one"

        resp = await client.post(
            "/api/admin/chats",
            json={"chat": "-1001234567890", "invite_link": "https://t.me/+hash", "title": "Закрытый чат"},
            headers=admin,
        )
        assert resp.status == 200
        chat_two = (await resp.json())["chat"]
        assert chat_two["type"] == "supergroup"
        assert chat_two["title"] == "Закрытый чат"

        resp = await client.get("/api/admin/chats", headers=admin)
        chats = (await resp.json())["chats"]
        assert [c["title"] for c in chats] == ["Chan One", "Закрытый чат"]

        # Друг приходит по реферальной ссылке админа (start_param внутри initData).
        friend = init_headers(6001, first_name="Друг", start_param=f"ref_{ADMIN_ID}")
        resp = await client.post("/api/auth", json={}, headers=friend)
        assert resp.status == 200
        friend_state = (await resp.json())["state"]
        assert friend_state["user"]["id"] == 6001
        assert friend_state["subscriptions_ok"] is False
        assert friend_state["qualified_referrals"] == 0
        assert friend_state["status"] == "in_progress"

        # Пока друг не нажал «Проверить», у админа он только в ожидающих.
        resp = await client.get("/api/state", headers=admin)
        admin_state = (await resp.json())["state"]
        assert admin_state["pending_referrals"] == 1
        assert admin_state["qualified_referrals"] == 0

        # Друг не подписан на первый канал — проверка не проходит, но это не ошибка API.
        tg.set_member(chat_one["chat_id"], 6001, "left")
        resp = await client.post("/api/check", json={}, headers=friend)
        assert resp.status == 200
        data = await resp.json()
        assert data["ok"] is True
        assert data["passed"] is False
        assert data["reason"] == "not_subscribed"
        assert [m["title"] for m in data["missing"]] == ["Chan One"]
        assert data["state"]["subscriptions_ok"] is False

        # Подписался на всё — проверка проходит, друг засчитывается.
        tg.set_member(chat_one["chat_id"], 6001, "member")
        tg.set_member(chat_two["chat_id"], 6001, "member")
        resp = await client.post("/api/check", json={}, headers=friend)
        data = await resp.json()
        assert data["ok"] is True
        assert data["passed"] is True
        assert data["reason"] == "ok"
        assert data["state"]["subscriptions_ok"] is True

        # Первый друг засчитан (нужно 2) — статус всё ещё in_progress.
        resp = await client.get("/api/state", headers=admin)
        admin_state = (await resp.json())["state"]
        assert admin_state["qualified_referrals"] == 1
        assert admin_state["pending_referrals"] == 0
        assert admin_state["status"] == "in_progress"

        # Второй друг.
        friend2 = init_headers(6002, first_name="Друг 2", start_param=f"ref_{ADMIN_ID}")
        await client.post("/api/auth", json={}, headers=friend2)
        resp = await client.post("/api/check", json={}, headers=friend2)
        assert (await resp.json())["passed"] is True

        # Админ подтвердил свою подписку и получил 2 друзей → ready.
        resp = await client.post("/api/check", json={}, headers=admin)
        assert (await resp.json())["passed"] is True
        resp = await client.get("/api/state", headers=admin)
        admin_state = (await resp.json())["state"]
        assert admin_state["qualified_referrals"] == 2
        assert admin_state["status"] == "ready"

        # Битый initData → 401 invalid_init_data.
        bad = dict(init_headers(6001))
        bad["X-Telegram-Init-Data"] = bad["X-Telegram-Init-Data"] + "tampered"
        resp = await client.get("/api/state", headers=bad)
        assert resp.status == 401
        assert (await resp.json())["code"] == "invalid_init_data"


# ── проверка подписки и ошибки Telegram ──────────────────────────────────────


async def test_check_endpoint_creates_profile_and_handles_telegram_errors(web_env, env):
    client, tg = web_env.client, env.tg
    admin = dev_headers(ADMIN_ID)
    await client.post("/api/auth", json={}, headers=admin)
    await client.post("/api/admin/chats", json={"chat": "@chan_one"}, headers=admin)
    await client.post("/api/admin/chats", json={"chat": "@chan_two"}, headers=admin)

    # /api/check без предварительного /api/auth сам создаёт профиль.
    fresh = dev_headers(7001)
    resp = await client.post("/api/check", json={}, headers=fresh)
    data = await resp.json()
    assert resp.status == 200
    assert data["passed"] is True
    assert data["state"]["user"]["id"] == 7001

    # Telegram вернул ошибку по одному из каналов — reason=check_error, не 500.
    calls = {"n": 0}
    original = tg.get_chat_member

    async def flaky(chat_id, user_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TelegramError("getChatMember", "Internal Server Error", code=500)
        return await original(chat_id, user_id)

    tg.get_chat_member = flaky
    resp = await client.post("/api/check", json={}, headers=dev_headers(7002))
    data = await resp.json()
    assert resp.status == 200
    assert data["ok"] is True
    assert data["passed"] is False
    assert data["reason"] == "check_error"
    assert len(data["errors"]) == 1
    assert data["state"]["subscriptions_ok"] is False

    # «user not found» от getChatMember тоже означает «не подписан».
    tg.default_subscribed = False

    async def not_found(chat_id, user_id):
        raise TelegramBadRequest("getChatMember", "Bad Request: user not found", code=400)

    tg.get_chat_member = not_found
    resp = await client.post("/api/check", json={}, headers=dev_headers(7003))
    data = await resp.json()
    assert data["passed"] is False
    assert data["reason"] == "not_subscribed"
    assert len(data["missing"]) == 2


# ── админка ──────────────────────────────────────────────────────────────────


async def test_admin_endpoints_require_admin(web_env):
    client = web_env.client
    user = dev_headers(5001)
    await client.post("/api/auth", json={}, headers=user)

    calls = [
        ("get", "/api/admin/bears", None),
        ("get", "/api/admin/chats", None),
        ("get", "/api/admin/stats", None),
        ("get", "/api/admin/admins", None),
        ("get", "/api/admin/broadcast/current", None),
        ("post", "/api/admin/bears/issue", {"user_id": 5001}),
        ("post", "/api/admin/bears/revoke", {"user_id": 5001}),
        ("post", "/api/admin/chats", {"chat": "@x"}),
        ("delete", "/api/admin/chats/1", None),
        ("post", "/api/admin/chats", {"chat": "@x"}),
        ("post", "/api/admin/admins", {"user": "5001"}),
        ("delete", "/api/admin/admins/5001", None),
        ("post", "/api/admin/broadcast", {"text": "привет"}),
    ]
    for method, path, body in calls:
        if method == "get":
            resp = await client.get(path, headers=user)
        elif method == "post":
            resp = await client.post(path, json=body, headers=user)
        else:
            resp = await client.delete(path, headers=user)
        assert resp.status == 403, (method, path, resp.status)
        data = await resp.json()
        assert data["ok"] is False
        assert data["code"] == "forbidden"


async def test_admin_bears_chats_stats_flow(web_env, env):
    client, tg = web_env.client, env.tg
    admin = dev_headers(ADMIN_ID)
    await client.post("/api/auth", json={}, headers=admin)

    # Добавление чатов: валидация и нормализация.
    resp = await client.post("/api/admin/chats", json={}, headers=admin)
    assert resp.status == 400
    assert (await resp.json())["code"] == "chat_required"

    resp = await client.post("/api/admin/chats", json={"chat": "-100777"}, headers=admin)
    assert resp.status == 400
    assert (await resp.json())["ok"] is False

    # Ссылку-приглашение нельзя вставить в поле «Канал или чат» — нужен ID.
    resp = await client.post("/api/admin/chats", json={"chat": "https://t.me/+invitehash"}, headers=admin)
    assert resp.status == 400
    assert (await resp.json())["code"] == "invite_link_not_supported"

    resp = await client.post("/api/admin/chats", json={"chat": "@chan_one"}, headers=admin)
    assert resp.status == 200
    created = await resp.json()
    chat1 = created["chat"]
    assert created["updated"] is False
    assert created["reset_checks"] is True

    resp = await client.post(
        "/api/admin/chats",
        json={"chat": "-100555000111", "invite_link": "https://t.me/+invitehash", "title": "Чат по ссылке"},
        headers=admin,
    )
    assert resp.status == 200
    chat2 = (await resp.json())["chat"]
    assert chat2["type"] == "supergroup"
    assert chat2["title"] == "Чат по ссылке"
    assert chat2["link"] == "https://t.me/+invitehash"

    # Повторное добавление того же канала не создаёт дубликат, а обновляет запись.
    resp = await client.post("/api/admin/chats", json={"chat": "@chan_one", "title": "Новое имя"}, headers=admin)
    assert resp.status == 200
    updated = await resp.json()
    assert updated["updated"] is True
    assert updated["reset_checks"] is False
    assert updated["chat"]["id"] == chat1["id"]
    assert updated["chat"]["title"] == "Новое имя"
    assert len(updated["chats"]) == 2

    # Реферер и два друга.
    await client.post("/api/auth", json={}, headers=admin)
    await client.post("/api/check", json={}, headers=admin)
    referrer = dev_headers(5001, first_name="Иван")
    await client.post("/api/auth", json={}, headers=referrer)
    await client.post("/api/check", json={}, headers=referrer)
    for fid in (6001, 6002):
        fh = dev_headers(fid, start_param="ref_5001")
        await client.post("/api/auth", json={}, headers=fh)
        resp = await client.post("/api/check", json={}, headers=fh)
        assert (await resp.json())["passed"] is True

    # Кому надо выдать мишку.
    resp = await client.get("/api/admin/bears", headers=admin)
    bears = await resp.json()
    assert bears["ok"] is True
    assert [u["id"] for u in bears["ready"]] == [5001]
    assert bears["issued"] == []

    # Выдать мишку: не тому пользователю — ошибка, тому — успех и уведомление.
    resp = await client.post("/api/admin/bears/issue", json={"user_id": "abc"}, headers=admin)
    assert resp.status == 400
    resp = await client.post("/api/admin/bears/issue", json={"user_id": 6001}, headers=admin)
    assert resp.status == 409
    assert (await resp.json())["code"] == "not_eligible"
    resp = await client.post("/api/admin/bears/issue", json={"user_id": 404404}, headers=admin)
    assert resp.status == 404
    resp = await client.post("/api/admin/bears/issue", json={"user_id": 5001}, headers=admin)
    assert resp.status == 200
    data = await resp.json()
    assert data["ok"] is True
    assert any("мишк" in m["text"].lower() for m in tg.messages_to(5001))

    # Пользователь видит статус issued.
    resp = await client.get("/api/state", headers=referrer)
    state = (await resp.json())["state"]
    assert state["issued_bear"] is True
    assert state["status"] == "issued"

    resp = await client.get("/api/admin/bears", headers=admin)
    bears = await resp.json()
    assert bears["ready"] == []
    assert [u["id"] for u in bears["issued"]] == [5001]

    # Отмена выдачи.
    resp = await client.post("/api/admin/bears/revoke", json={"user_id": 5001}, headers=admin)
    assert resp.status == 200
    resp = await client.get("/api/state", headers=referrer)
    state = (await resp.json())["state"]
    assert state["issued_bear"] is False
    assert state["status"] == "ready"

    # Статистика.
    resp = await client.get("/api/admin/stats", headers=admin)
    stats = (await resp.json())["stats"]
    assert stats["total_users"] >= 4
    assert stats["qualified_referrals"] == 2
    assert stats["issued_bears"] == 0
    assert stats["ready_for_bear"] >= 1
    assert stats["required_chats"] == 2
    assert stats["required_referrals"] == 2
    assert stats["max_user_id"] == 8_000_000_000
    assert stats["top_referrers"][0]["id"] == 5001

    # Удаление чата: все неподтверждённые снова должны нажать «Проверить».
    resp = await client.delete(f"/api/admin/chats/{chat1['id']}", headers=admin)
    assert resp.status == 200
    resp = await client.delete(f"/api/admin/chats/{chat1['id']}", headers=admin)
    assert resp.status == 404
    resp = await client.get("/api/admin/chats", headers=admin)
    chats = (await resp.json())["chats"]
    assert [c["id"] for c in chats] == [chat2["id"]]


async def test_admin_management_endpoints(web_env, env):
    client, tg, service = web_env.client, env.tg, env.service
    admin = dev_headers(ADMIN_ID, first_name="Главный")
    await client.post("/api/auth", json={}, headers=admin)

    # Обычный пользователь уже открывал приложение — его можно добавить по @username.
    helper = dev_headers(9001, first_name="Помощник", username="helper")
    helper_state = (await (await client.post("/api/auth", json={}, headers=helper)).json())["state"]
    assert helper_state["is_admin"] is False
    assert (await client.get("/api/admin/admins", headers=helper)).status == 403

    resp = await client.get("/api/admin/admins", headers=admin)
    data = await resp.json()
    assert data["ok"] is True
    assert data["env_admin_ids"] == [ADMIN_ID]
    assert [a["id"] for a in data["admins"]] == [ADMIN_ID]
    assert data["admins"][0]["source"] == "env"
    assert data["admins"][0]["removable"] is False
    assert data["admins"][0]["is_self"] is True

    resp = await client.post("/api/admin/admins", json={"user": "@helper"}, headers=admin)
    assert resp.status == 200
    added = await resp.json()
    assert added["message"] == "Администратор добавлен"
    assert [a["id"] for a in added["admins"]] == [ADMIN_ID, 9001]
    panel_admin = added["admins"][1]
    assert panel_admin["source"] == "panel"
    assert panel_admin["removable"] is True
    assert panel_admin["username"] == "helper"
    assert panel_admin["is_self"] is False
    assert any("права администратора" in m["text"] for m in tg.messages_to(9001))

    # Новый админ сразу получает доступ к API и видит кнопку «Админ» в состоянии.
    resp = await client.get("/api/state", headers=helper)
    assert (await resp.json())["state"]["is_admin"] is True
    resp = await client.get("/api/admin/admins", headers=helper)
    assert resp.status == 200
    helper_view = await resp.json()
    me = next(a for a in helper_view["admins"] if a["id"] == 9001)
    assert me["is_self"] is True
    assert (await client.get("/api/admin/stats", headers=helper)).status == 200

    # Валидация.
    resp = await client.post("/api/admin/admins", json={}, headers=admin)
    assert resp.status == 400 and (await resp.json())["code"] == "admin_required"
    resp = await client.post("/api/admin/admins", json={"user": True}, headers=admin)
    assert resp.status == 400 and (await resp.json())["code"] == "bad_admin_ref"
    resp = await client.post("/api/admin/admins", json={"user": "???"}, headers=admin)
    assert resp.status == 400 and (await resp.json())["code"] == "bad_admin_ref"
    resp = await client.post("/api/admin/admins", json={"user": "9001"}, headers=admin)
    assert resp.status == 409 and (await resp.json())["code"] == "admin_exists"
    resp = await client.post("/api/admin/admins", json={"user": "@ghost_user"}, headers=admin)
    assert resp.status == 404 and (await resp.json())["code"] == "admin_user_not_found"

    # Нельзя снять самого себя (панельного админа) и админа из ADMIN_IDS.
    resp = await client.delete("/api/admin/admins/9001", headers=helper)
    assert resp.status == 400 and (await resp.json())["code"] == "cannot_remove_self"
    resp = await client.delete(f"/api/admin/admins/{ADMIN_ID}", headers=helper)
    assert resp.status == 400 and (await resp.json())["code"] == "env_admin"

    # Добавление по числовому ID (пользователь ещё не заходил) + исключение из антифрода.
    resp = await client.post("/api/admin/admins", json={"user": 8_000_000_009}, headers=admin)
    assert resp.status == 200
    data = await resp.json()
    assert [a["id"] for a in data["admins"]] == [ADMIN_ID, 9001, 8_000_000_009]
    new_admin = dev_headers(8_000_000_009, first_name="Новичок")
    resp = await client.get("/api/state", headers=new_admin)
    state = (await resp.json())["state"]
    assert state["is_admin"] is True
    assert state["account_ok"] is True

    # Снятие админа сразу закрывает доступ.
    resp = await client.delete("/api/admin/admins/9001", headers=admin)
    assert resp.status == 200
    data = await resp.json()
    assert data["message"] == "Администратор снят"
    assert [a["id"] for a in data["admins"]] == [ADMIN_ID, 8_000_000_009]
    resp = await client.get("/api/admin/admins", headers=helper)
    assert resp.status == 403
    resp = await client.get("/api/state", headers=helper)
    assert (await resp.json())["state"]["is_admin"] is False
    resp = await client.delete("/api/admin/admins/9001", headers=admin)
    assert resp.status == 404 and (await resp.json())["code"] == "not_found"
    resp = await client.delete("/api/admin/admins/not-a-number", headers=admin)
    assert resp.status == 400

    # Рассылка не уходит администраторам, добавленным через панель, но уходит остальным.
    resp = await client.post("/api/admin/broadcast", json={"text": "Привет"}, headers=admin)
    assert resp.status == 200
    await web_env.broadcast.wait()
    assert not [m for m in tg.messages_to(8_000_000_009) if m["text"] == "Привет"]
    assert [m for m in tg.messages_to(9001) if m["text"] == "Привет"]


async def test_join_request_pending_flow_via_web(web_env, env):
    client, tg, service = web_env.client, env.tg, env.service
    admin = dev_headers(ADMIN_ID)
    await client.post("/api/auth", json={}, headers=admin)
    chat1 = (await (await client.post("/api/admin/chats", json={"chat": "@chan_req"}, headers=admin)).json())["chat"]
    chat2 = (await (await client.post("/api/admin/chats", json={"chat": "@chan_two"}, headers=admin)).json())["chat"]

    user = dev_headers(6001, first_name="Заявитель")
    await client.post("/api/auth", json={}, headers=user)
    tg.default_subscribed = False
    tg.set_member(chat2["chat_id"], 6001, "member")
    await service.handle_join_request(
        {"chat": {"id": chat1["chat_id"], "title": chat1["title"], "type": "channel"}, "from": {"id": 6001}}
    )

    # Состояние показывает заявку, проверка не пропускает и возвращает reason=pending_approval.
    resp = await client.get("/api/state", headers=user)
    state = (await resp.json())["state"]
    assert state["pending_chat_ids"] == [chat1["id"]]
    assert state["subscriptions_ok"] is False

    resp = await client.post("/api/check", json={}, headers=user)
    data = await resp.json()
    assert data["ok"] is True
    assert data["passed"] is False
    assert data["reason"] == "pending_approval"
    assert data["pending"] == [{"id": chat1["id"], "title": "Chan Req"}]
    assert data["missing"] == []
    assert data["state"]["pending_chat_ids"] == [chat1["id"]]

    # Канал одобрил заявку: chat_member subscribed + подписка на второй канал → проверка проходит.
    tg.set_member(chat1["chat_id"], 6001, "member")
    tg.set_member(chat2["chat_id"], 6001, "member")
    await service.handle_chat_member_update(
        {
            "chat": {"id": chat1["chat_id"], "title": chat1["title"]},
            "from": {"id": ADMIN_ID},
            "old_chat_member": {"status": "left", "user": {"id": 6001}},
            "new_chat_member": {"status": "member", "user": {"id": 6001}},
        }
    )
    resp = await client.get("/api/state", headers=user)
    assert (await resp.json())["state"]["pending_chat_ids"] == []
    resp = await client.post("/api/check", json={}, headers=user)
    data = await resp.json()
    assert data["passed"] is True
    assert data["reason"] == "ok"
    assert data["state"]["subscriptions_ok"] is True


# ── рассылка ─────────────────────────────────────────────────────────────────


async def test_broadcast_validation_and_lifecycle(web_env, env):
    client, tg, service = web_env.client, env.tg, env.service
    admin = dev_headers(ADMIN_ID)
    await client.post("/api/auth", json={}, headers=admin)

    for uid in (7001, 7002, 7003):
        await client.post("/api/auth", json={}, headers=dev_headers(uid, first_name=f"Юзер {uid}"))

    # Валидация текста.
    resp = await client.post("/api/admin/broadcast", json={"text": "   "}, headers=admin)
    assert resp.status == 400
    assert (await resp.json())["code"] == "empty_text"
    resp = await client.post("/api/admin/broadcast", json={"text": "x" * 4097}, headers=admin)
    assert resp.status == 400
    assert (await resp.json())["code"] == "text_too_long"

    # До запуска текущей рассылки нет.
    resp = await client.get("/api/admin/broadcast/current", headers=admin)
    assert (await resp.json())["job"] is None
    resp = await client.get("/api/admin/broadcast/nope", headers=admin)
    assert resp.status == 404

    # 7002 заблокировал бота: рассылка шлёт остальным, а его помечает bot_blocked.
    tg.blocked_users.add(7002)
    resp = await client.post("/api/admin/broadcast", json={"text": "Привет всем!"}, headers=admin)
    assert resp.status == 200
    data = await resp.json()
    assert data["started"] is True
    assert data["message"] is None
    job_id = data["job"]["id"]

    await web_env.broadcast.wait()

    resp = await client.get(f"/api/admin/broadcast/{job_id}", headers=admin)
    job = (await resp.json())["job"]
    assert job["status"] == "done"
    assert job["total"] == 3
    assert job["processed"] == 3
    assert job["sent"] == 2
    assert job["blocked"] == 1
    assert job["failed"] == 0
    assert job["finished_at"] is not None

    # Админам рассылка не приходит, остальным — приходит с кнопкой на Mini App.
    assert tg.messages_to(ADMIN_ID) == []
    for uid in (7001, 7003):
        msgs = [m for m in tg.messages_to(uid) if m["text"] == "Привет всем!"]
        assert len(msgs) == 1
        markup = msgs[0]["reply_markup"]
        assert markup["inline_keyboard"][0][0]["url"] == "https://t.me/test_bot/app"
        assert "Открыть раздачу" in markup["inline_keyboard"][0][0]["text"]

    # Заблокировавший бота помечен и больше не получает рассылок.
    resp = await client.get("/api/admin/stats", headers=admin)
    stats = (await resp.json())["stats"]
    assert stats["bot_blocked_users"] == 1

    resp = await client.get("/api/admin/broadcast/current", headers=admin)
    assert (await resp.json())["job"]["id"] == job_id

    # Пользователь разблокировал бота (событие my_chat_member) — снова получает рассылки.
    tg.blocked_users.discard(7002)
    await service.handle_my_chat_member_update(
        {"chat": {"type": "private", "id": 7002}, "from": {"id": 7002}, "new_chat_member": {"status": "member"}}
    )
    resp = await client.get("/api/admin/stats", headers=admin)
    stats = (await resp.json())["stats"]
    assert stats["bot_blocked_users"] == 0

    web_env.broadcast.delay_seconds = 0.05
    try:
        resp = await client.post("/api/admin/broadcast", json={"text": "Второй заход"}, headers=admin)
        first = await resp.json()
        assert first["started"] is True

        # Пока идёт первая — вторая не запускается.
        resp = await client.post("/api/admin/broadcast", json={"text": "Дубликат"}, headers=admin)
        second = await resp.json()
        assert second["started"] is False
        assert second["job"]["id"] == first["job"]["id"]
        assert second["message"]
    finally:
        await web_env.broadcast.wait()
        web_env.broadcast.delay_seconds = 0

    # 7002 теперь без bot_blocked и снова в списке получателей.
    resp = await client.get(f"/api/admin/broadcast/{first['job']['id']}", headers=admin)
    job2 = (await resp.json())["job"]
    assert job2["status"] == "done"
    assert job2["total"] == 3
    assert job2["sent"] == 3
    assert job2["failed"] == 0


async def test_broadcast_manager_handles_failed_and_non_block_forbidden(env):
    from conftest import register

    await register(env.service, 8001, name="Первый")
    await register(env.service, 8002, name="Второй")
    await register(env.service, 8003, name="Третий")

    blocked_calls: list[int] = []

    class FakeTelegram:
        async def send_message(self, chat_id, text, **kwargs):
            if chat_id == 8001:
                raise TelegramForbidden("sendMessage", "Forbidden: user is deactivated", code=403)
            if chat_id == 8002:
                raise TelegramForbidden("sendMessage", "Forbidden: bot can't initiate conversation with a user", code=403)
            if chat_id == 8003:
                raise TelegramError("sendMessage", "Too Many Requests", code=429)
            return {"message_id": 1}

    manager = BroadcastManager(
        env.sessions,
        FakeTelegram(),
        frozenset({ADMIN_ID}),
        app_link=None,
        on_blocked=blocked_calls.append,
        delay_seconds=0,
    )
    job, started = await manager.start("Тест")
    assert started is True
    await manager.wait()

    current = manager.current()
    assert current["status"] == "done"
    assert current["total"] == 3
    assert current["processed"] == 3
    assert current["sent"] == 0
    # «user is deactivated» — тоже блокировка; остальные 403/429 — просто failed.
    assert current["blocked"] == 1
    assert current["failed"] == 2
    assert blocked_calls == [8001]
    assert manager.get_job(job["id"])["status"] == "done"
    assert manager.get_job("other") is None


async def test_broadcast_endpoint_started_without_app_link(env, tmp_path):
    """Если ссылка на Mini App не настроена, рассылка всё равно уходит, но без кнопки."""
    from conftest import register

    docs = make_docs(tmp_path)
    settings = replace(env.settings, dev_mode=True, docs_dir=docs)
    await register(env.service, 8101, name="Юзер")
    env.service.bot_username = ""
    async with build_web(env, settings) as web:
        broadcast = web.broadcast
        broadcast.app_link = None
        job, started = await broadcast.start("Без кнопки")
        assert started is True
        await broadcast.wait()
        assert broadcast.current()["sent"] == 1
        msg = env.tg.messages_to(8101)[-1]
        assert msg["text"] == "Без кнопки"
        assert msg["reply_markup"] is None
