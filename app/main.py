"""uvicorn 入口：`uvicorn app.main:app --port 8000`。

启动时按需建表并写入演示种子（SOP_SEED_DEMO=0 可关闭）。
"""

from __future__ import annotations

import os

from app.api import create_app
from app.config import Settings
from app.db import build_session_factory, create_engine_from_url, create_schema
from app.seed import seed


def build_default_app():
    settings = Settings.from_env()
    engine = create_engine_from_url(settings.database_url, echo=settings.sql_echo)
    create_schema(engine)
    factory = build_session_factory(engine)
    if os.getenv("SOP_SEED_DEMO", "1") == "1":
        with factory() as session:
            seed(session)
    return create_app(settings=settings, engine=engine, session_factory=factory)


app = build_default_app()
