"""验收复算：任意输入 + 标准答案可复算（证据：evidence/verify-arbitrary.txt）。

为什么要单独有这个脚本（避免循环验证）：
- 期望值由本脚本**内部独立实现**的工作日算法算出，不 import app/calendar.py，也不读
  app/seed.py 里的常量：实现改了、seed 改了，都不会让「期望值」跟着一起变。
- 7 条待办的标题、条数、时限来自运行中服务的 `GET /api/sop/templates/{code}`（服务对外
  声明的标准答案），用例只比较响应 JSON 的字段。
- 输入不固定：`--cases N --seed S` 生成 N 组任意 event_id / occurred_at / contract_id；
  第 0 组固定用样例事件（周五 16:00），其余为随机日期与钟点（含周末触发）。
- 判定全部落在可复核字段上：HTTP 码、counts、due_at、assignee_id、seq、title、role_code、
  replay 的 reason、outbox 的 count。任一字段不符即 verdict=FAIL、退出码 1。

用法：
    python scripts/verify_acceptance.py                     # 样例 + 6 组随机输入
    python scripts/verify_acceptance.py --cases 12 --seed 7 # 换一批任意输入
    python scripts/verify_acceptance.py --holidays 2026-12-07  # 配置了节假日例外时传入
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import socket
import sys
import threading
import time
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api import create_app  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import build_session_factory, create_engine_from_url, create_schema  # noqa: E402
from app.seed import seed  # noqa: E402

SAMPLE = ROOT / "samples" / "contract_signed_event.json"
EVIDENCE = ROOT / "evidence" / "verify-arbitrary.txt"
TZ = ZoneInfo("Asia/Shanghai")


# ---------------------------------------------------------------- 独立标准答案
def expected_due(trigger: dt.datetime, business_days: int, holidays: set[dt.date]) -> dt.datetime:
    """独立实现：自然日推进、只数工作日、时分秒不变（不复用被测代码）。"""

    day = trigger.date()
    remaining = business_days
    while remaining > 0:
        day += dt.timedelta(days=1)
        if day.weekday() < 5 and day not in holidays:
            remaining -= 1
    return trigger.replace(year=day.year, month=day.month, day=day.day)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def poll_tasks(client: httpx.Client, company_id: str, want_instances: int,
               max_attempts: int = 30, interval: float = 1.0) -> dict:
    """独立轮询实现：最多 30 次、间隔 1 秒，就绪即返回。"""

    last: dict = {}
    for attempt in range(1, max_attempts + 1):
        last = client.get("/api/sop/tasks", params={"company_id": company_id}).json()
        if last["counts"]["instances"] >= want_instances and last["counts"]["tasks"] >= want_instances * 7:
            last["_attempts"] = attempt
            return last
        if attempt < max_attempts:
            time.sleep(interval)
    last["_attempts"] = max_attempts
    return last


def make_cases(sample: dict, count: int, rng: random.Random) -> list[dict]:
    cases = [
        {
            "label": "sample-friday-1600",
            "event_id": sample["event_id"],
            "occurred_at": sample["occurred_at"],
            "contract_id": sample["payload"]["contract_id"],
            "amount_cents": sample["payload"]["amount_cents"],
        }
    ]
    base = dt.datetime(2026, 11, 1, tzinfo=TZ)
    for i in range(1, count):
        trigger = (base + dt.timedelta(days=rng.randrange(0, 150),
                                       hours=rng.randrange(0, 24),
                                       minutes=rng.choice([0, 15, 30, 45]))).replace(second=0, microsecond=0)
        cases.append(
            {
                "label": f"random-{i:02d}-{trigger.strftime('%a')}",
                "event_id": f"evt-verify-{rng.getrandbits(32):08x}-{i:02d}",
                "occurred_at": trigger.isoformat(),
                "contract_id": str(uuid.UUID(int=rng.getrandbits(128))),
                "amount_cents": rng.randrange(1000, 5000000),
            }
        )
    return cases


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=int, default=7, help="用例数（含第 0 组样例）")
    parser.add_argument("--seed", type=int, default=20261212, help="任意输入的随机种子")
    parser.add_argument("--holidays", nargs="*", default=[], help="节假日例外 YYYY-MM-DD（与库内配置一致才填）")
    args = parser.parse_args()
    holidays = {dt.date.fromisoformat(d) for d in args.holidays}

    db_path = ROOT / "var" / "verify-arbitrary.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    database_url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    settings = Settings(database_url=database_url, timezone="Asia/Shanghai")
    engine = create_engine_from_url(database_url)
    create_schema(engine)
    factory = build_session_factory(engine)
    with factory() as session:
        seeded = seed(session)
    app_api = create_app(settings=settings, engine=engine, session_factory=factory)

    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app_api, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="uvicorn-verify", daemon=True)
    thread.start()

    lines: list[str] = []
    failures: list[str] = []
    checks = 0

    def record(text: str = "") -> None:
        print(text)
        lines.append(text)

    def expect(case: str, field: str, actual, wanted) -> None:
        nonlocal checks
        checks += 1
        ok = actual == wanted
        if not ok:
            failures.append(f"{case}.{field}: 实际 {actual!r} != 期望 {wanted!r}")
        record(f"  [{'OK  ' if ok else 'FAIL'}] {case}.{field} = {actual!r}" + ("" if ok else f"（期望 {wanted!r}）"))

    started = time.time()
    record(
        "验收复算：任意输入 + 标准答案可复算（真实 uvicorn + httpx，独立轮询与独立工作日算法）\n"
        f"时间：{dt.datetime.now(TZ).isoformat(timespec='seconds')}\n"
        f"Python：{sys.version.split()[0]}　数据库：{db_path.name}（新建空库）\n"
        f"随机种子：{args.seed}　用例数：{args.cases}　节假日例外：{sorted(map(str, holidays)) or '无'}\n"
        f"监听：http://127.0.0.1:{port}"
    )
    try:
        deadline = time.time() + 30
        while not server.started and time.time() < deadline:
            time.sleep(0.05)
        if not server.started:
            raise RuntimeError("uvicorn 未在 30 秒内启动")

        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10.0, trust_env=False) as client:
            template = client.get(f"/api/sop/templates/{seeded['template_code']}").json()
            template_titles = [step["name"] for step in template["steps"]]
            record(
                f"\n标准答案来自服务自身声明：模板 {template['code']} v{template['version']}　"
                f"步骤数 {len(template_titles)}　时限 {template['business_days']} 个工作日"
            )
            record("步骤：" + " / ".join(f"{i + 1}.{t}" for i, t in enumerate(template_titles)))

            member_manager = client.get(
                "/api/sop/tasks", params={"company_id": seeded["company_id"]}
            ).json()["member_manager"]

            rng = random.Random(args.seed)
            cases = make_cases(json.loads(SAMPLE.read_text(encoding="utf-8")), args.cases, rng)
            for index, case in enumerate(cases):
                case["occurred_at"] = dt.datetime.fromisoformat(case["occurred_at"]).astimezone(TZ)
                trigger = case["occurred_at"]
                want_due = expected_due(trigger, template["business_days"], holidays)
                record(
                    f"\n=== 用例 {index}：{case['label']}　触发 {trigger.isoformat()}（{trigger.strftime('%a')}）"
                    f"　标准答案 due_at={want_due.isoformat()} ==="
                )
                event = {
                    "event_id": case["event_id"],
                    "event_type": "contract.signed",
                    "occurred_at": trigger.isoformat(),
                    "producer": "verify-acceptance",
                    "payload": {
                        "contract_id": case["contract_id"],
                        "company_id": seeded["company_id"],
                        "contract_no": f"HT-VERIFY-{index:02d}",
                        "amount_cents": case["amount_cents"],
                    },
                }
                posted = client.post("/api/events", json=event)
                body = posted.json()
                expect(case["label"], "POST /api/events 状态码", posted.status_code, 202)
                expect(case["label"], "created", body.get("created"), True)
                expect(case["label"], "task_count", body.get("task_count"), len(template_titles))
                expect(case["label"], "due_at", dt.datetime.fromisoformat(body["due_at"]), want_due)

                view = poll_tasks(client, seeded["company_id"], want_instances=index + 1)
                expect(case["label"], "轮询次数 ≤ 30", view["_attempts"] <= 30, True)
                expect(case["label"], "counts.instances", view["counts"]["instances"], index + 1)
                expect(case["label"], "counts.tasks", view["counts"]["tasks"], (index + 1) * len(template_titles))
                instance = view["instances"][index]
                expect(case["label"], "实例 due_at", dt.datetime.fromisoformat(instance["due_at"]), want_due)
                expect(case["label"], "instance.source_event_id", instance["source_event_id"], case["event_id"])
                expect(case["label"], "instance.assignee_id", instance["assignee_id"],
                       str(member_manager["staff_id"]))
                mine = [t for t in view["tasks"] if t["instance_id"] == instance["instance_id"]]
                expect(case["label"], "本实例待办数", len(mine), len(template_titles))
                expect(case["label"], "待办 seq", [t["seq"] for t in mine], list(range(1, len(template_titles) + 1)))
                expect(case["label"], "待办标题", [t["title"] for t in mine], template_titles)
                expect(case["label"], "待办 role_code", {t["role_code"] for t in mine}, {"member_manager"})
                expect(case["label"], "待办 assignee_id", {t["assignee_id"] for t in mine},
                       {str(member_manager["staff_id"])})
                expect(case["label"], "待办 due_at", {dt.datetime.fromisoformat(t["due_at"]) for t in mine},
                       {want_due})

                replay = client.post("/api/events", json=event)
                replay_body = replay.json()
                after = client.get("/api/sop/tasks", params={"company_id": seeded["company_id"]}).json()
                expect(case["label"], "重投状态码", replay.status_code, 200)
                expect(case["label"], "重投 reason", replay_body.get("reason"), "event_id_replay")
                expect(case["label"], "重投后 counts", after["counts"],
                       {"instances": index + 1, "tasks": (index + 1) * len(template_titles)})
                outbox = client.get("/api/wecom/outbox", params={"company_id": seeded["company_id"]}).json()
                expect(case["label"], "outbox.count", outbox["count"], index + 1)
                expect(case["label"], "outbox 接收人",
                       {m["recipient_userid"] for m in outbox["messages"]}, {member_manager["wecom_userid"]})
                expect(case["label"], "每条通知是一实例一条", 
                       len({m["instance_id"] for m in outbox["messages"]}), index + 1)
    except Exception as exc:  # 失败也要留证据
        failures.append(f"执行异常：{type(exc).__name__}: {exc}")
        record(f"\n执行异常：{type(exc).__name__}: {exc}")
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        record(f"\n服务已停止（端口 {port} 已释放），耗时 {time.time() - started:.1f} 秒")

    verdict = "PASS" if not failures else "FAIL"
    summary = {"verdict": verdict, "checks": checks, "failed": failures[:10], "cases": args.cases,
               "seed": args.seed, "elapsed_seconds": round(time.time() - started, 1)}
    record("\n判定字段：" + json.dumps(summary, ensure_ascii=False))
    EVIDENCE.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"\n证据已写入 {EVIDENCE.relative_to(ROOT)}")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
