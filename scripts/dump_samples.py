"""生成 samples/sop_tasks_response.json：真实跑一遍派发，再把查询响应落盘。

用法：python scripts/dump_samples.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api import create_app  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import Base, build_session_factory, create_engine_from_url  # noqa: E402
from app.seed import seed  # noqa: E402

SAMPLE = ROOT / "samples" / "contract_signed_event.json"
TARGET = ROOT / "samples" / "sop_tasks_response.json"


def main() -> int:
    db_path = ROOT / "var" / "sample.db"
    if db_path.exists():
        db_path.unlink()
    database_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    engine = create_engine_from_url(database_url)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        seeded = seed(session)
    app = create_app(
        settings=Settings(database_url=database_url),
        engine=engine,
        session_factory=factory,
    )
    event = json.loads(SAMPLE.read_text(encoding="utf-8"))

    async def dump() -> int:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://sop.local") as client:
            posted = await client.post("/api/events", json=event)
            posted.raise_for_status()
            response = await client.get(
                "/api/sop/tasks", params={"company_id": seeded["company_id"]}
            )
            response.raise_for_status()
            TARGET.write_text(
                json.dumps(response.json(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            print(f"wrote {TARGET.relative_to(ROOT)} (HTTP {response.status_code})")
            return 0

    code = asyncio.run(dump())
    engine.dispose()
    db_path.unlink(missing_ok=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
