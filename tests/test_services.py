from __future__ import annotations

import pytest

from backend.models import JoinRequest, now_ts
from backend.services import JOIN_REQUEST_TTL_SECONDS, GiveawayService, ServiceError
from conftest import ADMIN_ID, add_two_chats, make_ready_pair, register, tg_user


async def test_full_referral_flow_and_issue(env):
    service, tg = env.service, env.tg
    chats = await add_two_chats(service)
    assert len(chats) == 2
    assert {c["type"] for c in chats} == {"channel", "supergroup"}
    assert all(c["link"] for c in chats)

    # Реферер заходит первым.
    ref_state = await register(service, 5001, name="Иван", username="ivan")
    assert ref_state["qualified_referrals"] == 0
    assert ref_state["referral_link"] == "https://t.me/test_bot/app?startapp=ref_5001"
    assert ref_state["required_chats"][0]["title"]
    assert (await service.check_subscriptions(5001))["ok"] is True

    # Друг переходит по реферальной ссылке — пока pending.
    friend1_state = await register(service, 6001, name="Петя", start_param="ref_5001")
    assert friend1_state["qualified_referrals"] == 0
    assert friend1_state["subscriptions_ok"] is False
    ref_state = await service.get_state(5001)
    assert ref_state["pending_referrals"] == 1
    assert ref_state["qualified_referrals"] == 0
    assert ref_state["status"] == "in_progress"

    # Друг нажал «Проверить» — подписки подтверждены, реферал засчитан.
    result = await service.check_subscriptions(6001)
    assert result["ok"] is True
    assert result["reason"] == "ok"
    assert result["missing"] == []
    ref_state = await service.get_state(5001)
    assert ref_state["qualified_referrals"] == 1
    assert ref_state["pending_referrals"] == 0
    assert ref_state["status"] == "in_progress"
    assert any("+1 друг" in m["text"] for m in tg.messages_to(5001))

    # Второй друг (проверяем сценарий с частичной подпиской).
    await register(service, 6002, name="Маша", start_param="ref_5001")
    tg.default_subscribed = False
    result = await service.check_subscriptions(6002)
    assert result["ok"] is False
    assert result["reason"] == "not_subscribed"
    assert len(result["missing"]) == 2
    assert (await service.get_state(5001))["qualified_referrals"] == 1

    tg.set_member(chats[0]["chat_id"], 6002, "member")
    tg.set_member(chats[1]["chat_id"], 6002, "restricted", is_member=False)
    result = await service.check_subscriptions(6002)
    assert result["ok"] is False
    assert len(result["missing"]) == 1
    assert result["missing"][0]["id"] == chats[1]["id"]

    tg.set_member(chats[1]["chat_id"], 6002, "administrator")
    result = await service.check_subscriptions(6002)
    assert result["ok"] is True

    ref_state = await service.get_state(5001)
    assert ref_state["qualified_referrals"] == 2
    assert ref_state["subscriptions_ok"] is True
    assert ref_state["status"] == "ready"
    assert ref_state["eligible"] is True
    assert any("Пора выдать мишку" in m["text"] for m in tg.messages_to(ADMIN_ID))
    assert any("Ты выполнил все условия" in m["text"] for m in tg.messages_to(5001))

    # Админ видит, кому пора выдать мишку.
    bears = await service.admin_get_bears()
    assert [u["id"] for u in bears["ready"]] == [5001]
    assert bears["ready"][0]["qualified_referrals"] == 2
    assert bears["issued"] == []

    stats = await service.admin_stats()
    assert stats["total_users"] == 3
    assert stats["qualified_referrals"] == 2
    assert stats["ready_for_bear"] == 1
    assert stats["issued_bears"] == 0
    assert stats["top_referrers"][0]["id"] == 5001
    assert stats["top_referrers"][0]["qualified_referrals"] == 2

    # Выдача мишки.
    issued = await service.admin_issue_bear(5001, ADMIN_ID)
    assert issued["ready"] == []
    assert [u["id"] for u in issued["issued"]] == [5001]
    assert issued["issued"][0]["issued_by"] == ADMIN_ID
    state = await service.get_state(5001)
    assert state["status"] == "issued"
    assert state["issued_bear"] is True
    assert any("мишка тебе выдан" in m["text"] for m in tg.messages_to(5001))
    assert (await service.admin_get_bears())["ready"] == []

    # Повторная выдача идемпотентна.
    again = await service.admin_issue_bear(5001, ADMIN_ID)
    assert "уже" in again["message"].lower()

    # Отмена выдачи возвращает в список.
    revoked = await service.admin_revoke_bear(5001)
    assert [u["id"] for u in revoked["ready"]] == [5001]
    assert revoked["issued"] == []
    assert (await service.get_state(5001))["status"] == "ready"


