"""Бизнес-логика раздачи: рефералы, проверки подписок, антифрод, админ-операции."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable
from urllib.parse import quote

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .auth import parse_referrer_id
from .config import Settings
from .cryptobot import CryptoBotClient, CryptoBotError, InMemoryCryptoBotClient
from .models import (
    Admin,
    AppSetting,
    JoinRequest,
    Payment,
    PendingReferral,
    Referral,
    RequiredChat,
    User,
    now_ts,
)
from .telegram import (
    InMemoryTelegramClient,
    TelegramBadRequest,
    TelegramClient,
    TelegramError,
    TelegramForbidden,
    is_blocked_error,
    is_member_subscribed,
    is_not_participant_error,
)

log = logging.getLogger(__name__)

TelegramLike = TelegramClient | InMemoryTelegramClient
CryptoBotLike = CryptoBotClient | InMemoryCryptoBotClient

USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
CHAT_TYPES = {"channel", "supergroup", "group"}
# Сколько храним заявку на вступление, если Telegram не прислал событие об одобрении/отказе.
JOIN_REQUEST_TTL_SECONDS = 3 * 24 * 60 * 60
STARS_CURRENCY = "XTR"
MAX_REQUIRED_REFERRALS = 1000
MAX_PRICE_STARS = 1_000_000
MAX_PRICE_GRAM = Decimal("1000000")
MAX_GRAM_DECIMALS = 9


@dataclass(frozen=True)
class GiveawayConfig:
    """Текущие настройки раздачи (из БД, с запасными значениями из env)."""

    required_referrals: int
    payments_enabled: bool
    price_stars: int
    price_gram: str


class ServiceError(Exception):
    """Ошибка, которую можно показать пользователю/администратору."""

    def __init__(self, message: str, *, code: str = "bad_request", status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


class GiveawayService:
    def __init__(
        self,
        settings: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        tg: TelegramLike,
        crypto: CryptoBotLike | None = None,
    ) -> None:
        self.settings = settings
        self.sessions = sessionmaker
        self.tg = tg
        self.crypto = crypto
        self.bot_username: str = (settings.bot_username or getattr(tg, "username", "") or "").strip().lstrip("@")
        self._check_alert_at: dict[int, float] = {}
        # Администраторы, добавленные через панель (кэш таблицы admins).
        self._extra_admins: set[int] = set()

    # ── маленькие помощники ─────────────────────────────────────────────────

    def all_admin_ids(self) -> set[int]:
        return set(self.settings.admin_ids) | self._extra_admins

    def is_admin(self, telegram_id: int) -> bool:
        uid = int(telegram_id)
        return uid in self.settings.admin_ids or uid in self._extra_admins

    async def load_admins(self) -> None:
        """Загружает администраторов, добавленных через панель (вызывается при старте)."""
        async with self.sessions() as session:
            ids = list(await session.scalars(select(Admin.telegram_id)))
        self._extra_admins = {int(i) for i in ids}

    # ── настройки раздачи (БД) ──────────────────────────────────────────────

    def _cryptobot_available(self) -> bool:
        if isinstance(self.crypto, InMemoryCryptoBotClient):
            return True
        return bool(self.settings.cryptobot_token) and self.crypto is not None

    @staticmethod
    def normalize_price_gram(raw: Any) -> str:
        """Проверяет и нормализует сумму в GRAM (TON): '1,50' -> '1.5'."""
        if raw is None or isinstance(raw, bool):
            raise ServiceError("Укажите цену в GRAM числом больше нуля", code="bad_price_gram")
        text = str(raw).strip().replace(",", ".").replace(" ", "")
        if not text:
            raise ServiceError("Укажите цену в GRAM числом больше нуля", code="bad_price_gram")
        try:
            value = Decimal(text)
        except (InvalidOperation, ValueError) as exc:
            raise ServiceError("Цена в GRAM должна быть числом, например 1 или 1.5", code="bad_price_gram") from exc
        if not value.is_finite() or value <= 0:
            raise ServiceError("Цена в GRAM должна быть больше нуля", code="bad_price_gram")
        if value > MAX_PRICE_GRAM:
            raise ServiceError("Слишком большая цена в GRAM", code="bad_price_gram")
        exponent = value.as_tuple().exponent
        if isinstance(exponent, int) and exponent < 0 and -exponent > MAX_GRAM_DECIMALS:
            raise ServiceError(f"В GRAM не больше {MAX_GRAM_DECIMALS} знаков после запятой", code="bad_price_gram")
        normalized = format(value.normalize(), "f")
        if "." in normalized:
            whole, frac = normalized.split(".", 1)
            frac = frac.rstrip("0")
            normalized = whole + ("." + frac if frac else "")
        if not normalized or normalized in {"0", "-0"}:
            raise ServiceError("Цена в GRAM должна быть больше нуля", code="bad_price_gram")
        return normalized

    @staticmethod
    def _parse_bool_setting(raw: str | None, default: bool) -> bool:
        if raw is None:
            return default
        value = str(raw).strip().lower()
        if value in {"1", "true", "yes", "on", "да"}:
            return True
        if value in {"0", "false", "no", "off", "нет"}:
            return False
        return default

    def _default_config(self) -> GiveawayConfig:
        try:
            price_gram = self.normalize_price_gram(self.settings.price_gram)
        except ServiceError:
            price_gram = "1"
        required = min(MAX_REQUIRED_REFERRALS, max(1, int(self.settings.required_referrals or 1)))
        price_stars = min(MAX_PRICE_STARS, max(1, int(self.settings.price_stars or 1)))
        return GiveawayConfig(
            required_referrals=required,
            payments_enabled=bool(self.settings.payments_enabled),
            price_stars=price_stars,
            price_gram=price_gram,
        )

    async def _read_config(self, session: AsyncSession) -> GiveawayConfig:
        rows = (await session.execute(select(AppSetting.key, AppSetting.value))).all()
        stored = {str(key): str(value) for key, value in rows}
        default = self._default_config()

        required = default.required_referrals
        try:
            parsed_required = int(stored.get("required_referrals", ""))
            if 1 <= parsed_required <= MAX_REQUIRED_REFERRALS:
                required = parsed_required
        except (TypeError, ValueError):
            pass

        payments_enabled = self._parse_bool_setting(stored.get("payments_enabled"), default.payments_enabled)

        price_stars = default.price_stars
        try:
            parsed_stars = int(stored.get("price_stars", ""))
            if 1 <= parsed_stars <= MAX_PRICE_STARS:
                price_stars = parsed_stars
        except (TypeError, ValueError):
            pass

        price_gram = default.price_gram
        if "price_gram" in stored:
            try:
                price_gram = self.normalize_price_gram(stored["price_gram"])
            except ServiceError:
                pass

        return GiveawayConfig(
            required_referrals=required,
            payments_enabled=payments_enabled,
            price_stars=price_stars,
            price_gram=price_gram,
        )

    def _settings_payload(self, cfg: GiveawayConfig) -> dict[str, Any]:
        asset = (self.settings.cryptobot_asset or "TON").strip().upper() or "TON"
        return {
            "required_referrals": cfg.required_referrals,
            "payments_enabled": cfg.payments_enabled,
            "price_stars": cfg.price_stars,
            "price_gram": cfg.price_gram,
            "cryptobot_available": self._cryptobot_available(),
            "price_gram_asset": asset,
        }

    async def admin_get_settings(self) -> dict[str, Any]:
        async with self.sessions() as session:
            cfg = await self._read_config(session)
        return self._settings_payload(cfg)

    async def admin_update_settings(
        self,
        *,
        required_referrals: Any = None,
        payments_enabled: Any = None,
        price_stars: Any = None,
        price_gram: Any = None,
    ) -> dict[str, Any]:
        async with self.sessions() as session:
            current = await self._read_config(session)

        if required_referrals is not None:
            if isinstance(required_referrals, bool):
                raise ServiceError("Количество друзей должно быть целым числом", code="bad_required_referrals")
            try:
                new_required = int(required_referrals)
            except (TypeError, ValueError) as exc:
                raise ServiceError("Количество друзей должно быть целым числом", code="bad_required_referrals") from exc
            if str(required_referrals).strip() not in {str(new_required), f"+{new_required}"} and not isinstance(required_referrals, int):
                raise ServiceError("Количество друзей должно быть целым числом", code="bad_required_referrals")
            if not (1 <= new_required <= MAX_REQUIRED_REFERRALS):
                raise ServiceError(
                    f"Количество друзей должно быть от 1 до {MAX_REQUIRED_REFERRALS}",
                    code="bad_required_referrals",
                )
        else:
            new_required = current.required_referrals

        if payments_enabled is not None:
            if isinstance(payments_enabled, bool):
                new_payments = payments_enabled
            elif payments_enabled in (0, 1):
                new_payments = bool(payments_enabled)
            elif isinstance(payments_enabled, str) and payments_enabled.strip().lower() in {"true", "false", "1", "0"}:
                new_payments = payments_enabled.strip().lower() in {"true", "1"}
            else:
                raise ServiceError("Некорректное значение переключателя оплаты", code="bad_payments_enabled")
        else:
            new_payments = current.payments_enabled

        if price_stars is not None:
            if isinstance(price_stars, bool):
                raise ServiceError("Цена в Stars должна быть целым числом", code="bad_price_stars")
            try:
                new_stars = int(price_stars)
            except (TypeError, ValueError) as exc:
                raise ServiceError("Цена в Stars должна быть целым числом", code="bad_price_stars") from exc
            if not isinstance(price_stars, int) and str(price_stars).strip() not in {str(new_stars), f"+{new_stars}"}:
                raise ServiceError("Цена в Stars должна быть целым числом", code="bad_price_stars")
            if not (1 <= new_stars <= MAX_PRICE_STARS):
                raise ServiceError(f"Цена в Stars должна быть от 1 до {MAX_PRICE_STARS}", code="bad_price_stars")
        else:
            new_stars = current.price_stars

        if price_gram is not None:
            new_gram = self.normalize_price_gram(price_gram)
        else:
            new_gram = current.price_gram

        now = now_ts()
        values = {
            "required_referrals": str(new_required),
            "payments_enabled": "1" if new_payments else "0",
            "price_stars": str(new_stars),
            "price_gram": new_gram,
        }
        newly_ready = 0
        async with self.sessions() as session:
            async with session.begin():
                for key, value in values.items():
                    row = await session.get(AppSetting, key)
                    if row is None:
                        session.add(AppSetting(key=key, value=value, updated_at=now))
                    else:
                        row.value = value
                        row.updated_at = now
                users = list(await session.scalars(select(User).where(User.issued_bear == 0)))
                for user in users:
                    if await self._refresh_ready(session, user.telegram_id):
                        newly_ready += 1

        payload = await self.admin_get_settings()
        payload["message"] = "Настройки сохранены"
        if newly_ready:
            await self._send_admin_alert(
                "⚙️ Настройки раздачи изменены.\n"
                f"В список «Пора выдать мишку» добавились участники: {newly_ready}. "
                "Открой приложение → «Админ» → «Мишки»."
            )
        return payload

    def is_account_ok(self, telegram_id: int) -> bool:
        """Антифрод «не новорег».

        Telegram ID растут по мере регистрации, поэтому «старые» аккаунты имеют
        ID меньше порога MAX_USER_ID. Администраторы исключение.
        """
        limit = self.settings.max_user_id
        if limit <= 0 or self.is_admin(telegram_id):
            return True
        return int(telegram_id) < limit

    def app_link(self, start_param: str | None = None) -> str | None:
        username = (self.settings.bot_username or self.bot_username or getattr(self.tg, "username", "") or "").strip().lstrip("@")
        if not username:
            return None
        base = f"https://t.me/{username}/{self.settings.app_short_name}"
        if start_param:
            base += f"?startapp={quote(start_param, safe='')}"
        return base

    def _app_button(self, text: str = "🎁 Открыть приложение") -> dict[str, Any] | None:
        link = self.app_link()
        if not link:
            return None
        return {"inline_keyboard": [[{"text": text, "url": link}]]}

    @staticmethod
    def _display_name(user: User) -> str:
        name = " ".join(p for p in [user.first_name or "", user.last_name or ""] if p).strip()
        return name or "Пользователь"

    @classmethod
    def _display_with_username(cls, user: User) -> str:
        name = cls._display_name(user)
        if user.username:
            return f"{name} (@{user.username})"
        return f"{name} (ID {user.telegram_id})"

    def _link_for_chat(self, chat: RequiredChat) -> str | None:
        if chat.invite_link:
            return chat.invite_link
        if chat.username:
            return f"https://t.me/{chat.username}"
        return None

    def _serialize_chat(self, chat: RequiredChat) -> dict[str, Any]:
        return {
            "id": chat.id,
            "chat_id": chat.chat_id,
            "title": chat.title,
            "username": chat.username,
            "type": chat.chat_type,
            "type_label": "Канал" if chat.chat_type == "channel" else "Чат",
            "link": self._link_for_chat(chat),
            "created_at": chat.created_at,
        }

    @staticmethod
    def _format_time(ts: int | None) -> str:
        if not ts:
            return ""
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d.%m.%Y")

    # ── подсчёты ────────────────────────────────────────────────────────────

    async def _qualified_count(self, session: AsyncSession, user_id: int) -> int:
        value = await session.scalar(
            select(func.count()).select_from(Referral).where(Referral.referrer_id == user_id, Referral.status == "qualified")
        )
        return int(value or 0)

    async def _referral_counts(self, session: AsyncSession, user_id: int) -> dict[str, int]:
        rows = (
            await session.execute(
                select(Referral.status, func.count()).where(Referral.referrer_id == user_id).group_by(Referral.status)
            )
        ).all()
        counts = {"pending": 0, "qualified": 0, "invalid": 0}
        for status, count in rows:
            if status in counts:
                counts[status] = int(count)
        return counts

    async def _has_paid(self, session: AsyncSession, user_id: int) -> bool:
        payment_id = await session.scalar(
            select(Payment.id).where(Payment.user_id == int(user_id), Payment.status == "paid").limit(1)
        )
        return payment_id is not None

    async def _build_state(self, session: AsyncSession, user_id: int) -> dict[str, Any]:
        user = await session.get(User, user_id)
        if user is None:
            raise ServiceError("Пользователь не найден", code="not_found", status=404)
        chats = list(await session.scalars(select(RequiredChat).order_by(RequiredChat.id)))
        counts = await self._referral_counts(session, user_id)
        cfg = await self._read_config(session)
        paid = await self._has_paid(session, user_id)
        payment_required = bool(cfg.payments_enabled and not paid and not user.issued_bear)
        account_ok = self.is_account_ok(user_id)
        required = cfg.required_referrals
        qualified = counts["qualified"]
        eligible = bool(
            account_ok
            and user.subscriptions_ok
            and not user.bot_blocked
            and qualified >= required
            and not payment_required
        )
        if user.issued_bear:
            status = "issued"
        elif eligible:
            status = "ready"
        else:
            status = "in_progress"
        referral_link = None if payment_required else self.app_link(f"ref_{user_id}")
        pending_rows = await session.scalars(
            select(JoinRequest.chat_id).where(
                JoinRequest.user_id == user_id,
                JoinRequest.created_at >= now_ts() - JOIN_REQUEST_TTL_SECONDS,
            )
        )
        # Фронтенду нужны id записей RequiredChat (а не Telegram chat_id).
        chat_id_to_pk = {int(c.chat_id): int(c.id) for c in chats}
        pending_chat_ids = [chat_id_to_pk[int(cid)] for cid in pending_rows if int(cid) in chat_id_to_pk]
        first_name = user.first_name or "Друг"
        share_text = (
            f"🧸 {first_name}, держи шанс забрать Telegram-мишку! "
            f"Подпишись на каналы по ссылке и участвуй в раздаче:"
        )
        return {
            "user": {
                "id": user.telegram_id,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "username": user.username,
                "is_admin": self.is_admin(user_id),
            },
            "is_admin": self.is_admin(user_id),
            "account_ok": account_ok,
            "subscriptions_ok": bool(user.subscriptions_ok),
            "required_chats": [self._serialize_chat(c) for c in chats],
            "pending_chat_ids": pending_chat_ids,
            "required_referrals": required,
            "qualified_referrals": qualified,
            "pending_referrals": counts["pending"],
            "invalid_referrals": counts["invalid"],
            "eligible": eligible,
            "issued_bear": bool(user.issued_bear),
            "issued_at": user.issued_at,
            "status": status,
            "referral_link": referral_link,
            "share_text": share_text,
            "payments_enabled": bool(cfg.payments_enabled),
            "paid": bool(paid),
            "payment_required": payment_required,
            "price_stars": cfg.price_stars,
            "price_gram": cfg.price_gram,
            "cryptobot_available": self._cryptobot_available(),
            "bot_username": (self.settings.bot_username or self.bot_username or "").strip().lstrip("@"),
            "app_short_name": self.settings.app_short_name,
        }

    async def _refresh_ready(self, session: AsyncSession, user_id: int) -> bool:
        """Синхронизирует флаг ready_notified. Возвращает True при переходе в ready."""
        user = await session.get(User, user_id)
        if user is None:
            return False
        cfg = await self._read_config(session)
        qualified = await self._qualified_count(session, user_id)
        payment_required = bool(cfg.payments_enabled and not await self._has_paid(session, user_id))
        eligible = bool(
            self.is_account_ok(user_id)
            and user.subscriptions_ok
            and not user.bot_blocked
            and qualified >= cfg.required_referrals
            and not payment_required
        )
        should_be_ready = eligible and not user.issued_bear
        if should_be_ready and not user.ready_notified:
            user.ready_notified = 1
            user.updated_at = now_ts()
            return True
        if not should_be_ready and user.ready_notified:
            user.ready_notified = 0
            user.updated_at = now_ts()
        return False

    # ── рефералы ────────────────────────────────────────────────────────────

    async def _bind_referral(self, session: AsyncSession, new_user_id: int, start_param: str | None, now: int) -> None:
        # 1) startapp=ref_<id> из подписанного initData
        referrer_id = parse_referrer_id(start_param)
        # 2) запасной вариант: пользователь нажал /start ref_<id> в боте
        pending = await session.get(PendingReferral, new_user_id)
        if pending is not None:
            if referrer_id is None:
                referrer_id = pending.referrer_id
            await session.delete(pending)

        if referrer_id is None or referrer_id == new_user_id:
            return
        referrer = await session.get(User, referrer_id)
        if referrer is None:
            return
        existing = await session.scalar(select(Referral.id).where(Referral.referred_id == new_user_id))
        if existing is not None:
            return
        session.add(
            Referral(
                referrer_id=referrer_id,
                referred_id=new_user_id,
                status="pending",
                created_at=now,
            )
        )

    def _invalidate_referral(self, referral: Referral, reason: str, now: int) -> None:
        referral.status = "invalid"
        referral.invalidated_at = now
        referral.invalid_reason = reason[:128]

    # ── авторизация и состояние ─────────────────────────────────────────────

    async def authenticate_user(self, tg_user: dict[str, Any], start_param: str | None = None) -> dict[str, Any]:
        uid = int(tg_user["id"])
        username = (tg_user.get("username") or None)
        if username:
            username = str(username).lstrip("@")[:64] or None
        first_name = str(tg_user.get("first_name") or "")[:256]
        last_name = (str(tg_user.get("last_name"))[:256] if tg_user.get("last_name") else None)
        now = now_ts()

        last_error: Exception | None = None
        for attempt in range(2):
            try:
                async with self.sessions() as session:
                    async with session.begin():
                        user = await session.get(User, uid)
                        if user is None:
                            user = User(
                                telegram_id=uid,
                                username=username,
                                first_name=first_name,
                                last_name=last_name,
                                bot_blocked=0,
                                subscriptions_ok=0,
                                issued_bear=0,
                                ready_notified=0,
                                created_at=now,
                                updated_at=now,
                                last_seen_at=now,
                            )
                            session.add(user)
                            await session.flush()
                            await self._bind_referral(session, uid, start_param, now)
                        else:
                            user.username = username
                            user.first_name = first_name
                            user.last_name = last_name
                            user.last_seen_at = now
                            user.updated_at = now
                            if user.bot_blocked:
                                # Пользователь снова открыл Mini App — значит бот разблокирован.
                                user.bot_blocked = 0
                                await self._refresh_ready(session, uid)
                            pending = await session.get(PendingReferral, uid)
                            if pending is not None:
                                await session.delete(pending)
                        state = await self._build_state(session, uid)
                return state
            except IntegrityError as exc:
                last_error = exc
                # Гонка двух первых открытий: просто перечитываем пользователя.
                if attempt == 1:
                    break
        raise ServiceError("Не удалось создать профиль, попробуйте ещё раз", code="db_error", status=500) from last_error

    async def get_state(self, user_id: int) -> dict[str, Any]:
        async with self.sessions() as session:
            return await self._build_state(session, user_id)

    # ── проверка подписок ───────────────────────────────────────────────────

    async def _check_memberships(
        self, user_id: int, chats: list[RequiredChat]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """Возвращает (missing, pending, errors).

        pending — пользователь не состоит в канале, но в базе есть его заявка
        на вступление (chat_join_request), которую администратор канала ещё не одобрил.
        """
        now = now_ts()
        cutoff = now - JOIN_REQUEST_TTL_SECONDS
        async with self.sessions() as session:
            rows = (
                await session.execute(
                    select(JoinRequest.chat_id, JoinRequest.created_at).where(JoinRequest.user_id == user_id)
                )
            ).all()
        pending_map = {int(cid): int(ts) for cid, ts in rows if int(ts) >= cutoff}
        had_expired = any(int(ts) < cutoff for _, ts in rows)

        async def check_one(chat: RequiredChat) -> tuple[str, RequiredChat, str]:
            def not_member_kind() -> str:
                return "pending" if chat.chat_id in pending_map else "missing"

            try:
                member = await self.tg.get_chat_member(chat.chat_id, user_id)
                if is_member_subscribed(member):
                    return ("ok", chat, "")
                return (not_member_kind(), chat, "")
            except TelegramError as exc:
                if is_not_participant_error(exc):
                    return (not_member_kind(), chat, "")
                log.warning("getChatMember chat=%s user=%s: %s", chat.chat_id, user_id, exc.description)
                self._alert_check_error(chat, exc)
                return ("error", chat, exc.description or "Не удалось проверить канал")
            except Exception as exc:  # noqa: BLE001 - не роняем проверку из-за одного чата
                log.exception("Ошибка проверки чата %s", chat.chat_id)
                self._alert_check_error(chat, exc)
                return ("error", chat, "Не удалось проверить канал")

        results = await asyncio.gather(*(check_one(c) for c in chats)) if chats else []

        missing: list[dict[str, Any]] = []
        pending: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        approved_chat_ids: list[int] = []
        for kind, chat, message in results:
            item = {"id": chat.id, "chat_id": chat.chat_id, "title": chat.title}
            if kind == "missing":
                missing.append(item)
            elif kind == "pending":
                pending.append(item)
            elif kind == "error":
                errors.append({**item, "message": message})
            elif chat.chat_id in pending_map:
                # Подписка подтверждена (заявку одобрили) — запись о заявке больше не нужна.
                approved_chat_ids.append(chat.chat_id)

        if approved_chat_ids or had_expired:
            async with self.sessions() as session:
                async with session.begin():
                    if approved_chat_ids:
                        await session.execute(
                            delete(JoinRequest).where(
                                JoinRequest.user_id == user_id, JoinRequest.chat_id.in_(approved_chat_ids)
                            )
                        )
                    if had_expired:
                        await session.execute(
                            delete(JoinRequest).where(JoinRequest.user_id == user_id, JoinRequest.created_at < cutoff)
                        )
        return missing, pending, errors

    def _alert_check_error(self, chat: RequiredChat, exc: Exception) -> None:
        now = time.time()
        last = self._check_alert_at.get(chat.chat_id, 0)
        if now - last < 3600:
            return
        self._check_alert_at[chat.chat_id] = now
        description = getattr(exc, "description", "") or str(exc)
        text = (
            f"⚠️ Не удалось проверить подписку в «{chat.title}».\n"
            f"Ответ Telegram: {description[:300]}\n\n"
            "Убедитесь, что бот назначен администратором этого канала/чата."
        )
        try:
            asyncio.get_running_loop().create_task(self._send_admin_alert(text))
        except RuntimeError:
            pass

    async def check_subscriptions(self, user_id: int) -> dict[str, Any]:
        async with self.sessions() as session:
            user = await session.get(User, user_id)
            if user is None:
                raise ServiceError("Пользователь не найден", code="not_found", status=404)
            chats = list(await session.scalars(select(RequiredChat).order_by(RequiredChat.id)))

        if not self.is_account_ok(user_id):
            state = await self.get_state(user_id)
            return {"ok": False, "reason": "new_account", "missing": [], "pending": [], "errors": [], "state": state}

        missing, pending, errors = await self._check_memberships(user_id, chats)
        all_ok = not missing and not pending and not errors
        now = now_ts()

        became_ready = False
        newly_qualified = False
        qualified_referrer_id: int | None = None
        referrer_became_ready = False
        invalidated_referrer_id: int | None = None
        invalid_chat_title = ""
        user_name = ""

        async with self.sessions() as session:
            async with session.begin():
                user = await session.get(User, user_id)
                if user is None:
                    raise ServiceError("Пользователь не найден", code="not_found", status=404)
                user.subscriptions_ok = 1 if all_ok else 0
                user.updated_at = now
                user.last_seen_at = now
                user_name = self._display_name(user)

                referral = await session.scalar(select(Referral).where(Referral.referred_id == user_id))
                if all_ok and referral is not None and referral.status == "pending":
                    referral.status = "qualified"
                    referral.qualified_at = now
                    referral.invalidated_at = None
                    referral.invalid_reason = None
                    newly_qualified = True
                    qualified_referrer_id = referral.referrer_id
                elif (not all_ok) and (missing or pending) and referral is not None and referral.status == "qualified":
                    # Пользователь сам нажал «Проверить» и оказался не подписан —
                    # значит друг вылетел из канала, даже если событие не пришло.
                    lost_chat = (missing or pending)[0]
                    self._invalidate_referral(referral, f"left_chat:{lost_chat['chat_id']}", now)
                    invalidated_referrer_id = referral.referrer_id
                    invalid_chat_title = lost_chat["title"]

                became_ready = await self._refresh_ready(session, user_id)
                if invalidated_referrer_id is not None:
                    await self._refresh_ready(session, invalidated_referrer_id)
                if qualified_referrer_id is not None:
                    referrer_became_ready = await self._refresh_ready(session, qualified_referrer_id)

                state = await self._build_state(session, user_id)

        # ── побочные эффекты только после коммита ───────────────────────────
        if invalidated_referrer_id is not None:
            await self._notify_referral_invalid(
                invalidated_referrer_id, user_name, f"больше не подписан на «{invalid_chat_title}»"
            )
        if became_ready:
            await self._notify_ready(user_id)
        if newly_qualified and qualified_referrer_id is not None:
            if referrer_became_ready:
                await self._notify_ready(
                    qualified_referrer_id,
                    extra_user_text=f"🎉 Твой друг {user_name} выполнил все условия и засчитан!\n\n",
                )
            else:
                await self._notify_referrer_qualified(qualified_referrer_id, user_name)

        if all_ok:
            reason = "ok"
        elif missing:
            reason = "not_subscribed"
        elif pending:
            reason = "pending_approval"
        else:
            reason = "check_error"
        return {
            "ok": all_ok,
            "reason": reason,
            "missing": [{"id": m["id"], "title": m["title"]} for m in missing],
            "pending": [{"id": p["id"], "title": p["title"]} for p in pending],
            "errors": [{"id": e["id"], "title": e["title"], "message": e["message"]} for e in errors],
            "state": state,
        }

    # ── уведомления ─────────────────────────────────────────────────────────

    async def _send_safe(self, user_id: int, text: str, reply_markup: dict[str, Any] | None = None) -> bool:
        try:
            await self.tg.send_message(user_id, text, reply_markup=reply_markup)
            return True
        except TelegramForbidden as exc:
            if is_blocked_error(exc):
                await self._mark_bot_blocked(user_id, notify=True)
            else:
                log.info("Не удалось отправить сообщение %s: %s", user_id, exc.description)
        except TelegramError as exc:
            log.info("Не удалось отправить сообщение %s: %s", user_id, exc.description)
        except Exception:  # noqa: BLE001
            log.exception("Не удалось отправить сообщение %s", user_id)
        return False

    async def _send_admin_alert(self, text: str, reply_markup: dict[str, Any] | None = None) -> None:
        for admin_id in sorted(self.all_admin_ids()):
            try:
                await self.tg.send_message(admin_id, text, reply_markup=reply_markup)
            except Exception as exc:  # noqa: BLE001
                log.info("Не удалось уведомить админа %s: %s", admin_id, getattr(exc, "description", exc))

    async def _notify_ready(self, user_id: int, *, extra_user_text: str = "") -> None:
        async with self.sessions() as session:
            user = await session.get(User, user_id)
            if user is None:
                return
            qualified = await self._qualified_count(session, user_id)
            display = self._display_with_username(user)
            cfg = await self._read_config(session)
        required = cfg.required_referrals
        admin_text = (
            "🎉 Пора выдать мишку!\n\n"
            f"{display} выполнил все условия: приглашено {qualified} из {required} друзей.\n\n"
            "Открой приложение → «Админ» → «Мишки», чтобы отметить выдачу."
        )
        await self._send_admin_alert(admin_text, reply_markup=self._app_button())
        user_text = (
            f"{extra_user_text}"
            "🎉 Ты выполнил все условия!\n"
            f"Засчитано друзей: {qualified} из {required}.\n\n"
            "Заявка уже у администратора — мишка будет выдан в ближайшее время. 🧸"
        )
        await self._send_safe(user_id, user_text, reply_markup=self._app_button("🧸 Открыть раздачу"))

    async def _notify_referrer_qualified(self, referrer_id: int, referred_name: str) -> None:
        async with self.sessions() as session:
            referrer = await session.get(User, referrer_id)
            if referrer is None:
                return
            qualified = await self._qualified_count(session, referrer_id)
            blocked = bool(referrer.bot_blocked)
            cfg = await self._read_config(session)
        if blocked:
            return
        required = cfg.required_referrals
        text = (
            f"🎉 +1 друг! {referred_name} подписался на все каналы и засчитан.\n"
            f"Засчитано друзей: {qualified} из {required}."
        )
        await self._send_safe(referrer_id, text)

    async def _notify_referral_invalid(self, referrer_id: int, referred_name: str, reason_text: str) -> None:
        async with self.sessions() as session:
            referrer = await session.get(User, referrer_id)
            if referrer is None:
                return
            qualified = await self._qualified_count(session, referrer_id)
            blocked = bool(referrer.bot_blocked)
            cfg = await self._read_config(session)
        if blocked:
            return
        required = cfg.required_referrals
        text = (
            f"😔 {referred_name} больше не участвует в раздаче: {reason_text}.\n"
            f"Этот друг снят. Засчитано друзей: {qualified} из {required}."
        )
        await self._send_safe(referrer_id, text)

    # ── события Telegram: выход из канала / блокировка бота ─────────────────

    async def _member_lost(self, user_id: int, chat_id: int, reason_text: str) -> None:
        now = now_ts()
        invalidated_referrer_id: int | None = None
        referred_name = ""
        async with self.sessions() as session:
            async with session.begin():
                user = await session.get(User, user_id)
                if user is None:
                    return
                referred_name = self._display_name(user)
                if user.subscriptions_ok:
                    user.subscriptions_ok = 0
                    user.updated_at = now
                await self._refresh_ready(session, user_id)

                referral = await session.scalar(select(Referral).where(Referral.referred_id == user_id))
                if referral is not None and referral.status == "qualified":
                    self._invalidate_referral(referral, f"left_chat:{chat_id}", now)
                    invalidated_referrer_id = referral.referrer_id
                    await self._refresh_ready(session, invalidated_referrer_id)

        if invalidated_referrer_id is not None:
            await self._notify_referral_invalid(invalidated_referrer_id, referred_name, reason_text)

    async def handle_chat_member_update(self, update: dict[str, Any]) -> None:
        """Обрабатывает chat_member: участник вышел/исключён из обязательного чата."""
        chat = update.get("chat") or {}
        new_member = update.get("new_chat_member") or {}
        old_member = update.get("old_chat_member") or {}
        # Важно: update["from"] — тот, кто совершил действие (например, админ,
        # исключивший участника), а не сам участник. Берём пользователя из ChatMember.
        user = new_member.get("user") or old_member.get("user") or {}
        chat_id = chat.get("id")
        user_id = user.get("id")
        if not chat_id or not user_id:
            return
        if is_member_subscribed(new_member):
            # Заявку одобрили — запись об ожидающей заявке больше не нужна.
            async with self.sessions() as session:
                async with session.begin():
                    await session.execute(
                        delete(JoinRequest).where(
                            JoinRequest.user_id == int(user_id), JoinRequest.chat_id == int(chat_id)
                        )
                    )
            # Вступление/возврат не восстанавливает снятого реферала — нужно снова нажать «Проверить».
            return
        if old_member and is_member_subscribed(old_member):
            pass
        elif old_member:
            # Статус не менялся на «вышел» (например, restricted -> restricted).
            return

        async with self.sessions() as session:
            required = await session.scalar(select(RequiredChat).where(RequiredChat.chat_id == int(chat_id)))
        if required is None:
            return
        title = required.title or chat.get("title") or "канал"
        await self._member_lost(int(user_id), int(chat_id), f"вышел из канала «{title}»")

    async def handle_join_request(self, update: dict[str, Any]) -> None:
        """Обрабатывает chat_join_request: пользователь подал заявку на вступление.

        getChatMember для такого пользователя возвращает «не состоит», поэтому
        запоминаем заявку, чтобы при проверке показать «Заявка на рассмотрении»
        вместо «Не подписан». Засчитывается подписка только после одобрения.
        """
        chat = update.get("chat") or {}
        sender = update.get("from") or {}
        chat_id = chat.get("id")
        user_id = sender.get("id")
        if not chat_id or not user_id or sender.get("is_bot"):
            return
        chat_id = int(chat_id)
        user_id = int(user_id)
        now = now_ts()
        async with self.sessions() as session:
            async with session.begin():
                required = await session.scalar(select(RequiredChat).where(RequiredChat.chat_id == chat_id))
                if required is None:
                    return
                existing = await session.get(JoinRequest, {"user_id": user_id, "chat_id": chat_id})
                if existing is None:
                    session.add(JoinRequest(user_id=user_id, chat_id=chat_id, created_at=now))
                else:
                    existing.created_at = now

    async def _mark_bot_blocked(self, user_id: int, *, notify: bool = True) -> None:
        now = now_ts()
        invalidated_referrer_id: int | None = None
        referred_name = ""
        async with self.sessions() as session:
            async with session.begin():
                user = await session.get(User, user_id)
                if user is None:
                    return
                referred_name = self._display_name(user)
                user.bot_blocked = 1
                user.updated_at = now
                await self._refresh_ready(session, user_id)

                referral = await session.scalar(select(Referral).where(Referral.referred_id == user_id))
                if referral is not None and referral.status == "qualified":
                    self._invalidate_referral(referral, "blocked_bot", now)
                    invalidated_referrer_id = referral.referrer_id
                    await self._refresh_ready(session, invalidated_referrer_id)

        if invalidated_referrer_id is not None and notify:
            await self._notify_referral_invalid(invalidated_referrer_id, referred_name, "заблокировал бота")

    async def mark_bot_blocked(self, user_id: int) -> None:
        await self._mark_bot_blocked(user_id, notify=True)

    async def handle_my_chat_member_update(self, update: dict[str, Any]) -> None:
        """my_chat_member: пользователь заблокировал/разблокировал бота или удалил бота из чата."""
        chat = update.get("chat") or {}
        new_member = update.get("new_chat_member") or {}
        status = new_member.get("status")
        if chat.get("type") == "private":
            actor = update.get("from") or {}
            user_id = actor.get("id") or chat.get("id")
            if not user_id:
                return
            if status == "kicked":
                await self._mark_bot_blocked(int(user_id), notify=True)
            elif status in {"member", "administrator", "creator"}:
                await self._bot_unblocked(int(user_id))
            return

        if status in {"left", "kicked"}:
            title = chat.get("title") or str(chat.get("id") or "")
            await self._send_admin_alert(
                f"⚠️ Бот удалён из «{title}». Проверка подписки в этом чате теперь невозможна.\n"
                "Верните бота администратором или удалите чат из обязательных в админ-панели."
            )

    async def _bot_unblocked(self, user_id: int) -> None:
        async with self.sessions() as session:
            async with session.begin():
                user = await session.get(User, user_id)
                if user is None or not user.bot_blocked:
                    return
                user.bot_blocked = 0
                user.updated_at = now_ts()
                # Флаг ready_notified выставляем без повторного пуша админам.
                await self._refresh_ready(session, user_id)

    # ── фоновая сверка ──────────────────────────────────────────────────────

    async def _probe_blocked(self, user_id: int) -> bool:
        try:
            await self.tg.send_chat_action(user_id, "typing")
            return False
        except TelegramForbidden as exc:
            return is_blocked_error(exc)
        except TelegramError as exc:
            log.debug("sendChatAction %s: %s", user_id, exc.description)
            return False
        except Exception:  # noqa: BLE001
            return False

    async def _apply_reconcile_missing(
        self,
        user_id: int,
        missing: list[dict[str, Any]],
        *,
        own_active: bool,
        as_referral: bool,
    ) -> str | None:
        now = now_ts()
        referrer_id: int | None = None
        reason_text = ""
        name = ""
        subs_lost = False
        async with self.sessions() as session:
            async with session.begin():
                user = await session.get(User, user_id)
                if user is None:
                    return None
                name = self._display_name(user)
                if own_active and user.subscriptions_ok and not user.issued_bear:
                    user.subscriptions_ok = 0
                    user.updated_at = now
                    subs_lost = True
                    await self._refresh_ready(session, user_id)
                if as_referral:
                    referral = await session.scalar(
                        select(Referral).where(Referral.referred_id == user_id, Referral.status == "qualified")
                    )
                    if referral is not None:
                        chat = missing[0]
                        self._invalidate_referral(referral, f"left_chat:{chat['chat_id']}", now)
                        referrer_id = referral.referrer_id
                        reason_text = f"больше не подписан на «{chat['title']}»"
                        await self._refresh_ready(session, referrer_id)
        if referrer_id is not None:
            await self._notify_referral_invalid(referrer_id, name, reason_text)
            return "referral_invalidated"
        if subs_lost:
            return "subscriptions_lost"
        return None

    async def reconcile(self) -> dict[str, int]:
        """Сверяет подписки и блокировки по актуальным данным Telegram.

        Нужна как страховка: события chat_member/my_chat_member могли не дойти,
        пока сервис спал или перезапускался. Снимает только тех, кто реально
        вышел из обязательного чата или заблокировал бота.
        """
        async with self.sessions() as session:
            qualified = list(await session.scalars(select(Referral).where(Referral.status == "qualified")))
            active_users = list(
                await session.scalars(select(User).where(User.subscriptions_ok == 1, User.issued_bear == 0))
            )
            chats = list(await session.scalars(select(RequiredChat).order_by(RequiredChat.id)))

        qualified_ids = {r.referred_id for r in qualified}
        active_ids = {u.telegram_id for u in active_users}
        targets = sorted(qualified_ids | active_ids)
        stats = {
            "users_checked": len(targets),
            "blocked": 0,
            "referrals_invalidated": 0,
            "subscriptions_lost": 0,
            "api_errors": 0,
        }
        if not targets:
            await self._sync_all_ready_flags()
            return stats

        semaphore = asyncio.Semaphore(5)

        async def check_user(uid: int) -> tuple[int, bool, list[dict[str, Any]], int]:
            async with semaphore:
                blocked = await self._probe_blocked(uid)
                if blocked:
                    return uid, True, [], 0
                missing, pending, errors = await self._check_memberships(uid, chats)
                # Заявка на вступление не считается подпиской: для уже засчитанных
                # пользователей это такой же повод снять статус, как выход из канала.
                return uid, False, missing + pending, len(errors)

        results = await asyncio.gather(*(check_user(uid) for uid in targets))
        for uid, blocked, missing, error_count in results:
            stats["api_errors"] += error_count
            if blocked:
                if uid in qualified_ids:
                    stats["referrals_invalidated"] += 1
                await self._mark_bot_blocked(uid, notify=True)
                stats["blocked"] += 1
                continue
            if not missing:
                continue
            outcome = await self._apply_reconcile_missing(
                uid, missing, own_active=uid in active_ids, as_referral=uid in qualified_ids
            )
            if outcome == "referral_invalidated":
                stats["referrals_invalidated"] += 1
            elif outcome == "subscriptions_lost":
                stats["subscriptions_lost"] += 1

        await self._sync_all_ready_flags()
        return stats

    async def _sync_all_ready_flags(self) -> None:
        async with self.sessions() as session:
            async with session.begin():
                users = list(await session.scalars(select(User).where(User.issued_bear == 0)))
                for user in users:
                    await self._refresh_ready(session, user.telegram_id)

    # ── оплата участия: Telegram Stars и CryptoBot ──────────────────────────

    @staticmethod
    def _stars_payload(payment_id: int, user_id: int) -> str:
        return f"stars:{int(payment_id)}:{int(user_id)}"

    @staticmethod
    def _crypto_payload(payment_id: int, user_id: int) -> str:
        return f"crypto:{int(payment_id)}:{int(user_id)}"

    @staticmethod
    def _parse_payment_payload(payload: Any, prefix: str) -> tuple[int, int] | None:
        parts = str(payload or "").split(":")
        if len(parts) != 3 or parts[0] != prefix:
            return None
        if not parts[1].isdigit() or not parts[2].isdigit():
            return None
        payment_id = int(parts[1])
        user_id = int(parts[2])
        if payment_id <= 0 or user_id <= 0:
            return None
        return payment_id, user_id

    @staticmethod
    def _safe_int(value: Any) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return -1

    async def _mark_payment_status(self, payment_id: int, status: str) -> None:
        async with self.sessions() as session:
            async with session.begin():
                payment = await session.get(Payment, int(payment_id))
                if payment is not None and payment.status == "pending":
                    payment.status = status

    async def _set_payment_external_id(self, payment_id: int, external_id: str) -> None:
        async with self.sessions() as session:
            async with session.begin():
                payment = await session.get(Payment, int(payment_id))
                if payment is not None:
                    payment.external_id = external_id[:128]

    async def _complete_payment(
        self,
        payment_id: int,
        *,
        user_id: int,
        provider: str,
        external_id: str | None = None,
    ) -> bool:
        """Отмечает счёт оплаченным. Возвращает True, если оплата засчитана впервые."""
        user_id = int(user_id)
        became_ready = False
        newly_paid = False
        async with self.sessions() as session:
            async with session.begin():
                payment = await session.get(Payment, int(payment_id))
                if payment is None or int(payment.user_id) != user_id or payment.provider != provider:
                    return False
                if payment.status == "paid":
                    return False
                payment.status = "paid"
                payment.paid_at = now_ts()
                if external_id:
                    payment.external_id = str(external_id)[:128]
                await session.flush()
                newly_paid = True
                became_ready = await self._refresh_ready(session, user_id)

        if newly_paid:
            log.info("Оплата получена: user=%s payment=%s provider=%s", user_id, payment_id, provider)
            await self._send_safe(
                user_id,
                "✅ Оплата получена! Спасибо за участие.\n"
                "Твоя реферальная ссылка уже доступна в приложении — приглашай друзей и забирай мишку. 🧸",
                reply_markup=self._app_button("🧸 Открыть раздачу"),
            )
            if became_ready:
                await self._notify_ready(user_id)
        return newly_paid

    async def create_stars_invoice(self, user_id: int) -> dict[str, Any]:
        user_id = int(user_id)
        async with self.sessions() as session:
            cfg = await self._read_config(session)
            if not cfg.payments_enabled:
                raise ServiceError("Оплата участия сейчас выключена", code="payments_disabled", status=409)
            user = await session.get(User, user_id)
            if user is None:
                raise ServiceError("Пользователь не найден", code="not_found", status=404)
            if await self._has_paid(session, user_id):
                return {"already_paid": True, "message": "Оплата уже получена"}

        now = now_ts()
        async with self.sessions() as session:
            async with session.begin():
                payment = Payment(
                    user_id=user_id,
                    provider="stars",
                    amount=str(cfg.price_stars),
                    currency=STARS_CURRENCY,
                    status="pending",
                    payload="",
                    created_at=now,
                )
                session.add(payment)
                await session.flush()
                payload = self._stars_payload(payment.id, user_id)
                payment.payload = payload
                payment_id = int(payment.id)

        try:
            invoice_url = await self.tg.create_invoice_link(
                title="Участие в раздаче «Мишка»",
                description=f"Доступ к реферальной ссылке и участие в розыгрыше мишки. Цена: {cfg.price_stars} ⭐",
                payload=payload,
                currency=STARS_CURRENCY,
                prices=[{"label": "Участие в раздаче", "amount": int(cfg.price_stars)}],
                provider_token="",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("createInvoiceLink: %s", exc)
            await self._mark_payment_status(payment_id, "canceled")
            raise ServiceError(
                "Не удалось создать счёт в Telegram Stars. Попробуйте ещё раз чуть позже.",
                code="stars_error",
                status=502,
            ) from exc

        if not invoice_url:
            await self._mark_payment_status(payment_id, "canceled")
            raise ServiceError(
                "Не удалось создать счёт в Telegram Stars. Попробуйте ещё раз чуть позже.",
                code="stars_error",
                status=502,
            )
        return {"payment_id": payment_id, "invoice_url": invoice_url, "price_stars": cfg.price_stars}

    async def create_cryptobot_invoice(self, user_id: int) -> dict[str, Any]:
        user_id = int(user_id)
        if not self._cryptobot_available() or self.crypto is None:
            raise ServiceError(
                "Оплата через CryptoBot не настроена: нужно указать CRYPTOBOT_TOKEN на сервере.",
                code="cryptobot_not_configured",
                status=400,
            )
        async with self.sessions() as session:
            cfg = await self._read_config(session)
            if not cfg.payments_enabled:
                raise ServiceError("Оплата участия сейчас выключена", code="payments_disabled", status=409)
            user = await session.get(User, user_id)
            if user is None:
                raise ServiceError("Пользователь не найден", code="not_found", status=404)
            if await self._has_paid(session, user_id):
                return {"already_paid": True, "message": "Оплата уже получена"}

        asset = (self.settings.cryptobot_asset or "TON").strip().upper() or "TON"
        now = now_ts()
        async with self.sessions() as session:
            async with session.begin():
                payment = Payment(
                    user_id=user_id,
                    provider="cryptobot",
                    amount=cfg.price_gram,
                    currency=asset,
                    status="pending",
                    payload="",
                    created_at=now,
                )
                session.add(payment)
                await session.flush()
                payload = self._crypto_payload(payment.id, user_id)
                payment.payload = payload
                payment_id = int(payment.id)

        try:
            invoice = await self.crypto.create_invoice(
                asset=asset,
                amount=cfg.price_gram,
                description="Участие в раздаче «Мишка» — доступ к реферальной ссылке.",
                payload=payload,
            )
        except CryptoBotError as exc:
            log.warning("CryptoBot createInvoice: %s", exc.message)
            await self._mark_payment_status(payment_id, "canceled")
            raise ServiceError(
                "Не удалось создать счёт в CryptoBot. Попробуйте ещё раз чуть позже.",
                code="cryptobot_error",
                status=502,
            ) from exc
        except Exception as exc:  # noqa: BLE001
            log.exception("CryptoBot createInvoice: неожиданная ошибка")
            await self._mark_payment_status(payment_id, "canceled")
            raise ServiceError(
                "Не удалось создать счёт в CryptoBot. Попробуйте ещё раз чуть позже.",
                code="cryptobot_error",
                status=502,
            ) from exc

        invoice_id = str(invoice.get("invoice_id") or "").strip()
        pay_url = str(
            invoice.get("bot_invoice_url")
            or invoice.get("mini_app_invoice_url")
            or invoice.get("pay_url")
            or ""
        ).strip()
        if not invoice_id or not pay_url:
            log.warning("CryptoBot createInvoice: неполный ответ %r", invoice)
            await self._mark_payment_status(payment_id, "canceled")
            raise ServiceError(
                "Не удалось создать счёт в CryptoBot. Попробуйте ещё раз чуть позже.",
                code="cryptobot_error",
                status=502,
            )
        await self._set_payment_external_id(payment_id, invoice_id)
        return {
            "payment_id": payment_id,
            "invoice_id": invoice_id,
            "pay_url": pay_url,
            "price_gram": cfg.price_gram,
            "asset": asset,
        }

    async def check_cryptobot_payments(self, user_id: int) -> dict[str, Any]:
        user_id = int(user_id)
        if not self._cryptobot_available() or self.crypto is None:
            raise ServiceError(
                "Оплата через CryptoBot не настроена: нужно указать CRYPTOBOT_TOKEN на сервере.",
                code="cryptobot_not_configured",
                status=400,
            )
        async with self.sessions() as session:
            pending = list(
                await session.scalars(
                    select(Payment)
                    .where(
                        Payment.user_id == user_id,
                        Payment.provider == "cryptobot",
                        Payment.status == "pending",
                    )
                    .order_by(Payment.id.desc())
                )
            )
            already_paid = await self._has_paid(session, user_id)

        new_paid = False
        expired_ids: list[int] = []
        any_active = False
        if pending:
            ids = [int(p.external_id) for p in pending if p.external_id and str(p.external_id).isdigit()]
            statuses: dict[str, str] = {}
            if ids:
                try:
                    items = await self.crypto.get_invoices(invoice_ids=ids)
                except CryptoBotError as exc:
                    log.warning("CryptoBot getInvoices: %s", exc.message)
                    raise ServiceError(
                        "Не удалось проверить оплату в CryptoBot. Попробуйте ещё раз.",
                        code="cryptobot_error",
                        status=502,
                    ) from exc
                except Exception as exc:  # noqa: BLE001
                    log.exception("CryptoBot getInvoices: неожиданная ошибка")
                    raise ServiceError(
                        "Не удалось проверить оплату в CryptoBot. Попробуйте ещё раз.",
                        code="cryptobot_error",
                        status=502,
                    ) from exc
                statuses = {
                    str(item.get("invoice_id")): str(item.get("status") or "") for item in items if item
                }
            for payment in pending:
                status = statuses.get(str(payment.external_id))
                if status == "paid":
                    if await self._complete_payment(
                        payment.id,
                        user_id=user_id,
                        provider="cryptobot",
                        external_id=str(payment.external_id),
                    ):
                        new_paid = True
                elif status in {"expired", "canceled"}:
                    expired_ids.append(int(payment.id))
                elif ids:
                    any_active = True

        if expired_ids:
            async with self.sessions() as session:
                async with session.begin():
                    await session.execute(
                        update(Payment)
                        .where(Payment.id.in_(expired_ids), Payment.status == "pending")
                        .values(status="expired")
                    )

        async with self.sessions() as session:
            state = await self._build_state(session, user_id)
        paid = bool(state.get("paid"))
        if paid:
            payment_status = "paid"
        elif any_active:
            payment_status = "active"
        elif expired_ids:
            payment_status = "expired"
        else:
            payment_status = "none"
        return {
            "paid": paid or new_paid or bool(already_paid),
            "status": payment_status,
            "state": state,
        }

    async def dev_confirm_payment(self, user_id: int) -> dict[str, Any]:
        """Только для DEV_MODE: имитирует успешную оплату последнего счёта."""
        if not self.settings.dev_mode:
            raise ServiceError("Доступно только в демо-режиме", code="not_found", status=404)
        user_id = int(user_id)
        async with self.sessions() as session:
            payment = await session.scalar(
                select(Payment)
                .where(Payment.user_id == user_id, Payment.status == "pending")
                .order_by(Payment.id.desc())
                .limit(1)
            )
            already_paid = await self._has_paid(session, user_id)
        if payment is not None:
            await self._complete_payment(
                payment.id,
                user_id=user_id,
                provider=payment.provider,
                external_id=payment.external_id or "dev",
            )
        elif not already_paid:
            raise ServiceError("Нет активного счёта для оплаты", code="no_payment", status=409)
        async with self.sessions() as session:
            state = await self._build_state(session, user_id)
        return {"paid": True, "state": state}

    async def handle_pre_checkout_query(self, pcq: dict[str, Any]) -> None:
        pcq_id = str(pcq.get("id") or "")
        if not pcq_id:
            return
        ok = False
        error = "Счёт устарел. Создайте новый в приложении."
        parsed = self._parse_payment_payload(pcq.get("invoice_payload"), "stars")
        sender = pcq.get("from") or {}
        sender_id = self._safe_int(sender.get("id"))
        if parsed is not None:
            payment_id, uid = parsed
            async with self.sessions() as session:
                payment = await session.get(Payment, payment_id)
                if (
                    payment is not None
                    and payment.provider == "stars"
                    and int(payment.user_id) == uid
                    and sender_id == uid
                    and payment.status in {"pending", "paid"}
                    and str(pcq.get("currency") or "") == STARS_CURRENCY
                    and self._safe_int(pcq.get("total_amount")) == self._safe_int(payment.amount)
                ):
                    ok = True
        try:
            await self.tg.answer_pre_checkout_query(pcq_id, ok=ok, error_message=None if ok else error)
        except TelegramError as exc:
            log.warning("answerPreCheckoutQuery: %s", exc)

    async def handle_successful_payment(self, message: dict[str, Any]) -> None:
        sp = message.get("successful_payment") or {}
        sender = message.get("from") or {}
        user_id = self._safe_int(sender.get("id"))
        payload = sp.get("invoice_payload")
        parsed = self._parse_payment_payload(payload, "stars")
        if user_id <= 0 or parsed is None:
            log.warning("successful_payment: непонятный payload %r", payload)
            return
        payment_id, payload_uid = parsed
        if payload_uid != user_id:
            log.warning("successful_payment: user mismatch %s != %s", user_id, payload_uid)
            return
        currency = str(sp.get("currency") or "")
        if currency and currency != STARS_CURRENCY:
            log.warning("successful_payment: неожиданная валюта %s", currency)
        total_amount = self._safe_int(sp.get("total_amount"))
        async with self.sessions() as session:
            payment = await session.get(Payment, payment_id)
            if payment is None or int(payment.user_id) != user_id or payment.provider != "stars":
                log.warning("successful_payment: счёт %s не найден или чужой", payment_id)
                return
            if total_amount != self._safe_int(payment.amount):
                log.warning(
                    "successful_payment: сумма %s не совпадает со счётом %s (payment=%s)",
                    total_amount,
                    payment.amount,
                    payment_id,
                )
                return
        charge_id = str(sp.get("telegram_payment_charge_id") or "")
        await self._complete_payment(payment_id, user_id=user_id, provider="stars", external_id=charge_id)

    # ── админка: выдача мишек ───────────────────────────────────────────────

    async def _collect_bears(self, session: AsyncSession) -> dict[str, Any]:
        qualified_subq = (
            select(
                Referral.referrer_id.label("uid"),
                func.count().label("cnt"),
                func.max(Referral.qualified_at).label("last_q"),
            )
            .where(Referral.status == "qualified")
            .group_by(Referral.referrer_id)
            .subquery()
        )
        stmt = select(User, func.coalesce(qualified_subq.c.cnt, 0), qualified_subq.c.last_q).outerjoin(
            qualified_subq, User.telegram_id == qualified_subq.c.uid
        )
        rows = (await session.execute(stmt)).all()
        cfg = await self._read_config(session)
        required = cfg.required_referrals
        paid_ids = {int(uid) for uid in await session.scalars(select(Payment.user_id).where(Payment.status == "paid"))}
        ready: list[dict[str, Any]] = []
        issued: list[dict[str, Any]] = []
        for user, count, last_q in rows:
            count_int = int(count or 0)
            base = {
                "id": user.telegram_id,
                "first_name": user.first_name,
                "last_name": user.last_name or "",
                "username": user.username,
                "qualified_referrals": count_int,
                "required_referrals": required,
                "qualified_at": int(last_q) if last_q else None,
                "created_at": user.created_at,
            }
            if user.issued_bear:
                issued.append({**base, "issued_at": user.issued_at, "issued_by": user.issued_by})
            elif (
                count_int >= required
                and user.subscriptions_ok
                and not user.bot_blocked
                and self.is_account_ok(user.telegram_id)
                and (not cfg.payments_enabled or int(user.telegram_id) in paid_ids)
            ):
                ready.append(base)
        ready.sort(key=lambda item: item["qualified_at"] or 0, reverse=True)
        issued.sort(key=lambda item: item["issued_at"] or 0, reverse=True)
        return {"ready": ready, "issued": issued, "required_referrals": required}

    async def admin_get_bears(self) -> dict[str, Any]:
        async with self.sessions() as session:
            return await self._collect_bears(session)

    async def admin_issue_bear(self, target_id: int, admin_id: int) -> dict[str, Any]:
        now = now_ts()
        async with self.sessions() as session:
            async with session.begin():
                user = await session.get(User, target_id)
                if user is None:
                    raise ServiceError("Пользователь не найден", code="not_found", status=404)
                if user.issued_bear:
                    bears = await self._collect_bears(session)
                    return {**bears, "message": "Мишка уже отмечен как выданный"}
                qualified = await self._qualified_count(session, target_id)
                cfg = await self._read_config(session)
                paid = await self._has_paid(session, target_id)
                payment_required = bool(cfg.payments_enabled and not paid)
                eligible = bool(
                    self.is_account_ok(target_id)
                    and user.subscriptions_ok
                    and not user.bot_blocked
                    and qualified >= cfg.required_referrals
                    and not payment_required
                )
                if not eligible:
                    extra = " Также требуется оплата участия." if payment_required else ""
                    raise ServiceError(
                        "Пользователь пока не выполнил все условия: нужны подтверждённая подписка, "
                        f"{cfg.required_referrals} засчитанных друзей и отсутствие блокировки бота.{extra}",
                        code="not_eligible",
                        status=409,
                    )
                user.issued_bear = 1
                user.issued_at = now
                user.issued_by = admin_id
                user.ready_notified = 0
                user.updated_at = now
                bears = await self._collect_bears(session)
        await self._send_safe(
            target_id,
            "🎁 Администратор отметил, что мишка тебе выдан!\nСпасибо за участие в раздаче. 🧸",
            reply_markup=self._app_button("🧸 Открыть раздачу"),
        )
        return {**bears, "message": "Мишка отмечен как выданный"}

    async def admin_revoke_bear(self, target_id: int) -> dict[str, Any]:
        async with self.sessions() as session:
            async with session.begin():
                user = await session.get(User, target_id)
                if user is None:
                    raise ServiceError("Пользователь не найден", code="not_found", status=404)
                if not user.issued_bear:
                    raise ServiceError("Мишка ещё не отмечен как выданный", code="not_issued", status=409)
                user.issued_bear = 0
                user.issued_at = None
                user.issued_by = None
                user.updated_at = now_ts()
                await self._refresh_ready(session, target_id)
                bears = await self._collect_bears(session)
        return {**bears, "message": "Выдача отменена — пользователь снова в списке на выдачу"}

    # ── админка: каналы и чаты ──────────────────────────────────────────────

    async def admin_list_chats(self) -> dict[str, Any]:
        async with self.sessions() as session:
            chats = list(await session.scalars(select(RequiredChat).order_by(RequiredChat.id)))
            return {"chats": [self._serialize_chat(c) for c in chats]}

    @staticmethod
    def _normalize_chat_ref(raw: str) -> int | str:
        value = (raw or "").strip()
        if not value:
            raise ServiceError("Укажите @username или числовой ID канала/чата", code="chat_required")
        lower = value.lower()
        had_scheme = False
        for prefix in ("https://", "http://"):
            if lower.startswith(prefix):
                lower = lower[len(prefix) :]
                had_scheme = True
                break
        if lower.startswith("t.me/") or lower.startswith("telegram.me/"):
            path = lower.split("/", 1)[1].split("?", 1)[0].strip("/")
            if not path or path.startswith(("+", "joinchat", "c/", "addlist", "share", "proxy", "socks")):
                raise ServiceError(
                    "Bot API не умеет определять канал по ссылке-приглашению. "
                    "Укажите @username или числовой ID (например, -1001234567890), "
                    "а ссылку-приглашение вставьте в отдельное поле.",
                    code="invite_link_not_supported",
                )
            value = "@" + path.split("/", 1)[0]
        elif had_scheme:
            raise ServiceError("Поддерживаются только ссылки t.me или @username / числовой ID", code="bad_chat_ref")

        if value.lstrip("-").isdigit():
            return int(value)
        if value.startswith("@"):
            username = value[1:]
            if not USERNAME_RE.match(username):
                raise ServiceError("Некорректный @username канала или чата", code="bad_chat_ref")
            return "@" + username
        if USERNAME_RE.match(value):
            return "@" + value
        raise ServiceError(
            "Не похоже на @username или ID. Пример: @my_channel или -1001234567890",
            code="bad_chat_ref",
        )

    @staticmethod
    def _normalize_invite_link(raw: str | None) -> str | None:
        value = (raw or "").strip()
        if not value:
            return None
        if value.startswith("http://"):
            value = "https://" + value[len("http://") :]
        if value.startswith("https://telegram.me/"):
            value = "https://t.me/" + value[len("https://telegram.me/") :]
        if not value.startswith("https://t.me/"):
            raise ServiceError("Ссылка-приглашение должна начинаться с https://t.me/", code="bad_invite_link")
        if len(value) > 512:
            raise ServiceError("Слишком длинная ссылка-приглашение", code="bad_invite_link")
        return value

    async def admin_add_chat(
        self,
        raw_chat: str,
        *,
        invite_link: str | None = None,
        title: str | None = None,
        admin_id: int | None = None,
    ) -> dict[str, Any]:
        chat_ident = self._normalize_chat_ref(raw_chat)
        manual_link = self._normalize_invite_link(invite_link)
        manual_title = (title or "").strip()[:256]

        try:
            tg_chat = await self.tg.get_chat(chat_ident)
        except TelegramError as exc:
            raise ServiceError(
                "Не удалось найти канал/чат. Проверьте @username или ID и убедитесь, что бот добавлен туда администратором. "
                f"Ответ Telegram: {exc.description[:180]}",
                code="chat_not_found",
                status=400,
            ) from exc

        chat_id = int(tg_chat.get("id") or 0)
        chat_type = str(tg_chat.get("type") or "")
        if not chat_id or chat_type not in CHAT_TYPES:
            raise ServiceError(
                "Это не канал и не групповой чат. Бот не может проверять личные аккаунты.",
                code="bad_chat_type",
            )

        # Бот обязан быть администратором: иначе getChatMember и chat_member не работают.
        bot_id = getattr(self.tg, "bot_id", None)
        if bot_id:
            try:
                bot_member = await self.tg.get_chat_member(chat_id, int(bot_id))
                bot_status = (bot_member or {}).get("status")
            except TelegramError as exc:
                raise ServiceError(
                    "Бот не является администратором этого канала/чата. "
                    "Назначьте бота администратором (с правом публикации/приглашений) и повторите.",
                    code="bot_not_admin",
                ) from exc
            if bot_status not in {"administrator", "creator"}:
                raise ServiceError(
                    "Бот не является администратором этого канала/чата. Назначьте бота администратором и повторите.",
                    code="bot_not_admin",
                )

        username = (tg_chat.get("username") or "").strip().lstrip("@") or None
        tg_invite = (tg_chat.get("invite_link") or "").strip() or None
        link = manual_link or tg_invite
        if username and not manual_link:
            # Публичному каналу ссылка-приглашение не нужна.
            link = None
        resolved_title = manual_title or str(tg_chat.get("title") or "").strip() or (f"@{username}" if username else str(chat_id))
        resolved_title = resolved_title[:256]

        if not username and not link:
            raise ServiceError(
                "Для закрытого канала нужна ссылка-приглашение: вставьте её в поле «Ссылка-приглашение».",
                code="invite_link_required",
            )
        # Для публичного канала ссылка строится из username (если админ не указал
        # ручную ссылку-приглашение — она имеет приоритет и хранится в invite_link).

        now = now_ts()
        updated = False
        async with self.sessions() as session:
            async with session.begin():
                existing = await session.scalar(select(RequiredChat).where(RequiredChat.chat_id == chat_id))
                if existing is not None:
                    updated = True
                    existing.title = resolved_title
                    existing.username = username
                    existing.chat_type = chat_type
                    if link:
                        existing.invite_link = link
                    elif username:
                        existing.invite_link = None
                    chat = existing
                else:
                    chat = RequiredChat(
                        chat_id=chat_id,
                        title=resolved_title,
                        username=username,
                        invite_link=link,
                        chat_type=chat_type,
                        added_by=admin_id,
                        created_at=now,
                    )
                    session.add(chat)
                    await session.flush()
                    # Новый обязательный канал: всем, кто ещё не получил мишку,
                    # нужно заново нажать «Проверить», подтверждая подписку на него.
                    await session.execute(
                        update(User)
                        .where(User.issued_bear == 0)
                        .values(subscriptions_ok=0, ready_notified=0, updated_at=now)
                    )
                chats = list(await session.scalars(select(RequiredChat).order_by(RequiredChat.id)))
                payload = {
                    "chat": self._serialize_chat(chat),
                    "updated": updated,
                    "reset_checks": not updated,
                    "chats": [self._serialize_chat(c) for c in chats],
                    "note": (
                        "Канал обновлён"
                        if updated
                        else "Канал добавлен. Всем участникам нужно заново нажать «Проверить», чтобы подтвердить подписку."
                    ),
                }
        return payload

    async def admin_remove_chat(self, chat_pk: int) -> dict[str, Any]:
        async with self.sessions() as session:
            async with session.begin():
                chat = await session.get(RequiredChat, chat_pk)
                if chat is None:
                    raise ServiceError("Канал не найден", code="not_found", status=404)
                title = chat.title
                chat_id = int(chat.chat_id)
                await session.execute(delete(RequiredChat).where(RequiredChat.id == chat_pk))
                await session.execute(delete(JoinRequest).where(JoinRequest.chat_id == chat_id))
                chats = list(await session.scalars(select(RequiredChat).order_by(RequiredChat.id)))
                return {
                    "message": f"«{title}» удалён из обязательных",
                    "chats": [self._serialize_chat(c) for c in chats],
                }

    # ── админка: статистика ─────────────────────────────────────────────────

    async def admin_stats(self) -> dict[str, Any]:
        now = now_ts()
        start_of_day = int(datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        async with self.sessions() as session:
            total_users = int(await session.scalar(select(func.count()).select_from(User)) or 0)
            new_today = int(
                await session.scalar(select(func.count()).select_from(User).where(User.created_at >= start_of_day)) or 0
            )
            subscribed_users = int(
                await session.scalar(
                    select(func.count())
                    .select_from(User)
                    .where(User.subscriptions_ok == 1, User.bot_blocked == 0)
                )
                or 0
            )
            blocked_users = int(
                await session.scalar(select(func.count()).select_from(User).where(User.bot_blocked == 1)) or 0
            )
            ref_rows = (await session.execute(select(Referral.status, func.count()).group_by(Referral.status))).all()
            ref_counts = {"pending": 0, "qualified": 0, "invalid": 0}
            for status, count in ref_rows:
                if status in ref_counts:
                    ref_counts[status] = int(count)
            chats_count = int(await session.scalar(select(func.count()).select_from(RequiredChat)) or 0)
            cfg = await self._read_config(session)
            paid_users = int(
                await session.scalar(
                    select(func.count(func.distinct(Payment.user_id))).where(Payment.status == "paid")
                )
                or 0
            )

            bears = await self._collect_bears(session)

            top_stmt = (
                select(
                    User,
                    func.count(Referral.id).label("cnt"),
                )
                .join(Referral, Referral.referrer_id == User.telegram_id)
                .where(Referral.status == "qualified")
                .group_by(User.telegram_id)
                .order_by(func.count(Referral.id).desc(), User.telegram_id.asc())
                .limit(10)
            )
            top_rows = (await session.execute(top_stmt)).all()
            top_referrers = [
                {
                    "id": user.telegram_id,
                    "first_name": user.first_name,
                    "last_name": user.last_name or "",
                    "username": user.username,
                    "qualified_referrals": int(count or 0),
                }
                for user, count in top_rows
            ]

        return {
            "total_users": total_users,
            "new_today": new_today,
            "subscribed_users": subscribed_users,
            "bot_blocked_users": blocked_users,
            "qualified_referrals": ref_counts["qualified"],
            "pending_referrals": ref_counts["pending"],
            "invalid_referrals": ref_counts["invalid"],
            "ready_for_bear": len(bears["ready"]),
            "issued_bears": len(bears["issued"]),
            "required_chats": chats_count,
            "required_referrals": cfg.required_referrals,
            "payments_enabled": cfg.payments_enabled,
            "price_stars": cfg.price_stars,
            "price_gram": cfg.price_gram,
            "paid_users": paid_users,
            "max_user_id": self.settings.max_user_id,
            "top_referrers": top_referrers,
        }

    # ── админка: администраторы ─────────────────────────────────────────────

    @staticmethod
    def _admin_entry(
        uid: int, user: User | None, source: str, added_at: int | None, actor_id: int | None
    ) -> dict[str, Any]:
        return {
            "id": uid,
            "first_name": (user.first_name if user else "") or "",
            "last_name": ((user.last_name or "") if user else ""),
            "username": user.username if user else None,
            "source": source,
            "added_at": added_at,
            "removable": source == "panel",
            "is_self": actor_id is not None and uid == int(actor_id),
        }

    async def admin_list_admins(self, actor_id: int | None = None) -> dict[str, Any]:
        async with self.sessions() as session:
            rows = list(await session.scalars(select(Admin).order_by(Admin.created_at, Admin.telegram_id)))
            env_ids = sorted(int(i) for i in self.settings.admin_ids)
            panel_ids = [int(row.telegram_id) for row in rows]
            ids = set(env_ids) | set(panel_ids)
            users: dict[int, User] = {}
            if ids:
                result = await session.scalars(select(User).where(User.telegram_id.in_(ids)))
                users = {int(u.telegram_id): u for u in result}
            admins: list[dict[str, Any]] = []
            for env_id in env_ids:
                admins.append(self._admin_entry(env_id, users.get(env_id), "env", None, actor_id))
            for row in rows:
                uid = int(row.telegram_id)
                admins.append(
                    self._admin_entry(uid, users.get(uid), "panel", int(row.created_at), actor_id)
                )
            return {"admins": admins, "env_admin_ids": env_ids}

    async def admin_add_admin(self, raw: str, actor_id: int) -> dict[str, Any]:
        value = (raw or "").strip()
        if not value:
            raise ServiceError("Укажите Telegram ID или @username нового администратора", code="admin_required")
        lower = value.lower()
        for prefix in ("https://t.me/", "http://t.me/", "t.me/", "https://telegram.me/", "http://telegram.me/", "telegram.me/"):
            if lower.startswith(prefix):
                tail = value[len(prefix) :].split("?", 1)[0].split("/", 1)[0].strip()
                value = "@" + tail.lstrip("@")
                break

        if value.lstrip("+").isdigit():
            target_id = int(value.lstrip("+"))
            if target_id <= 0:
                raise ServiceError("Telegram ID должен быть положительным числом", code="bad_admin_ref")
        elif value.startswith("@"):
            nick = value[1:].strip()
            if not USERNAME_RE.match(nick):
                raise ServiceError("Некорректный @username", code="bad_admin_ref")
            async with self.sessions() as session:
                user = await session.scalar(select(User).where(func.lower(User.username) == nick.lower()))
            if user is None:
                raise ServiceError(
                    f"Пользователь @{nick} ещё не открывал приложение. Попросите его открыть Mini App "
                    "или добавьте администратора по числовому Telegram ID.",
                    code="admin_user_not_found",
                    status=404,
                )
            target_id = int(user.telegram_id)
        else:
            raise ServiceError(
                "Укажите числовой Telegram ID (например, 123456789) или @username", code="bad_admin_ref"
            )

        if self.is_admin(target_id):
            raise ServiceError("Этот пользователь уже администратор", code="admin_exists", status=409)

        now = now_ts()
        try:
            async with self.sessions() as session:
                async with session.begin():
                    session.add(Admin(telegram_id=target_id, added_by=actor_id, created_at=now))
        except IntegrityError as exc:
            raise ServiceError("Этот пользователь уже администратор", code="admin_exists", status=409) from exc

        self._extra_admins.add(target_id)
        await self._send_safe(
            target_id,
            "🛡 Тебе выданы права администратора раздачи «Мишка».\n"
            "Открой приложение и нажми «Админ» в шапке — там выдача мишек, каналы, статистика, администраторы и рассылка.",
            reply_markup=self._app_button("🧸 Открыть раздачу"),
        )
        payload = await self.admin_list_admins(actor_id)
        return {**payload, "message": "Администратор добавлен"}

    async def admin_remove_admin(self, target_id: int, actor_id: int) -> dict[str, Any]:
        target_id = int(target_id)
        if target_id in self.settings.admin_ids:
            raise ServiceError(
                "Этого администратора нельзя снять из панели: он указан в ADMIN_IDS в настройках сервера.",
                code="env_admin",
                status=400,
            )
        if target_id == int(actor_id):
            raise ServiceError("Нельзя снять с должности самого себя", code="cannot_remove_self", status=400)
        async with self.sessions() as session:
            async with session.begin():
                admin = await session.get(Admin, target_id)
                if admin is None:
                    raise ServiceError("Администратор не найден", code="not_found", status=404)
                await session.delete(admin)
        self._extra_admins.discard(target_id)
        payload = await self.admin_list_admins(actor_id)
        return {**payload, "message": "Администратор снят"}

    # ── бот: команды ────────────────────────────────────────────────────────

    async def save_pending_referral(self, user_id: int, referrer_id: int) -> bool:
        """Запоминает реферера из /start ref_<id>, если пользователь ещё не открывал Mini App."""
        if user_id == referrer_id:
            return False
        async with self.sessions() as session:
            async with session.begin():
                if await session.get(User, user_id) is not None:
                    return False
                referrer = await session.get(User, referrer_id)
                if referrer is None:
                    return False
                existing = await session.get(PendingReferral, user_id)
                if existing is None:
                    session.add(PendingReferral(user_id=user_id, referrer_id=referrer_id, created_at=now_ts()))
                return True

    async def handle_bot_start(self, message: dict[str, Any]) -> None:
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        if chat.get("type") != "private" or not sender.get("id"):
            return
        user_id = int(sender["id"])
        text = str(message.get("text") or "")
        parts = text.strip().split(maxsplit=1)
        payload = parts[1].strip() if len(parts) > 1 else ""
        referrer_id = parse_referrer_id(payload)
        if referrer_id is not None:
            await self.save_pending_referral(user_id, referrer_id)

        start_param = f"ref_{referrer_id}" if referrer_id is not None else None
        link = self.app_link(start_param) or self.app_link()
        reply_markup = None
        if link:
            reply_markup = {"inline_keyboard": [[{"text": "🧸 Открыть раздачу", "url": link}]]}

        async with self.sessions() as session:
            cfg = await self._read_config(session)

        if text.startswith("/help"):
            steps = [
                "1. Открой приложение кнопкой ниже.",
                "2. Подпишись на все каналы и чаты и нажми «Проверить».",
            ]
            if cfg.payments_enabled:
                steps.append(
                    "3. Оплати участие в приложении (Telegram Stars или CryptoBot), чтобы получить реферальную ссылку."
                )
            invite_step = len(steps) + 1
            steps.append(f"{invite_step}. Пригласи {cfg.required_referrals} друзей по своей ссылке.")
            steps.append(f"{invite_step + 1}. Когда все друзья будут засчитаны, администратор выдаст тебе мишку.")
            body = (
                "Как участвовать в раздаче:\n\n"
                + "\n".join(steps)
                + "\n\nВажно: друг должен подписаться на все каналы и не выходить из них. "
                "Если друг выйдет из канала или заблокирует бота, друг снимается."
            )
        else:
            name = sender.get("first_name") or "друг"
            body = (
                f"Привет, {name}! 🧸\n\n"
                "Здесь разыгрывается Telegram-мишка.\n"
                "Подпишись на каналы, пригласи друзей — и он твой.\n\n"
                "Нажми кнопку ниже, чтобы открыть раздачу."
            )
        try:
            await self.tg.send_message(user_id, body, reply_markup=reply_markup)
        except TelegramError as exc:
            log.info("Не удалось ответить на /start пользователю %s: %s", user_id, exc.description)
