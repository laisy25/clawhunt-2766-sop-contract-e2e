# S3-SOP 引擎 / 工作台对接契约（本单最小集）

本单的用例打在 `app/` 这个同构桩上。真实 S3-SOP 引擎接入时，只要满足下面的 HTTP 与表级约定，
`tests/` 不用改一行。字段命名、状态取值、时间格式与本仓库保持一致即可。

## 1. 事件入口

```
POST /api/events
Content-Type: application/json
```

```json
{
  "event_id": "evt-2766-contract-signed-0001",
  "event_type": "contract.signed",
  "occurred_at": "2026-12-04T16:00:00+08:00",
  "org_id": "11111111-1111-4111-8111-111111111111",
  "site_id": "22222222-2222-4222-8222-222222222222",
  "producer": "crm-contract-service",
  "payload": {
    "contract_id": "66666666-6666-4666-8666-666666666666",
    "company_id": "33333333-3333-4333-8333-333333333333",
    "contract_no": "HT-2026-1204-0001",
    "amount_cents": 1280000,
    "signed_at": "2026-12-04T15:58:00+08:00",
    "member_manager_id": "44444444-4444-4444-8444-444444444444",
    "source": "crm"
  }
}
```

约定：

- `event_id` 是幂等键，同 org 内唯一；生产方重投必须复用同一值。
- `occurred_at` 决定截止时间的起算点；不带时区时按站点时区解释。
- `amount_cents` 只接受整数分，浮点直接 422。
- `payload.member_manager_id` 可选：缺省按 `company.member_manager_id` 派发；给了也仍以企业当前
  分配为准（避免上游缓存过期导致派给已调岗的人）。

响应（首次受理）：

```json
{
  "accepted": true,
  "handled": true,
  "event_id": "evt-2766-contract-signed-0001",
  "created": true,
  "reason": "dispatched",
  "instance_id": "13f5d648-417c-4d3d-8b22-10111a09e0ae",
  "task_count": 7,
  "due_at": "2026-12-09T16:00:00+08:00"
}
```

## 2. 待办查询

```
GET /api/sop/tasks?company_id=<uuid>
```

```json
{
  "company_id": "33333333-3333-4333-8333-333333333333",
  "company_name": "星桥科技（虚构）",
  "member_manager": {
    "staff_id": "44444444-4444-4444-8444-444444444444",
    "name": "陈嘉禾（虚构）",
    "wecom_userid": "wx_mm_1001"
  },
  "instances": [
    {
      "instance_id": "13f5d648-417c-4d3d-8b22-10111a09e0ae",
      "template_code": "NEW_MEMBER_ONBOARDING",
      "template_version": 1,
      "status": "running",
      "assignee_id": "44444444-4444-4444-8444-444444444444",
      "assignee_name": "陈嘉禾（虚构）",
      "trigger_at": "2026-12-04T16:00:00+08:00",
      "due_at": "2026-12-09T16:00:00+08:00",
      "task_total": 7,
      "source_event_id": "evt-2766-contract-signed-0001"
    }
  ],
  "tasks": [
    {
      "task_id": "…",
      "instance_id": "13f5d648-417c-4d3d-8b22-10111a09e0ae",
      "seq": 1,
      "title": "核对入会资料",
      "role_code": "member_manager",
      "assignee_id": "44444444-4444-4444-8444-444444444444",
      "assignee_name": "陈嘉禾（虚构）",
      "due_at": "2026-12-09T16:00:00+08:00",
      "status": "pending"
    }
  ],
  "counts": { "instances": 1, "tasks": 7 }
}
```

- 待办按 `instance_id` 分组、组内按 `seq` 升序；时间带站点时区偏移。
- 企业存在但没有实例时返回 `200` + 空数组与 `counts={0,0}`；企业不属于该 org 返回 `404`。
- 工作台「新会员入会」列表页可直接消费该响应，不需要二次拼接。

## 3. 幂等键

| 层 | 键 | 冲突行为 |
| --- | --- | --- |
| 事件 | `sop_event(org_id, event_id)` | 首次结果原样返回，`reason=event_id_replay` |
| 实例 | `sop_instance(org_id, source_key)`，`source_key=contract.signed:<contract_id>` | 复用已有实例，`reason=business_key_exists` |
| 通知 | `wecom_outbox.dedup_key=sop_instance:<instance_id>:wecom_digest` | 不重复发，会员经理只收到 1 条 |

同一 `event_id` 但载荷不同 → `409 event_id_payload_mismatch`，不覆盖首次结果。

## 4. 企业微信桩 outbox

`wecom_outbox` 每个实例一条 `sop_todo_digest`：

```json
{
  "msg_type": "sop_todo_digest",
  "title": "新会员入会待办（7 项）",
  "instance_id": "13f5d648-…",
  "template_code": "NEW_MEMBER_ONBOARDING",
  "company": { "id": "33333333-…", "name": "星桥科技（虚构）" },
  "assignee": { "staff_id": "44444444-…", "name": "陈嘉禾（虚构）", "wecom_userid": "wx_mm_1001" },
  "due_at": "2026-12-09T16:00:00+08:00",
  "task_total": 7,
  "tasks": [{ "task_id": "…", "seq": 1, "title": "核对入会资料" }],
  "deep_link": "/workbench/sop/instances/13f5d648-…"
}
```

真实适配器消费 `status=pending` 的行，发送成功回写 `status=sent, sent_at`，失败累加 `attempts`
并写 `last_error`；`dedup_key` 唯一保证重试不会重复打扰会员经理。

## 5. 工作日历

- 表 `calendar_exception(org_id, day, kind)`，`kind=holiday` 跳过、`kind=workday` 补班；
- 模板 `sop_template.business_days` 是时限（本单 3 个工作日）；
- 截止时刻保留触发时刻的时分秒：周五 16:00 → 下周三 16:00（周一、周二、周三各算一天）；
- 计算在站点时区，存储用 UTC，接口输出站点时区偏移。

## 6. 替换清单

| 桩实现 | 真实系统 |
| --- | --- |
| `app/service.py::dispatch_event` | S3-SOP 的「事件→实例」编排服务（或消息消费者） |
| `sop_template` / `sop_step` 表 | S3-SOP 模板库（只读取 `status=published` 的最新版本） |
| `sop_instance` / `sop_task` 表 | S3-SOP 实例/待办表（字段对齐即可） |
| `wecom_outbox` + `GET /api/wecom/outbox` | 企业微信适配器发件箱与查询接口 |
| `calendar_exception` | 站点日历配置（无表时用 `BusinessCalendar(holidays=…, makeup_workdays=…)`） |

对接完成后跑 `python -m pytest` 与 `python scripts/run_e2e.py`，断言不变即视为通过。