async def test_not_subscribed_and_new_account(env):
    service, tg = env.service, env.tg
    await add_two_chats(service)
    await register(service, 5001, name="Реферер")

    # Друг не подписан.
    await register(service, 6001, name="Друг", start_param="ref_5001")
    tg.default_subscribed = False
    result = await service.check_subscriptions(6001)
    assert result["ok"] is False
    assert result["reason"] == "not_subscribed"
    state = await service.get_state(5001)
    assert state["qualified_referrals"] == 0
    assert state["pending_referrals"] == 1

    # Новорег (ID выше порога) не проходит антифрод и не засчитывается.
    tg.default_subscribed = True
    newreg_id = 8_000_000_001
    await register(service, newreg_id, name="Новорег", start_param="ref_5001")
    res = await service.check_subscriptions(newreg_id)
    assert res["ok"] is False
    assert res["reason"] == "new_account"
    assert res["state"]["account_ok"] is False
    assert (await service.get_state(newreg_id))["subscriptions_ok"] is False
    state = await service.get_state(5001)
    assert state["qualified_referrals"] == 0
    assert state["pending_referrals"] == 2

    # Админ — исключение из антифрода, даже если его ID выше порога.
    from dataclasses import replace

    from backend.services import GiveawayService

    admin_service = GiveawayService(
        replace(env.settings, admin_ids=frozenset({ADMIN_ID, 9_000_000_000})),
        env.sessions,
        tg,
    )
    await register(admin_service, 9_000_000_000, name="Админ")
    assert (await admin_service.get_state(9_000_000_000))["account_ok"] is True
    assert (await admin_service.get_state(8_000_000_001))["account_ok"] is False


async def test_existing_user_is_not_rebound_and_self_ref_ignored(env):
    service = env.service
    await add_two_chats(service)
    await register(service, 5001, name="Реферер")
    await register(service, 5002, name="Второй")

    # Пользователь уже открывал приложение — чужая реф-ссылка не перепривязывает.
    await register(service, 7001, name="Старый")
    await register(service, 7001, name="Старый", start_param="ref_5001")
    assert (await service.get_state(5001))["pending_referrals"] == 0
    assert (await service.get_state(5002))["pending_referrals"] == 0

    # Ссылка на самого себя игнорируется.
    await register(service, 7002, name="Сам", start_param="ref_7002")
    assert (await service.get_state(7002))["pending_referrals"] == 0

    # Ссылка на несуществующего реферера игнорируется.
    await register(service, 7003, name="Сирота", start_param="ref_999999")
    assert (await service.get_state(7003))["pending_referrals"] == 0

    # Запасной путь: /start ref_<id> в боте до первого открытия Mini App.
    assert await service.save_pending_referral(8001, 5001) is True
    await register(service, 8001, name="Из бота")
    await service.check_subscriptions(8001)
    assert (await service.get_state(5001))["qualified_referrals"] == 1

    # start_param имеет приоритет над pending.
    await service.save_pending_referral(8002, 5002)
    await register(service, 8002, name="С двумя", start_param="ref_5001")
    await service.check_subscriptions(8002)
    assert (await service.get_state(5001))["qualified_referrals"] == 2
    assert (await service.get_state(5002))["qualified_referrals"] == 0


