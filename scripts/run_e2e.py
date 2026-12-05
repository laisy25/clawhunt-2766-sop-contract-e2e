"""真实 uvicorn + 真实 HTTP 的端到端演示（证据：evidence/e2e-run.txt）。

流程与用例一致：投递样例事件 → 最多 30 次 / 间隔 1 秒轮询 → 重复投递 → 查 outbox。

用法：
    python scripts/run_e2e.py            # 自动选空闲端口
    python scripts/run_e2e.py --port 8766
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api import create_app  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import build_session_factory, create_engine_from_url, create_schema  # noqa: E402
from app.polling import poll_company_tasks_sync  # noqa: E402
from app.seed import seed  # noqa: E402

SAMPLE = ROOT / "samples" / "contract_signed_event.json"
EVIDENCE = ROOT / "evidence" / "e2e-run.txt"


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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0, help="0 = 自动选择空闲端口")
    args = parser.parse_args()

    db_path = ROOT / "var" / "e2e-run.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    database_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    settings = Settings(
        database_url=database_url,
        timezone="Asia/Shanghai",
        poll_max_attempts=30,
        poll_interval_seconds=1.0,
    )
    engine = create_engine_from_url(database_url)
    create_schema(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        seeded = seed(session)
    app = create_app(settings=settings, engine=engine, session_factory=factory)

    port = args.port or free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="uvicorn-e2e", daemon=True)
    thread.start()

    lines: list[str] = []
    checks: list[tuple[str, bool, str]] = []

    def record(text: str = "") -> None:
        print(text)
        lines.append(text)

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append((name, ok, detail))
        record(f"  [{'PASS' if ok else 'FAIL'}] {name} — {detail}")

    record(
        "SOP 事件派发端到端演示（真实 uvicorn + httpx）"
        f"\n时间：{dt.datetime.now().astimezone().isoformat(timespec='seconds')}"
        f"\nPython：{sys.version.split()[0]}　数据库：SQLite 文件（同一套 ORM 元数据）"
        f"\n监听：http://127.0.0.1:{port}"
    )
    record()

    try:
        wait_until_started(server)
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}", timeout=10.0, trust_env=False
        ) as client:
            health = client.get("/healthz")
            check("健康检查", health.status_code == 200, health.json()["status"])

            meta = client.get("/api/meta").json()
            record(
                "\n配置：事件类型={}　模板={}　时区={}　轮询预算={} 次 / {} 秒".format(
                    ",".join(meta["supported_event_types"]),
                    meta["template_code"],
                    meta["timezone"],
                    meta["poll_budget"]["max_attempts"],
                    meta["poll_budget"]["interval_seconds"],
                )
            )

            event = json.loads(SAMPLE.read_text(encoding="utf-8"))
            record(
                "\n① 投递事件 contract.signed（event_id={}，occurred_at={}）".format(
                    event["event_id"], event["occurred_at"]
                )
            )
            started = time.perf_counter()
            posted = client.post("/api/events", json=event)
            elapsed_ms = (time.perf_counter() - started) * 1000
            body = posted.json()
            record(
                f"   HTTP {posted.status_code}　{elapsed_ms:.0f} ms　created={body.get('created')}"
                f"　task_count={body.get('task_count')}　due_at={body.get('due_at')}"
            )
            check(
                "事件入口受理并派发",
                posted.status_code == 202 and body.get("task_count") == 7,
                f"HTTP {posted.status_code}, task_count={body.get('task_count')}",
            )

            record("\n② 轮询 GET /api/sop/tasks?company_id=（最多 30 次、间隔 1 秒）")
            outcome = poll_company_tasks_sync(
                client, seeded["company_id"], max_attempts=30, interval_seconds=1.0
            )
            record(
                f"   第 {outcome.attempts} 次命中，耗时 {outcome.elapsed_seconds:.3f} 秒"
                f"　实例 {outcome.body['counts']['instances']} 个 / 待办 {outcome.body['counts']['tasks']} 条"
            )
            instance = outcome.body["instances"][0]
            record(
                "   实例 {}　负责人 {}（{}）　触发 {} → 截止 {}".format(
                    instance["instance_id"],
                    instance["assignee_name"],
                    instance["assignee_id"],
                    instance["trigger_at"],
                    instance["due_at"],
                )
            )
            check(
                "实例数 1、待办数 7",
                outcome.body["counts"] == {"instances": 1, "tasks": 7},
                str(outcome.body["counts"]),
            )
            check(
                "负责人为该企业的会员经理",
                instance["assignee_id"] == seeded["member_manager_id"]
                and all(task["assignee_id"] == seeded["member_manager_id"] for task in outcome.body["tasks"]),
                instance["assignee_name"],
            )
            check(
                "周五 16:00 触发的截止时间为下周三 16:00",
                instance["due_at"] == "2026-12-09T16:00:00+08:00",
                instance["due_at"],
            )

            record("\n   待办清单：")
            for task in outcome.body["tasks"]:
                record(
                    "   {seq:>2}. {title}　状态={status}　负责人={assignee_name}　截止={due_at}".format(
                        **task
                    )
                )

            record("\n③ 同一 event_id 再投递一次")
            replay = client.post("/api/events", json=event)
            replay_body = replay.json()
            record(
                f"   HTTP {replay.status_code}　created={replay_body.get('created')}"
                f"　reason={replay_body.get('reason')}　instance_id={replay_body.get('instance_id')}"
            )
            again = client.get(
                "/api/sop/tasks", params={"company_id": seeded["company_id"]}
            ).json()
            check(
                "重复投递后实例数仍为 1",
                replay_body.get("reason") == "event_id_replay"
                and again["counts"] == {"instances": 1, "tasks": 7},
                f"reason={replay_body.get('reason')}, counts={again['counts']}",
            )

            record("\n④ 企业微信桩 outbox")
            outbox = client.get("/api/wecom/outbox").json()
            message = outbox["messages"][0] if outbox["messages"] else {}
            record(
                f"   通知数 {outbox['count']}　接收人 {message.get('recipient_userid')}"
                f"　类型 {message.get('message_type')}　状态 {message.get('status')}"
                f"　标题 {(message.get('payload') or {}).get('title')}"
            )
            check("会员经理收到且仅收到 1 条待办通知", outbox["count"] == 1, str(outbox["count"]))

            audit = client.get(f"/api/events/{event['event_id']}").json()
            check(
                "事件审计状态为 dispatched",
                audit.get("status") == "dispatched" and audit.get("instance_id") == instance["instance_id"],
                str(audit.get("status")),
            )
    except Exception as exc:  # 把失败也写进证据
        record(f"\n执行异常：{type(exc).__name__}: {exc}")
        checks.append(("执行未抛异常", False, str(exc)))
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        record(f"\n服务已停止（监听端口 {port} 已释放）")

    failed = [name for name, ok, _ in checks if not ok]
    summary = (
        f"\n结果：{len(checks) - len(failed)}/{len(checks)} 项通过"
        + ("" if not failed else "，未通过：" + "、".join(failed))
    )
    record(summary)

    EVIDENCE.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"\n报告已写入 {EVIDENCE.relative_to(ROOT)}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
