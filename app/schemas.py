"""事件入口的请求模型：信封 + contract.signed 专有段。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ContractSignedPayload(BaseModel):
    """contract.signed 的业务段：金额只收整数分，避免浮点误差。"""

    model_config = ConfigDict(extra="forbid")

    contract_id: uuid.UUID
    company_id: uuid.UUID
    contract_no: str | None = Field(default=None, max_length=64)
    amount_cents: int = Field(ge=0)
    signed_at: datetime | None = None
    member_manager_id: uuid.UUID | None = None
    source: str | None = Field(default=None, max_length=32)

    @field_validator("amount_cents", mode="before")
    @classmethod
    def _reject_float_money(cls, value: Any) -> Any:
        if isinstance(value, float):
            raise ValueError("amount_cents must be an integer number of cents")
        return value


class EventEnvelope(BaseModel):
    """事件信封：event_id 是幂等键，由生产方生成并在重投时保持不变。"""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    event_type: str = Field(min_length=3, max_length=64)
    occurred_at: datetime
    payload: dict[str, Any]
    org_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    producer: str | None = Field(default=None, max_length=64)

    @field_validator("event_type")
    @classmethod
    def _known_event_types(cls, value: str) -> str:
        # 未订阅的事件类型不落库，由接口层直接 202 忽略；这里只拦明显非法的命名。
        if not value.replace(".", "").replace("_", "").replace("-", "").isalnum():
            raise ValueError("event_type must be dot-separated words")
        return value


class EventAccepted(BaseModel):
    accepted: bool = True
    handled: bool
    event_id: str
    instance_id: uuid.UUID | None = None
    created: bool = False
    reason: str | None = None
    task_count: int = 0
    due_at: datetime | None = None