async def test_referral_leaves_chat_is_invalidated_forever(env):
    service, tg = env.service, env.tg
    chats = await make_ready_pair(env)
    assert (await service.get_state(5001))["status"] == "ready"
    assert len((await service.admin_get_bears())["ready"]) == 1

    # Друг 6001 выходит из первого канала (событие chat_member).
    update = {
        "chat": {"id": chats[0]["chat_id"], "title": chats[0]["title"], "type": "channel"},
        "from": {"id": 6001},
        "old_chat_member": {"status": "member", "user": {"id": 6001}},
        "new_chat_member": {"status": "left", "user": {"id": 6001}},
    }
    await service.handle_chat_member_update(update)
    state = await service.get_state(5001)
    assert state["qualified_referrals"] == 1
    assert state["invalid_referrals"] == 1
    assert state["status"] == "in_progress"
    assert state["eligible"] is False
    assert (await service.get_state(6001))["subscriptions_ok"] is False
    assert (await service.admin_get_bears())["ready"] == []
    assert any("больше не участвует" in m["text"] for m in tg.messages_to(5001))

    # Возврат в канал и повторная проверка НЕ восстанавливают снятого друга.
    tg.set_member(chats[0]["chat_id"], 6001, "member")
    rejoin = {
        "chat": {"id": chats[0]["chat_id"]},
        "from": {"id": 6001},
        "old_chat_member": {"status": "left", "user": {"id": 6001}},
        "new_chat_member": {"status": "member", "user": {"id": 6001}},
    }
    await service.handle_chat_member_update(rejoin)
    result = await service.check_subscriptions(6001)
    assert result["ok"] is True
    state = await service.get_state(5001)
    assert state["qualified_referrals"] == 1
    assert state["invalid_referrals"] == 1

    # Кик от администратора: участник берётся из new_chat_member.user, а не из from.
    kick = {
        "chat": {"id": chats[1]["chat_id"], "title": chats[1]["title"]},
        "from": {"id": ADMIN_ID},
        "old_chat_member": {"status": "member", "user": {"id": 6002}},
        "new_chat_member": {"status": "kicked", "user": {"id": 6002}},
    }
    await service.handle_chat_member_update(kick)
    state = await service.get_state(5001)
    assert state["qualified_referrals"] == 0
    assert state["invalid_referrals"] == 2

    # Событие по необязательному чату игнорируется.
    other = {
        "chat": {"id": -100999, "title": "Другой"},
        "from": {"id": 123},
        "old_chat_member": {"status": "member", "user": {"id": 123}},
        "new_chat_member": {"status": "left", "user": {"id": 123}},
    }
    await service.handle_chat_member_update(other)


async def test_referrer_leaves_chat_then_reconfirms(env):
    service, tg = env.service, env.tg
    chats = await make_ready_pair(env)
    assert (await service.get_state(5001))["status"] == "ready"

    leave = {
        "chat": {"id": chats[0]["chat_id"], "title": chats[0]["title"]},
        "from": {"id": 5001},
        "old_chat_member": {"status": "member", "user": {"id": 5001}},
        "new_chat_member": {"status": "left", "user": {"id": 5001}},
    }
    await service.handle_chat_member_update(leave)
    state = await service.get_state(5001)
    assert state["subscriptions_ok"] is False
    assert state["status"] == "in_progress"
    assert state["qualified_referrals"] == 2  # друзья не пострадали
    assert (await service.admin_get_bears())["ready"] == []

    # Вернулся, нажал «Проверить» — снова ready, админ снова получает уведомление.
    tg.set_member(chats[0]["chat_id"], 5001, "member")
    result = await service.check_subscriptions(5001)
    assert result["ok"] is True
    state = await service.get_state(5001)
    assert state["subscriptions_ok"] is True
    assert state["status"] == "ready"
    assert [u["id"] for u in (await service.admin_get_bears())["ready"]] == [5001]


async def test_friend_blocks_bot_invalidates_referral(env):
    service, tg = env.service, env.tg
    await make_ready_pair(env)
    assert (await service.get_state(5001))["status"] == "ready"

    blocked = {
        "chat": {"id": 6001, "type": "private"},
        "from": {"id": 6001},
        "new_chat_member": {"status": "kicked", "user": {"id": tg.bot_id}},
    }
    await service.handle_my_chat_member_update(blocked)
    state = await service.get_state(5001)
    assert state["qualified_referrals"] == 1
    assert state["invalid_referrals"] == 1
    assert state["status"] == "in_progress"
    assert (await service.get_state(6001))["account_ok"] is True
    assert (await service.admin_get_bears())["ready"] == []
    assert any("заблокировал бота" in m["text"] for m in tg.messages_to(5001))

    # Разблокировка не восстанавливает снятого реферала.
    unblocked = {
        "chat": {"id": 6001, "type": "private"},
        "from": {"id": 6001},
        "new_chat_member": {"status": "member", "user": {"id": tg.bot_id}},
    }
    await service.handle_my_chat_member_update(unblocked)
    await register(service, 6001, name="Друг 6001")
    result = await service.check_subscriptions(6001)
    assert result["ok"] is True
    state = await service.get_state(5001)
    assert state["qualified_referrals"] == 1
    assert state["invalid_referrals"] == 1


