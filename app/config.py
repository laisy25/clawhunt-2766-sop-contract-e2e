"""运行配置：只从环境变量读取，缺省值仅用于本机演示与测试。

生产部署时至少覆盖 DATABASE_URL、SOP_ORG_ID、SOP_SITE_ID 三项；其余参数都有安全缺省值。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = REPO_ROOT / "var" / "sop-e2e.db"


def _env(name: str, default: str) -> str:
    value = os.getenv(name)
    return value if value not in (None, "") else default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw in (None, ""):
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw in (None, ""):
        return default
    return float(raw)


def default_database_url() -> str:
    """默认落在仓库 var/ 下的 SQLite 文件；生产用 postgresql+psycopg://... 覆盖。"""

    return f"sqlite+pysqlite:///{DEFAULT_DB_PATH.as_posix()}"


@dataclass(frozen=True)
class Settings:
    database_url: str = ""
    timezone: str = "Asia/Shanghai"
    org_id: str = "11111111-1111-4111-8111-111111111111"
    site_id: str = "22222222-2222-4222-8222-222222222222"
    actor: str = "qa.e2e"
    sop_template_code: str = "NEW_MEMBER_ONBOARDING"
    wecom_stub_name: str = "wecom-stub"
    poll_max_attempts: int = 30
    poll_interval_seconds: float = 1.0
    sql_echo: bool = False

    def __post_init__(self) -> None:
        if not self.database_url:
            object.__setattr__(self, "database_url", default_database_url())
        if self.poll_max_attempts < 1:
            raise ValueError("poll_max_attempts must be >= 1")
        if self.poll_interval_seconds < 0:
            raise ValueError("poll_interval_seconds must be >= 0")

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=_env("DATABASE_URL", default_database_url()),
            timezone=_env("SOP_TIMEZONE", "Asia/Shanghai"),
            org_id=_env("SOP_ORG_ID", "11111111-1111-4111-8111-111111111111"),
            site_id=_env("SOP_SITE_ID", "22222222-2222-4222-8222-222222222222"),
            actor=_env("SOP_ACTOR", "qa.e2e"),
            sop_template_code=_env("SOP_TEMPLATE_CODE", "NEW_MEMBER_ONBOARDING"),
            wecom_stub_name=_env("WECOM_STUB_NAME", "wecom-stub"),
            poll_max_attempts=_env_int("SOP_POLL_MAX_ATTEMPTS", 30),
            poll_interval_seconds=_env_float("SOP_POLL_INTERVAL_SECONDS", 1.0),
            sql_echo=_env("SOP_SQL_ECHO", "0") == "1",
        )
