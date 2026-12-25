from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest
import pytest_asyncio

from backend.bot import ALLOWED_UPDATES, BotRunner
from backend.models import Payment
from backend.services import GiveawayService, ServiceError
from backend.web import create_app
from conftest import ADMIN_ID, add_two_chats, register, tg_user
from test_web import build_web, dev_headers, init_headers, make_docs


async def _enable_payments(service: GiveawayService, **overrides):
    payload = {
        "required_referrals": 2,
        "payments_enabled": True,
        "price_stars": 30,
        "price_gram": "2.5",
    }
    payload.update(overrides)
    return await service.admin_update_settings(**payload)


async def test_admin_settings_validation_and_persistence(env):
    service = env.service

    defaults = await service.admin_get_settings()
    assert defaults["required_referrals"] == 2
    assert defaults["payments_enabled"] is False
    assert defaults["price_stars"] == 50
    assert defaults["price_gram"] == "1"
    assert defaults["cryptobot_available"] is True

    updated = await service.admin_update_settings(
        required_referrals=3,
        payments_enabled=True,
        price_stars=25,
        price_gram="1,50",
    )
    assert updated["message"] == "Настройки сохранены"
    assert updated["required_referrals"] == 3
    assert updated["payments_enabled"] is True
    assert updated["price_stars"] == 25
    assert updated["price_gram"] == "1.5"

    # Сохраняется в БД и читается новым экземпляром сервиса.
    fresh = GiveawayService(env.settings, env.sessions, env.tg, crypto=env.crypto)
    again = await fresh.admin_get_settings()
    assert again["required_referrals"] == 3
    assert again["payments_enabled"] is True
    assert again["price_stars"] == 25
    assert again["price_gram"] == "1.5"

    # Частичное обновление не сбрасывает остальные поля.
    partial = await service.admin_update_settings(price_stars=99)
    assert partial["required_referrals"] == 3
    assert partial["payments_enabled"] is True
    assert partial["price_stars"] == 99
    assert partial["price_gram"] == "1.5"

    # Валидация.
    bad_cases = [
        ({"required_referrals": 0}, "bad_required_referrals"),
        ({"required_referrals": 1001}, "bad_required_referrals"),
        ({"required_referrals": "abc"}, "bad_required_referrals"),
        ({"required_referrals": 2.5}, "bad_required_referrals"),
        ({"price_stars": 0}, "bad_price_stars"),
        ({"price_stars": -5}, "bad_price_stars"),
        ({"price_stars": "1.5"}, "bad_price_stars"),
        ({"price_gram": "0"}, "bad_price_gram"),
        ({"price_gram": "-1"}, "bad_price_gram"),
        ({"price_gram": "abc"}, "bad_price_gram"),
        ({"price_gram": "1.1234567890"}, "bad_price_gram"),
        ({"payments_enabled": "maybe"}, "bad_payments_enabled"),
    ]
    for kwargs, code in bad_cases:
        with pytest.raises(ServiceError) as exc_info:
            await service.admin_update_settings(**kwargs)
        assert exc_info.value.code == code

    # Настройки остались прежними после ошибок.
    final = await service.admin_get_settings()
    assert final["required_referrals"] == 3
    assert final["price_stars"] == 99
    assert final["price_gram"] == "1.5"


async def test_admin_changes_required_referrals_and_ready_list(env):
    service, tg = env.service, env.tg
    await add_two_chats(service)
    await register(service, 5001, name="Реферер")
    await service.check_subscriptions(5001)
    await register(service, 6001, name="Друг", start_param="ref_5001")
    assert (await service.check_subscriptions(6001))["ok"] is True
    assert (await service.get_state(5001))["status"] == "in_progress"

    # Снижаем порог до 1 друга — участник становится готов.
    await service.admin_update_settings(required_referrals=1)
    state = await service.get_state(5001)
    assert state["required_referrals"] == 1
    assert state["qualified_referrals"] == 1
    assert state["status"] == "ready"
    assert [u["id"] for u in (await service.admin_get_bears())["ready"]] == [5001]
    assert any("Настройки раздачи изменены" in m["text"] for m in tg.messages_to(ADMIN_ID))

    # Повышаем порог обратно — готовность снимается.
    await service.admin_update_settings(required_referrals=5)
    state = await service.get_state(5001)
    assert state["status"] == "in_progress"
    assert state["eligible"] is False
    assert (await service.admin_get_bears())["ready"] == []