async def test_referrer_blocks_bot_then_returns(env):
    service, tg = env.service, env.tg
    await make_ready_pair(env)
    blocked = {
        "chat": {"id": 5001, "type": "private"},
        "from": {"id": 5001},
        "new_chat_member": {"status": "kicked", "user": {"id": tg.bot_id}},
    }
    await service.handle_my_chat_member_update(blocked)
    assert (await service.admin_get_bears())["ready"] == []
    assert (await service.get_state(5001))["status"] == "in_progress"

    # Пользователь разблокировал бота и открыл Mini App (повторная авторизация).
    state = await register(service, 5001, name="Реферер", username="referrer")
    assert state["status"] == "ready"
    assert [u["id"] for u in (await service.admin_get_bears())["ready"]] == [5001]


async def test_adding_new_chat_resets_confirmations_but_keeps_referrals(env):
    service = env.service
    await make_ready_pair(env)
    assert (await service.get_state(5001))["status"] == "ready"

    payload = await service.admin_add_chat("@chan_three", admin_id=ADMIN_ID)
    assert payload["updated"] is False
    assert payload["reset_checks"] is True
    assert len(payload["chats"]) == 3

    ref = await service.get_state(5001)
    assert ref["subscriptions_ok"] is False
    assert ref["qualified_referrals"] == 2  # друзья остаются засчитанными
    assert ref["status"] == "in_progress"
    assert (await service.admin_get_bears())["ready"] == []

    # После повторной проверки (друг тоже подписан на новый канал) снова ready.
    result = await service.check_subscriptions(5001)
    assert result["ok"] is True
    assert (await service.get_state(5001))["status"] == "ready"
    assert [u["id"] for u in (await service.admin_get_bears())["ready"]] == [5001]


async def test_reconcile_detects_leaves_and_blocks(env):
    service, tg = env.service, env.tg
    chats = await make_ready_pair(env)
    assert (await service.get_state(5001))["status"] == "ready"

    # Друг 6001 вышел из канала (событие потеряно), друг 6002 заблокировал бота.
    tg.set_member(chats[0]["chat_id"], 6001, "left")
    tg.blocked_users.add(6002)

    stats = await service.reconcile()
    assert stats["blocked"] >= 1
    assert stats["referrals_invalidated"] == 2
    state = await service.get_state(5001)
    assert state["qualified_referrals"] == 0
    assert state["invalid_referrals"] == 2
    assert state["status"] == "in_progress"
    assert (await service.get_state(6002))["account_ok"] is True
    # 6002 помечен как заблокировавший бота (проверяем через БД-сессию).
    async with env.sessions() as session:
        from backend.models import User

        assert (await session.get(User, 6002)).bot_blocked == 1
    assert (await service.admin_get_bears())["ready"] == []


async def test_reconcile_detects_referrer_left_chat(env):
    service, tg = env.service, env.tg
    chats = await make_ready_pair(env)
    tg.set_member(chats[1]["chat_id"], 5001, "left")
    stats = await service.reconcile()
    assert stats["subscriptions_lost"] == 1
    state = await service.get_state(5001)
    assert state["subscriptions_ok"] is False
    assert state["qualified_referrals"] == 2
    assert (await service.admin_get_bears())["ready"] == []


