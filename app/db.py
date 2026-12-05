"""数据库装配：生产 PostgreSQL 16，本机测试用 SQLite 文件库（同一套 ORM 元数据）。

JSON 列在 PostgreSQL 上落 jsonb，在 SQLite 上落 text——同一份模型，两种方言。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

JsonType = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    """所有业务表的公共元数据。"""


def utcnow() -> datetime:
    """统一带时区的 UTC 时间，避免各库默认值不一致。"""

    return datetime.now(timezone.utc)


def ensure_aware(value: datetime | None) -> datetime | None:
    """SQLite 读回的 DateTime(timezone=True) 是 naive 的，统一按 UTC 补上时区。"""

    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def new_id() -> uuid.UUID:
    return uuid.uuid4()


def create_engine_from_url(url: str, *, echo: bool = False) -> Engine:
    kwargs: dict[str, object] = {"future": True, "echo": echo, "pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **kwargs)


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def create_schema(engine: Engine) -> None:
    Base.metadata.create_all(engine)
