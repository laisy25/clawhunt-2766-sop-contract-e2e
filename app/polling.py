"""轮询封装：GET /api/sop/tasks?company_id= 最多 30 次、间隔 1 秒（值可配）。

测试与手工联调共用同一实现，避免「用例里一套、脚本里另一套」。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import httpx


class PollTimeout(RuntimeError):
    def __init__(self, company_id: str, attempts: int, interval_seconds: float):
        super().__init__(
            f"SOP tasks for company {company_id} not ready after {attempts} attempts "
            f"({interval_seconds}s interval)"
        )
        self.company_id = company_id
        self.attempts = attempts
        self.interval_seconds = interval_seconds


@dataclass(frozen=True)
class PollOutcome:
    body: dict
    attempts: int
    elapsed_seconds: float


async def poll_company_tasks(
    client: httpx.AsyncClient,
    company_id,
    *,
    max_attempts: int = 30,
    interval_seconds: float = 1.0,
    min_tasks: int = 1,
) -> PollOutcome:
    """按「先查后等」的节奏轮询：条件满足立即返回，不空等满 30 秒。"""

    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    started = time.perf_counter()
    company = str(company_id)
    last_body: dict = {}
    for attempt in range(1, max_attempts + 1):
        response = await client.get("/api/sop/tasks", params={"company_id": company})
        response.raise_for_status()
        last_body = response.json()
        if len(last_body.get("tasks", [])) >= min_tasks:
            return PollOutcome(
                body=last_body,
                attempts=attempt,
                elapsed_seconds=time.perf_counter() - started,
            )
        if attempt < max_attempts:
            await asyncio.sleep(interval_seconds)
    raise PollTimeout(company, max_attempts, interval_seconds)


def poll_company_tasks_sync(
    client: httpx.Client,
    company_id,
    *,
    max_attempts: int = 30,
    interval_seconds: float = 1.0,
    min_tasks: int = 1,
) -> PollOutcome:
    """同步版本：给 run_e2e / pg_live_check 等脚本使用。"""

    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    started = time.perf_counter()
    company = str(company_id)
    for attempt in range(1, max_attempts + 1):
        response = client.get("/api/sop/tasks", params={"company_id": company})
        response.raise_for_status()
        body = response.json()
        if len(body.get("tasks", [])) >= min_tasks:
            return PollOutcome(
                body=body, attempts=attempt, elapsed_seconds=time.perf_counter() - started
            )
        if attempt < max_attempts:
            time.sleep(interval_seconds)
    raise PollTimeout(company, max_attempts, interval_seconds)