async def test_admin_chat_management_and_validation(env):
    service = env.service
    # Публичный канал по @username и по ссылке t.me.
    first = await service.admin_add_chat("@my_channel", admin_id=ADMIN_ID)
    assert first["chat"]["title"] == "My Channel"
    assert first["chat"]["link"] == "https://t.me/my_channel"
    dup = await service.admin_add_chat("https://t.me/my_channel", title="Новое имя", admin_id=ADMIN_ID)
    assert dup["updated"] is True
    assert dup["reset_checks"] is False
    assert len(dup["chats"]) == 1
    assert dup["chat"]["title"] == "Новое имя"

    # Закрытый чат по ID без ссылки — ошибка, со ссылкой — ок.
    with pytest.raises(ServiceError) as exc_info:
        await service.admin_add_chat("-1007777777777", admin_id=ADMIN_ID)
    assert exc_info.value.code == "invite_link_required"

    private = await service.admin_add_chat("-1007777777777", invite_link="http://t.me/+abcd", admin_id=ADMIN_ID)
    assert private["chat"]["link"] == "https://t.me/+abcd"
    assert len(private["chats"]) == 2

    # Ссылку-приглашение нельзя передать в поле chat.
    with pytest.raises(ServiceError) as exc_info:
        await service.admin_add_chat("https://t.me/+invitehash", admin_id=ADMIN_ID)
    assert exc_info.value.code == "invite_link_not_supported"

    with pytest.raises(ServiceError) as exc_info:
        await service.admin_add_chat("не канал", admin_id=ADMIN_ID)
    assert exc_info.value.code == "bad_chat_ref"

    with pytest.raises(ServiceError) as exc_info:
        await service.admin_add_chat("@valid_chat", invite_link="https://example.com/join", admin_id=ADMIN_ID)
    assert exc_info.value.code == "bad_invite_link"

    # Удаление.
    removed = await service.admin_remove_chat(first["chat"]["id"])
    assert [c["title"] for c in removed["chats"]] == [private["chat"]["title"]]
    with pytest.raises(ServiceError) as exc_info:
        await service.admin_remove_chat(99999)
    assert exc_info.value.code == "not_found"


async def test_issue_requires_eligibility_and_unknown_users(env):
    service = env.service
    await add_two_chats(service)
    await register(service, 5001, name="Реферер")
    with pytest.raises(ServiceError) as exc_info:
        await service.admin_issue_bear(5001, ADMIN_ID)
    assert exc_info.value.status == 409
    assert exc_info.value.code == "not_eligible"

    with pytest.raises(ServiceError) as exc_info:
        await service.admin_issue_bear(987654, ADMIN_ID)
    assert exc_info.value.status == 404

    with pytest.raises(ServiceError) as exc_info:
        await service.admin_revoke_bear(5001)
    assert exc_info.value.code == "not_issued"


async def test_bot_start_records_pending_referral(env):
    service, tg = env.service, env.tg
    await register(service, 5001, name="Реферер")
    message = {"chat": {"id": 7001, "type": "private"}, "from": {"id": 7001, "first_name": "Коля"}, "text": "/start ref_5001"}
    await service.handle_bot_start(message)
    msgs = tg.messages_to(7001)
    assert msgs and "Привет, Коля" in msgs[0]["text"]
    button = msgs[0]["reply_markup"]["inline_keyboard"][0][0]
    assert button["url"] == "https://t.me/test_bot/app?startapp=ref_5001"

    # Сообщение /help тоже отвечает кнопкой.
    await service.handle_bot_start({**message, "text": "/help"})
    assert len(tg.messages_to(7001)) == 2
    assert "Как участвовать" in tg.messages_to(7001)[1]["text"]