async def test_payments_hide_referral_link_until_stars_paid(env):
    service, tg = env.service, env.tg
    await _enable_payments(service, price_stars=30)
    await add_two_chats(service)
    await register(service, 5001, name="Аня")
    assert (await service.check_subscriptions(5001))["ok"] is True

    state = await service.get_state(5001)
    assert state["payments_enabled"] is True
    assert state["payment_required"] is True
    assert state["paid"] is False
    assert state["referral_link"] is None
    assert state["cryptobot_available"] is True
    assert state["price_stars"] == 30
    assert state["price_gram"] == "2.5"

    invoice = await service.create_stars_invoice(5001)
    assert invoice["invoice_url"].startswith("https://t.me/")
    assert invoice["price_stars"] == 30
    sent_invoice = tg.invoices[-1]
    assert sent_invoice["currency"] == "XTR"
    assert sent_invoice["prices"] == [{"label": "Участие в раздаче", "amount": 30}]
    assert sent_invoice["payload"].startswith("stars:")
    payload = sent_invoice["payload"]

    # Неверная сумма / чужой пользователь отклоняются.
    await service.handle_pre_checkout_query(
        {
            "id": "pcq-bad",
            "from": {"id": 5001},
            "currency": "XTR",
            "total_amount": 1,
            "invoice_payload": payload,
        }
    )
    assert tg.pre_checkout_answers[-1] == {
        "id": "pcq-bad",
        "ok": False,
        "error_message": "Счёт устарел. Создайте новый в приложении.",
    }
    await service.handle_pre_checkout_query(
        {
            "id": "pcq-ok",
            "from": {"id": 5001},
            "currency": "XTR",
            "total_amount": 30,
            "invoice_payload": payload,
        }
    )
    assert tg.pre_checkout_answers[-1]["ok"] is True

    await service.handle_successful_payment(
        {
            "from": {"id": 5001, "first_name": "Аня"},
            "successful_payment": {
                "currency": "XTR",
                "total_amount": 30,
                "invoice_payload": payload,
                "telegram_payment_charge_id": "charge_5001",
            },
        }
    )
    state = await service.get_state(5001)
    assert state["paid"] is True
    assert state["payment_required"] is False
    assert state["referral_link"] == "https://t.me/test_bot/app?startapp=ref_5001"
    assert any("Оплата получена" in m["text"] for m in tg.messages_to(5001))

    # Повторное уведомление о том же платеже идемпотентно.
    paid_messages = [m for m in tg.messages_to(5001) if "Оплата получена" in m["text"]]
    await service.handle_successful_payment(
        {
            "from": {"id": 5001, "first_name": "Аня"},
            "successful_payment": {
                "currency": "XTR",
                "total_amount": 30,
                "invoice_payload": payload,
                "telegram_payment_charge_id": "charge_5001",
            },
        }
    )
    assert len([m for m in tg.messages_to(5001) if "Оплата получена" in m["text"]]) == len(paid_messages)

    assert (await service.create_stars_invoice(5001))["already_paid"] is True
    stats = await service.admin_stats()
    assert stats["payments_enabled"] is True
    assert stats["paid_users"] == 1
    assert stats["price_stars"] == 30
    assert stats["price_gram"] == "2.5"


