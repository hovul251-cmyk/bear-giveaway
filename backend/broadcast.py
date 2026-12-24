"""Фоновая рассылка сообщений всем участникам."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .models import User
from .telegram import TelegramError, TelegramForbidden, is_blocked_error

log = logging.getLogger(__name__)


@dataclass
class BroadcastJob:
    id: str
    status: str = "running"  # running | done
    total: int = 0
    processed: int = 0
    sent: int = 0
    failed: int = 0
    blocked: int = 0
    created_at: int = field(default_factory=lambda: int(time.time()))
    finished_at: int | None = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "total": self.total,
            "processed": self.processed,
            "sent": self.sent,
            "failed": self.failed,
            "blocked": self.blocked,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
        }


class BroadcastManager:
    """Одновременно выполняется только одна рассылка."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        tg: Any,
        admin_ids: frozenset[int],
        app_link: str | None = None,
        on_blocked: Callable[[int], Awaitable[Any]] | None = None,
        *,
        delay_seconds: float = 0.055,
        admin_ids_provider: Callable[[], Iterable[int]] | None = None,
    ) -> None:
        self.sessions = sessionmaker
        self.tg = tg
        self.admin_ids = admin_ids
        self.admin_ids_provider = admin_ids_provider
        self.app_link = app_link
        self.on_blocked = on_blocked
        self.delay_seconds = delay_seconds
        self._current: BroadcastJob | None = None
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    def current(self) -> dict[str, Any] | None:
        job = self._current
        return job.public() if job is not None else None

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = self._current
        if job is None or job.id != job_id:
            return None
        return job.public()

    async def start(self, text: str) -> tuple[dict[str, Any], bool]:
        """Запускает рассылку. Возвращает (job, started). Если уже идёт — started=False."""
        async with self._lock:
            if self._current is not None and self._current.status == "running":
                return self._current.public(), False
            job = BroadcastJob(id=uuid.uuid4().hex[:12])
            self._current = job
            self._task = asyncio.create_task(self._run(job, text))
            return job.public(), True

    async def wait(self) -> None:
        """Дождаться завершения текущей рассылки (используется в тестах)."""
        task = self._task
        if task is not None:
            await task

    async def _targets(self) -> list[int]:
        admins: set[int] = set(self.admin_ids)
        if self.admin_ids_provider is not None:
            try:
                admins |= {int(i) for i in self.admin_ids_provider()}
            except Exception:  # noqa: BLE001
                log.exception("Не удалось получить список администраторов")
        async with self.sessions() as session:
            rows = await session.scalars(select(User.telegram_id).where(User.bot_blocked == 0).order_by(User.telegram_id))
            return [int(uid) for uid in rows if int(uid) not in admins]

    def _markup(self) -> dict[str, Any] | None:
        if not self.app_link:
            return None
        return {"inline_keyboard": [[{"text": "🧸 Открыть раздачу", "url": self.app_link}]]}

    async def _run(self, job: BroadcastJob, text: str) -> None:
        try:
            targets = await self._targets()
            job.total = len(targets)
            markup = self._markup()
            for uid in targets:
                try:
                    await self.tg.send_message(uid, text, reply_markup=markup)
                    job.sent += 1
                except TelegramForbidden as exc:
                    if is_blocked_error(exc):
                        job.blocked += 1
                        if self.on_blocked is not None:
                            try:
                                await self.on_blocked(uid)
                            except Exception:  # noqa: BLE001
                                log.exception("Не удалось обработать блокировку %s", uid)
                    else:
                        job.failed += 1
                except TelegramError as exc:
                    job.failed += 1
                    log.info("Рассылка: не доставлено %s: %s", uid, exc.description)
                except Exception:  # noqa: BLE001
                    job.failed += 1
                    log.exception("Рассылка: ошибка отправки %s", uid)
                finally:
                    job.processed += 1
                if self.delay_seconds > 0:
                    await asyncio.sleep(self.delay_seconds)
        except asyncio.CancelledError:
            job.status = "done"
            job.finished_at = int(time.time())
            raise
        except Exception:  # noqa: BLE001
            log.exception("Рассылка упала с ошибкой")
        finally:
            job.status = "done"
            job.finished_at = int(time.time())