async def test_panel_admins_crud_and_alerts(env):
    service, tg = env.service, env.tg
    assert service.all_admin_ids() == {ADMIN_ID}

    await register(service, 7001, name="Помощник", username="helper")
    listed = await service.admin_list_admins(ADMIN_ID)
    assert [a["id"] for a in listed["admins"]] == [ADMIN_ID]
    assert listed["admins"][0]["source"] == "env"
    assert listed["admins"][0]["removable"] is False
    assert listed["admins"][0]["is_self"] is True
    assert listed["env_admin_ids"] == [ADMIN_ID]

    # Добавление по @username (регистр не важен).
    added = await service.admin_add_admin("@Helper", ADMIN_ID)
    assert added["message"] == "Администратор добавлен"
    by_id = {a["id"]: a for a in added["admins"]}
    assert by_id[7001]["source"] == "panel"
    assert by_id[7001]["removable"] is True
    assert by_id[7001]["is_self"] is False
    assert by_id[7001]["username"] == "helper"
    assert by_id[7001]["first_name"] == "Помощник"
    assert service.is_admin(7001) is True
    assert any("права администратора" in m["text"] for m in tg.messages_to(7001))

    # Дубликат и ошибки валидации.
    with pytest.raises(ServiceError) as exc_info:
        await service.admin_add_admin("7001", ADMIN_ID)
    assert exc_info.value.code == "admin_exists" and exc_info.value.status == 409
    with pytest.raises(ServiceError) as exc_info:
        await service.admin_add_admin("   ", ADMIN_ID)
    assert exc_info.value.code == "admin_required"
    with pytest.raises(ServiceError) as exc_info:
        await service.admin_add_admin("не админ", ADMIN_ID)
    assert exc_info.value.code == "bad_admin_ref"
    with pytest.raises(ServiceError) as exc_info:
        await service.admin_add_admin("@nobody_here", ADMIN_ID)
    assert exc_info.value.code == "admin_user_not_found" and exc_info.value.status == 404

    # По числовому ID можно добавить даже того, кто ещё не открывал приложение;
    # исключение из антифрода для админа действует сразу после входа.
    added = await service.admin_add_admin("8000000009", ADMIN_ID)
    assert service.is_admin(8_000_000_009) is True
    assert [a["id"] for a in added["admins"]] == [ADMIN_ID, 7001, 8_000_000_009]
    state = await register(service, 8_000_000_009, name="Новый админ")
    assert state["account_ok"] is True
    assert state["is_admin"] is True

    # Уведомления о готовности/ошибках уходят и добавленным админам.
    await service._send_admin_alert("Проверка связи")
    assert any("Проверка связи" in m["text"] for m in tg.messages_to(7001))
    assert any("Проверка связи" in m["text"] for m in tg.messages_to(8_000_000_009))

    # Снять самого себя нельзя; админа из ADMIN_IDS — тоже.
    with pytest.raises(ServiceError) as exc_info:
        await service.admin_remove_admin(7001, 7001)
    assert exc_info.value.code == "cannot_remove_self"
    with pytest.raises(ServiceError) as exc_info:
        await service.admin_remove_admin(ADMIN_ID, 7001)
    assert exc_info.value.code == "env_admin"

    # Новый экземпляр сервиса подхватывает добавленных админов из БД.
    fresh = GiveawayService(env.settings, env.sessions, tg)
    await fresh.load_admins()
    assert fresh.all_admin_ids() == {ADMIN_ID, 7001, 8_000_000_009}

    removed = await service.admin_remove_admin(7001, ADMIN_ID)
    assert [a["id"] for a in removed["admins"]] == [ADMIN_ID, 8_000_000_009]
    assert service.is_admin(7001) is False
    with pytest.raises(ServiceError) as exc_info:
        await service.admin_remove_admin(7001, ADMIN_ID)
    assert exc_info.value.code == "not_found"