async def test_cryptobot_invoice_check_active_paid_expired(env):
    service, crypto = env.service, env.crypto
    await _enable_payments(service, price_gram="2.5")
    await register(service, 6001, name="Иван")
    assert (await service.check_subscriptions(6001))["ok"] is True
    assert (await service.get_state(6001))["referral_link"] is None

    created = await service.create_cryptobot_invoice(6001)
    assert created["pay_url"].startswith("https://t.me/CryptoBot?start=")
    assert created["asset"] == "TON"
    invoice_id = int(created["invoice_id"])
    assert crypto.invoices[invoice_id]["amount"] == "2.5"
    assert crypto.invoices[invoice_id]["asset"] == "TON"
    assert crypto.invoices[invoice_id]["payload"].startswith("crypto:")

    active = await service.check_cryptobot_payments(6001)
    assert active["paid"] is False
    assert active["status"] == "active"
    assert active["state"]["referral_link"] is None

    crypto.invoices[invoice_id]["status"] = "paid"
    paid = await service.check_cryptobot_payments(6001)
    assert paid["paid"] is True
    assert paid["status"] == "paid"
    assert paid["state"]["payment_required"] is False
    assert paid["state"]["referral_link"] == "https://t.me/test_bot/app?startapp=ref_6001"
    assert any("Оплата получена" in m["text"] for m in env.tg.messages_to(6001))

    # Повторная проверка не дублирует сообщение.
    before = len([m for m in env.tg.messages_to(6001) if "Оплата получена" in m["text"]])
    again = await service.check_cryptobot_payments(6001)
    assert again["paid"] is True
    after = len([m for m in env.tg.messages_to(6001) if "Оплата получена" in m["text"]])
    assert after == before

    # Истёкший счёт.
    await register(service, 6002, name="Пётр")
    created2 = await service.create_cryptobot_invoice(6002)
    invoice2 = int(created2["invoice_id"])
    crypto.invoices[invoice2]["status"] = "expired"
    expired = await service.check_cryptobot_payments(6002)
    assert expired["paid"] is False
    assert expired["status"] == "expired"
    assert expired["state"]["payment_required"] is True
    async with env.sessions() as session:
        payment = await session.get(Payment, created2["payment_id"])
        assert payment.status == "expired"


async def test_cryptobot_not_configured(env):
    service = GiveawayService(env.settings, env.sessions, env.tg, crypto=None)
    assert (await service.admin_get_settings())["cryptobot_available"] is False
    await _enable_payments(service)
    await register(service, 7001, name="Без CryptoBot")
    state = await service.get_state(7001)
    assert state["payment_required"] is True
    assert state["cryptobot_available"] is False
    with pytest.raises(ServiceError) as exc_info:
        await service.create_cryptobot_invoice(7001)
    assert exc_info.value.code == "cryptobot_not_configured"
    # Stars при этом работает.
    invoice = await service.create_stars_invoice(7001)
    assert invoice["invoice_url"]


async def test_payment_required_for_ready_and_issue(env):
    service = env.service
    await _enable_payments(service, required_referrals=1)
    await add_two_chats(service)
    await register(service, 8001, name="Оплативший")
    await service.check_subscriptions(8001)

    # Друг пришёл по ссылке (даже если реферер ещё не оплатил) и засчитан.
    await register(service, 8002, name="Друг", start_param="ref_8001")
    assert (await service.check_subscriptions(8002))["ok"] is True

    state = await service.get_state(8001)
    assert state["qualified_referrals"] == 1
    assert state["payment_required"] is True
    assert state["status"] == "in_progress"
    assert state["eligible"] is False
    assert (await service.admin_get_bears())["ready"] == []

    with pytest.raises(ServiceError) as exc_info:
        await service.admin_issue_bear(8001, ADMIN_ID)
    assert exc_info.value.code == "not_eligible"
    assert "оплата" in exc_info.value.message

    # После оплаты пользователь становится готов к выдаче.
    created = await service.create_cryptobot_invoice(8001)
    env.crypto.invoices[int(created["invoice_id"])]["status"] = "paid"
    result = await service.check_cryptobot_payments(8001)
    assert result["state"]["status"] == "ready"
    assert result["state"]["eligible"] is True
    assert [u["id"] for u in (await service.admin_get_bears())["ready"]] == [8001]
    issued = await service.admin_issue_bear(8001, ADMIN_ID)
    assert [u["id"] for u in issued["issued"]] == [8001]


