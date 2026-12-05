"""HTTP 接口：事件入口 + SOP 待办查询 + 企业微信桩 outbox 查询。

事件入口是本单的对接点：上游合同系统把 contract.signed 投到 POST /api/events，
下游工作台按 GET /api/sop/tasks?company_id= 轮询可见性。
"""

from __future__ import annotations

import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import Settings
from app.db import build_session_factory, create_engine_from_url
from app.errors import DomainError
from app.schemas import EventEnvelope
from app.service import (
    SUPPORTED_EVENT_TYPES,
    company_sop_view,
    dispatch_event,
    event_view,
    outbox_view,
    template_view,
    to_local_iso,
)


def _org_from(query_org: uuid.UUID | None, settings: Settings) -> uuid.UUID:
    return query_org or uuid.UUID(settings.org_id)


def create_app(
    *, settings: Settings | None = None, engine=None, session_factory=None
) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = engine or create_engine_from_url(settings.database_url, echo=settings.sql_echo)
    factory = session_factory or build_session_factory(engine)

    app = FastAPI(
        title="会员空间平台 · SOP 事件派发（单工单 S4-E2E-012 交付）",
        version="1.0.0",
        description="contract.signed → SOP 实例/7 条待办/企业微信桩通知，含幂等与工作日历。",
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = factory

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_body())

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok", "service": "sop-event-dispatch", "timezone": settings.timezone}

    @app.get("/api/meta")
    def meta() -> dict:
        return {
            "service": "sop-event-dispatch",
            "timezone": settings.timezone,
            "template_code": settings.sop_template_code,
            "supported_event_types": list(SUPPORTED_EVENT_TYPES),
            "poll_budget": {
                "max_attempts": settings.poll_max_attempts,
                "interval_seconds": settings.poll_interval_seconds,
            },
            "wecom_stub": settings.wecom_stub_name,
        }

    @app.post("/api/events")
    def ingest_event(envelope: EventEnvelope):
        return _ingest(factory, envelope, settings)

    @app.post("/api/events/contract-signed")
    def ingest_contract_signed(envelope: EventEnvelope):
        return _ingest(factory, envelope, settings)

    @app.get("/api/events/{event_id}")
    def get_event(event_id: str, org_id: uuid.UUID | None = None):
        with factory() as session:
            return event_view(
                session,
                org_id=_org_from(org_id, settings),
                event_id=event_id,
                settings=settings,
            )

    @app.get("/api/sop/tasks")
    def list_sop_tasks(company_id: uuid.UUID, org_id: uuid.UUID | None = None):
        with factory() as session:
            return company_sop_view(
                session,
                org_id=_org_from(org_id, settings),
                company_id=company_id,
                settings=settings,
            )

    @app.get("/api/sop/instances")
    def list_sop_instances(company_id: uuid.UUID, org_id: uuid.UUID | None = None):
        with factory() as session:
            view = company_sop_view(
                session,
                org_id=_org_from(org_id, settings),
                company_id=company_id,
                settings=settings,
            )
        return {
            "company_id": view["company_id"],
            "instances": view["instances"],
            "counts": {"instances": view["counts"]["instances"]},
        }

    @app.get("/api/sop/templates/{code}")
    def get_template(code: str, org_id: uuid.UUID | None = None):
        with factory() as session:
            return template_view(
                session, org_id=_org_from(org_id, settings), code=code, settings=settings
            )

    @app.get("/api/wecom/outbox")
    def list_outbox(
        recipient_userid: str | None = None,
        company_id: uuid.UUID | None = None,
        status: str | None = None,
        org_id: uuid.UUID | None = None,
    ):
        with factory() as session:
            return outbox_view(
                session,
                org_id=_org_from(org_id, settings),
                settings=settings,
                recipient_userid=recipient_userid,
                company_id=company_id,
                status=status,
            )

    return app


def _ingest(factory, envelope: EventEnvelope, settings: Settings) -> JSONResponse:
    if envelope.event_type not in SUPPORTED_EVENT_TYPES:
        # 未订阅的事件类型不落库、不建实例，但仍回 202，避免上游把整批事件标成失败。
        return JSONResponse(
            status_code=202,
            content={
                "accepted": True,
                "handled": False,
                "event_id": envelope.event_id,
                "reason": "event_type_not_subscribed",
                "task_count": 0,
            },
        )
    with factory() as session:
        result = dispatch_event(session, envelope, settings)
    status_code = 202 if result.created else 200
    return JSONResponse(
        status_code=status_code,
        content={
            "accepted": True,
            "handled": True,
            "event_id": result.event_id,
            "created": result.created,
            "reason": result.reason,
            "instance_id": str(result.instance_id) if result.instance_id else None,
            "task_count": result.task_count,
            "due_at": to_local_iso(result.due_at, settings),
        },
    )