async def test_join_request_is_pending_until_approved(env):
    service, tg = env.service, env.tg
    chats = await add_two_chats(service)
    await register(service, 5001, name="Реферер")
    await register(service, 6001, name="Друг", start_param="ref_5001")
    tg.default_subscribed = False

    async def apply(chat, uid, *, is_bot=False):
        await service.handle_join_request(
            {
                "chat": {"id": chat["chat_id"], "title": chat["title"], "type": chat["type"]},
                "from": {"id": uid, "is_bot": is_bot},
            }
        )

    # Заявка в обязательный канал: в состоянии — pending, проверка не проходит.
    tg.set_member(chats[1]["chat_id"], 6001, "member")
    await apply(chats[0], 6001)
    state = await service.get_state(6001)
    assert state["pending_chat_ids"] == [chats[0]["id"]]
    assert state["subscriptions_ok"] is False

    result = await service.check_subscriptions(6001)
    assert result["ok"] is False
    assert result["reason"] == "pending_approval"
    assert result["missing"] == []
    assert [p["id"] for p in result["pending"]] == [chats[0]["id"]]
    assert result["state"]["pending_chat_ids"] == [chats[0]["id"]]
    ref_state = await service.get_state(5001)
    assert ref_state["qualified_referrals"] == 0
    assert ref_state["pending_referrals"] == 1

    # Второй канал ещё не подписан — проверка сообщает и о pending, и о missing.
    tg.set_member(chats[1]["chat_id"], 6001, "left")
    result = await service.check_subscriptions(6001)
    assert result["reason"] == "not_subscribed"
    assert [m["id"] for m in result["missing"]] == [chats[1]["id"]]
    assert [p["id"] for p in result["pending"]] == [chats[0]["id"]]

    # Заявку одобрили (chat_member subscribed) — pending исчезает, но подписка ещё не полная.
    tg.set_member(chats[0]["chat_id"], 6001, "member")
    await service.handle_chat_member_update(
        {
            "chat": {"id": chats[0]["chat_id"], "title": chats[0]["title"]},
            "from": {"id": ADMIN_ID},
            "old_chat_member": {"status": "left", "user": {"id": 6001}},
            "new_chat_member": {"status": "member", "user": {"id": 6001}},
        }
    )
    state = await service.get_state(6001)
    assert state["pending_chat_ids"] == []
    result = await service.check_subscriptions(6001)
    assert result["reason"] == "not_subscribed"
    assert [m["id"] for m in result["missing"]] == [chats[1]["id"]]
    assert result["pending"] == []

    # Подписался на второй канал — проверка проходит, друг засчитан.
    tg.set_member(chats[1]["chat_id"], 6001, "member")
    result = await service.check_subscriptions(6001)
    assert result["ok"] is True
    assert result["reason"] == "ok"
    assert (await service.get_state(5001))["qualified_referrals"] == 1

    # Заявка в необязательный чат и заявка от бота игнорируются.
    await apply({"chat_id": -100999, "title": "Лишний", "type": "channel"}, 6001)
    await apply(chats[0], 6001, is_bot=True)
    assert (await service.get_state(6001))["pending_chat_ids"] == []

    # Просроченная заявка (3 суток) больше не считается ожидающей и удаляется.
    await register(service, 6002, name="Второй")
    await apply(chats[0], 6002)
    async with env.sessions() as session:
        async with session.begin():
            row = await session.get(JoinRequest, {"user_id": 6002, "chat_id": chats[0]["chat_id"]})
            row.created_at = now_ts() - JOIN_REQUEST_TTL_SECONDS - 10
    assert (await service.get_state(6002))["pending_chat_ids"] == []
    result = await service.check_subscriptions(6002)
    assert result["reason"] == "not_subscribed"
    assert [m["id"] for m in result["missing"]] == [chats[0]["id"], chats[1]["id"]]
    assert result["pending"] == []
    async with env.sessions() as session:
        assert await session.get(JoinRequest, {"user_id": 6002, "chat_id": chats[0]["chat_id"]}) is None

    # Удаление канала из обязательных очищает его заявки.
    await apply(chats[1], 6002)
    assert (await service.get_state(6002))["pending_chat_ids"] == [chats[1]["id"]]
    await service.admin_remove_chat(chats[1]["id"])
    assert (await service.get_state(6002))["pending_chat_ids"] == []


async def test_reconcile_treats_pending_request_as_not_subscribed(env):
    service, tg = env.service, env.tg
    chats = await make_ready_pair(env)

    # Друг 6001 вышел из канала и подал заявку на возврат: заявка не подписка.
    tg.set_member(chats[0]["chat_id"], 6001, "left")
    await service.handle_join_request({"chat": {"id": chats[0]["chat_id"]}, "from": {"id": 6001}})
    assert (await service.get_state(6001))["pending_chat_ids"] == [chats[0]["id"]]

    stats = await service.reconcile()
    assert stats["referrals_invalidated"] == 1
    assert (await service.get_state(5001))["qualified_referrals"] == 1
    state = await service.get_state(6001)
    assert state["subscriptions_ok"] is False
    assert state["pending_chat_ids"] == [chats[0]["id"]]


async def test_bot_update_dispatch_for_join_request(env):
    from backend.bot import ALLOWED_UPDATES, BotRunner

    assert "chat_join_request" in ALLOWED_UPDATES
    chats = await add_two_chats(env.service)
    await register(env.service, 4444, name="Заявитель")
    runner = BotRunner(env.service)
    await runner.handle_update(
        {
            "update_id": 1,
            "chat_join_request": {
                "chat": {"id": chats[0]["chat_id"], "title": chats[0]["title"], "type": "channel"},
                "from": {"id": 4444, "first_name": "Заявитель"},
            },
        }
    )
    assert (await env.service.get_state(4444))["pending_chat_ids"] == [chats[0]["id"]]
