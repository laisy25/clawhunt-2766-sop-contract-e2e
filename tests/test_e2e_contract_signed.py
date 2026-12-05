"""验收主用例：contract.signed 投递 → 轮询 SOP 待办 → 幂等重投 → outbox 通知数。

对应本单验收 1/2/3 条；事件样例取自 samples/contract_signed_event.json（event_id 固定）。
"""

from __future__ import annotations

from datetime import datetime

from app.polling import poll_company_tasks
from app.seed import STEPS
from tests.conftest import DUE_WEDNESDAY, FIXED_EVENT_ID


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value)


async def test_sample_event_creates_one_instance_with_seven_tasks(ctx, client):
    response = await client.post("/api/events", json=ctx.event())
    assert response.status_code == 202, response.text
    accepted = response.json()
    assert accepted["accepted"] is True and accepted["handled"] is True
    assert accepted["created"] is True
    assert accepted["event_id"] == FIXED_EVENT_ID
    assert accepted["task_count"] == 7

    outcome = await poll_company_tasks(
        client, ctx.company_id, max_attempts=30, interval_seconds=1.0
    )
    body = outcome.body
    assert body["counts"] == {"instances": 1, "tasks": 7}
    assert len(body["instances"]) == 1
    assert len(body["tasks"]) == 7

    instance = body["instances"][0]
    assert instance["template_code"] == "NEW_MEMBER_ONBOARDING"
    assert instance["template_version"] == 1
    assert instance["status"] == "running"
    assert instance["task_total"] == 7
    assert instance["source_event_id"] == FIXED_EVENT_ID

    company = ctx.company()
    assert instance["assignee_id"] == str(company.member_manager_id)
    assert instance["assignee_name"] == "陈嘉禾（虚构）"
    assert body["member_manager"]["staff_id"] == str(ctx.manager_id)
    assert body["member_manager"]["wecom_userid"] == "wx_mm_1001"

    assert [task["seq"] for task in body["tasks"]] == [1, 2, 3, 4, 5, 6, 7]
    assert [task["title"] for task in body["tasks"]] == list(STEPS)
    assert {task["status"] for task in body["tasks"]} == {"pending"}
    assert {task["role_code"] for task in body["tasks"]} == {"member_manager"}
    assert {task["assignee_id"] for task in body["tasks"]} == {str(ctx.manager_id)}
    assert {task["assignee_name"] for task in body["tasks"]} == {"陈嘉禾（虚构）"}


async def test_due_at_is_next_wednesday_1600_for_friday_trigger(ctx, client):
    await client.post("/api/events", json=ctx.event())
    outcome = await poll_company_tasks(client, ctx.company_id)
    instance = outcome.body["instances"][0]

    trigger = _parse(instance["trigger_at"])
    due = _parse(instance["due_at"])
    assert trigger.weekday() == 4, "样例触发时刻必须是周五"
    assert trigger.strftime("%Y-%m-%d %H:%M") == "2026-12-04 16:00"
    assert due.weekday() == 2, "3 个工作日后的截止时刻必须是周三"
    assert due.strftime("%Y-%m-%d %H:%M") == "2026-12-09 16:00"
    assert instance["due_at"] == DUE_WEDNESDAY
    assert {task["due_at"] for task in outcome.body["tasks"]} == {DUE_WEDNESDAY}


async def test_manager_receives_exactly_one_wecom_outbox_message(ctx, client):
    await client.post("/api/events", json=ctx.event())
    outcome = await poll_company_tasks(client, ctx.company_id)
    instance_id = outcome.body["instances"][0]["instance_id"]

    outbox = ctx.outbox()
    assert len(outbox) == 1
    message = outbox[0]
    assert message.message_type == "sop_todo_digest"
    assert str(message.instance_id) == instance_id
    assert str(message.recipient_staff_id) == str(ctx.manager_id)
    assert message.recipient_userid == "wx_mm_1001"
    assert message.status == "pending"
    assert message.attempts == 0
    assert message.dedup_key == f"sop_instance:{instance_id}:wecom_digest"

    payload = message.payload
    assert payload["task_total"] == 7
    assert len(payload["tasks"]) == 7
    assert [task["seq"] for task in payload["tasks"]] == [1, 2, 3, 4, 5, 6, 7]
    assert payload["due_at"] == DUE_WEDNESDAY
    assert payload["assignee"]["staff_id"] == str(ctx.manager_id)
    assert payload["deep_link"] == f"/workbench/sop/instances/{instance_id}"

    api = await client.get("/api/wecom/outbox", params={"recipient_userid": "wx_mm_1001"})
    assert api.status_code == 200
    assert api.json()["count"] == 1


async def test_replay_same_event_id_keeps_single_instance_and_single_notification(ctx, client):
    first = await client.post("/api/events", json=ctx.event())
    assert first.status_code == 202
    instance_id = first.json()["instance_id"]

    second = await client.post("/api/events", json=ctx.event())
    assert second.status_code == 200, second.text
    replayed = second.json()
    assert replayed["created"] is False
    assert replayed["reason"] == "event_id_replay"
    assert replayed["instance_id"] == instance_id
    assert replayed["task_count"] == 7

    outcome = await poll_company_tasks(client, ctx.company_id)
    assert outcome.body["counts"] == {"instances": 1, "tasks": 7}
    assert len(ctx.instances()) == 1
    assert len(ctx.tasks()) == 7
    assert len(ctx.outbox()) == 1
    assert len(ctx.events()) == 1
    assert ctx.events()[0].status == "dispatched"
    assert str(ctx.events()[0].instance_id) == instance_id


async def test_repeated_polling_does_not_create_extra_instances(ctx, client):
    await client.post("/api/events", json=ctx.event())
    for _ in range(3):
        outcome = await poll_company_tasks(client, ctx.company_id)
        assert outcome.body["counts"] == {"instances": 1, "tasks": 7}
    assert len(ctx.instances()) == 1
    assert len(ctx.tasks()) == 7
    assert len(ctx.outbox()) == 1


async def test_polling_returns_on_first_attempt_and_keeps_30x1s_budget(ctx, client):
    settings = ctx.settings
    assert settings.poll_max_attempts == 30
    assert settings.poll_interval_seconds == 1.0

    meta = await client.get("/api/meta")
    assert meta.status_code == 200
    assert meta.json()["poll_budget"] == {"max_attempts": 30, "interval_seconds": 1.0}

    await client.post("/api/events", json=ctx.event())
    outcome = await poll_company_tasks(
        client, ctx.company_id, max_attempts=30, interval_seconds=1.0
    )
    assert outcome.attempts == 1
    assert outcome.elapsed_seconds < 1.0, "待办已就绪时不应再空等 1 秒"
