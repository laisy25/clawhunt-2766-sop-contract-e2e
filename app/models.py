"""业务模型：会员企业、员工、SOP 模板/步骤、事件收件箱、SOP 实例/待办、企业微信 outbox。

约定（与客户统一技术约定一致）：
- 主键 UUID；业务表统一带 org_id、site_id、created_at、created_by、updated_at、deleted_at；
- 金额一律整数「分」（contract_signed 事件的 payload.amount_cents）；
- 同一 org 内 event_id 唯一（幂等键），同一 org 内 SOP 实例的来源业务键唯一。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, JsonType, new_id, utcnow


class BusinessMixin:
    """客户要求每张业务表都带的公共列。"""

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    org_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    site_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Staff(BusinessMixin, Base):
    """员工：本单只用「会员经理」这一个角色，但保留角色列以便扩展。"""

    __tablename__ = "staff"
    __table_args__ = (UniqueConstraint("org_id", "employee_no", name="uq_staff_org_employee_no"),)

    name: Mapped[str] = mapped_column(String(64), nullable=False)
    employee_no: Mapped[str] = mapped_column(String(32), nullable=False)
    role_code: Mapped[str] = mapped_column(String(32), nullable=False, default="member_manager")
    wecom_userid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")


class Company(BusinessMixin, Base):
    """会员企业。member_manager_id 为空表示尚未分配会员经理，派发时必须拒绝。"""

    __tablename__ = "company"
    __table_args__ = (UniqueConstraint("org_id", "code", name="uq_company_org_code"),)

    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    member_manager_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("staff.id", name="fk_company_member_manager"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    member_manager: Mapped[Staff | None] = relationship(foreign_keys=[member_manager_id])


class SopTemplate(BusinessMixin, Base):
    """SOP 模板：同一个 code 可有多版本，只有 status=published 的版本参与派发。"""

    __tablename__ = "sop_template"
    __table_args__ = (
        UniqueConstraint("org_id", "code", "version", name="uq_sop_template_org_code_version"),
    )

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    owner_role_code: Mapped[str] = mapped_column(String(32), nullable=False)
    business_days: Mapped[int] = mapped_column(Integer, nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    steps: Mapped[list["SopStep"]] = relationship(
        back_populates="template", order_by="SopStep.seq", cascade="all, delete-orphan"
    )


class SopStep(BusinessMixin, Base):
    __tablename__ = "sop_step"
    __table_args__ = (UniqueConstraint("template_id", "seq", name="uq_sop_step_template_seq"),)

    template_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sop_template.id", name="fk_sop_step_template"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    role_code: Mapped[str] = mapped_column(String(32), nullable=False)
    template: Mapped[SopTemplate] = relationship(back_populates="steps")


class SopEvent(BusinessMixin, Base):
    """事件收件箱：本地幂等键是 (org_id, event_id)，重复投递不产生第二次副作用。"""

    __tablename__ = "sop_event"
    __table_args__ = (
        UniqueConstraint("org_id", "event_id", name="uq_sop_event_org_event"),
        Index("ix_sop_event_event_type", "event_type"),
    )

    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict] = mapped_column(JsonType, nullable=False)
    payload_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    producer: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="received")
    instance_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class SopInstance(BusinessMixin, Base):
    """SOP 实例：一个来源业务键（contract.signed:<contract_id>）只允许一个实例。"""

    __tablename__ = "sop_instance"
    __table_args__ = (
        UniqueConstraint("org_id", "source_key", name="uq_sop_instance_org_source"),
        Index("ix_sop_instance_company", "company_id"),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("company.id", name="fk_sop_instance_company"), nullable=False
    )
    template_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sop_template.id", name="fk_sop_instance_template"), nullable=False
    )
    template_code: Mapped[str] = mapped_column(String(64), nullable=False)
    template_version: Mapped[int] = mapped_column(Integer, nullable=False)
    source_key: Mapped[str] = mapped_column(String(160), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    assignee_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("staff.id", name="fk_sop_instance_assignee"), nullable=False
    )
    trigger_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    task_total: Mapped[int] = mapped_column(Integer, nullable=False)
    tasks: Mapped[list["SopTask"]] = relationship(
        back_populates="instance", order_by="SopTask.seq", cascade="all, delete-orphan"
    )


class SopTask(BusinessMixin, Base):
    __tablename__ = "sop_task"
    __table_args__ = (Index("ix_sop_task_instance_seq", "instance_id", "seq"),)

    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sop_instance.id", name="fk_sop_task_instance"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    role_code: Mapped[str] = mapped_column(String(32), nullable=False)
    assignee_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("staff.id", name="fk_sop_task_assignee"), nullable=False
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    instance: Mapped[SopInstance] = relationship(back_populates="tasks")


class WecomOutbox(BusinessMixin, Base):
    """企业微信桩的发件箱：一个 SOP 实例只投递一条聚合待办通知。

    真实适配器按 status=pending 领取、发送、回写 sent/attempts；本单只落 outbox 供断言与后续消费。
    """

    __tablename__ = "wecom_outbox"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_wecom_outbox_dedup"),
        Index("ix_wecom_outbox_recipient", "recipient_userid"),
    )

    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sop_instance.id", name="fk_wecom_outbox_instance"), nullable=False
    )
    recipient_userid: Mapped[str] = mapped_column(String(64), nullable=False)
    recipient_staff_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("staff.id", name="fk_wecom_outbox_recipient"), nullable=False
    )
    message_type: Mapped[str] = mapped_column(String(32), nullable=False, default="sop_todo_digest")
    dedup_key: Mapped[str] = mapped_column(String(160), nullable=False)
    payload: Mapped[dict] = mapped_column(JsonType, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(String(512), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CalendarException(BusinessMixin, Base):
    """工作日历例外：法定节假日（holiday）与调休上班日（workday）。"""

    __tablename__ = "calendar_exception"
    __table_args__ = (UniqueConstraint("org_id", "day", name="uq_calendar_exception_org_day"),)

    day: Mapped[date] = mapped_column(Date, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    note: Mapped[str | None] = mapped_column(String(128), nullable=True)
