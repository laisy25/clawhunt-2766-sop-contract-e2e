"""迁移自检：Alembic 迁移覆盖全部 9 张表，且与 ORM 元数据同源（不需要连库）。"""

from __future__ import annotations

import re
from pathlib import Path

from app.db import Base

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = ROOT / "migrations" / "versions"
MIGRATION = next(VERSIONS.glob("*_init_sop_event_dispatch.py"))
TEXT = MIGRATION.read_text(encoding="utf-8")


def test_migration_creates_exactly_the_orm_tables():
    created = set(re.findall(r"op\.create_table\('([^']+)'", TEXT))
    assert created == set(Base.metadata.tables)


def test_migration_downgrade_drops_every_table():
    dropped = set(re.findall(r"op\.drop_table\('([^']+)'", TEXT))
    assert dropped == set(Base.metadata.tables)


def test_migration_uses_pg_types_and_unique_keys():
    assert "postgresql.JSONB" in TEXT
    assert "sa.Uuid()" in TEXT
    assert "sa.DateTime(timezone=True)" in TEXT
    for name in (
        "uq_sop_event_org_event",
        "uq_sop_instance_org_source",
        "uq_wecom_outbox_dedup",
        "uq_sop_template_org_code_version",
    ):
        assert name in TEXT


def test_alembic_config_points_to_migrations():
    ini = (ROOT / "alembic.ini").read_text(encoding="utf-8")
    assert "script_location = migrations" in ini
    env = (ROOT / "migrations" / "env.py").read_text(encoding="utf-8")
    assert "target_metadata = Base.metadata" in env
    assert "DATABASE_URL" in env
