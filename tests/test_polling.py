"""轮询契约：30 次 / 1 秒预算、就绪即返回、超时抛出、HTTP 错误透传。"""

from __future__ import annotations

import time
import uuid

import httpx
import pytest

from app.polling import (
    PollTimeout,
    poll_company_tasks,
    poll_company_tasks_sync,
)
from tests.conftest import DUE_WEDNESDAY


def _tasks_body(company_id, count: int) -> dict:
    tasks = [
        {"task_id": str(uuid.uuid4()), "seq": index, "title": f"待办 {index}"}
        for index in range(1, count + 1)
    ]
    return {
        "company_id": str(company_id),
        "instances": [{"instance_id": str(uuid.uuid4())}],
        "tasks": tasks,
        "counts": {"instances": 1, "tasks": count},
    }


async def test_poll_returns_on_first_attempt_when_ready(ctx, client):
    await client.post("/api/events", json=ctx.event())
    outcome = await poll_company_tasks(
        client, ctx.company_id, max_attempts=30, interval_seconds=1.0
    )
    assert outcome.attempts == 1
    assert outcome.body["counts"]["tasks"] == 7


async def test_poll_retries_until_tasks_appear(ctx):
    company_id = str(ctx.company_id)
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(
                200,
                json={
                    "company_id": company_id,
                    "instances": [],
                    "tasks": [],
                    "counts": {"instances": 0, "tasks": 0},
                },
            )
        return httpx.Response(200, json=_tasks_body(company_id, 7))

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://sop.local"
    ) as fake:
        outcome = await poll_company_tasks(
            fake, company_id, max_attempts=30, interval_seconds=0.01
        )
    assert outcome.attempts == 3
    assert len(calls) == 3
    assert outcome.body["counts"]["tasks"] == 7


async def test_poll_raises_after_budget_is_exhausted(ctx):
    company_id = str(ctx.company_id)
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            200,
            json={
                "company_id": company_id,
                "instances": [],
                "tasks": [],
                "counts": {"instances": 0, "tasks": 0},
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://sop.local"
    ) as fake:
        started = time.perf_counter()
        with pytest.raises(PollTimeout) as excinfo:
            await poll_company_tasks(fake, company_id, max_attempts=3, interval_seconds=0.02)
        elapsed = time.perf_counter() - started

    assert excinfo.value.attempts == 3
    assert len(calls) == 3
    # 3 次查询之间只有 2 个间隔，最后一次查询后不再空等
    assert 0.04 <= elapsed < 0.2


async def test_poll_propagates_http_errors(ctx):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://sop.local"
    ) as fake:
        with pytest.raises(httpx.HTTPStatusError):
            await poll_company_tasks(fake, ctx.company_id, max_attempts=3, interval_seconds=0.01)


def test_sync_poller_matches_async_behaviour(ctx):
    company_id = str(ctx.company_id)
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 2:
            return httpx.Response(
                200,
                json={
                    "company_id": company_id,
                    "instances": [],
                    "tasks": [],
                    "counts": {"instances": 0, "tasks": 0},
                },
            )
        return httpx.Response(200, json=_tasks_body(company_id, 7))

    with httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://sop.local"
    ) as fake:
        outcome = poll_company_tasks_sync(
            fake, company_id, max_attempts=30, interval_seconds=0.01
        )
    assert outcome.attempts == 2
    assert outcome.body["counts"]["tasks"] == 7


async def test_tasks_endpoint_rejects_unknown_company(ctx, client):
    response = await client.get(
        "/api/sop/tasks", params={"company_id": str(uuid.uuid4())}
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "company_not_found"


async def test_tasks_endpoint_returns_empty_payload_before_dispatch(ctx, client):
    response = await client.get("/api/sop/tasks", params={"company_id": str(ctx.company_id)})
    assert response.status_code == 200
    body = response.json()
    assert body["counts"] == {"instances": 0, "tasks": 0}
    assert body["instances"] == [] and body["tasks"] == []
    assert body["company_name"] == "星桥科技（虚构）"


async def test_tasks_response_uses_local_offsets(ctx, client):
    await client.post("/api/events", json=ctx.event())
    body = (await client.get("/api/sop/tasks", params={"company_id": str(ctx.company_id)})).json()
    for instance in body["instances"]:
        assert instance["trigger_at"].endswith("+08:00")
        assert instance["due_at"].endswith("+08:00")
        assert instance["due_at"] == DUE_WEDNESDAY
    for task in body["tasks"]:
        assert task["due_at"].endswith("+08:00")
        assert task["due_at"] == DUE_WEDNESDAY


async def test_instances_endpoint_returns_same_instance(ctx, client):
    await client.post("/api/events", json=ctx.event())
    body = (await client.get("/api/sop/instances", params={"company_id": str(ctx.company_id)})).json()
    assert body["counts"] == {"instances": 1}
    assert len(body["instances"]) == 1
    assert body["instances"][0]["task_total"] == 7
