"""文档契约自检：README / 样例 JSON 必须与实现的字段、路径、命令一致。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from app.schemas import ContractSignedPayload, EventEnvelope

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
DOC = (ROOT / "docs" / "sop-engine-contract.md").read_text(encoding="utf-8")
SAMPLE = json.loads((ROOT / "samples" / "contract_signed_event.json").read_text(encoding="utf-8"))
RESPONSE = json.loads((ROOT / "samples" / "sop_tasks_response.json").read_text(encoding="utf-8"))


def test_readme_documents_every_endpoint():
    for path in (
        "POST /api/events",
        "GET /api/sop/tasks?company_id=",
        "GET /api/wecom/outbox",
        "GET /api/events/{event_id}",
        "GET /api/sop/templates/{code}",
    ):
        assert path in README, path


def test_readme_documents_every_event_field():
    for field in EventEnvelope.model_fields:
        assert f"`{field}`" in README, field
    for field in ContractSignedPayload.model_fields:
        assert f"`payload.{field}`" in README, field


def test_sample_event_matches_envelope_schema():
    envelope = EventEnvelope.model_validate(SAMPLE)
    assert envelope.event_type == "contract.signed"
    assert envelope.event_id == "evt-2766-contract-signed-0001"
    assert envelope.occurred_at.weekday() == 4
    assert envelope.occurred_at.strftime("%Y-%m-%d %H:%M") == "2026-12-04 16:00"
    payload = ContractSignedPayload.model_validate(envelope.payload)
    assert isinstance(payload.amount_cents, int) and payload.amount_cents == 1280000
    assert payload.contract_id is not None and payload.company_id is not None


def test_sample_response_has_seven_tasks_and_wednesday_due():
    assert RESPONSE["counts"] == {"instances": 1, "tasks": 7}
    assert len(RESPONSE["tasks"]) == 7
    assert [task["seq"] for task in RESPONSE["tasks"]] == [1, 2, 3, 4, 5, 6, 7]
    assert {task["due_at"] for task in RESPONSE["tasks"]} == {"2026-12-09T16:00:00+08:00"}
    assert RESPONSE["instances"][0]["task_total"] == 7
    assert datetime.fromisoformat(RESPONSE["instances"][0]["due_at"]).weekday() == 2


def test_readme_has_reproducible_commands_and_evidence_pointer():
    for command in (
        "python -m pytest",
        "python scripts/refresh_evidence.py",
        "python scripts/run_e2e.py",
        "python scripts/pg_live_check.py",
    ):
        assert command in README, command
    for evidence in ("evidence/tests.txt", "evidence/e2e-run.txt", "evidence/pg-live.txt"):
        assert evidence in README, evidence


def test_readme_states_dedup_and_poll_budget():
    assert "event_id_replay" in README
    assert "business_key_exists" in README
    assert "30 次" in README
    assert "1 秒" in README
    assert "2026-12-09" in README