async def test_bot_dispatch_pre_checkout_and_successful_payment(env):
    service, tg = env.service, env.tg
    assert "pre_checkout_query" in ALLOWED_UPDATES
    await _enable_payments(service, price_stars=15)
    await register(service, 8101, name="Бот")
    invoice = await service.create_stars_invoice(8101)
    payload = tg.invoices[-1]["payload"]

    runner = BotRunner(service)
    await runner.handle_update(
        {
            "update_id": 10,
            "pre_checkout_query": {
                "id": "pcq-bot",
                "from": {"id": 8101},
                "currency": "XTR",
                "total_amount": 15,
                "invoice_payload": payload,
            },
        }
    )
    assert tg.pre_checkout_answers[-1]["ok"] is True

    await runner.handle_update(
        {
            "update_id": 11,
            "message": {
                "chat": {"id": 8101, "type": "private"},
                "from": {"id": 8101, "first_name": "Бот"},
                "successful_payment": {
                    "currency": "XTR",
                    "total_amount": 15,
                    "invoice_payload": payload,
                    "telegram_payment_charge_id": "charge_bot",
                },
            },
        }
    )
    assert (await service.get_state(8101))["paid"] is True
    assert invoice["invoice_url"]


async def test_help_command_mentions_payment_and_required(env):
    service, tg = env.service, env.tg
    await _enable_payments(service, required_referrals=4)
    await service.handle_bot_start(
        {
            "chat": {"id": 8201, "type": "private"},
            "from": {"id": 8201, "first_name": "Вася"},
            "text": "/help",
        }
    )
    text = tg.messages_to(8201)[-1]["text"]
    assert "4" in text
    assert "Оплати участие" in text


# ── HTTP API ─────────────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def web_env(env, tmp_path):
    settings = replace(env.settings, dev_mode=True, docs_dir=tmp_path / "docs")
    env.service = GiveawayService(settings, env.sessions, env.tg, crypto=env.crypto)
    async with build_web(env, settings) as web:
        yield web


async def test_admin_settings_api_access_and_update(web_env):
    client = web_env.client

    resp = await client.get("/api/admin/settings")
    assert resp.status == 401

    resp = await client.get("/api/admin/settings", headers=dev_headers(7001))
    assert resp.status == 403

    admin = dev_headers(ADMIN_ID)
    resp = await client.get("/api/admin/settings", headers=admin)
    assert resp.status == 200
    settings = (await resp.json())["settings"]
    assert settings["required_referrals"] == 2
    assert settings["payments_enabled"] is False
    assert settings["price_stars"] == 50
    assert settings["price_gram"] == "1"
    assert settings["cryptobot_available"] is True

    resp = await client.post(
        "/api/admin/settings",
        json={
            "required_referrals": 7,
            "payments_enabled": True,
            "price_stars": 42,
            "price_gram": "3,25",
        },
        headers=admin,
    )
    assert resp.status == 200
    data = await resp.json()
    assert data["message"] == "Настройки сохранены"
    assert data["settings"]["required_referrals"] == 7
    assert data["settings"]["payments_enabled"] is True
    assert data["settings"]["price_stars"] == 42
    assert data["settings"]["price_gram"] == "3.25"

    resp = await client.get("/api/admin/settings", headers=admin)
    assert (await resp.json())["settings"]["required_referrals"] == 7

    resp = await client.post("/api/admin/settings", json={"price_gram": "-5"}, headers=admin)
    assert resp.status == 400
    body = await resp.json()
    assert body["ok"] is False
    assert body["code"] == "bad_price_gram"


