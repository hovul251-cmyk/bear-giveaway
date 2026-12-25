from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest_asyncio

from backend.config import Settings
from backend.cryptobot import InMemoryCryptoBotClient
from backend.db import create_engine_and_sessionmaker, init_db
from backend.services import GiveawayService
from backend.telegram import InMemoryTelegramClient

ADMIN_ID = 1001


def make_settings(tmp_path: Path, **overrides) -> Settings:
    data = dict(
        bot_token="123456:TEST_TOKEN",
        admin_ids=frozenset({ADMIN_ID}),
        app_short_name="app",
        bot_username="test_bot",
        required_referrals=2,
        max_user_id=8_000_000_000,
        host="127.0.0.1",
        port=0,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}",
        frontend_origins=("*",),
        reconcile_interval_minutes=0,
        init_data_max_age_seconds=86_400,
        dev_mode=False,
        docs_dir=tmp_path / "docs",
    )
    data.update(overrides)
    return Settings(**data)


@pytest_asyncio.fixture
async def env(tmp_path: Path):
    settings = make_settings(tmp_path)
    engine, sessions = create_engine_and_sessionmaker(settings)
    await init_db(engine)
    tg = InMemoryTelegramClient()
    crypto = InMemoryCryptoBotClient(asset=settings.cryptobot_asset)
    service = GiveawayService(settings, sessions, tg, crypto=crypto)
    ctx = SimpleNamespace(
        settings=settings, engine=engine, sessions=sessions, tg=tg, crypto=crypto, service=service
    )
    yield ctx
    await engine.dispose()


def tg_user(uid: int, first_name: str = "Тест", username: str | None = None, last_name: str | None = None) -> dict:
    data = {"id": uid, "first_name": first_name, "is_bot": False}
    if username:
        data["username"] = username
    if last_name:
        data["last_name"] = last_name
    return data


async def add_two_chats(service: GiveawayService):
    await service.admin_add_chat("@chan_one", admin_id=ADMIN_ID)
    await service.admin_add_chat("-1001234567890", invite_link="https://t.me/+invitehash", admin_id=ADMIN_ID)
    return (await service.admin_list_chats())["chats"]


async def register(service: GiveawayService, uid: int, *, name: str = "Тест", username: str | None = None, start_param: str | None = None):
    return await service.authenticate_user(tg_user(uid, first_name=name, username=username), start_param)


async def make_ready_pair(env, *, referrer_id: int = 5001, friend_ids: tuple[int, int] = (6001, 6002)):
    """Создаёт реферера с двумя засчитанными друзьями (required_referrals=2)."""
    service = env.service
    chats = await add_two_chats(service)
    await register(service, referrer_id, name="Реферер", username="referrer")
    referrer_check = await service.check_subscriptions(referrer_id)
    assert referrer_check["ok"], referrer_check
    for fid in friend_ids:
        await register(service, fid, name=f"Друг {fid}", start_param=f"ref_{referrer_id}")
        result = await service.check_subscriptions(fid)
        assert result["ok"], result
    return chats
