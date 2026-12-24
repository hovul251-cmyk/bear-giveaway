"""Модели базы данных (SQLAlchemy 2.0, async)."""

from __future__ import annotations

import time

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now_ts() -> int:
    return int(time.time())


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_name: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    last_name: Mapped[str | None] = mapped_column(String(256), nullable=True)

    # Пользователь заблокировал бота (прилетел my_chat_member -> kicked).
    bot_blocked: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Последняя проверка подписок прошла успешно.
    subscriptions_ok: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Администратор уже отметил выдачу мишки.
    issued_bear: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    issued_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    issued_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Админам уже отправлено уведомление «пора выдать мишку».
    ready_notified: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ts, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ts, nullable=False)
    last_seen_at: Mapped[int] = mapped_column(BigInteger, default=now_ts, nullable=False)


class RequiredChat(Base):
    __tablename__ = "required_chats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    invite_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    chat_type: Mapped[str] = mapped_column(String(32), default="channel", nullable=False)
    added_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ts, nullable=False)


class Referral(Base):
    __tablename__ = "referrals"
    __table_args__ = (Index("ix_referrals_referrer_status", "referrer_id", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    referrer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False, index=True
    )
    referred_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False, unique=True
    )
    # pending — перешёл по ссылке; qualified — засчитан; invalid — снят навсегда.
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ts, nullable=False)
    qualified_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    invalidated_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    invalid_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)


class PendingReferral(Base):
    """Реферал, полученный ботом в /start ref_<id> до первого открытия Mini App."""

    __tablename__ = "pending_referrals"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    referrer_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ts, nullable=False)


class Admin(Base):
    """Администратор, добавленный через админ-панель (в дополнение к ADMIN_IDS)."""

    __tablename__ = "admins"

    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    added_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ts, nullable=False)


class JoinRequest(Base):
    """Заявка на вступление в обязательный канал/чат (ещё не одобрена админом)."""

    __tablename__ = "join_requests"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ts, nullable=False)
