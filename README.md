# 官网活动日历公开读模型（S4-SITE-016 / 工单 3052）

面向「会员空间平台」官网活动日历的只读投影（read model）：把活动模块里的公开活动同步成一张可直接对外查询的表，字段做白名单裁剪，**报名人数与报名者信息在物理表结构里就不存在**。

- 技术栈：Python 3.11 / FastAPI / SQLAlchemy 2.0 / Alembic / PostgreSQL 16（pgvector 环境，本单未用到向量）
- 统一业务字段：`id`(UUID) / `org_id` / `site_id` / `created_at` / `created_by` / `updated_at` / `deleted_at`（软删除）
- 配置与密钥只从环境变量读取（见 `.env.example`），仓库内无任何口令、无真实企业/个人信息

## 1. 一条命令跑通测试

```bash
pip install -r requirements.txt
python -m pytest -q
```

默认使用 SQLite 内存库，**37 passed**。

### 1.1 跑在 PostgreSQL 16 上（推荐，本交付已实测）

```bash
# PowerShell
$env:SITE_EVENT_TEST_DATABASE_URL = "postgresql+psycopg://<user>:<secret>@<host>:<port>/<database>"
python -m pytest -q
```

测试会先 `DROP/CREATE SCHEMA site_event_test` 并用 `search_path` 指向该 schema，不会污染库里其他表。本机实测：PostgreSQL 16.16 + pgvector 0.8.7，**37 passed**。

### 1.2 迁移与 PostgreSQL 冒烟

```bash
$env:SITE_EVENT_DATABASE_URL = "postgresql+psycopg://<user>:<secret>@<host>:<port>/<database>"
alembic upgrade head          # 建表
python scripts/pg_smoke.py    # 迁移 → 列名比对 → 同步 → 闭门会过滤 → 软删除 → downgrade base
```

真实输出见 `docs/evidence/pg16-smoke.txt`，末行 `PG16 SMOKE: OK`。

## 2. 目录结构

```text
app/
  config.py                     # 只从环境变量读配置，缺 DB URL 直接报错
  db.py                         # Engine / Session 工厂 / FastAPI 依赖
  main.py                       # FastAPI 入口（/healthz，可选内置同步循环）
  api/public_events.py          # GET /api/v1/site/events（只输出白名单字段）
  models/base.py                # Base、命名约定、统一业务字段 Mixin
  models/site_event_view.py     # 读模型表 + 列白名单 + 禁用列名清单 + 枚举
  models/sync_state.py          # 同步状态表（失败计数 / 告警水位）
  adapters/base.py              # EventSource 协议 + SourceEvent + 适配器异常
  adapters/event_source_mock.py # 活动模块接口桩（含失败注入、增量过滤）
  sync/normalize.py             # 字段归一化（截断、地址剥离、枚举回落）
  sync/event_sync.py            # 增量同步服务、软删除、告警、CLI、循环
alembic/versions/20261203_0001_create_site_event_read_model.py
tests/
  conftest.py                   # SQLite / PostgreSQL 16 双后端夹具 + 假时钟
  test_site_event_sync.py       # AC1~AC4 各一组 + 归一化 + 增量同步
  test_migration.py             # alembic upgrade head / downgrade base
  test_public_api.py            # 接口输出模型不含禁用字段
scripts/pg_smoke.py             # PostgreSQL 16 端到端冒烟
docs/evidence/                  # 真实运行日志（pytest SQLite/PG16、PG 冒烟）
```

## 3. 字段映射表

