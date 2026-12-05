"""写入演示种子：用于手工联调 / 起 uvicorn 之前。

用法：
    set DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5417/sop_e2e
    python scripts/seed_demo.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.db import build_session_factory, create_engine_from_url, create_schema  # noqa: E402
from app.seed import seed  # noqa: E402


def main() -> int:
    settings = Settings.from_env()
    engine = create_engine_from_url(settings.database_url)
    create_schema(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        ids = seed(session)
    print(json.dumps({"database_url": settings.database_url, **ids}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
