"""模型与方言：业务表公共列齐全、金额只存整数、PostgreSQL 16 DDL 可编译。"""

from __future__ import annotations

from sqlalchemy import Float, Integer
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable
from sqlalchemy.types import Date, DateTime, Uuid

from app.db import Base

BUSINESS_TABLES = {
    "staff",
    "company",
    "sop_template",
    "sop_step",
    "sop_event",
    "sop_instance",
    "sop_task",
    "wecom_outbox",
    "calendar_exception",
}
REQUIRED_COLUMNS = {
    "id",
    "org_id",
    "site_id",
    "created_at",
    "created_by",
    "updated_at",
    "deleted_at",
}


def test_all_business_tables_exist():
    assert set(Base.metadata.tables) == BUSINESS_TABLES


def test_required_columns_on_every_table():
    for name, table in Base.metadata.tables.items():
        missing = REQUIRED_COLUMNS - set(table.columns.keys())
        assert not missing, f"{name} missing {missing}"


def test_ids_are_uuid_typed():
    for name, table in Base.metadata.tables.items():
        assert isinstance(table.columns["id"].type, Uuid), name
        assert isinstance(table.columns["org_id"].type, Uuid), name
        assert isinstance(table.columns["site_id"].type, Uuid), name


def test_no_floating_point_columns():
    for table in Base.metadata.tables.values():
        for column in table.columns:
            assert not isinstance(column.type, Float), f"{table.name}.{column.name}"


def test_money_is_integer_cents_in_event_payload():
    event = Base.metadata.tables["sop_event"]
    assert "payload" in event.columns
    # 金额在事件 payload.amount_cents 里，用整数分；表里不出现 float 金额列
    assert not [column for column in event.columns if "amount" in column.name]
    assert isinstance(Base.metadata.tables["sop_instance"].columns["task_total"].type, Integer)


def test_calendar_exception_day_is_date():
    column = Base.metadata.tables["calendar_exception"].columns["day"]
    assert isinstance(column.type, Date)


def test_postgresql_ddl_compiles_with_jsonb_and_timestamptz():
    dialect = postgresql.dialect()
    for table in Base.metadata.tables.values():
        ddl = str(CreateTable(table).compile(dialect=dialect))
        assert "CREATE TABLE" in ddl
        for column in table.columns:
            if isinstance(column.type, DateTime):
                assert "TIMESTAMP WITH TIME ZONE" in ddl, table.name
    event_ddl = str(CreateTable(Base.metadata.tables["sop_event"]).compile(dialect=dialect))
    outbox_ddl = str(CreateTable(Base.metadata.tables["wecom_outbox"]).compile(dialect=dialect))
    assert "JSONB" in event_ddl
    assert "JSONB" in outbox_ddl
    assert "uq_sop_event_org_event" in event_ddl
    assert "uq_wecom_outbox_dedup" in outbox_ddl
    assert "UUID" in event_ddl


def test_unique_indexes_cover_idempotency_keys():
    def unique_names(table_name: str) -> set[str]:
        table = Base.metadata.tables[table_name]
        return {
            constraint.name
            for constraint in table.constraints
            if getattr(constraint, "name", None)
        }

    assert "uq_sop_event_org_event" in unique_names("sop_event")
    assert "uq_sop_instance_org_source" in unique_names("sop_instance")
    assert "uq_wecom_outbox_dedup" in unique_names("wecom_outbox")
