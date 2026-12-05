"""SOP 派发服务：contract.signed 事件 → 1 个 SOP 实例 + 7 条待办 + 1 条企业微信桩通知。

幂等三层：
1. 事件层：sop_event(org_id, event_id) 唯一，重复投递直接返回首次结果；
2. 业务层：sop_instance(org_id, source_key) 唯一，同一份合同换 event_id 重投也只建一个实例；
3. 通知层：wecom_outbox.dedup_key 唯一，任何重试都不会让会员经理收到第二条同样的待办通知。

并发：事件行用 INSERT ... ON CONFLICT DO NOTHING（PG 与 SQLite 同语义），两个同 event_id 的
请求只有一个能写进去；撞业务键时回滚重读，最多重试 3 次。
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.calendar import BusinessCalendar, calendar_for_session
from app.config import Settings
from app.db import ensure_aware, new_id, utcnow
from app.errors import ConflictError, NotFoundError, UnprocessableError
from app.models import (
    Company,
    SopEvent,
    SopInstance,
    SopStep,
    SopTask,
    SopTemplate,
    Staff,
    WecomOutbox,
)
from app.schemas import ContractSignedPayload, EventEnvelope

SUPPORTED_EVENT_TYPES = ("contract.signed",)
EVENT_INSERT_ATTEMPTS = 3


@dataclass(frozen=True)
class DispatchResult:
    created: bool
    reason: str
    event_id: str
    instance_id: uuid.UUID | None
    task_count: int
    due_at: datetime | None
    assignee_id: uuid.UUID | None


def payload_checksum(envelope: EventEnvelope) -> str:
    canonical = json.dumps(
        {
            "event_type": envelope.event_type,
            "occurred_at": _utc_iso(envelope.occurred_at),
            "payload": envelope.payload,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _as_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _utc_iso(moment: datetime) -> str:
    return _as_utc(moment).isoformat()


def parse_payload(envelope: EventEnvelope) -> ContractSignedPayload:
    try:
        return ContractSignedPayload.model_validate(envelope.payload)
    except ValidationError as exc:
        raise UnprocessableError(
            "contract.signed payload is invalid",
            code="invalid_contract_signed_payload",
            details={"errors": json.loads(exc.json())},
        ) from exc


def published_template(session: Session, org_id: uuid.UUID, code: str) -> SopTemplate:
    template = session.execute(
        select(SopTemplate)
        .where(
            SopTemplate.org_id == org_id,
            SopTemplate.code == code,
            SopTemplate.status == "published",
            SopTemplate.deleted_at.is_(None),
        )
        .order_by(SopTemplate.version.desc())
        .limit(1)
    ).scalar_one_or_none()
    if template is None:
        raise ConflictError(
            f"no published SOP template for code {code}",
            code="no_published_sop_template",
            details={"template_code": code},
        )
    return template


def _active_steps(session: Session, template: SopTemplate) -> list[SopStep]:
    steps = list(
        session.execute(
            select(SopStep)
            .where(SopStep.template_id == template.id, SopStep.deleted_at.is_(None))
            .order_by(SopStep.seq)
        ).scalars()
    )
    if not steps:
        raise ConflictError(
            "published SOP template has no steps",
            code="sop_template_has_no_steps",
            details={"template_id": str(template.id)},
        )
    return steps


def _resolve_company(session: Session, org_id: uuid.UUID, company_id: uuid.UUID) -> Company:
    company = session.execute(
        select(Company).where(
            Company.id == company_id,
            Company.org_id == org_id,
            Company.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if company is None:
        raise NotFoundError(
            "company not found in this org",
            code="company_not_found",
            details={"company_id": str(company_id)},
        )
    if company.status != "active":
        raise ConflictError(
            "company is not active",
            code="company_inactive",
            details={"company_id": str(company_id), "status": company.status},
        )
    return company


def _resolve_manager(session: Session, company: Company) -> Staff:
    if company.member_manager_id is None:
        raise ConflictError(
            "company has no member manager assigned",
            code="company_has_no_member_manager",
            details={"company_id": str(company.id)},
        )
    manager = session.execute(
        select(Staff).where(
            Staff.id == company.member_manager_id,
            Staff.org_id == company.org_id,
            Staff.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if manager is None or manager.status != "active":
        raise ConflictError(
            "member manager is missing or inactive",
            code="member_manager_unavailable",
            details={"company_id": str(company.id), "staff_id": str(company.member_manager_id)},
        )
    if manager.role_code != "member_manager":
        raise ConflictError(
            "assigned staff is not a member manager",
            code="assignee_role_mismatch",
            details={"staff_id": str(manager.id), "role_code": manager.role_code},
        )
    return manager


def _recipient_userid(manager: Staff) -> str:
    return manager.wecom_userid or f"staff:{manager.id}"


def dispatch_event(session: Session, envelope: EventEnvelope, settings: Settings) -> DispatchResult:
    """入口：撞唯一键时回滚重试，保证并发重投最终也只落一个实例。"""

    if envelope.event_type not in SUPPORTED_EVENT_TYPES:
        raise UnprocessableError(
            f"event type {envelope.event_type} is not subscribed by this consumer",
            code="event_type_not_subscribed",
            details={"event_type": envelope.event_type, "supported": list(SUPPORTED_EVENT_TYPES)},
        )
    last_error: IntegrityError | None = None
    for attempt in range(EVENT_INSERT_ATTEMPTS):
        try:
            return _dispatch_once(session, envelope, settings)
        except IntegrityError as exc:  # 并发撞唯一键：回滚后按已存在记录返回
            session.rollback()
            last_error = exc
            if attempt + 1 < EVENT_INSERT_ATTEMPTS:
                time.sleep(0.05 * (attempt + 1))
    raise ConflictError(
        "concurrent dispatch conflict, please retry",
        code="dispatch_conflict",
    ) from last_error


def _insert_event_row(
    session: Session,
    *,
    envelope: EventEnvelope,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    checksum: str,
    status: str,
    instance_id: uuid.UUID | None,
) -> uuid.UUID | None:
    """写事件行；同 (org_id, event_id) 已存在时返回 None（不抛异常）。"""

    dialect = session.get_bind().dialect.name
    values = {
        "id": new_id(),
        "org_id": org_id,
        "site_id": site_id,
        "created_by": "event-ingress",
        "created_at": utcnow(),
        "updated_at": utcnow(),
        "event_id": envelope.event_id,
        "event_type": envelope.event_type,
        "occurred_at": _as_utc(envelope.occurred_at),
        "payload": envelope.payload,
        "payload_checksum": checksum,
        "producer": envelope.producer,
        "status": status,
        "instance_id": instance_id,
        "received_at": utcnow(),
    }
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    else:
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    statement = (
        dialect_insert(SopEvent)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["org_id", "event_id"])
        .returning(SopEvent.id)
    )
    return session.execute(statement).scalar_one_or_none()


def _load_event(session: Session, org_id: uuid.UUID, event_id: str) -> SopEvent | None:
    return session.execute(
        select(SopEvent).where(SopEvent.org_id == org_id, SopEvent.event_id == event_id)
    ).scalar_one_or_none()


def _dispatch_once(session: Session, envelope: EventEnvelope, settings: Settings) -> DispatchResult:
    org_id = envelope.org_id or uuid.UUID(settings.org_id)
    site_id = envelope.site_id or uuid.UUID(settings.site_id)
    payload = parse_payload(envelope)
    checksum = payload_checksum(envelope)

    existing_event = _load_event(session, org_id, envelope.event_id)
    if existing_event is not None:
        if existing_event.payload_checksum != checksum:
            raise ConflictError(
                "event_id already used with a different payload",
                code="event_id_payload_mismatch",
                details={"event_id": envelope.event_id},
            )
        return _duplicate_result(session, existing_event, reason="event_id_replay")

    company = _resolve_company(session, org_id, payload.company_id)
    manager = _resolve_manager(session, company)
    template = published_template(session, org_id, settings.sop_template_code)
    steps = _active_steps(session, template)

    if envelope.occurred_at.tzinfo is None:
        trigger_local = envelope.occurred_at.replace(tzinfo=settings.tz)
    else:
        trigger_local = envelope.occurred_at.astimezone(settings.tz)
    calendar: BusinessCalendar = calendar_for_session(session, org_id, settings.tz)
    due_local = calendar.add_business_days(trigger_local, template.business_days)
    due_utc = due_local.astimezone(timezone.utc)
    source_key = f"contract.signed:{payload.contract_id}"

    existing_instance = session.execute(
        select(SopInstance).where(
            SopInstance.org_id == org_id, SopInstance.source_key == source_key
        )
    ).scalar_one_or_none()
    if existing_instance is not None:
        inserted = _insert_event_row(
            session,
            envelope=envelope,
            org_id=org_id,
            site_id=site_id,
            checksum=checksum,
            status="deduplicated",
            instance_id=existing_instance.id,
        )
        if inserted is None:
            replay = _load_event(session, org_id, envelope.event_id)
            if replay is not None and replay.payload_checksum != checksum:
                raise ConflictError(
                    "event_id already used with a different payload",
                    code="event_id_payload_mismatch",
                    details={"event_id": envelope.event_id},
                )
            session.commit()
            return _duplicate_result(session, replay, reason="event_id_replay")
        session.commit()
        return DispatchResult(
            created=False,
            reason="business_key_exists",
            event_id=envelope.event_id,
            instance_id=existing_instance.id,
            task_count=existing_instance.task_total,
            due_at=ensure_aware(existing_instance.due_at),
            assignee_id=existing_instance.assignee_id,
        )

    inserted_event_id = _insert_event_row(
        session,
        envelope=envelope,
        org_id=org_id,
        site_id=site_id,
        checksum=checksum,
        status="received",
        instance_id=None,
    )
    if inserted_event_id is None:
        replay = _load_event(session, org_id, envelope.event_id)
        if replay is not None and replay.payload_checksum != checksum:
            raise ConflictError(
                "event_id already used with a different payload",
                code="event_id_payload_mismatch",
                details={"event_id": envelope.event_id},
            )
        session.commit()
        return _duplicate_result(session, replay, reason="event_id_replay")

    instance_id = new_id()
    instance = SopInstance(
        id=instance_id,
        org_id=org_id,
        site_id=site_id,
        created_by=settings.actor,
        company_id=company.id,
        template_id=template.id,
        template_code=template.code,
        template_version=template.version,
        source_key=source_key,
        source_event_id=envelope.event_id,
        status="running",
        assignee_id=manager.id,
        trigger_at=_as_utc(envelope.occurred_at),
        due_at=due_utc,
        task_total=len(steps),
    )
    session.add(instance)

    task_ids: list[uuid.UUID] = []
    for step in steps:
        task = SopTask(
            id=new_id(),
            org_id=org_id,
            site_id=site_id,
            created_by=settings.actor,
            instance_id=instance_id,
            seq=step.seq,
            title=step.name,
            role_code=step.role_code,
            assignee_id=manager.id,
            due_at=due_utc,
            status="pending",
        )
        task_ids.append(task.id)
        session.add(task)

    outbox = WecomOutbox(
        id=new_id(),
        org_id=org_id,
        site_id=site_id,
        created_by=settings.actor,
        instance_id=instance_id,
        recipient_userid=_recipient_userid(manager),
        recipient_staff_id=manager.id,
        message_type="sop_todo_digest",
        dedup_key=f"sop_instance:{instance_id}:wecom_digest",
        payload={
            "msg_type": "sop_todo_digest",
            "title": f"{template.name}待办（{len(steps)} 项）",
            "instance_id": str(instance_id),
            "template_code": template.code,
            "company": {"id": str(company.id), "name": company.name},
            "assignee": {
                "staff_id": str(manager.id),
                "name": manager.name,
                "wecom_userid": _recipient_userid(manager),
            },
            "due_at": due_local.isoformat(),
            "task_total": len(steps),
            "tasks": [
                {"task_id": str(task_id), "seq": step.seq, "title": step.name}
                for task_id, step in zip(task_ids, steps)
            ],
            "deep_link": f"/workbench/sop/instances/{instance_id}",
        },
        status="pending",
    )
    session.add(outbox)

    event = session.get(SopEvent, inserted_event_id)
    event.status = "dispatched"
    event.instance_id = instance_id
    event.updated_at = utcnow()

    session.commit()

    return DispatchResult(
        created=True,
        reason="dispatched",
        event_id=envelope.event_id,
        instance_id=instance_id,
        task_count=len(steps),
        due_at=due_utc,
        assignee_id=manager.id,
    )


def _duplicate_result(session: Session, existing_event: SopEvent | None, *, reason: str) -> DispatchResult:
    if existing_event is None:
        raise ConflictError(
            "event already processed but its audit row is unavailable",
            code="event_audit_missing",
        )
    instance = None
    if existing_event.instance_id is not None:
        instance = session.get(SopInstance, existing_event.instance_id)
    return DispatchResult(
        created=False,
        reason=reason,
        event_id=existing_event.event_id,
        instance_id=existing_event.instance_id,
        task_count=instance.task_total if instance else 0,
        due_at=ensure_aware(instance.due_at) if instance else None,
        assignee_id=instance.assignee_id if instance else None,
    )


def to_local_iso(moment: datetime | None, settings: Settings) -> str | None:
    aware = ensure_aware(moment)
    if aware is None:
        return None
    return aware.astimezone(settings.tz).isoformat()


def company_sop_view(
    session: Session, *, org_id: uuid.UUID, company_id: uuid.UUID, settings: Settings
) -> dict:
    company = session.execute(
        select(Company).where(
            Company.id == company_id,
            Company.org_id == org_id,
            Company.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if company is None:
        raise NotFoundError(
            "company not found in this org",
            code="company_not_found",
            details={"company_id": str(company_id)},
        )
    manager = (
        session.get(Staff, company.member_manager_id) if company.member_manager_id else None
    )
    instances = list(
        session.execute(
            select(SopInstance)
            .where(
                SopInstance.company_id == company.id,
                SopInstance.org_id == org_id,
                SopInstance.deleted_at.is_(None),
            )
            .order_by(SopInstance.created_at)
        ).scalars()
    )
    instance_ids = [item.id for item in instances]
    tasks = []
    if instance_ids:
        tasks = list(
            session.execute(
                select(SopTask)
                .where(SopTask.instance_id.in_(instance_ids), SopTask.deleted_at.is_(None))
                .order_by(SopTask.instance_id, SopTask.seq)
            ).scalars()
        )
    staff_names = {}
    if tasks:
        for staff in session.execute(
            select(Staff).where(Staff.id.in_({task.assignee_id for task in tasks}))
        ).scalars():
            staff_names[staff.id] = staff.name
    return {
        "company_id": str(company.id),
        "company_name": company.name,
        "member_manager": (
            {
                "staff_id": str(manager.id),
                "name": manager.name,
                "wecom_userid": _recipient_userid(manager),
            }
            if manager
            else None
        ),
        "instances": [
            {
                "instance_id": str(instance.id),
                "template_code": instance.template_code,
                "template_version": instance.template_version,
                "status": instance.status,
                "assignee_id": str(instance.assignee_id),
                "assignee_name": manager.name if manager else None,
                "trigger_at": to_local_iso(instance.trigger_at, settings),
                "due_at": to_local_iso(instance.due_at, settings),
                "task_total": instance.task_total,
                "source_event_id": instance.source_event_id,
            }
            for instance in instances
        ],
        "tasks": [
            {
                "task_id": str(task.id),
                "instance_id": str(task.instance_id),
                "seq": task.seq,
                "title": task.title,
                "role_code": task.role_code,
                "assignee_id": str(task.assignee_id),
                "assignee_name": staff_names.get(task.assignee_id),
                "due_at": to_local_iso(task.due_at, settings),
                "status": task.status,
            }
            for task in tasks
        ],
        "counts": {"instances": len(instances), "tasks": len(tasks)},
    }


def template_view(session: Session, *, org_id: uuid.UUID, code: str, settings: Settings) -> dict:
    template = published_template(session, org_id, code)
    steps = _active_steps(session, template)
    return {
        "template_id": str(template.id),
        "code": template.code,
        "name": template.name,
        "version": template.version,
        "status": template.status,
        "owner_role_code": template.owner_role_code,
        "business_days": template.business_days,
        "published_at": to_local_iso(template.published_at, settings),
        "steps": [
            {"seq": step.seq, "name": step.name, "role_code": step.role_code} for step in steps
        ],
    }


def outbox_view(
    session: Session,
    *,
    org_id: uuid.UUID,
    settings: Settings,
    recipient_userid: str | None = None,
    company_id: uuid.UUID | None = None,
    status: str | None = None,
) -> dict:
    stmt = (
        select(WecomOutbox, SopInstance.company_id)
        .join(SopInstance, WecomOutbox.instance_id == SopInstance.id)
        .where(WecomOutbox.org_id == org_id, WecomOutbox.deleted_at.is_(None))
    )
    if recipient_userid:
        stmt = stmt.where(WecomOutbox.recipient_userid == recipient_userid)
    if company_id:
        stmt = stmt.where(SopInstance.company_id == company_id)
    if status:
        stmt = stmt.where(WecomOutbox.status == status)
    stmt = stmt.order_by(WecomOutbox.created_at)
    rows = list(session.execute(stmt).all())
    return {
        "count": len(rows),
        "messages": [
            {
                "message_id": str(message.id),
                "instance_id": str(message.instance_id),
                "company_id": str(row_company_id),
                "recipient_userid": message.recipient_userid,
                "message_type": message.message_type,
                "dedup_key": message.dedup_key,
                "status": message.status,
                "attempts": message.attempts,
                "created_at": to_local_iso(message.created_at, settings),
                "payload": message.payload,
            }
            for message, row_company_id in rows
        ],
    }


def event_view(session: Session, *, org_id: uuid.UUID, event_id: str, settings: Settings) -> dict:
    event = _load_event(session, org_id, event_id)
    if event is None:
        raise NotFoundError("event not found", code="event_not_found", details={"event_id": event_id})
    return {
        "event_id": event.event_id,
        "event_type": event.event_type,
        "status": event.status,
        "instance_id": str(event.instance_id) if event.instance_id else None,
        "occurred_at": to_local_iso(event.occurred_at, settings),
        "received_at": to_local_iso(event.received_at, settings),
        "payload_checksum": event.payload_checksum,
    }