async def test_payment_api_stars_dev_confirm_flow(web_env):
    client = web_env.client
    admin = dev_headers(ADMIN_ID)
    resp = await client.post(
        "/api/admin/settings",
        json={"payments_enabled": True, "price_stars": 12, "price_gram": "1.5"},
        headers=admin,
    )
    assert resp.status == 200

    user = dev_headers(5000000042, first_name="Аня")
    resp = await client.post("/api/auth", headers=user)
    assert resp.status == 200
    state = (await resp.json())["state"]
    assert state["payment_required"] is True
    assert state["referral_link"] is None

    resp = await client.post("/api/check", headers=user)
    assert resp.status == 200
    assert (await resp.json())["passed"] is True

    resp = await client.post("/api/payment/stars")
    assert resp.status == 401

    resp = await client.post("/api/payment/stars", headers=user)
    assert resp.status == 200
    created = await resp.json()
    assert created["invoice_url"].startswith("https://t.me/")
    assert created["price_stars"] == 12

    resp = await client.post("/api/payment/dev-confirm", headers=user)
    assert resp.status == 200
    confirmed = await resp.json()
    assert confirmed["paid"] is True
    assert confirmed["state"]["payment_required"] is False
    assert confirmed["state"]["referral_link"] == "https://t.me/test_bot/app?startapp=ref_5000000042"

    resp = await client.get("/api/state", headers=user)
    state = (await resp.json())["state"]
    assert state["paid"] is True
    assert state["referral_link"].endswith("ref_5000000042")


async def test_payment_api_cryptobot_flow(web_env, env):
    client = web_env.client
    admin = dev_headers(ADMIN_ID)
    resp = await client.post(
        "/api/admin/settings",
        json={"payments_enabled": True, "price_stars": 10, "price_gram": "2"},
        headers=admin,
    )
    assert resp.status == 200

    user = dev_headers(5000000077, first_name="Иван")
    await client.post("/api/auth", headers=user)
    await client.post("/api/check", headers=user)
    assert (await (await client.get("/api/state", headers=user)).json())["state"]["referral_link"] is None

    resp = await client.post("/api/payment/cryptobot", headers=user)
    assert resp.status == 200
    created = await resp.json()
    assert created["pay_url"].startswith("https://t.me/CryptoBot?start=")
    invoice_id = int(created["invoice_id"])

    resp = await client.post("/api/payment/cryptobot/check", headers=user)
    assert resp.status == 200
    active = await resp.json()
    assert active["paid"] is False
    assert active["status"] == "active"
    assert active["state"]["referral_link"] is None

    env.crypto.invoices[invoice_id]["status"] = "paid"
    resp = await client.post("/api/payment/cryptobot/check", headers=user)
    assert resp.status == 200
    paid = await resp.json()
    assert paid["paid"] is True
    assert paid["status"] == "paid"
    assert paid["state"]["referral_link"] == "https://t.me/test_bot/app?startapp=ref_5000000077"

    # В демо-режиме кнопка «Проверить оплату» для CryptoBot тоже работает через dev-confirm.
    user2 = dev_headers(5000000079, first_name="Ольга")
    await client.post("/api/auth", headers=user2)
    await client.post("/api/check", headers=user2)
    await client.post("/api/payment/cryptobot", headers=user2)
    resp = await client.post("/api/payment/dev-confirm", headers=user2)
    assert resp.status == 200
    assert (await resp.json())["state"]["paid"] is True


async def test_dev_confirm_disabled_without_dev_mode(env, tmp_path):
    docs = make_docs(tmp_path)
    settings = replace(env.settings, dev_mode=False, docs_dir=docs)
    async with build_web(env, settings) as web:
        resp = await web.client.post("/api/payment/dev-confirm", headers=init_headers(5001))
        assert resp.status == 404
        body = await resp.json()
        assert body["code"] == "not_found"
    assert not settings.dev_mode
    assert docs.is_dir()
