"""幂等与去重：事件层、业务层、通知层三道唯一键。"""

from __future__ import annotations

import uuid

from sqlalchemy import UniqueConstraint

from app.models import SopEvent, SopInstance, SopTemplate, WecomOutbox


async def test_same_event_id_twice_creates_one_instance(ctx, client):
    first = await client.post("/api/events", json=ctx.event())
    second = await client.post("/api/events", json=ctx.event())

    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json()["reason"] == "event_id_replay"
    assert second.json()["instance_id"] == first.json()["instance_id"]

    assert len(ctx.instances()) == 1
    assert len(ctx.tasks()) == 7
    assert len(ctx.outbox()) == 1
    events = ctx.events()
    assert len(events) == 1
    assert events[0].status == "dispatched"


async def test_same_event_id_with_different_payload_is_a_conflict(ctx, client):
    await client.post("/api/events", json=ctx.event())
    response = await client.post(
        "/api/events", json=ctx.event(payload={"amount_cents": 999900})
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "event_id_payload_mismatch"
    assert len(ctx.instances()) == 1
    assert len(ctx.events()) == 1


async def test_same_contract_with_new_event_id_reuses_instance(ctx, client):
    first = await client.post("/api/events", json=ctx.event())
    second = await client.post(
        "/api/events", json=ctx.event(event_id="evt-2766-contract-signed-retry-0002")
    )
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["created"] is False
    assert body["reason"] == "business_key_exists"
    assert body["instance_id"] == first.json()["instance_id"]

    assert len(ctx.instances()) == 1
    assert len(ctx.tasks()) == 7
    assert len(ctx.outbox()) == 1
    events = sorted(ctx.events(), key=lambda event: event.received_at)
    assert [event.status for event in events] == ["dispatched", "deduplicated"]


async def test_different_contracts_create_separate_instances(ctx, client):
    other_contract = uuid.uuid4()
    first = await client.post("/api/events", json=ctx.event())
    second = await client.post(
        "/api/events",
        json=ctx.event(
            event_id="evt-2766-contract-signed-0002",
            payload={"contract_id": str(other_contract), "contract_no": "HT-2026-1204-0002"},
        ),
    )
    assert first.status_code == 202
    assert second.status_code == 202
    assert second.json()["instance_id"] != first.json()["instance_id"]
    assert len(ctx.instances()) == 2
    assert len(ctx.tasks()) == 14
    assert len(ctx.outbox()) == 2
    assert {message.payload["task_total"] for message in ctx.outbox()} == {7}


async def test_three_replays_stay_at_one_instance(ctx, client):
    for index in range(3):
        response = await client.post(
            "/api/events",
            json=ctx.event(event_id=f"evt-2766-contract-signed-replay-{index:04d}"),
        )
        assert response.status_code in (200, 202)
    assert len(ctx.instances()) == 1
    assert len(ctx.tasks()) == 7
    assert len(ctx.outbox()) == 1


async def test_published_version_is_used_even_if_draft_exists(ctx, client):
    draft = ctx.template(version=2)
    assert draft.status == "draft"
    assert draft.business_days == 5

    response = await client.post("/api/events", json=ctx.event())
    instance = ctx.instances()[0]
    assert response.status_code == 202
    assert instance.template_version == 1
    assert instance.template_code == draft.code
    # 若误用草稿的 5 个工作日，截止日会落到下周一，而不是周三
    assert ctx.instances()[0].due_at.isoformat().startswith("2026-12-09")


def test_unique_constraints_are_declared():
    def names(model) -> set[str]:
        return {
            constraint.name
            for constraint in model.__table__.constraints
            if isinstance(constraint, UniqueConstraint) and constraint.name
        }

    assert "uq_sop_event_org_event" in names(SopEvent)
    assert "uq_sop_instance_org_source" in names(SopInstance)
    assert "uq_wecom_outbox_dedup" in names(WecomOutbox)
    assert "uq_sop_template_org_code_version" in names(SopTemplate)
