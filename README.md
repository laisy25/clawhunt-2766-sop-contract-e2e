# 会员空间平台 · 闭环二：签约事件触发「新会员入会」SOP 自动派发（S4-E2E-012）

`contract.signed` 事件投递到测试环境事件入口后，系统在**一个数据库事务里**创建 1 个 SOP 实例、7 条待办、1 条企业微信桩通知；截止时间按工作日历（可配置节假日与调休）计算；同一 `event_id` 重投不产生第二个实例，会员经理只收到 1 条待办通知。

本仓库是该工单的**用例 + 可执行的被测服务桩**：S3-SOP 引擎与工作台尚未联调，因此按客户「依赖其他工单时用接口桩或 mock，并在 README 写明对接点」的约定，实现了与真实 SOP 引擎同构的最小服务，用例直接打在它上面；对接真实引擎时只需替换实现，HTTP 契约与断言不变（见 [S3-SOP 对接点](#s3-sop-对接点)）。

## 交付物

| 路径 | 内容 |
| --- | --- |
| `tests/test_e2e_contract_signed.py` | 验收主用例：投递 → 30×1s 轮询 → 实例/待办/负责人/截止 → 重投 → outbox |
| `tests/test_business_calendar.py` | 工作日历：周末、节假日、调休、时区、钟点保持、周五 16:00 → 下周三 16:00 |
| `tests/test_idempotency.py` | 事件层 / 业务层 / 通知层三道唯一键，重投与并发去重 |
| `tests/test_event_entry.py` | 事件入口契约与错误路径（422/404/409）、租户隔离、事件审计 |
| `tests/test_polling.py` | 轮询预算 30 次 / 1 秒、就绪即返回、超时与 HTTP 错误透传 |
| `tests/test_outbox.py` | 企业微信桩：一实例一条聚合通知、去重键唯一、过滤查询 |
| `tests/test_schema.py` | 9 张业务表公共列、UUID/整数金额、PostgreSQL 16 DDL 可编译 |
| `tests/test_docs.py` | 本 README 与样例 JSON 的契约自检 |
| `samples/contract_signed_event.json` | 事件样例（`event_id` 固定，可直接复跑） |
| `samples/sop_tasks_response.json` | `GET /api/sop/tasks` 的真实响应样例 |
| `scripts/run_e2e.py` | 起真实 uvicorn，走真实 HTTP 复跑主链路 → `evidence/e2e-run.txt` |
| `scripts/pg_live_check.py` | 真实 PostgreSQL 16.9：迁移、jsonb、并发重投、唯一键 → `evidence/pg-live.txt` |
| `scripts/refresh_evidence.py` | 跑全量 pytest 并写 `evidence/tests.txt` |
| `scripts/verify_acceptance.py` | **验收复算**：任意 event_id/occurred_at + 独立工作日算法算期望值，逐字段核对 HTTP/due_at/负责人/待办/重投/outbox → `evidence/verify-arbitrary.txt` |
| `migrations/versions/3a7d5add212e_init_sop_event_dispatch.py` | 9 张表的 Alembic 迁移（真库 autogenerate） |
| `evidence/tests.txt` / `evidence/e2e-run.txt` / `evidence/pg-live.txt` | 三份实跑证据 |
| `docs/sop-engine-contract.md` | 与真实 S3-SOP 引擎/工作台对接的契约 |

## 快速开始

```bash
python -m pip install -r requirements.txt
python -m pytest                       # 全量用例
python scripts/refresh_evidence.py     # 重写 evidence/tests.txt
python scripts/run_e2e.py              # 真实 uvicorn + HTTP，写 evidence/e2e-run.txt
python scripts/pg_live_check.py        # 需要本机 PG 16.9：迁移 + 并发复跑
python scripts/verify_acceptance.py --cases 7 --seed 20261212   # 任意输入复算，写 evidence/verify-arbitrary.txt
```

本机默认 SQLite 文件库（`var/sop-e2e.db`）；指定 PostgreSQL 时只改环境变量：

```bash
set DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5432/sop_e2e
python -m alembic upgrade head
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## 事件入口

### `POST /api/events`（别名 `POST /api/events/contract-signed`）

请求体是事件信封 + `contract.signed` 专有段（`extra="forbid"`，多一个字段即 422）：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `event_id` | string(8–128) | 是 | 幂等键，生产方生成并在重投时保持不变；同 org 内唯一 |
| `event_type` | string | 是 | 本单只订阅 `contract.signed`，其他类型 202 但 `handled=false`，不落库 |
| `occurred_at` | ISO8601 datetime | 是 | 签约/触发时刻；带偏移按偏移，不带偏移按站点时区（缺省 `Asia/Shanghai`） |
| `payload` | object | 是 | `contract.signed` 专有段，字段见下 |
| `payload.contract_id` | UUID | 是 | 合同业务键，同一合同只允许一个实例 |
| `payload.company_id` | UUID | 是 | 会员企业；必须属于当前 org 且 `status=active` |
| `payload.amount_cents` | 整数 | 是 | 金额一律「分」存整数，传浮点直接 422 |
| `payload.contract_no` | string | 否 | 合同编号，进审计与通知 |
| `payload.signed_at` | ISO8601 | 否 | 合同签署时刻 |
| `payload.member_manager_id` | UUID | 否 | 上游给的会员经理；为空时按企业当前分配的会员经理派发 |
| `payload.source` | string | 否 | 事件来源渠道，进审计 |
| `producer` | string | 否 | 生产方标识，落库用于审计 |
| `org_id` / `site_id` | UUID | 否 | 缺省取 `SOP_ORG_ID` / `SOP_SITE_ID` |

响应码语义：

| 场景 | HTTP | 关键字段 |
| --- | --- | --- |
| 首次受理并派发 | `202` | `created=true, reason=dispatched, task_count=7, due_at` |
| 同 `event_id` 重投 | `200` | `created=false, reason=event_id_replay`，返回首次的 `instance_id` |
| 同合同换 `event_id` 重投 | `200` | `created=false, reason=business_key_exists`，实例不增加，通知不增加 |
| `event_id` 已用于不同载荷 | `409` | `error.code=event_id_payload_mismatch` |
| 企业不存在 / 不在本 org | `404` | `error.code=company_not_found` |
| 企业未分配会员经理 / 已停用 / 角色不符 | `409` | `company_has_no_member_manager`、`company_inactive`、`assignee_role_mismatch` |
| 没有已发布的 SOP 模板 | `409` | `no_published_sop_template` |
| 载荷校验失败（缺字段、浮点金额、负金额） | `422` | `error.code=invalid_contract_signed_payload` |

投递样例（完整文件见 `samples/contract_signed_event.json`）：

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
    "signed_at": "2026-12-04T15:58:00+08:00"
  }
}
```

### 查询待办：`GET /api/sop/tasks?company_id=<uuid>`

用例按「最多 30 次、间隔 1 秒」轮询，就绪立即返回：

```bash
curl "http://127.0.0.1:8000/api/sop/tasks?company_id=33333333-3333-4333-8333-333333333333"
```

响应含 `instances[]`、`tasks[]`、`member_manager`、`counts{instances,tasks}`；时间统一输出站点时区偏移（`+08:00`）。契约：

- 实例：`instance_id`、`template_code`、`template_version`、`status=running`、`assignee_id`、`assignee_name`、`trigger_at`、`due_at`、`task_total=7`、`source_event_id`；
- 待办：`task_id`、`instance_id`、`seq`（1–7）、`title`、`role_code=member_manager`、`assignee_id`、`assignee_name`、`due_at`、`status=pending`；
- 企业不存在或不属于该 org：`404 company_not_found`；存在但尚无实例：`200` 且 `counts={0,0}`。

其他接口：`GET /api/sop/instances?company_id=`、`GET /api/sop/templates/{code}`、`GET /api/events/{event_id}`（审计）、`GET /api/wecom/outbox`（`recipient_userid`/`company_id`/`status` 过滤）、`GET /api/meta`、`GET /healthz`。

## 关键实现

1. **一个事务写完整条链路**：事件行、实例、7 条待办、1 条 outbox 通知同事务提交，任一步失败全部回滚；不会出现「有实例没待办」或「有待办没通知」。
2. **事件层幂等**：`sop_event(org_id, event_id)` 唯一，写入用 `INSERT ... ON CONFLICT DO NOTHING RETURNING id`（PostgreSQL 与 SQLite 同语义），并发重投只有一个请求能落下事件行；重复请求读回首次结果。
3. **业务层幂等**：`sop_instance(org_id, source_key)` 唯一，`source_key = contract.signed:<contract_id>`；同一份合同换 `event_id` 重投返回 `business_key_exists`，并额外写一条 `status=deduplicated` 的事件审计。
4. **通知层幂等**：`wecom_outbox.dedup_key = sop_instance:<instance_id>:wecom_digest` 唯一，**一个实例只产生一条聚合通知**（payload 里带 7 条 task_id），重试/重投不会让会员经理收到第二条。
5. **工作日历**：自然日推进、只数工作日，保留触发时刻的时分秒；`calendar_exception` 表存 `holiday`（跳过）与 `workday`（调休上班），计算在站点时区内完成、存储用 UTC。周五 16:00 + 3 个工作日 = 下周三 16:00。
6. **前置数据校验**：企业必须属于当前 org、`status=active`、已分配 `role_code=member_manager` 的在职员工；模板必须 `published`（草稿版本即使版本号更大也不参与派发）。校验在写库之前完成，被拒绝的事件不留半成品，修好前置数据后可直接重投。
7. **轮询封装**：`app/polling.py` 同时提供 async/sync 两个版本，用例与脚本复用同一实现；就绪即返回，不空等满 30 秒，超时抛 `PollTimeout` 并带上已尝试次数。

## 工作日历规则

- 工作日 = 周一至周五，且不在 `calendar_exception(kind=holiday)` 里；
- `calendar_exception(kind=workday)` 的周六/周日按工作日计（调休上班）；
- 截止时刻 = 触发时刻 + `sop_template.business_days` 个工作日，时分秒不变；
- 计算与展示用站点时区，库里存 UTC；输入带时区按输入，不带时区按站点时区解释。

```text
Fri 2026-12-04 16:00 +08  ──3 个工作日──▶  Wed 2026-12-09 16:00 +08
        （周末跳过）                    （7 条待办截止时间相同）
```

前置要求：演示种子不配置 `calendar_exception`（无节假日、无调休），所以 `due_at` 断言为固定的
`2026-12-09T16:00:00+08:00`。若目标环境的 `calendar_exception` 有 holiday/workday 行，同一触发时刻的
截止会相应前移/后移；此时用 `python scripts/verify_acceptance.py --holidays <YYYY-MM-DD> ...` 传入同一组
例外，脚本会用与库里一致的日历算期望值，断言字段不变。

## 数据与配置来源

| 数据/配置 | 来源 | 获取方式 |
| --- | --- | --- |
| 会员企业、员工 | `company`、`staff` 表 | 本单种子（虚构数据）；上线读 CRM 同步表，`company.member_manager_id` 指向会员经理 |
| SOP 模板与步骤 | `sop_template`、`sop_step` | 种子发布「新会员入会」v1（7 步 / 3 个工作日）；上线由 S3-SOP 工作台发布 |
| 工作日历例外 | `calendar_exception` | 运营按站点维护；未配置时按周一至周五 |
| 事件 | `POST /api/events` | 合同系统/CRM 投递，`event_id` 由生产方生成 |
| 企业微信通知 | `wecom_outbox` 表 | 桩落库；真实适配器按 `status=pending` 领取并回写 |
| 连接串 | 环境变量 `DATABASE_URL` | 缺省 SQLite 文件库，生产 `postgresql+psycopg://…` |
| 时区/站点/模板 | `SOP_TIMEZONE`、`SOP_ORG_ID`、`SOP_SITE_ID`、`SOP_TEMPLATE_CODE` | `Settings.from_env()` |
| 轮询预算 | `SOP_POLL_MAX_ATTEMPTS`、`SOP_POLL_INTERVAL_SECONDS` | 缺省 30 / 1.0 |
| 企业微信桩标识 | `WECOM_STUB_NAME` | 缺省 `wecom-stub` |

## 表结构（9 张，均含 id/org_id/site_id/created_at/created_by/updated_at/deleted_at）

`staff`、`company`、`sop_template`、`sop_step`、`sop_event`、`sop_instance`、`sop_task`、`wecom_outbox`、`calendar_exception`。

唯一键：`uq_sop_event_org_event(org_id, event_id)`、`uq_sop_instance_org_source(org_id, source_key)`、`uq_wecom_outbox_dedup(dedup_key)`、`uq_sop_template_org_code_version(org_id, code, version)`、`uq_sop_step_template_seq(template_id, seq)`、`uq_company_org_code(org_id, code)`、`uq_staff_org_employee_no(org_id, employee_no)`、`uq_calendar_exception_org_day(org_id, day)`。

## S3-SOP 对接点

本仓库的 `app/` 就是 S3-SOP 引擎在本单所需的最小实现。接真实引擎时按下面替换，用例断言不变：

| 本仓库 | 真实 S3-SOP / 工作台 | 对接方式 |
| --- | --- | --- |
| `POST /api/events` | 事件总线订阅 `contract.signed` | 事件入口契约不变；真实实现可在网关层加签名校验 |
| `sop_template` / `sop_step` | S3-SOP 模板与步骤表 | 只读已发布版本；本单要求 7 步、负责角色 `member_manager`、时限 3 个工作日 |
| `sop_instance` / `sop_task` 表 | S3-SOP 实例/待办表 | 真实实现写自己的表，但 `GET /api/sop/tasks?company_id=` 的字段必须一致 |
| `wecom_outbox` | 企业微信适配器的发件箱 | 一个实例一条聚合消息，`dedup_key` 由实例 ID 派生；真实适配器负责发送与重试 |
| `calendar_exception` | 站点工作日历 | 若无此表，用配置传入节假日/调休集合，`BusinessCalendar` 接口不变 |

详细字段与示例见 `docs/sop-engine-contract.md`。

## 验收对照

| 验收原文 | 用例 | 断言 |
| --- | --- | --- |
| 1. 实例数 1、待办数 7、负责人正确 | `tests/test_e2e_contract_signed.py::test_sample_event_creates_one_instance_with_seven_tasks` | 轮询返回 `counts={instances:1,tasks:7}`；7 条 `seq=1..7`、标题等于模板步骤；`assignee_id` 与 `company.member_manager_id` 一致 |
| 2. 周五 16:00 触发用例的截止时间为下周三 16:00 | `tests/test_e2e_contract_signed.py::test_due_at_is_next_wednesday_1600_for_friday_trigger`、`tests/test_business_calendar.py::test_friday_1600_plus_three_business_days_is_next_wednesday_1600` | 触发 `2026-12-04T16:00+08:00`（周五），实例与 7 条待办 `due_at=2026-12-09T16:00:00+08:00`（周三） |
| 3. 重复投递后实例数仍为 1，outbox 中通知数为 1 | `tests/test_e2e_contract_signed.py::test_replay_same_event_id_keeps_single_instance_and_single_notification`、`tests/test_idempotency.py::test_same_event_id_twice_creates_one_instance` | 第二次 `200/event_id_replay`；实例 1、待办 7、事件 1、outbox 1 |

补充覆盖：节假日/调休（`test_holiday_exception_shifts_dispatch_deadline`）、草稿版本不参与派发（`test_published_version_is_used_even_if_draft_exists`）、并发重投（`scripts/pg_live_check.py`，4 线程 → 1 实例 / 1 通知）。

## 证据

| 证据 | 内容 |
| --- | --- |
| `evidence/tests.txt` | `python -m pytest` 全量输出（UTF-8） |
| `evidence/e2e-run.txt` | 真实 uvicorn + httpx：投递、轮询、重投、outbox，逐项 PASS |
| `evidence/verify-arbitrary.txt` | 任意输入复算：`verdict`、`checks`、逐字段 `OK/FAIL`（第 0 组为样例事件） |
| `evidence/pg-live.txt` | 真实 PostgreSQL 16.9：`alembic upgrade head`、jsonb/uuid/timestamptz、4 线程并发重投、唯一键拦截 |
| `evidence/ci-run.txt` | GitHub Actions 运行记录（pytest + PostgreSQL 16 两个 job 均 success） |

## 切换真实环境（三处配置 + 前置校验）

演示环境与真实联调环境的差别只在下面三处；改完不需要动用例与断言：

| 配置 | 演示值 | 真实环境取值 | 影响 |
| --- | --- | --- | --- |
| `BASE_URL`（用例/脚本的 `base_url`） | `http://127.0.0.1:8000` | 客户测试环境网关域名（`--base-url` 或 `Settings`） | 事件入口与轮询目标；生产在网关层加签，本仓库不加登录态 |
| `DATABASE_URL` | `sqlite+pysqlite:///var/*.db` | `postgresql+psycopg://<user>:<pwd>@<host>:5432/<db>` | 先 `python -m alembic upgrade head`；迁移 `3a7d5add212e` |
| `SOP_ORG_ID` / `SOP_SITE_ID` / `SOP_TEMPLATE_CODE` | 种子常量 | 客户真实机构/站点/模板编码 | 决定租户隔离、工作日历与派发用哪个已发布模板 |

前置数据不满足时的报错码与处理（响应体 `error.code`，全部不落半成品，修好后原事件可直接重投）：

| 症状 | `error.code` / HTTP | 处理 |
| --- | --- | --- |
| 企业不存在或不属于该 org | `company_not_found` / `404` | 核对 `company_id` 与 `SOP_ORG_ID` |
| 企业已停用 | `company_inactive` / `409` | 在 CRM 恢复 `company.status=active` |
| 企业没有会员经理 | `company_has_no_member_manager` / `409` | 分配 `role_code=member_manager` 的在职员工 |
| 负责人角色不符 | `assignee_role_mismatch` / `409` | 改用会员经理，或修正 `payload.member_manager_id` |
| 模板没有 published 版本 | `no_published_sop_template` / `409` | 在 S3-SOP 工作台发布 v1（7 步 / 3 个工作日） |

## 验收复算（非循环）

`scripts/verify_acceptance.py` 不依赖被测实现算期望值：

- 期望 `due_at` 由脚本内独立工作日算法算出（不 import `app/calendar.py`），7 步标题与时限取自服务对外
  声明的 `GET /api/sop/templates/{code}`（不读 `app/seed.py` 常量）；
- 输入任意：`--cases N --seed S` 生成 N 组 event_id/occurred_at/contract_id，第 0 组固定为样例（周五 16:00）；
- 判定字段：`POST /api/events` 状态码与 `created`/`task_count`/`due_at`、轮询 `counts`、实例
  `due_at`/`assignee_id`/`source_event_id`、7 条待办的 `seq`/`title`/`role_code`/`assignee_id`/`due_at`、
  同 `event_id` 重投的 `200`/`event_id_replay` 与重投后 `counts`、`GET /api/wecom/outbox` 的 `count` 与接收人；
- 判定行：`evidence/verify-arbitrary.txt` 末行 `判定字段：{"verdict":"PASS",...}`；退出码 0 才算通过。

## CI（GitHub Actions）

![tests](https://github.com/laisy25/clawhunt-2766-sop-contract-e2e/actions/workflows/tests.yml/badge.svg)

[`.github/workflows/tests.yml`](.github/workflows/tests.yml) 两个 job：

1. **pytest (SQLite)**：`python -m pytest`，85 条全绿；
2. **PostgreSQL 16 live check**：`postgres:16` service 容器 + `alembic upgrade head` + 4 线程并发重投，
   校验 1 实例 / 7 待办 / 1 通知与 jsonb / timestamptz / uuid，`evidence/pg-live.txt` 作为 artifact 上传。

最近一次运行：<https://github.com/laisy25/clawhunt-2766-sop-contract-e2e/actions/runs/47579778415>（success，见 `evidence/ci-run.txt`）。

## 生产可行性与未真跑项

- **多实例/并发**：事件行 `ON CONFLICT DO NOTHING`、实例与通知各有唯一键；真库 4 线程并发实测只落 1 个实例、1 条通知。复现命令 `python scripts/pg_live_check.py`，判定行 `evidence/pg-live.txt` 末尾的 `结果：19/19 项通过` 与 `[PASS] 数据库唯一键拦得住重复 event_id — IntegrityError`；需要本机 PostgreSQL 16，连接串用 `--dsn` 或 `PG_DSN` 覆盖。
- **重试/去重**：三层唯一键 + 冲突后回滚重读；重复投递幂等，事件审计保留 `dispatched` / `deduplicated` 两种状态。
- **超时/失败**：前置数据缺失返回明确错误码且不落半成品；轮询预算可配；真实企业微信发送失败由适配器按 `attempts` 退避重试（本单只落 outbox）。
- **未真跑**：Docker 容器、CI 运行记录、客户云账号、真实企业微信/微信小程序登录态、真实 S3-SOP 引擎联调。本机以 PostgreSQL 16.9 + 真实 uvicorn/HTTP 等价验证；若验收方要求容器内执行，`requirements.txt` 可直接构建镜像，无需改代码。

## 目录

```text
app/            api.py config.py db.py models.py service.py calendar.py polling.py seed.py
tests/          9 个测试模块（pytest + httpx，ASGI 传输）
scripts/        run_e2e.py pg_live_check.py refresh_evidence.py verify_acceptance.py seed_demo.py
samples/        contract_signed_event.json sop_tasks_response.json
migrations/     Alembic 迁移（真库 autogenerate）
evidence/       tests.txt e2e-run.txt pg-live.txt
docs/           sop-engine-contract.md
```
