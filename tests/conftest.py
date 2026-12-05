"""测试夹具：每个用例一份独立 SQLite 库、独立 app、独立 httpx 客户端。"""

from __future__ import annotations

import copy
import json
import sys
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select, func
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api import create_app  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import Base, build_session_factory, create_engine_from_url  # noqa: E402
from app.models import Company, SopEvent, SopInstance, SopTask, SopTemplate, WecomOutbox  # noqa: E402
from app.seed import (  # noqa: E402
    DEMO_COMPANY_ID,
    DEMO_CONTRACT_ID,
    DEMO_MANAGER_ID,
    DEMO_ORG_ID,
    DEMO_SITE_ID,
    DEMO_TEMPLATE_ID,
    seed,
)

SAMPLE_PATH = ROOT / "samples" / "contract_signed_event.json"
FIXED_EVENT_ID = "evt-2766-contract-signed-0001"
DUE_WEDNESDAY = "2026-12-09T16:00:00+08:00"


def load_sample_event() -> dict:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


def make_event(**overrides) -> dict:
    """基于样例事件做深合并，避免每条用例重复抄 12 个字段。"""

    document = load_sample_event()
    for key, value in overrides.items():
        if key == "payload":
            merged = copy.deepcopy(document["payload"])
            merged.update(value or {})
            document["payload"] = merged
        else:
            document[key] = value
    return document


@dataclass
class Ctx:
    app: object
    session_factory: object
    settings: Settings
    db_path: Path
    ids: dict = field(default_factory=dict)

    org_id: uuid.UUID = DEMO_ORG_ID
    site_id: uuid.UUID = DEMO_SITE_ID
    company_id: uuid.UUID = DEMO_COMPANY_ID
    manager_id: uuid.UUID = DEMO_MANAGER_ID
    template_id: uuid.UUID = DEMO_TEMPLATE_ID
    contract_id: uuid.UUID = DEMO_CONTRACT_ID

    def event(self, **overrides) -> dict:
        return make_event(**overrides)

    @contextmanager
    def db(self):
        session: Session = self.session_factory()
        try:
            yield session
        finally:
            session.close()

    def count(self, model: type) -> int:
        with self.db() as session:
            return int(session.execute(select(func.count()).select_from(model)).scalar_one())

    def instances(self) -> list[SopInstance]:
        with self.db() as session:
            return list(session.execute(select(SopInstance)).scalars().all())

    def tasks(self) -> list[SopTask]:
        with self.db() as session:
            return list(
                session.execute(select(SopTask).order_by(SopTask.seq)).scalars().all()
            )

    def outbox(self) -> list[WecomOutbox]:
        with self.db() as session:
            return list(session.execute(select(WecomOutbox)).scalars().all())

    def events(self) -> list[SopEvent]:
        with self.db() as session:
            return list(session.execute(select(SopEvent)).scalars().all())

    def template(self, version: int = 1) -> SopTemplate:
        with self.db() as session:
            return session.execute(
                select(SopTemplate).where(
                    SopTemplate.org_id == self.org_id,
                    SopTemplate.code == "NEW_MEMBER_ONBOARDING",
                    SopTemplate.version == version,
                )
            ).scalar_one()

    def company(self) -> Company:
        with self.db() as session:
            return session.get(Company, self.company_id)


@pytest.fixture()
def ctx(tmp_path):
    db_path = tmp_path / "sop-e2e.db"
    database_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    engine = create_engine_from_url(database_url)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)
    settings = Settings(
        database_url=database_url,
        timezone="Asia/Shanghai",
        org_id=str(DEMO_ORG_ID),
        site_id=str(DEMO_SITE_ID),
        actor="qa.e2e",
        poll_max_attempts=30,
        poll_interval_seconds=1.0,
    )
    app = create_app(settings=settings, engine=engine, session_factory=factory)
    with factory() as session:
        ids = seed(session)
    return Ctx(app=app, session_factory=factory, settings=settings, db_path=db_path, ids=ids)


@pytest.fixture()
async def client(ctx):
    transport = httpx.ASGITransport(app=ctx.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://sop.local") as http:
        yield http
