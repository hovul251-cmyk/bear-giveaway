"""Настройки приложения.

Все значения читаются из переменных окружения (или файла .env в корне проекта).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DOCS_DIR = BASE_DIR / "docs"


def _parse_int(value: str | None, default: int) -> int:
    if value is None or not str(value).strip():
        return default
    try:
        return int(str(value).strip())
    except ValueError:
        return default


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on", "да"}


def _parse_ids(value: str | None) -> frozenset[int]:
    ids: set[int] = set()
    for chunk in (value or "").replace(";", ",").replace(" ", ",").split(","):
        chunk = chunk.strip()
        if chunk and chunk.lstrip("-").isdigit():
            ids.add(int(chunk))
    return frozenset(ids)


def normalize_database_url(url: str) -> str:
    """Приводит DATABASE_URL к формату SQLAlchemy async.

    Поддерживаются:
      * sqlite:///data/bear.db  -> sqlite+aiosqlite:///data/bear.db
      * postgres://...          -> postgresql+asyncpg://...
      * postgresql://...        -> postgresql+asyncpg://...
      * sslmode=require         -> ssl=require (так понимает asyncpg)
    """
    url = (url or "").strip()
    if not url:
        return "sqlite+aiosqlite:///data/bear.db"

    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]
    elif url.startswith("sqlite://") and not url.startswith("sqlite+aiosqlite://"):
        url = "sqlite+aiosqlite://" + url[len("sqlite://") :]

    if url.startswith("postgresql+asyncpg://"):
        # asyncpg не понимает sslmode, но понимает ssl=require/verify-full и т.п.
        if "sslmode=" in url:
            url = url.replace("sslmode=", "ssl=")
        # Некоторые провайдеры (Neon, Supabase) добавляют channel_binding — asyncpg
        # его не принимает, убираем.
        if "channel_binding=" in url:
            from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

            parts = urlsplit(url)
            query = [(k, v) for k, v in parse_qsl(parts.query) if k != "channel_binding"]
            url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))

    return url


def sqlite_path_from_url(url: str) -> Path | None:
    """Возвращает путь к файлу SQLite, чтобы создать родительскую папку."""
    prefix = "sqlite+aiosqlite:///"
    if not url.startswith(prefix):
        return None
    raw = url[len(prefix) :].split("?", 1)[0]
    if not raw or raw == ":memory:":
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


@dataclass(frozen=True)
class Settings:
    bot_token: str = ""
    admin_ids: frozenset[int] = field(default_factory=frozenset)
    app_short_name: str = "app"
    bot_username: str = ""
    required_referrals: int = 5
    payments_enabled: bool = False
    price_stars: int = 50
    price_gram: str = "1"
    cryptobot_token: str = ""
    cryptobot_asset: str = "TON"
    max_user_id: int = 8_000_000_000
    host: str = "0.0.0.0"
    port: int = 8080
    database_url: str = "sqlite+aiosqlite:///data/bear.db"
    frontend_origins: tuple[str, ...] = ("*",)
    reconcile_interval_minutes: int = 30
    init_data_max_age_seconds: int = 86_400
    dev_mode: bool = False
    docs_dir: Path = DOCS_DIR

    @classmethod
    def from_env(cls, *, require_token: bool = True) -> "Settings":
        # .env ищем в корне проекта и в текущей рабочей директории.
        load_dotenv(BASE_DIR / ".env")
        load_dotenv()

        token = (os.getenv("BOT_TOKEN") or "").strip()
        dev_mode = _parse_bool(os.getenv("DEV_MODE"), False)
        if require_token and not dev_mode and not token:
            raise RuntimeError(
                "Не задан BOT_TOKEN. Скопируйте .env.example в .env и укажите токен бота от @BotFather."
            )

        origins_raw = (os.getenv("FRONTEND_ORIGINS") or "*").strip()
        origins = tuple(o.strip().rstrip("/") for o in origins_raw.split(",") if o.strip()) or ("*",)

        return cls(
            bot_token=token,
            admin_ids=_parse_ids(os.getenv("ADMIN_IDS")),
            app_short_name=(os.getenv("APP_SHORT_NAME") or "app").strip().lstrip("/") or "app",
            bot_username=(os.getenv("BOT_USERNAME") or "").strip().lstrip("@"),
            required_referrals=max(1, _parse_int(os.getenv("REQUIRED_REFERRALS"), 5)),
            payments_enabled=_parse_bool(os.getenv("PAYMENTS_ENABLED"), False),
            price_stars=max(1, _parse_int(os.getenv("PRICE_STARS"), 50)),
            price_gram=(os.getenv("PRICE_GRAM") or "1").strip() or "1",
            cryptobot_token=(os.getenv("CRYPTOBOT_TOKEN") or "").strip(),
            cryptobot_asset=(os.getenv("CRYPTOBOT_ASSET") or "TON").strip().upper() or "TON",
            max_user_id=max(0, _parse_int(os.getenv("MAX_USER_ID"), 8_000_000_000)),
            host=(os.getenv("HOST") or "0.0.0.0").strip(),
            port=_parse_int(os.getenv("PORT"), 8080),
            database_url=normalize_database_url(os.getenv("DATABASE_URL") or ""),
            frontend_origins=origins,
            reconcile_interval_minutes=max(0, _parse_int(os.getenv("RECONCILE_INTERVAL_MINUTES"), 30)),
            init_data_max_age_seconds=max(60, _parse_int(os.getenv("INIT_DATA_MAX_AGE_SECONDS"), 86_400)),
            dev_mode=dev_mode,
        )

    @property
    def public_app_link_base(self) -> str:
        """Ссылка на Mini App без startapp-параметра (если известен username бота)."""
        username = self.bot_username.strip().lstrip("@")
        if not username:
            return ""
        return f"https://t.me/{username}/{self.app_short_name}"