| 活动模块来源字段 | 读模型列 | 处理规则 |
| --- | --- | --- |
| `event_id` | `event_id` | 活动模块内的自然键；唯一约束 `(org_id, site_id, event_id)` |
| `title` | `title` | 去首尾空白，最长 200 字 |
| `event_type` | `event_type` | 只收 `public` / `member_only`；`closed_door` **直接丢弃**（DB 枚举层也不接受该值） |
| `start_at` / `end_at` | `start_at` / `end_at` | 统一转 UTC 存储；`end_at` 可空 |
| `venue_name` + `venue_address` | `venue_label` | **只到空间名称**：先剔除与地址相同的片段，再按 `·`、`｜`、`，`、`,`、`(` 及地址尾巴正则截断，地址与楼层不出现在读模型 |
| `cover_url` | `cover_url` | 只接受 `http` / `https`，其他协议置空 |
| `summary` | `summary` | 上限 120 字；**按 Unicode 码点计长（中文 1 字 = 1 码点，不是 UTF-8 字节），含省略号 `…` 在内总长 ≤ 120**；超出**截断**为前 119 码点 + `…`（选截断而不是拒绝整条活动，避免一条超长简介让活动从日历消失） |
| `industry_tags` | `industry_tags` | 去空、去重、最多 20 条、每条 ≤32 字；PG 用 JSONB，SQLite 用 JSON |
| `signup_channel` | `signup_channel` | 枚举 `mini_program` / `onsite` / `none`，未知值回落 `none` |
| `capacity_status` | `capacity_status` | 枚举 `open` / `few_left` / `full` / `ended`，未知值回落 `open`；**只存状态枚举，不存任何人数数字** |
| `mini_program_path` | `mini_program_path` | 小程序页面路径，空值存 NULL |
| `status == cancelled` | `deleted_at` | 活动取消 → 软删除（写 `deleted_at`，行保留） |
| `signup_count` / `registrant_ids` | **不进入读模型** | 适配器里保留这两个字段，仅用于测试证明它们被丢弃（AC3） |
| — | `synced_at` | 本轮同步时间（同一轮所有行一致） |
| — | `id` / `org_id` / `site_id` / `created_at` / `created_by` / `updated_at` / `deleted_at` | 统一业务字段；`created_by` 固定为系统账号 `00000000-0000-0000-0000-000000000000` |

读模型共 20 列，白名单常量见 `app/models/site_event_view.py:63`，测试逐列比对。

## 4. 禁用列名清单（AC3）

`app/models/site_event_view.py:90` 的 `FORBIDDEN_COLUMN_TOKENS`：

```text
signup_count, signup_total, signup_num, signup_number, registered_count,
registrant, registration, attendee, participant, applicant,
报名人数, 报名者, 报名数, 人数, 手机号, phone, mobile, email, contact, id_card, identity_no
```

测试 `TestAC3NoSignupColumns` 会：

1. 用 `inspect(engine).get_columns("site_event_view")` 取真实列名，断言集合等于 20 列白名单；
2. 遍历禁用清单，断言没有任何列名包含这些片段；
3. 用裸 SQL 尝试写入 `capacity_status = '3'`（数字）与不存在的 `signup_count` 列，断言数据库拒绝；
4. 断言 `capacity_status` 的取值只能是四个枚举字面量。

## 5. 同步任务

### 5.1 调度方式（每 10 分钟增量）

三选一，均指向同一个 `EventSyncService.run_once()`：

1. **外部 cron / K8s CronJob（生产推荐）**：`*/10 * * * * cd /app && python -m app.sync.event_sync --once`
2. **进程内循环**：`python -m app.sync.event_sync --loop --interval-seconds 600`
3. **随 API 进程启动**：`SITE_EVENT_SYNC_ENABLED=1`，FastAPI lifespan 起一个 daemon 线程按 `SITE_EVENT_SYNC_INTERVAL_SECONDS`（默认 600）循环

### 5.2 增量逻辑

- 每轮取 `site_event_sync_state.last_success_at` 作为 `updated_since` 传给活动模块，只拉变更过的活动；
- **上游契约（含新建、含等于）**：上游必须返回 `updated_at >= updated_since` 的**所有**活动（含恰好等于），且活动新建时 `updated_at` 必须等于其 `created_at`——因此增量轮次不会漏掉新建的公开活动，不需要额外的全表扫描；取消、改为 `closed_door` 等跨状态变化同样通过 `updated_at` 前移体现（只改 status 不动 `updated_at` 会漏）；
- 同步服务按契约**原样**传入 `last_success_at`，不做「减一秒 / 截断」补偿；包含性由适配器实现（`MockEventSource` 用 `>=`，用例覆盖「恰好等于边界」与「新建活动」两种场景）；
- 新增：插入读模型；更新：覆盖白名单字段；活动取消或改成 `closed_door`：写 `deleted_at` **软删除**（行保留，可追溯）；活动重新公开：复活同一行（`deleted_at` 清空，`id` 稳定）；
- 幂等：同一批数据重复同步不会产生重复行（唯一约束 + upsert 语义）。

### 5.3 失败与告警（AC4）

- 适配器异常**不向外抛**，只写 `site_event_sync_state`：`consecutive_failures + 1`、`last_error`、`last_attempt_at`；读模型保持上次数据不动（失败不清表）；
- 当 `consecutive_failures >= 3` 且 `alerted_at` 为空时，打一条 `ALERT site_event_sync_consecutive_failures ...`（`extra={"alert": True, ...}`）并写 `alerted_at`；**同一次连续故障只告警 1 条**，第 4、5 次失败不重复告警；
- 任意一轮成功：`consecutive_failures` 归零、`alerted_at` 清空，下轮故障重新计数。

