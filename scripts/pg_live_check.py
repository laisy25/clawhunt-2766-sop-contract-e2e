"""在真实 PostgreSQL 16.9 上复跑：迁移、jsonb/uuid/timestamptz、并发重投、唯一键。

前置：本机 PostgreSQL 16.9 已启动，且存在空库（默认 sop_e2e）。
脚本会 DROP SCHEMA public CASCADE 后从零执行 `alembic upgrade head`，再跑并发用例。

用法：
    python scripts/pg_live_check.py
    python scripts/pg_live_check.py --dsn postgresql+psycopg://postgres@127.0.0.1:5417/sop_e2e
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import uvicorn
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api import create_app  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import build_session_factory, create_engine_from_url, new_id  # noqa: E402
from app.models import SopEvent  # noqa: E402
from app.seed import seed  # noqa: E402

SAMPLE = ROOT / "samples" / "contract_signed_event.json"
EVIDENCE = ROOT / "evidence" / "pg-live.txt"
DEFAULT_DSN = "postgresql+psycopg://postgres@127.0.0.1:5417/sop_e2e"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_until_started(server: uvicorn.Server, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if server.started:
            return
        time.sleep(0.05)
    raise RuntimeError("uvicorn did not start in time")


def reset_schema(dsn: str) -> None:
    engine = create_engine_from_url(dsn)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()


def upgrade_head(dsn: str) -> None:
    os.environ["DATABASE_URL"] = dsn
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", dsn)
    command.upgrade(config, "head")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", default=os.getenv("PG_DSN", DEFAULT_DSN))
    args = parser.parse_args()
    dsn = args.dsn

    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    lines: list[str] = []
    checks: list[tuple[str, bool, str]] = []

    def record(text: str = "") -> None:
        print(text)
        lines.append(text)

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append((name, ok, detail))
        record(f"  [{'PASS' if ok else 'FAIL'}] {name} — {detail}")

    record(
        "真实 PostgreSQL 16.9 复跑（证据：evidence/pg-live.txt）"
        f"\n时间：{dt.datetime.now().astimezone().isoformat(timespec='seconds')}"
        f"\nPython：{sys.version.split()[0]}　DSN：{dsn}"
    )

    server: uvicorn.Server | None = None
    thread: threading.Thread | None = None
    engine = create_engine_from_url(dsn)
    try:
        version = engine.connect().execute(text("select version()")).scalar_one()
        record(f"\n① 连接与迁移\n   {version.split(',')[0]}")
        reset_schema(dsn)
        upgrade_head(dsn)

        with engine.connect() as conn:
            revision = conn.execute(text("select version_num from alembic_version")).scalar_one()
            payload_type = conn.execute(
                text(
                    "select data_type from information_schema.columns "
                    "where table_name='sop_event' and column_name='payload'"
                )
            ).scalar_one()
            created_type = conn.execute(
                text(
                    "select data_type from information_schema.columns "
                    "where table_name='sop_instance' and column_name='created_at'"
                )
            ).scalar_one()
            id_type = conn.execute(
                text(
                    "select data_type from information_schema.columns "
                    "where table_name='sop_instance' and column_name='id'"
                )
            ).scalar_one()
            constraints = set(
                conn.execute(
                    text(
                        "select constraint_name from information_schema.table_constraints "
                        "where table_schema='public'"
                    )
                ).scalars()
            )
            table_count = conn.execute(
                text(
                    "select count(*) from information_schema.tables "
                    "where table_schema='public' and table_name <> 'alembic_version'"
                )
            ).scalar_one()
        record(
            f"   alembic upgrade head → {revision}；业务表 {table_count} 张"
            f"；payload={payload_type}；created_at={created_type}；id={id_type}"
        )
        check("迁移在真库执行", revision == "3a7d5add212e", revision)
        check("业务表 9 张", table_count == 9, str(table_count))
        check("payload 落 jsonb", payload_type == "jsonb", payload_type)
        check("时间列为 timestamptz", created_type == "timestamp with time zone", created_type)
        check("主键列为 uuid", id_type == "uuid", id_type)
        check(
            "三层唯一键存在",
            {
                "uq_sop_event_org_event",
                "uq_sop_instance_org_source",
                "uq_wecom_outbox_dedup",
            }
            <= constraints,
            "、".join(sorted({"uq_sop_event_org_event", "uq_sop_instance_org_source", "uq_wecom_outbox_dedup"} & constraints)),
        )

        factory = build_session_factory(engine)
        with factory() as session:
            seeded = seed(session)
        company_id = seeded["company_id"]
        manager_id = seeded["member_manager_id"]
        record(
            f"\n② 种子数据：企业 {company_id}　会员经理 {manager_id}"
            f"　SOP {seeded['template_code']} v{seeded['template_version']}"
            f"（{seeded['step_count']} 步 / {seeded['business_days']} 个工作日）"
        )

        settings = Settings(database_url=dsn, timezone="Asia/Shanghai")
        app = create_app(settings=settings, engine=engine, session_factory=factory)
        port = free_port()
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        )
        thread = threading.Thread(target=server.run, name="uvicorn-pg", daemon=True)
        thread.start()
        wait_until_started(server)
        base_url = f"http://127.0.0.1:{port}"

        sample = json.loads(SAMPLE.read_text(encoding="utf-8"))
        same_contract = json.loads(SAMPLE.read_text(encoding="utf-8"))
        same_contract["event_id"] = "evt-2766-contract-signed-concurrent-0002"

        def post(document: dict) -> tuple[int, dict]:
            with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as client:
                response = client.post("/api/events", json=document)
                return response.status_code, response.json()

        record("\n③ 并发重投：2 个同 event_id + 2 个同合同不同 event_id（4 线程同时打）")
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(post, sample) for _ in range(2)]
            futures += [pool.submit(post, same_contract) for _ in range(2)]
            results = [future.result() for future in futures]
        for index, (status, body) in enumerate(results, start=1):
            record(
                f"   请求 {index}: HTTP {status}　created={body.get('created')}"
                f"　reason={body.get('reason')}　instance={body.get('instance_id')}"
            )
        check("并发请求无 5xx", all(status < 500 for status, _ in results), str([s for s, _ in results]))
        check(
            "并发下只创建一个实例",
            len({body.get("instance_id") for _, body in results if body.get("instance_id")}) == 1,
            str({body.get("instance_id") for _, body in results}),
        )

        with engine.connect() as conn:
            instance_count = conn.execute(text("select count(*) from sop_instance")).scalar_one()
            task_count = conn.execute(text("select count(*) from sop_task")).scalar_one()
            outbox_count = conn.execute(text("select count(*) from wecom_outbox")).scalar_one()
            event_count = conn.execute(text("select count(*) from sop_event")).scalar_one()
            due_tasks = conn.execute(
                text(
                    "select count(*) from sop_task "
                    "where due_at = timestamptz '2026-12-09 16:00:00+08:00'"
                )
            ).scalar_one()
            assignee = conn.execute(
                text("select distinct assignee_id::text from sop_task")
            ).scalars().all()
            contract_no = conn.execute(
                text("select payload->>'contract_no' from sop_event where status='dispatched'")
            ).scalar_one()
            jsonb_type = conn.execute(text("select pg_typeof(payload)::text from sop_event limit 1")).scalar_one()

        record(
            f"\n   库内实际：实例 {instance_count}、待办 {task_count}、outbox {outbox_count}、"
            f"事件 {event_count}；截止为周三 16:00 的待办 {due_tasks} 条"
        )
        check("实例数 1", instance_count == 1, str(instance_count))
        check("待办数 7", task_count == 7, str(task_count))
        check("outbox 通知数 1", outbox_count == 1, str(outbox_count))
        check("事件审计 2 条（1 dispatched + 1 deduplicated）", event_count == 2, str(event_count))
        check("7 条待办截止均为 2026-12-09 16:00+08", due_tasks == 7, str(due_tasks))
        check("待办负责人唯一且为会员经理", assignee == [manager_id], str(assignee))
        check("jsonb 取值可用", contract_no == "HT-2026-1204-0001", str(contract_no))
        check("payload 列类型 jsonb", jsonb_type == "jsonb", jsonb_type)

        with factory() as session:
            original = session.execute(select(SopEvent).limit(1)).scalar_one()
            duplicate = SopEvent(
                id=new_id(),
                org_id=original.org_id,
                site_id=original.site_id,
                created_by="qa.e2e",
                event_id=original.event_id,
                event_type="contract.signed",
                occurred_at=dt.datetime.now(dt.timezone.utc),
                payload={"duplicate": True},
                payload_checksum="0" * 64,
                status="received",
                received_at=dt.datetime.now(dt.timezone.utc),
            )
            session.add(duplicate)
            try:
                session.commit()
                inserted = True
            except IntegrityError:
                session.rollback()
                inserted = False
        check("数据库唯一键拦得住重复 event_id", inserted is False, "IntegrityError" if not inserted else "插入成功")

        with engine.connect() as conn:
            null_due = conn.execute(text("select count(*) from sop_task where due_at is null")).scalar_one()
            outbox_payload_type = conn.execute(
                text("select pg_typeof(payload)::text from wecom_outbox limit 1")
            ).scalar_one()
        check("待办截止时间均已落库", null_due == 0, str(null_due))
        check("outbox 载荷为 jsonb", outbox_payload_type == "jsonb", outbox_payload_type)
    except Exception as exc:
        record(f"\n执行异常：{type(exc).__name__}: {exc}")
        checks.append(("执行未抛异常", False, str(exc)))
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=10)
        engine.dispose()
        record("\nPG 实例与 uvicorn 均已停止（不删除客户数据库）")

    failed = [name for name, ok, _ in checks if not ok]
    record(
        f"\n结果：{len(checks) - len(failed)}/{len(checks)} 项通过"
        + ("" if not failed else "，未通过：" + "、".join(failed))
    )
    EVIDENCE.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"\n报告已写入 {EVIDENCE.relative_to(ROOT)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
