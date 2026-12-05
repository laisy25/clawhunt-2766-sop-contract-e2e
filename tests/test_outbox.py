"""企业微信桩 outbox：一个实例一条聚合通知，去重键唯一，可按接收人/企业/状态查询。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import WecomOutbox


async def test_single_digest_message_after_dispatch(ctx, client):
    posted = await client.post("/api/events", json=ctx.event())
    instance_id = posted.json()["instance_id"]

    response = await client.get("/api/wecom/outbox")
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    message = body["messages"][0]
    assert message["instance_id"] == instance_id
    assert message["message_type"] == "sop_todo_digest"
    assert message["status"] == "pending"
    assert message["attempts"] == 0
    assert message["recipient_userid"] == "wx_mm_1001"
    assert message["dedup_key"] == f"sop_instance:{instance_id}:wecom_digest"
    assert message["payload"]["task_total"] == 7
    assert message["payload"]["title"] == "新会员入会待办（7 项）"


async def test_payload_task_ids_match_persisted_tasks(ctx, client):
    await client.post("/api/events", json=ctx.event())
    message = ctx.outbox()[0]
    task_ids_db = {str(task.id) for task in ctx.tasks()}
    task_ids_payload = {task["task_id"] for task in message.payload["tasks"]}
    assert task_ids_payload == task_ids_db
    assert message.payload["instance_id"] == str(message.instance_id)


async def test_no_per_task_notifications(ctx, client):
    await client.post("/api/events", json=ctx.event())
    outbox = ctx.outbox()
    assert len(outbox) == 1
    assert len(outbox[0].payload["tasks"]) == 7
    assert all(message.message_type == "sop_todo_digest" for message in outbox)


async def test_dedup_key_is_unique_in_database(ctx, client):
    await client.post("/api/events", json=ctx.event())
    message = ctx.outbox()[0]
    with ctx.db() as session:
        duplicate = WecomOutbox(
            org_id=message.org_id,
            site_id=message.site_id,
            created_by="qa.e2e",
            instance_id=message.instance_id,
            recipient_userid="wx_mm_1001",
            recipient_staff_id=message.recipient_staff_id,
            message_type="sop_todo_digest",
            dedup_key=message.dedup_key,
            payload={"duplicate": True},
            status="pending",
        )
        session.add(duplicate)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
    assert len(ctx.outbox()) == 1


async def test_outbox_filters(ctx, client):
    await client.post("/api/events", json=ctx.event())
    by_recipient = await client.get(
        "/api/wecom/outbox", params={"recipient_userid": "wx_mm_1001"}
    )
    by_unknown_recipient = await client.get(
        "/api/wecom/outbox", params={"recipient_userid": "wx_not_exists"}
    )
    by_company = await client.get(
        "/api/wecom/outbox", params={"company_id": str(ctx.company_id)}
    )
    by_other_company = await client.get(
        "/api/wecom/outbox", params={"company_id": str(uuid.uuid4())}
    )
    by_status = await client.get("/api/wecom/outbox", params={"status": "pending"})
    by_sent = await client.get("/api/wecom/outbox", params={"status": "sent"})

    assert by_recipient.json()["count"] == 1
    assert by_unknown_recipient.json()["count"] == 0
    assert by_company.json()["count"] == 1
    assert by_other_company.json()["count"] == 0
    assert by_status.json()["count"] == 1
    assert by_sent.json()["count"] == 0


async def test_outbox_message_is_not_resent_on_replay(ctx, client):
    await client.post("/api/events", json=ctx.event())
    await client.post("/api/events", json=ctx.event())
    body = (await client.get("/api/wecom/outbox")).json()
    assert body["count"] == 1


async def test_outbox_payload_is_json_serialisable(ctx, client):
    await client.post("/api/events", json=ctx.event())
    message = ctx.outbox()[0]
    assert isinstance(message.payload["task_total"], int)
    assert isinstance(message.payload["tasks"], list)
    assert message.sent_at is None
    assert message.last_error is None