## 6. 对接点（替换 mock 的位置）

1. **活动模块「公开活动查询」**：实现 `app/adapters/base.py` 的 `EventSource` 协议——`fetch_public_events(*, org_id, site_id, updated_since) -> Sequence[SourceEvent]`。把 `MockEventSource` 换成 HTTP 实现即可，同步服务、模型、接口都不动。需要上游提供：增量查询（`updated_since`）、`event_type`、取消状态、`capacity_status`（或给出计算依据但不落库）、空间名称与地址（地址只用于剥离）、小程序路径。
2. **官网前端**：`GET /api/v1/site/events?org_id=<uuid>&site_id=<uuid>&only_upcoming=true&limit=100`，返回 14 个白名单字段，无人数、无报名者、无地址。
3. **活动模块推送变更（可选）**：上游若支持回调，可把回调实现为「触发一次 `run_once()`」，调度仍保留 10 分钟兜底。

## 7. PostgreSQL 16 与 SQLite 的差异（不假装跑过）

| 项 | PostgreSQL 16（实测） | SQLite（实测） |
| --- | --- | --- |
| 迁移 | `alembic upgrade head` 真跑，含原生 ENUM、JSONB、timestamptz | 迁移测试用临时文件库真跑 upgrade/downgrade |
| 列类型 | `uuid` / `jsonb` / `timestamptz` / 原生 `ENUM` | `Uuid`/`JSON`/`DateTime` 通用类型降级为 TEXT/DATETIME |
| `event_type` 约束 | 原生 ENUM 只允许 `public`、`member_only`，直接写 `closed_door` 报 `invalid input value for enum` | `create_constraint=True` 生成 CHECK 约束，同样拒绝 |
| 时区 | timestamptz 取回时按会话时区（本机 Asia/Shanghai），测试统一 `as_utc()` 归一 | 存 naive UTC，`as_utc()` 补 tzinfo |
| 结果 | 37 passed（`docs/evidence/pytest-postgresql16.txt`） | 37 passed（`docs/evidence/pytest-sqlite.txt`） |

`pgvector` 扩展在本单用不到（读模型无向量列），未创建扩展；目标库为 PG16 + pgvector 0.8.7 环境，冒烟脚本打印的 `select version()` 见证据文件。

## 8. 验收标准对应

| AC | 实现 | 测试 |
| --- | --- | --- |
| AC1 闭门会不进读模型 | `app/sync/event_sync.py:193`、`:234`（`_should_soft_delete` 对非公开类型返回真，且无既有行时只 `skipped += 1`，不插入）；枚举层 `app/models/site_event_view.py:124` 也不接受 `closed_door` | `tests/test_site_event_sync.py:92` `TestAC1ClosedDoorExcluded`（4 例） |
| AC2 改 `closed_door` 后软删除 | `app/sync/event_sync.py:193-198` 写 `deleted_at`，行保留；公开查询 `:270` 过滤 `deleted_at IS NULL` | `tests/test_site_event_sync.py:148` `TestAC2PublicToClosedDoorSoftDelete`（4 例） |
| AC3 无人数/报名者字段 | `app/models/site_event_view.py:63`（20 列白名单）、`:90`（禁用清单） | `tests/test_site_event_sync.py:229` `TestAC3NoSignupColumns`（7 例）、`tests/test_public_api.py`（2 例） |
| AC4 连续 3 次失败 1 条告警 | `app/sync/event_sync.py:138-186`（计数、`alerted_at` 去重、`extra.alert=True`） | `tests/test_site_event_sync.py:329` `TestAC4FailureAlert`（4 例） |

## 9. 已知限制

- 活动模块为**接口桩**（`MockEventSource`），未接真实上游；对接点见第 6 节。
- 调度为 cron / 进程内线程，未接 Redis 分布式锁：多副本同时跑会重复同步（数据幂等，但日志重复）。生产建议单副本或加 Redis 锁。
- `capacity_status` 由上游直接给出；本单**不实现**「按报名人数算余位」的规则（且任何人数都不得落库）。
- 官网读接口为公开只读，`org_id` / `site_id` 由调用方传入，未加鉴权（与「公开读模型」定位一致）。
- 本单不含前端页面，仅数据侧与接口。
- 测试数据全部虚构（`evt-demo-*`、`示例会所`），无真实企业/个人信息。
