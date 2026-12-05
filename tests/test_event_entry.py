"""事件入口契约与错误路径：字段校验、租户隔离、前置数据缺失时的拒绝语义。"""

from __future__ import annotations

import uuid

import pytest

from app.models import Company, Staff, SopTemplate
from app.seed import DEMO_ORG_ID, DEMO_SITE_ID
from tests.conftest import DUE_WEDNESDAY


async def test_unknown_event_type_is_accepted_but_not_handled(ctx, client):
    response = await client.post(
        "/api/events", json=ctx.event(event_type="contract.updated")
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["accepted"] is True
    assert body["handled"] is False
    assert body["reason"] == "event_type_not_subscribed"
    assert ctx.count(Company) == 1
    assert ctx.instances() == []
    assert ctx.outbox() == []
    assert ctx.events() == []


async def test_missing_event_id_is_rejected(ctx, client):
    document = ctx.event()
    document.pop("event_id")
    response = await client.post("/api/events", json=document)
    assert response.status_code == 422


async def test_malformed_event_id_is_rejected(ctx, client):
    response = await client.post("/api/events", json=ctx.event(event_id="bad id with spaces"))
    assert response.status_code == 422


async def test_unknown_envelope_field_is_rejected(ctx, client):
    document = ctx.event()
    document["trace_id"] = "not-allowed"
    response = await client.post("/api/events", json=document)
    assert response.status_code == 422


async def test_payload_missing_contract_id_is_rejected(ctx, client):
    document = ctx.event()
    document["payload"].pop("contract_id")
    response = await client.post("/api/events", json=document)
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["error"]["code"] == "invalid_contract_signed_payload"
    assert ctx.instances() == [] and ctx.events() == []


async def test_float_money_is_rejected(ctx, client):
    response = await client.post(
        "/api/events", json=ctx.event(payload={"amount_cents": 12800.5})
    )
    assert response.status_code == 422, response.text
    assert ctx.instances() == []


async def test_negative_money_is_rejected(ctx, client):
    response = await client.post("/api/events", json=ctx.event(payload={"amount_cents": -1}))
    assert response.status_code == 422
    assert ctx.instances() == []


async def test_unknown_company_is_rejected(ctx, client):
    response = await client.post(
        "/api/events", json=ctx.event(payload={"company_id": str(uuid.uuid4())})
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "company_not_found"
    assert ctx.instances() == [] and ctx.outbox() == [] and ctx.events() == []


async def test_company_without_member_manager_is_rejected(ctx, client):
    with ctx.db() as session:
        company = Company(
            org_id=DEMO_ORG_ID,
            site_id=DEMO_SITE_ID,
            created_by="qa.e2e",
            code="C0002",
            name="未分配经理的会员企业（虚构）",
            member_manager_id=None,
            status="active",
        )
        session.add(company)
        session.commit()
        company_id = company.id

    response = await client.post(
        "/api/events", json=ctx.event(payload={"company_id": str(company_id)})
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "company_has_no_member_manager"
    assert ctx.instances() == [] and ctx.outbox() == [] and ctx.events() == []


async def test_inactive_company_is_rejected(ctx, client):
    with ctx.db() as session:
        company = Company(
            org_id=DEMO_ORG_ID,
            site_id=DEMO_SITE_ID,
            created_by="qa.e2e",
            code="C0003",
            name="已停用会员企业（虚构）",
            member_manager_id=ctx.manager_id,
            status="frozen",
        )
        session.add(company)
        session.commit()
        company_id = company.id
    response = await client.post(
        "/api/events", json=ctx.event(payload={"company_id": str(company_id)})
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "company_inactive"


async def test_assignee_with_wrong_role_is_rejected(ctx, client):
    with ctx.db() as session:
        manager = session.get(Staff, ctx.manager_id)
        manager.role_code = "sales_rep"
        session.commit()
    response = await client.post("/api/events", json=ctx.event())
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "assignee_role_mismatch"
    assert ctx.instances() == []


async def test_missing_published_template_is_rejected(ctx, client):
    with ctx.db() as session:
        for template in session.query(SopTemplate).all():
            template.status = "draft"
        session.commit()
    response = await client.post("/api/events", json=ctx.event())
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "no_published_sop_template"
    assert ctx.instances() == []


async def test_naive_occurred_at_is_interpreted_as_site_timezone(ctx, client):
    response = await client.post(
        "/api/events", json=ctx.event(occurred_at="2026-12-04T16:00:00")
    )
    assert response.status_code == 202, response.text
    assert response.json()["due_at"] == DUE_WEDNESDAY


async def test_utc_occurred_at_maps_to_same_local_deadline(ctx, client):
    response = await client.post(
        "/api/events", json=ctx.event(occurred_at="2026-12-04T08:00:00Z")
    )
    assert response.status_code == 202, response.text
    assert response.json()["due_at"] == DUE_WEDNESDAY


async def test_event_audit_endpoint_reports_dispatched(ctx, client):
    posted = await client.post("/api/events", json=ctx.event())
    instance_id = posted.json()["instance_id"]

    audit = await client.get(f"/api/events/{ctx.event()['event_id']}")
    assert audit.status_code == 200
    body = audit.json()
    assert body["status"] == "dispatched"
    assert body["instance_id"] == instance_id
    assert body["event_type"] == "contract.signed"
    assert len(body["payload_checksum"]) == 64


async def test_unknown_event_audit_returns_404(ctx, client):
    response = await client.get("/api/events/evt-does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "event_not_found"


async def test_alias_event_route_works(ctx, client):
    response = await client.post("/api/events/contract-signed", json=ctx.event())
    assert response.status_code == 202, response.text
    assert response.json()["task_count"] == 7


async def test_org_isolation_rejects_foreign_company(ctx, client):
    response = await client.post(
        "/api/events", json=ctx.event(org_id=str(uuid.uuid4()))
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "company_not_found"


async def test_producer_is_persisted_for_audit(ctx, client):
    await client.post("/api/events", json=ctx.event(producer="crm-contract-service"))
    events = ctx.events()
    assert len(events) == 1
    assert events[0].producer == "crm-contract-service"
    assert events[0].payload["amount_cents"] == 1280000


async def test_health_and_meta(ctx, client):
    health = await client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    meta = await client.get("/api/meta")
    assert meta.status_code == 200
    body = meta.json()
    assert body["supported_event_types"] == ["contract.signed"]
    assert body["template_code"] == "NEW_MEMBER_ONBOARDING"
    assert body["timezone"] == "Asia/Shanghai"
    assert body["wecom_stub"] == "wecom-stub"


@pytest.mark.parametrize(
    "field",
    ["contract_id", "company_id", "amount_cents"],
)
async def test_required_payload_fields(ctx, client, field):
    document = ctx.event()
    document["payload"].pop(field)
    response = await client.post("/api/events", json=document)
    assert response.status_code == 422
    assert ctx.instances() == []
