# 响帮帮无忧保（响无忧）代码库测绘 · 共享接缝版

- 测绘时间：2026-12-01
- 测绘基线：`Demo/` 内嵌独立 git 仓库，HEAD = `d850294`（2026-12-01，`fix(test): 修掉停保累计回归测试每月 1 号必失败的日期陷阱`）
- **工作区有未提交改动**：story-p3b「身份证明文列下线」正在飞行中（见 §11.1）。本测绘描述**工作区现状**，并在每处标注哪些是已提交、哪些是未提交。
- 下游用途：判断「人员画像 / 人岗匹配 / 岗位定价」能不能、以及从哪里接入跨产品共享模块
- 口径：**以代码为准**。文档与代码冲突时记在 §10；每条结论带 `文件:行号`。本次测绘只读，未改动任何代码。

---

## 0. 一句话结论

**响无忧不是一个"缺少画像/匹配/定价能力"的系统，而是一个把这三件事全部做成了"保险业务的内部计算"、并且已经把它们焊死在保险实体上的系统。**

- **岗位定价**：已经存在，但它定的不是"岗位值多少钱"，而是"这个人这张保单的保费与佣金怎么分"——`services/pricing.py` 的输出是 insurance_base / commission / policy_floor / platform_margin，**定价的主体是保险方案（InsurancePlan），不是岗位**。岗位只提供一个字符串 `occupation_class` 当查价的 key。→ **PRODUCT-SPECIFIC，不可共享**。
- **人岗匹配**：已经存在 `services/employment_matching.py`，但它做的是**身份对齐**（把外部 HR 系统报来的一行人，认到系统里哪个 `InsuredPerson`），不是**适配度评分**。没有权重、没有属性、没有分数，只有三级确定性阶梯 + `ambiguous` 兜底。→ **名字撞车，能力不存在**；真正要做的人岗匹配在这个代码库里**零基础**。
- **人员画像**：**不存在，而且连存放画像的地方都没有**。`InsuredPerson` 只有身份 + 状态 14 个字段，`occupation` 和 `occupation_class` 是从岗位**抄过来的**，不是人的属性。全库 grep `技能/证书/画像/skill/certificate/tag` 在 models/services/routers 下**零命中**。→ 共享模块必须**自带人员属性存储**，不能指望这里。

**最大的技术障碍不是技术栈冲突，是两套互不兼容的职业类别词表**，详见 §9.4。

---

## 1. 最关键的五个发现

### 🔴 发现一：职业类别有两套词表，而且 `plan_price_for_class` 对不上时静默兜底

| 位置 | 类型 | 取值 |
|---|---|---|
| `backend/models/insured.py:84` | `String(20)`，自由文本 | 默认 `"3类"` |
| `backend/schemas/insured.py:9` | **无 Literal 约束** | 默认 `"3类"` |
| `backend/models/position.py:17` | `String(30)`，自由文本 | 默认 `"待定"` |
| `backend/schemas/position.py:9,16` | `Literal["1-3类","4类","5类","超5类"]` | 默认 `"1-3类"` |
| `backend/models/plan.py:39`（PlanTier） | `String(30)` | — |
| `backend/schemas/plan.py:6`（PlanTierIn） | `Literal["1-3类","4类","5类","超5类"]` | — |
| `backend/models/plan.py:20`（InsurancePlan） | `String(100)`，自由文本 | 默认 `"1-4类"` |

**`"3类"` 不在任何一套 Literal 词表里。** 它是 `InsuredPerson` 和开放平台建人时的硬编码默认值（`backend/services/openapi/declarations.py:223` `occupation_class="3类"`）。只有在 `position is not None` 时才会被岗位值覆盖（`declarations.py:229-231`、`backend/routers/insured.py:212`）。

而查价这样写（`backend/services/pricing.py:11-15`）：

```python
def plan_price_for_class(session,plan,occupation_class:str="") -> float:
    if occupation_class:
        tier=session.scalar(select(PlanTier).where(PlanTier.plan_id==plan.id,PlanTier.occupation_class==occupation_class,PlanTier.status=='active').order_by(PlanTier.id.desc()))
        if tier: return float(tier.price or 0)
    return float(plan.price or 0)
```

**匹配不到 tier 不报错，静默回落到 `plan.price`。** 开发库 `data.db` 里这已经是现实：`plan_tiers` 只有 `4类` 一档，而 `insured_people` 里有 `超5类` 的人——这个人的保费正在走 `plan.price` 而不是分档价，而且没有任何信号。

**对共享定价模块的含义**：任何想复用 `plan_price_for_class` 的共享定价都会继承这个静默兜底；任何想往 `occupation_class` 里写新词表（技能等级、岗位画像标签）的设计都会**无声地把价格打回底价**。这是接入时第一个必须加断言的地方。

### 🔴 发现二：及时率引擎的业务时区默认值还是墨尔本，而核心时钟早就改回北京了

`backend/core/business_time.py:6-9` 有一条自带事故记录的修复：

```python
# 中国保险系统，业务时钟统一用北京时间（UTC+8）。之前默认 Australia/Melbourne
# （UTC+10/+11）导致 business_now() 与 UTC 存的 created_at 相差约 10 小时，表现为
# "添加时间与生效时间不一致"（保经云问题 7.15 第 1 条）。
BUSINESS_TIMEZONE = ZoneInfo(os.getenv("BUSINESS_TIMEZONE", "Asia/Shanghai"))
```

但 v4.2 及时率子系统**另起了一套时区解析**，默认值没跟着改：

- `backend/services/timeliness_rules.py:32` `_DEFAULT_TIMEZONE = "Australia/Melbourne"`
- `backend/services/timeliness_rules.py:44` `"business_timezone": os.getenv("BUSINESS_TIMEZONE", _DEFAULT_TIMEZONE)`
- `backend/services/timeliness_recalc.py:111` 无快照无方案时的兜底规则里**硬编码** `"business_timezone": "Australia/Melbourne"`

而 `BUSINESS_TIMEZONE` **在部署配置里根本没有设**：`render.yaml:9-47` 的 envVars 列表里没有它，`.env.example` 全文 35 行也没有它。

**后果**：生产环境下 `business_now()` 走北京时间，`normalize_enrollment()` / `normalize_termination()` 的"次日零点"走墨尔本时间，两者相差 2-3 小时。"应生效时刻"算错 2-3 小时，直接影响参保/停保及时率判定（timely / early / late 的边界就是这个时刻）和归责。`timeliness_rules.py:11-16` 的 docstring 解释了"为什么另起一套"（§8 要求时区进版本化规则），理由成立——但默认值抄的是修复**之前**的那个值。

这是本次测绘最意外的发现：一个被明确记录、明确修复、还在注释里警示后人的时区事故，在三个月后的新子系统里原样复发了。

### 🟠 发现三：「负向范围限定」不是四个漏洞，是一种贯穿全库的 98 处编码惯例

`backend/core/rbac.py:14-17`：

```python
def assert_enterprise_scope(user: User, enterprise_id: int, detail: str = "无权访问该单位数据") -> None:
    if user.role == "enterprise" and user.enterprise_id != enterprise_id:
        raise HTTPException(status_code=403, detail=detail)
```

`role in {"admin","salesperson","insurer"}` 一律放行。全库 `role == "enterprise"` 的条件分支共 **98 处**（`backend/routers` + `backend/services`），全部是同一形状。

最要紧的是：**代码库自己知道这件事，而且写在注释里**（`backend/core/security.py:14-21`）：

> Every other role check in this codebase is *negative* scoping ("if enterprise, restrict to own data; otherwise full access") which silently treats any role that isn't "enterprise" as admin-equivalent. That's safe only because "admin"/"enterprise" were the only roles that could ever reach past current_user(). salesperson accounts must NOT fall through those checks, so they're allowlisted here…

也就是说：**负向范围限定的安全性，不由 rbac.py 保证，而由 `current_user()` 里的路径白名单保证**。白名单一旦漏一条路径，就有一个越权。详见 §7.2。

### 🟠 发现四：Java 后端不是"运行时镜像"，是一个有自己迁移历史的废弃分叉

`Demo/CLAUDE.md:14` 写"`java-backend/`（Maven）是运行时**镜像**，只同步实体与 Mapper，**不建立第二套迁移历史**"。代码不是这样：

- `java-backend/pom.xml:42-47` 依赖 `flyway-core` + `flyway-database-postgresql`
- `java-backend/src/main/resources/db/migration/` 有 `V1__baseline.sql` ~ `V4__add_recharge_accounts.sql`，**这就是第二套迁移历史**
- 生产 profile 的 datasource 指向**同一个 `${DATABASE_URL}`**，且 `baseline-on-migrate: true`
- 有自己的 `@SpringBootApplication` 入口、自己的种子账号、并且自己 serve `web/dist`

同时它早已跟不上 Python 侧：`User` 没有 `wx_openid`，`WorkPosition` 没有扫码参保三列，`InsuredPerson` 没有 hash/cipher 两列，`OpenApiClient` **零实现**。最后一次实质改动 2026-07-25，而 Python 侧 HEAD 是 2026-12-01。

**结论：把 java-backend 当作废弃代码处理，不要为共享模块同步它。** 但必须注意：它的 Flyway 如果在生产库上跑起来，会和 Alembic 抢 `flyway_schema_history`/`alembic_version` 之外的 DDL 控制权。

### 🟡 发现五：`requirements.txt` 完全不锁版本，而生产容器开机就跑 `alembic upgrade head`

`Demo/requirements.txt` 13 行，**只有 `boto3>=1.34` 带约束，其余 12 个依赖全裸**。

`Dockerfile:17-18` 是 `pip install --no-cache-dir -r requirements.txt`，`Dockerfile:29` 是 `CMD alembic upgrade head && uvicorn …`。

也就是说：**每次重建镜像，FastAPI / SQLAlchemy / Alembic / pydantic 的版本都可能变，然后立刻对生产库执行 DDL。** 当前 `.venv` 里实际装的是 FastAPI 0.139.0 / SQLAlchemy 2.0.51 / Alembic 1.18.5 / pydantic 2.13.4 / starlette 1.3.1 / psycopg 3.3.4 / cryptography 49.0.0——这些是"碰巧装到的"，不是契约。

接入共享模块前这件事要先修，否则共享模块的依赖约束和主仓的"无约束"会在镜像里打架。

---

## 2. 规模与事实核对（任务书的三个数字全部需要修正）

| 任务书 | 实测 | 说明 |
|---|---|---|
| 258 个 Java 文件 | **130** 个真实 Java 文件 | `find . -name '*.java'` = 258，但其中 128 个是 `.claude/worktrees/{billing-header-wrap,continuous-employee-add,wechat-pay-hardening}` 里的副本 |
| 165 个前端文件 | 前端实际 **90** 个（`web/src`: 51 `.vue` + 39 `.ts`） | 165 这个数字其实是**后端 Python 文件数**（`find backend -name '*.py'` = 166，含 `__init__.py`）。小程序另有约 98 个源文件 |
| 12 个 SQL | **4** 个唯一 SQL，全部属于 Java Flyway | 12 = 4 × (`src/main/resources` + `target/classes` + worktree 副本)。**Python 侧零 `.sql` 文件** |

其他实测规模：

- 数据库表：**50 张**（`grep -rn "__tablename__" backend/models/` = 50）
- Alembic 迁移：**30 个**，单一 head = `a3c7e1b9d402`（注意：**第 30 个尚未提交**，见 §11.1）
- HTTP 端点：**231 个**（`@router.{get,post,put,patch,delete}`），分布在 34 个 router 文件 + 8 个 openapi router 文件
- 测试脚本：**76 个**（`tests/*.py`），**无 pytest**
- SPA 路由白名单：`_FRONTEND_ROUTES` 30 条

---

## 3. 技术栈与运行形态（证据 = 依赖与入口文件，非文档声明）

### 3.1 后端

| 项 | 值 | 证据 |
|---|---|---|
| 框架 | FastAPI 0.139.0（未锁） | `requirements.txt:1`；`.venv/.../fastapi-0.139.0.dist-info` |
| ASGI | uvicorn[standard] 0.51.0 | `requirements.txt:2` |
| ORM | SQLAlchemy 2.0.51，**2.0 新式声明**（`DeclarativeBase` / `Mapped[]` / `mapped_column`） | `requirements.txt:3`；`backend/models/timeliness.py:30` |
| 校验 | pydantic v2（2.13.4）+ pydantic-settings | `requirements.txt:4` |
| 迁移 | Alembic 1.18.5 | `requirements.txt:10`；`alembic.ini` 在仓库根 |
| PG 驱动 | psycopg 3.3.4（binary） | `requirements.txt:9` |
| 加密 | cryptography（Fernet）；passlib[bcrypt]；PyJWT | `requirements.txt:7,8,11` |
| 表格/二维码/对象存储 | openpyxl / qrcode[pil] / boto3>=1.34 | `requirements.txt:6,13,12` |
| Python | 3.13-slim | `Dockerfile:8` |
| **无** | Redis、Celery、任何消息队列 | `grep -ni "redis\|celery" requirements.txt` 零命中 |

### 3.2 前端（Web 管理端）

`web/package.json`：Vue **3.5.39** / Vite **8.1.1** / TypeScript **~6.0.2** / vue-router **5.1.0** / Pinia **3.0.4** / Element Plus **2.14.3** / ECharts **6.1.0** / axios 1.18.1 / marked 18.2.1。构建门槛 `npm run build` = `vue-tsc -b && vite build`（`web/package.json:8`），即**类型检查是合并硬门槛**。

### 3.3 Java 侧实际是什么

Spring Boot（`spring-boot-starter-parent`）+ Java **21** + MyBatis 3.0.3 + **Flyway** + spring-boot-starter-security（`java-backend/pom.xml:9,22,23,38,42-47,59`）。详见 §1 发现四与 §10。

### 3.4 三端如何共用一个后端

`backend/app.py` 一个进程承担四件事：

1. `/api/*` 业务接口 —— Vue 管理端 + 微信小程序**共用同一套**，同一套 JWT
2. 挂载并 serve `web/dist` —— SPA 走 `_FRONTEND_ROUTES` **显式白名单**，无通配回退
3. `/openapi/v1/*` 企业开放平台 —— **不走 `/api`、不走 JWT**，HMAC v2 签名（§8）
4. lifespan 里一条 asyncio tick 循环（`backend/app.py:39-41`），PG 上用 `pg_try_advisory_lock` 保证多实例只有一个在跑

启动顺序（`backend/app.py:20-29`，注释明确写"次序不可变"）：

```
Base.metadata.create_all(engine)
  → run_sqlite_bridge_migrations(s, DATABASE_URL)
  → seed_default_accounts(s)
  → migrate_premium_balances(s)
```

这个 `startup()` 保留为模块级可独立调用，因为 **~70 个 smoke 都是 `from backend.app import startup; startup()`，属于测试契约**（`backend/app.py:21-24` 原注）。

生产则是 `alembic upgrade head` 先于 uvicorn（`Dockerfile:27-29`，注释解释了为什么不放在 startup 钩子里：多 worker/副本会在 DDL 上打架）。

**⚠️ 但 `create_all` 在生产也会跑。** 它对已存在的表是 no-op，但对"模型里有、Alembic 里没有"的新表**会直接在生产建出来**——这是模型与迁移历史静默漂移的通道，见 §11.3。

---

## 4. 数据模型

50 张表。完整表名清单（`grep -rn "__tablename__" backend/models/`）：

```
身份与范围  users  user_employer_scopes  audit_logs
企业与岗位  enterprises  actual_employers  work_positions  position_videos
            position_enroll_submissions
人员与保单  insured_people  policies  policy_members  pending_terminations
产品与定价  insurance_plans  plan_tiers
用工事实    employment_feedback_batches  employment_facts  employment_fact_matches
及时率      participation_operations  employment_timeliness_results  timeliness_outbox
佣金结算    agent_commissions  agent_commission_statements  agent_commission_statement_items
            agent_commission_payments  agent_commission_payment_allocations
资金账本    enterprise_premium_accounts  ledger_entries  payment_records
            recharge_requests  invoices
保司        insurers  insurer_accounts  insurer_account_links  insurer_monthly_settlements
理赔        claims  claim_documents  claim_timelines
集成        integration_api_keys  integration_nonces
开放平台    openapi_clients  openapi_declarations  openapi_declaration_items
            openapi_idempotency_keys  openapi_rate_counters  openapi_request_logs
            openapi_webhook_endpoints  openapi_webhook_deliveries  export_tasks
其他        enrollment_emails  system_settings
```

下面只展开共享模块必须挂靠的四类实体。

### 4.1 人员 `InsuredPerson`（`backend/models/insured.py:72-125`）

| 字段 | 类型 | 要点 |
|---|---|---|
| `id` | PK | |
| `enterprise_id` | FK enterprises | 租户键 |
| `name` | String(50) | |
| `phone` | String(30) | |
| `id_number_hash` | String(64), indexed | HMAC keyed digest，**精确查询唯一入口** |
| `id_number_cipher` | Text | Fernet 密文，仅供展示解密 |
| `id_number` | **描述符，非列**（`:80`） | `_IdNumberAccessor()`，详见 §11.1 |
| `occupation` | String(100) | **岗位名的副本** |
| `occupation_class` | String(20), default `"3类"` | **岗位职业类别的副本** |
| `position_id` | FK work_positions, nullable | **可空** |
| `status` | String(20), default `pending` | draft / pending / active / stopped … |
| `insurer_flag_reason` / `insurer_flagged_at` / `insurer_flagged_by` | — | 保司打标 |
| `policy_id` | FK policies, nullable | **不是保障期权威**，见 §4.1 警示 |
| `created_at` | DateTime | |

**人员一共就这 14 个业务字段，而且其中两个是岗位字段的拷贝。** 没有任何属性、技能、证书、经历、标签、评分列。

赋值点全部是"从岗位抄"：`backend/routers/insured.py:212`、`:327`、`:445`、`:546`、`:548`、`backend/routers/enroll_review.py:130`、`backend/services/openapi/declarations.py:229-231`。

**⚠️ 保障期权威红线**：`InsuredPerson.status` 和 `policy_id` **不得用于推断保障状态**。`backend/services/timeliness_recalc.py:116-118` 的注释写得很硬：

> `PolicyMember` 是保障期唯一权威（§8）；绝不从 `InsuredPerson.status` 或 `policy_id` 推断——`usage-coverage-authority-hotfix` 已经证明那种推断是错的。

保障期权威 = `PolicyMember.effective_at` / `terminated_at`（`backend/models/insured.py:144-161`，该表同时带 `rate_snapshot_json`、`endorsement_no`）。

### 4.2 岗位 `WorkPosition`（`backend/models/position.py:10-25`）

| 字段 | 要点 |
|---|---|
| `enterprise_id` | FK enterprises |
| `actual_employer_id` | FK actual_employers —— **真正的数据范围维度** |
| `actual_employer` | String，**反规范化的名字副本** |
| `name` | 岗位名 |
| `occupation_class` | String(30), default **`"待定"`** |
| `plan_id` | FK insurance_plans, nullable —— 岗位绑保险方案 |
| `status` | 审核状态 |
| `created_by` | FK users |
| `enable_personal_pay` / `enable_employer_pay` | 付费模式开关 |
| `enroll_token_version` | HMAC 签名的无状态扫码参保二维码撤销版本号 |

**岗位也没有任何能力/要求描述。** 岗位的全部语义是：属于哪个实际用工单位、叫什么、算哪一档保费、绑哪个方案、谁能扫码进来。

配套：`PositionVideo`、`PositionEnrollSubmission`（扫码参保审核队列，自带 `id_number_cipher` / `payment_mode` / `payment_status` / `review_status` / `insured_person_id` 回填）。

### 4.3 企业 `Enterprise` / `ActualEmployer` / `UserEmployerScope`（`backend/models/enterprise.py:1-91`）

- `Enterprise`：`name`、`kind`、`credit_code`、`status`、`agent_id`（业务员归属）、`premium_balance`、`usage_balance`、`usage_fee_daily` default `0.1`、`alert_days`、`usage_alert_threshold`
- `ActualEmployer`：`enterprise_id`、`name`、`credit_code` —— **一个投保单位下的多个实际用工单位**，这是全系统真正的数据切片维度
- `UserEmployerScope`：`user_id` / `enterprise_id` / `actual_employer_id` / `responsibility_type`(`primary|collaborator`) / `granted_by` / `revoked_at` / `status`，带 CHECK 约束和两个**部分唯一索引** `uq_scope_live_assignment`、`uq_scope_live_primary`（后者在 DB 层强制"一个实际用工单位同一时刻只能有一名有效主要负责人"）

### 4.4 用工事实 `employment_*`（`backend/models/employment.py:1-203`）

模块 docstring 就说明了三表拆分的理由，并写明"Identity numbers live here as ciphertext plus a keyed digest; plaintext only ever exists inside an import transaction (§6.4)"。

- **`EmploymentFeedbackBatch`** —— 上传/预览/确认三段生命周期；`ux_batch_confirmed_file` 部分唯一索引防重复确认；`confirm_token_digest` 绑定企业+上传人+文件哈希+预览版本且只能用一次
- **`EmploymentFact`** —— **append-only + 版本链**：`revision_no`、`previous_version_id`、`status` CHECK `active|superseded|pending_match|conflict|voided`。关键字段：`person_id`（**可空**，未匹配时为空）、`external_employee_no`、`external_employment_id`、`id_number_hash`、`id_number_cipher`、`person_name`、`actual_hire_at`、`actual_leave_at`、`feedback_reported_at`、`batch_id`、`source_event_id`（按企业的部分唯一索引做幂等）、索引 `ix_fact_scope_window`
- **`EmploymentFactMatch`** —— `match_status` `matched|pending|ambiguous|rejected`、`match_method` `external_employment_id|identity_hire|employee_no|manual`、候选与命中 person id、`confidence`
- **`IntegrationApiKey`** —— 自带 `allowed_employer_ids`，注释写明"**空表示该企业的全部实际用工单位**"（fail-open 语义，见 §11.5）
- **`IntegrationNonce`** —— 防重放

**⚠️ 这套能力建好了但没有数据**：开发库 `data.db` 里 `employment_facts` 与 `employment_fact_matches` 均为 **0 行**。（注意：这是开发库，不能据此推断生产库也是空的。）

### 4.5 及时率 `timeliness`（`backend/models/timeliness.py`）

- **`ParticipationOperation`**（`:39-60`）—— 冻结"谁在什么时候按哪套规则提交了什么"，**写一次永不更新**；`rule_snapshot_json` 存操作当时的规则快照
- **`EmploymentTimelinessResult`**（`:63-109`）—— **版本化而非可变**：重算是 supersede 旧行而不是改行。`ux_result_current` 部分唯一索引（`status='current'`）才是真正强制"一个幂等键只有一个当前结果"的东西，注释写明"the service alone could not survive a concurrent recalc"
- **`TimelinessOutbox`**（`:112-132`）—— `ux_outbox_live` 部分唯一索引保证同一事实只有一条在途任务

**注意：`ProductRuleVersion` 这张表不存在。** 规则版本化是用「`InsurancePlan` 现场快照成 JSON + 模块级 `RULE_VERSION` 常量」实现的（`backend/services/timeliness_rules.py:28,35-49`）。

---

## 5. 分层与边界（真实遵守度）

`Demo/CLAUDE.md:21` 声明的分层是 `routers/`（HTTP 与鉴权）→ `services/`（业务逻辑）→ `models/` + `schemas/`。

**实测：事务与审计边界事实上在 HTTP 层，不在 service 层。**

| 指标 | routers/ | services/ | 结论 |
|---|---|---|---|
| `.commit()` 调用 | 108 | 24（其中 16 个在 `services/openapi/` 基础设施里） | 事务边界在 router |
| `audit()` 调用 | 97 | 1 | 审计边界在 router |
| `response_model=` | 231 个端点里只有 **22 个**（9.5%），集中在 **4 个** router 文件 | — | 响应契约基本不存在 |

四个最大的 router（`insured.py`、`positions.py`、`enterprises.py`、`claims.py`）**`response_model` 用量为零**。

**这件事的直接后果**（见 §11.4）：`backend/services/serialization.py` 那 15 行的全局敏感列黑名单，只能拦住**走 `serialize()` 的**响应；手写 dict 的端点（即 90.5%）完全绕过它，而且**绕过时没有任何静态错误**。

`backend/core/` 横切能力 15 个文件：`config`、`db`、`security`（JWT + 角色路径闸门）、`rbac`（角色与企业范围）、`business_time`（业务时钟）、`audit`、`file_tokens`（短时签名下载）、`id_number`（哈希与加解密、两套脱敏）、`seed`、`migrations`（SQLite 兼容桥）等。

`backend/services/` 32 个模块，按域分：

- 参停保与保障期：`participation_lock`（使用费余额门禁）、`termination_scan`、`policies`、`policy_members`
- 定价与佣金：`pricing`、`commissions`、`accruals`、`ledger`、`agent_settlement`、`insurer_settlement`、`agent_portal_query`
- 范围：`employer_scopes`、`insurer_scope`、`plan_scope`、`operators`
- 用工事实：`employment_import`、`employment_facts`、`employment_matching`
- 及时率：`timeliness_rules`、`timeliness_engine`、`timeliness_recalc`、`timeliness_responsibility`、`timeliness_reporting`
- 基础：`serialization`、`spreadsheet`、`notify`、`ocr`、`claims`、`recharge`、`settings`
- 开放平台：`services/openapi/`（`auth`、`audit`、`background`、`declarations`、`export_tasks`、`idempotency`、`rate_limit`、`request_log`、`serializers`、`webhook_outbox`）

---

## 6. 认证与数据范围（RBAC）

### 6.1 真实机制

角色取值（`backend/models/user.py`）：`admin`（默认）/ `enterprise` / `salesperson` / `insurer`。企业内再分 `enterprise_role` CHECK `owner|project_manager`。另有 `insurer_id`、`is_owner`、`wx_openid`（unique）、`session_version`（改密/停用时 bump，使已签发 JWT 立即失效）。

`current_user()`（`backend/core/security.py:53-63`）的顺序：

```
解 JWT → 查 user → 校验 user.active → 校验 session_version → 校验角色在允许集合内
→ 按角色过路径闸门（salesperson / insurer 各自的 allowlist）
```

三组白名单：

- `SALESPERSON_ALLOWED_PATHS`（`:22`）、`SALESPERSON_ALLOWED_PREFIXES`（`:28`）
- `INSURER_ALLOWED_PATHS`（`:37`）、`INSURER_ALLOWED_PREFIXES`（`:41`）
- `INSURER_ALLOWED_SUFFIXES = ("/insurer-flag",)`（`:50`）—— **故意写成后缀而不是前缀**，这样保司能打标但够不到 `PATCH /api/insured/{id}`

`backend/core/rbac.py` 四个函数：`require_role(*roles)`（`:7-12`）、`assert_enterprise_scope`（`:14-17`）、`require_operator_manager`（`:20-25`，admin 或企业 owner）、`require_insurer_scope`（`:28-31`）。

### 6.2 🔴 陷阱：负向范围限定（必读）

**模式**：所有范围检查都写成"如果是 enterprise，限制到自己的数据；否则全放行"。

```python
# backend/core/rbac.py:14-17
def assert_enterprise_scope(user, enterprise_id, detail="无权访问该单位数据") -> None:
    if user.role == "enterprise" and user.enterprise_id != enterprise_id:
        raise HTTPException(403, detail)
```

→ **`admin` / `salesperson` / `insurer` 三个角色全部隐式信任、全部放行。**

同样形状的还有 `backend/services/insurer_scope.py:18-27`，它的 docstring 甚至把这件事当作设计声明：

```python
def assert_plan_belongs_to_insurer(session, user, plan_id) -> None:
    """role=='insurer' 专用越权检查：目标方案必须挂在自己 insurer_id 下。
    非 insurer 角色直接放行——这不是身份检查，是范围检查。"""
```

以及正向版本 `backend/services/employer_scopes.py:20-40` `allowed_employer_ids()`，它对 admin 和企业主管**返回 `None` 表示不限制**——又一个 fail-open 哨兵值。

**规模**：`role == "enterprise"` 的条件分支在 `backend/routers` + `backend/services` 下共 **98 处**。`assert_enterprise_scope` 的调用点只有 6 处（`routers/payments.py:37,106`、`routers/invoices.py:58,87,114`），剩下 90+ 处是**在 router 里手写同一个条件**。

**为什么还没全线崩**：`backend/core/security.py:14-21` 的注释说清楚了——

> That's safe only because "admin"/"enterprise" were the only roles that could ever reach past `current_user()`.

**安全性的真正承载者是 `current_user()` 里的路径白名单，不是 rbac.py。** 每新增一个角色、每放宽一条白名单路径，就新增一批潜在越权。上一轮的四个越权漏洞就是这个机制的产物。

**对共享模块的硬约束**：

1. 共享模块**绝不可以**复用 `assert_enterprise_scope` 当作范围保证。
2. 共享模块暴露的任何新端点，都必须在 `backend/core/security.py` 的白名单里**显式**决定每个角色能否到达——不写 = 对 salesperson/insurer 封闭（安全），但对 admin **默认全开**。
3. 共享模块应当用**正向范围**：先算出 `allowed_*_ids` 集合，再强制 join 过滤，缺省为空集而不是 `None`。

### 6.3 项目负责人（正向范围的唯一样板）

`backend/services/employer_scopes.py` 是全库唯一正向范围实现，可以作为共享模块的范本：

- `allowed_employer_ids()`（`:20-40`）：admin → `None`（不限）；企业主管 → `None`（不限，但必须绑定了 `enterprise_id`，否则 403）；`project_manager` → 从 `UserEmployerScope` 查 active 授权集合；**其他角色直接 403**（`:27-28`）
- `assert_employer_access()`（`:43-54`）：先查企业归属，再查授权集合
- `grant_employer_scope()` / `revoke_employer_scope()` / `replace_primary_manager()`：授权变更用"关旧+开新"保留历史，`replace_primary_manager` 用 `with_for_update()` 加行锁，并靠 DB 部分唯一索引兜并发（`:157-196`）

---

## 7. 开放平台 `/openapi/v1`

挂载点与 `/api` 完全分离，**不走 JWT**（`Demo/CLAUDE.md:15` 的描述与代码一致）。

### 7.1 认证（HMAC-SHA256 v2）

签名串 = `method\npath\ncanonical_query\ntimestamp\nnonce\nsha256(body)`。时钟容差 ±300s，nonce 落库防重放（唯一索引）。客户端 secret 用 **Fernet 加密存储**，支持 **7 天轮换宽限期**。

### 7.2 授权范围与 fail-open 语义

`backend/services/openapi/auth.py:59-66`：客户端的 `allowed_employer_ids` **为空时表示该企业的全部实际用工单位**。这与 `models/employment.py` 里 `IntegrationApiKey.allowed_employer_ids` 的注释一致，是一个一致的惯例——但它是 **fail-open**：授权表写坏/迁移漏数据，结果是"全开"而不是"全关"。接共享模块时必须把这条语义显式写进设计，不要照抄。

### 7.3 限流、幂等、异步、回调

- **限流**：DB 固定窗口计数（`openapi_rate_counters`），超限 429。**无 Redis**
- **幂等**：`openapi_idempotency_keys`，写接口按 Idempotency-Key 去重
- **异步导出**：`export_tasks` 表 + lifespan tick 循环驱动
- **Webhook outbox**：`openapi_webhook_endpoints` / `openapi_webhook_deliveries`，指数退避重试 + SSRF 防护
- **统一信封**：`{"code":0,"message","data","request_id"}`
- **审计**：`openapi_request_logs` 全量请求日志

### 7.4 管理面

签发/吊销密钥走 `backend/routers/openapi_admin.py`（`/api` + JWT），UI 在 `web/src/views/openapi/OpenApiClientsPanel.vue`。

### 7.5 申报单模型

开放平台的参保/停保是**异步申报单**：`openapi_declarations` + `openapi_declaration_items`。`services/openapi/declarations.py` 落库时复用 `/api/insured/batch-enroll` 的同一套 draft→pending 语义，并调 `record_operation(enrollment)` 写及时率快照（`:234-235`），机器操作用 `_machine_user()` 占位。

---

## 8. 共享接缝（本节最重要）

### 8.1 先说前提纠正

任务书把三件事并列为"要纳入跨产品共享模块的能力"。**代码里的实际情况是：三者的成熟度完全不同，而且其中两个和共享语义同名异义。**

| 共享模块候选 | 代码里有什么 | 实际语义 | 可共享性 |
|---|---|---|---|
| 人员画像 | **什么都没有** | — | 🟢 零冲突，但也零复用：必须自带存储 |
| 人岗匹配 | `services/employment_matching.py` | **身份对齐**（外部一行 ↔ 内部某人） | 🔴 同名异义，不可复用 |
| 岗位定价 | `services/pricing.py` + `plan_tiers` | **保费与佣金分配**（主体是保险方案） | 🔴 保险专属，不可上移 |

### 8.2 人员画像 —— 可以干净新建，但必须自带表

**接驳点：新表 FK → `insured_people.id`，不要动 `insured_people`。**

理由与证据：

1. `InsuredPerson` 只有 14 个业务字段，全是身份 + 状态（`backend/models/insured.py:72-125`）。
2. `occupation` / `occupation_class` **不是人的属性，是岗位属性的副本**，每次参保/复保/改岗都会被岗位值覆盖（`routers/insured.py:212`、`:327`、`:445`、`:546`、`:548`；`routers/enroll_review.py:130`；`services/openapi/declarations.py:229-231`）。**往这两列写画像数据会被下一次参保覆盖掉。**
3. 全库 grep `技能|证书|画像|skill|certificate|tag|profile` 在 `backend/models` / `services` / `routers` 下零命中。
4. `insured_people` 是 `users`/`enterprises` 之外被引用最多的表（`employment_facts`、`policy_members`、`claims`、`participation_operations`、`employment_timeliness_results`、`position_enroll_submissions`、`openapi_declaration_items` 都指向它）。**它是热点公共表，加列必须串行并走 Alembic**（§9）。

**裁决：SHARED（新建），不触碰现有人员表。**

### 8.3 人岗匹配 —— 名字撞车，能力为零

现有 `services/employment_matching.py`（110 行）做的是三级**确定性**阶梯：

```
external_employment_id  → confidence 1.0  method=external_employment_id
企业+实际用工单位+身份证哈希+入职时间 → 0.9  method=identity_hire
企业+实际用工单位+外部员工编号 → 0.7  method=employee_no
都不中 → pending / manual
```

第二级的真实 SQL（`backend/services/employment_matching.py`）：

```python
stmt = (select(InsuredPerson.id)
    .join(WorkPosition, InsuredPerson.position_id == WorkPosition.id)
    .where(InsuredPerson.enterprise_id == enterprise_id,
           WorkPosition.actual_employer_id == actual_employer_id,
           InsuredPerson.id_number_hash == id_hash(id_number)))
```

关键设计：`len(candidates) > 1` 时返回 `ambiguous` 并**立即停止**，不往下一级掉——注释给的理由是"a weaker rung agreeing by coincidence would paper over a real data-quality conflict"。返回 `MatchResult(status, method, person_id, confidence, reason)` NamedTuple。

**它匹配的是身份，不是适配度。没有评分、没有权重、没有属性比较。** `confidence` 是三个硬编码常数（1.0 / 0.9 / 0.7），表示"用哪一级规则认出来的"，不是"这个人多适合这个岗"。

**真正的人岗匹配在这个代码库里零基础**，因为两边都没有可匹配的内容：人没有能力属性（§8.2），岗位也没有要求属性（§4.2 —— 岗位只有名字、职业类别、绑定方案、付费开关）。

**裁决：PRODUCT-SPECIFIC（现有身份匹配留在响无忧，不要上移为共享"人岗匹配"）+ SHARED（新建）真正的适配匹配。两者必须用不同的名字，否则交接必然误读。**

**接入机制建议**：共享匹配模块消费 (人员画像表, 岗位要求表)，产出 (person_id, position_id, score, 解释)。它**可以**调用现有 `employment_matching` 来解决"外部报来的人是谁"，但绝不能反过来——现有模块不知道什么叫适配。

### 8.4 岗位定价 —— 不是岗位定价，不可上移

`services/pricing.py`（110 行）的实际职责：

- `plan_price_for_class(session, plan, occupation_class)`（`:11-15`）—— 按职业类别从 `plan_tiers` 查分档价，**查不到静默回落 `plan.price`**
- `pricing_snapshot(plan, relation, base_price)`（`:17-47`）—— 算出 `insurance_base` / `total_commission` / `policy_floor` / `profit` / `minimum_sale` / `sale` / `agent_commission` / `platform_margin`，支持 `rebate` 与 `price` 两种模式
- **三套方向相反的角色字段黑名单**：`_INTERNAL_PRICING_FIELDS`（`:61-74`，对企业屏蔽）、`_AGENT_INTERNAL_PRICING_FIELDS`（`:81`，业务员**保留** `minimum_sale_price`）、`_INSURER_HIDDEN_PRICING_FIELDS`（`:86-90`，对保司屏蔽**平台加价**而不是成本）；由 `_HIDDEN_PRICING_FIELDS_BY_ROLE`（`:92-96`）和 `strip_internal_pricing()`（`:98-101`）派发
- `validate_commission_price()`（`:103-110`）

**定价的主体是 `InsurancePlan`，不是 `WorkPosition`。** 岗位在整条链路里只贡献一个字符串 `occupation_class`。调用方全部是保险场景（`services/commissions.py:40`、`services/policies.py:34,60`、`services/policy_members.py:132`、`services/insurer_settlement.py:60,141`）。

而那三套互相矛盾的角色黑名单，是**保险经纪三方博弈**（平台 / 业务员 / 保司谁能看见谁的利润）的产物。这套语义**不能**上移到跨产品共享层——换一个产品，角色就不是这三个，"隐藏平台加价"也没有意义。

**裁决：PRODUCT-SPECIFIC。** 共享"岗位定价"如果要做，是另一件事（岗位的市场价/工价），只能**消费** `WorkPosition`，不能复用 `pricing.py`。

### 8.5 🔴 接入第一道障碍：职业类别词表

见 §1 发现一。对三个共享模块的具体影响：

- **人员画像**：想给人加"技能等级"就会想复用 `occupation_class`。**不要。** 它是岗位字段的副本，会被覆盖，而且它的词表有两套。
- **人岗匹配**：`occupation_class` 是目前唯一一个"人和岗都有"的可比字段，于是它看起来是天然的匹配维度。但人侧默认 `"3类"`（不在任何 Literal 里）、岗侧默认 `"待定"`、人侧 schema 无约束、岗侧 schema 有约束——**拿它做匹配等于拿一个没有约束的自由文本做 join**。
- **岗位定价**：`plan_price_for_class` 的静默兜底（`pricing.py:11-15`）会让词表不一致表现为"价格悄悄变成底价"而不是报错。开发库里已经发生：`plan_tiers` 只有 `4类` 一档，而人员里有 `超5类`。

**接入第一步建议（在任何设计动笔前）**：把职业类别抽成**单一枚举 + DB 约束**，`plan_price_for_class` 查不到档位时**抛错而不是兜底**，`InsuredPerson.occupation_class` 改为"从岗位派生的只读投影"或直接删除（改为 join 岗位）。这是一次会碰 `insured_people`、`work_positions`、`plan_tiers`、`pricing.py`、三个 schema 文件和一个 Alembic 迁移的改动，**全部在必须串行的公共区域内**（§9）。

### 8.6 可以安全复用的既有资产

| 资产 | 位置 | 为什么可以用 |
|---|---|---|
| 正向范围模型 | `services/employer_scopes.py`、`models/enterprise.py:UserEmployerScope` | 全库唯一正确的数据范围实现；`actual_employer_id` 是真正的切片维度 |
| append-only 版本化事实 | `models/employment.py:EmploymentFact` | 画像/匹配结果都需要"历史不可覆盖"，这里有现成范式（`revision_no` + `previous_version_id` + `superseded`） |
| 版本化结果 + outbox 重算 | `models/timeliness.py` 三张表 | 匹配分数也是"可重算的派生结果"，`ux_result_current` 部分唯一索引 + outbox 的组合可以直接照搬 |
| 身份证哈希+密文方案 | `core/id_number.py` | 画像涉及个人信息时的既成合规方案，两套脱敏（内部前6后4、对外前3后4） |
| 开放平台基础设施 | `services/openapi/{auth,idempotency,rate_limit,webhook_outbox,export_tasks}` | 共享模块若要对外提供接口，这套签名/幂等/限流/回调可整体复用 |
| 规则快照范式 | `services/timeliness_rules.py:35-49` | "规则随时间变、历史判定不能被改写"的正确做法 |

### 8.7 总裁决表

| 候选 | 裁决 | 理由（一句） | 接入机制 | 落地顺序 |
|---|---|---|---|---|
| **职业类别统一枚举** | **前置条件** | 两套词表 + 静默兜底，不先修则后面三件事都带病 | 新枚举 + DB CHECK + `plan_price_for_class` 改抛错 | **1（最先）** |
| 人员画像存储 | 🟢 **SHARED（新建）** | 现有人员表无任何属性列，且两列职业字段是岗位副本会被覆盖 | 新表 FK → `insured_people.id`，不改现有表 | 2 |
| 岗位要求存储 | 🟢 **SHARED（新建）** | 岗位同样无要求描述 | 新表 FK → `work_positions.id` | 2 |
| 适配度匹配 | 🟢 **SHARED（新建）** | 现有 matching 是身份对齐，与适配无关 | 消费画像表+要求表，产出 (person,position,score,解释) | 3 |
| 身份匹配 `employment_matching` | 🔴 **PRODUCT-SPECIFIC** | 三级阶梯绑死 `external_employment_id`/`id_number_hash`/`employee_no`，是用工事实导入的一部分 | 留在响无忧；共享层可**调用**不可**吸收** | — |
| 保费定价 `pricing.py` | 🔴 **PRODUCT-SPECIFIC** | 定价主体是 InsurancePlan；三套角色黑名单是保险经纪三方博弈 | 留在响无忧 | — |
| 数据范围 `employer_scopes` | 🟡 **SHARED-WITH-ADAPTER** | 模型（企业→实际用工单位→授权）通用，但函数签名绑 `User.role` 字面量 | 抽出 `allowed_scope_ids(principal)` 接口，响无忧提供适配器 | 2 |
| 事实/结果版本化范式 | 🟡 **SHARED-WITH-ADAPTER** | 范式通用，表结构保险专属 | 照搬 pattern，不复用表 | 伴随 2、3 |
| 开放平台基础设施 | 🟡 **SHARED-WITH-ADAPTER** | 签名/幂等/限流/outbox 通用，但 `allowed_employer_ids` 空=全开的 fail-open 语义必须改掉 | 抽库复用，范围语义改 fail-closed | 可选 |
| `assert_enterprise_scope` | ⛔ **不可复用** | 负向范围限定，对 admin/salesperson/insurer 全放行 | — | — |
| `java-backend` | ⛔ **不同步** | 废弃分叉，落后 4 个月，有自己的 Flyway 迁移史 | 不为共享模块同步 | — |

---

## 9. 必须串行修改的公共文件

权威来源：`docs/AI-DEVELOPMENT-PROTOCOL.md` §5（`:62-72`）与 §6（`:84-91`）。

### 9.1 九个必须串行的公共区域（原文）

1. 用户模型、登录、JWT、角色、租户和数据范围权限
2. Alembic 迁移、启动兼容迁移和数据库初始化
3. 参保、停保、生效规则、保费和有效天数计算
4. 返佣、业务员佣金、平台使用费、充值和账本
5. 首页、经营大屏、报表汇总
6. `backend/app.py`、模型/Schema 聚合入口
7. Web 公共类型、路由、导航和登录守卫
8. 小程序全局认证、API 地址和上传版本
9. Render 配置、生产环境变量和发布脚本

### 9.2 映射到共享模块会碰到的具体文件

| 区域 | 具体文件 | 共享模块为什么会碰 |
|---|---|---|
| 1 | `backend/models/user.py`、`backend/core/security.py`、`backend/core/rbac.py`、`backend/services/employer_scopes.py` | 新端点必须进 `security.py` 白名单；范围适配器要动 `employer_scopes` |
| 2 | `backend/migrations_alembic/versions/`、`backend/core/migrations.py`、`backend/core/db.py` | 画像表/要求表/匹配结果表都要新迁移 |
| 3 | `backend/services/pricing.py`、`backend/services/timeliness_rules.py`、`backend/core/business_time.py` | 职业类别统一会动 `pricing.py` |
| 6 | `backend/app.py`、`backend/models/__init__.py`、`backend/schemas/__init__.py` | 新模型必须在聚合入口注册，否则 `create_all` 看不到 |
| 7 | `web/src/types.ts`、`web/src/router/routes.ts`、`backend/app.py:_FRONTEND_ROUTES` | 新页面必须**同时**改 routes.ts 和 `_FRONTEND_ROUTES`（§11.6） |

### 9.3 迁移锁规则（§6，必须遵守）

- 同一时间只有一个 `active` 任务持有 `migration_owner: yes`
- 新迁移 `down_revision` 必须指向**最新已合并**的 head
- **已在共享或生产库跑过的迁移不得改写，只能追加修正迁移**
- **Python/Alembic 是唯一结构迁移来源**；Java 实体/Mapper/SQL 必须跟随同一结构（但见 §1 发现四：Java 侧事实上已经不跟了）
- 合并前必须验证空库初始化和旧库升级两条路径
- **新迁移合并前必须在真实 PostgreSQL 上跑一次**：`python3 scripts/pg_migration_check.py`（`Demo/CLAUDE.md:86-89`）

### 9.4 交接与协调机制

- 交接文件：`docs/ai-handoffs/<task>.md`，状态机 `planned|active|blocked|review|ready|merged|released|cancelled`（§3），**只有 `active` 可以改业务代码**
- 开始/恢复任务前必跑：`bash scripts/ai_coordination_check.sh`（只读预检，不得自动 reset/clean/commit/merge）
- 端口隔离：Claude 8001 / Codex 8010 / 合并后 main 8000（§8）
- 需升级给用户的情形（§12）：业务要求矛盾、不可逆迁移生产数据、真实资金/密钥、正式部署与微信提审、两种实现都会改变合同价格保障或考核结果
- 当前合并队列（§13）：① `recharge-accounts-phase-a` ② `role-timeliness-v42`（以①合并后的 main 为基线）③ 全量回归后统一部署

---

## 10. 文档与代码冲突清单（以代码为准）

| # | 文档声明 | 代码事实 | 严重度 |
|---|---|---|---|
| D1 | `CLAUDE.md:14`：java-backend 是运行时镜像，**不建立第二套迁移历史** | 有 `flyway-core` + `flyway-database-postgresql`（`pom.xml:42-47`）和 4 个 `V*.sql`，生产 profile 指向同一个 `${DATABASE_URL}` 且 `baseline-on-migrate: true` | 🔴 |
| D2 | `CLAUDE.md:13`：小程序默认连 `http://127.0.0.1:8001/api` | `miniprogram/app.js:3` 是 `https://bx.xbbzp.com/api`；`app.js:1-2` 并写明生产跑在自建 VPS、"Render 部署早已废弃无人维护" | 🔴 |
| D3 | `CLAUDE.md:24`：身份证 HMAC 哈希列 + Fernet 密文列，**ORM 双写** | 工作区已**删掉明文列**，`id_number` 改为描述符 `_IdNumberAccessor()`（`models/insured.py:80`）；未提交迁移 `a3c7e1b9d402_p3b_drop_plaintext_id_number.py` 执行 DROP。**不再是双写** | 🔴（未提交） |
| D4 | `SYSTEM-DESIGN-V4.2.md:52`：架构图含 **Redis（限流与任务协调）** | 无 Redis 依赖。限流是 DB 固定窗口（`openapi_rate_counters`），任务协调是 PG advisory lock（`app.py:39-41`） | 🟠 |
| D5 | `SYSTEM-DESIGN-V4.2.md:84`、§8：产品规则用 **`ProductRuleVersion`** 版本化模型 | 无此表。规则 = `InsurancePlan` 现场快照成 JSON + 模块级常量 `RULE_VERSION`（`services/timeliness_rules.py:28,35-49`） | 🟠 |
| D6 | `SYSTEM-DESIGN-V4.md` §7.3：`EnrollmentRequest` / `EnrollmentBatch` / `TerminationRequest` | 均不存在。实际是 `participation_operations` + `pending_terminations` | 🟠 |
| D7 | `SYSTEM-DESIGN-V4.md` §7.1、§7.5、§7.7：`Tenant`、`Account`、`BalanceSnapshot`、`OutboxEvent`、`ProductRateVersion`、`ProductRateTier` | 全部不存在。对应物是 `enterprises`、`enterprise_premium_accounts`、`ledger_entries`、`timeliness_outbox`、`plan_tiers` | 🟠 |
| D8 | `SYSTEM-DESIGN-V4.2.md:52`：架构图含独立 **Worker** 进程 | 无独立 worker。是 app 进程内的 asyncio tick 循环（`app.py:39-41`） | 🟡 |
| D9 | `SYSTEM-DESIGN-V4.2.md` §8：时区是版本化规则的一部分 | 规则里确实带 `business_timezone`，但**默认值与核心时钟不一致**（墨尔本 vs 上海），且 env 未设 → 见 §1 发现二 | 🔴 |
| D10 | 任务书：258 Java / 165 前端 / 12 SQL | 130 Java / 90 前端 / 4 唯一 SQL；165 其实是后端 Python 文件数 | 🟡 |
| D11 | `PRODUCT-DESIGN.md` §0 规划"业务员 SPA"、`SYSTEM-DESIGN-V4.2.md:46` 画三个 SPA | 只有**一个** Vue 应用（`web/`），业务员门户是其中的路由与视图（`routers/agent_portal.py` + `web/src/views/`） | 🟡 |

---

## 11. 陷阱与红线

### 11.1 🔴 身份证明文列正在下线，而且是未提交状态

`git status` 在 `Demo/` 内显示 story-p3b 的改动尚未提交。**本测绘记录的工作区状态：**

- `backend/models/insured.py:80`：`id_number = _IdNumberAccessor()` —— **不再是数据库列，是 Python 描述符**
- 描述符（`:17-69`）：`__get__` 返回 `obj.decrypted_id_number()`；`__set__` 同时写 `id_number_hash` 和 `id_number_cipher`；`__eq__` / `__ne__` / `like` / `ilike` / `in_` / `startswith` / `contains` **全部抛 `TypeError`**，注释理由是"静默查不到比报错危险得多"
- `decrypted_id_number()`（`:96-118`）：**无明文回退**，解密失败每进程只 error 级别打一次日志
- `core/id_number.py` 新增 `mask_id_number_openapi`（前3后4，长度 <8 全遮），从 `services/openapi/serializers.py` 上移到 core，使 SQLite 桥能共享同一套脱敏
- `models/openapi.py`：`OpenApiDeclarationItem.id_number` → **`id_number_masked`**（String(40)），申报快照只存脱敏值
- `services/openapi/declarations.py`：新增 `_masked_id()` 作为唯一写入闸口；`serialize_declaration_item` 直接输出 `item.id_number_masked`，**故意不再二次脱敏**——这样万一有完整号码漏进该列仍可被发现
- 未跟踪迁移 `a3c7e1b9d402_p3b_drop_plaintext_id_number.py`：DROP `insured_people.id_number`；重命名并就地脱敏 `openapi_declaration_items.id_number`；若有行只有明文没有密文则**拒绝执行**；内含一份**故意冻结**的脱敏函数副本

**红线**：

1. **任何对 `InsuredPerson.id_number` 的 SQL 比较都会在运行时抛 `TypeError`**。精确查询必须用 `InsuredPerson.id_number_hash == id_hash(value)`。
2. `ID_ENCRYPTION_KEY` 轮换 = 所有已存密文无法解密。`render.yaml:16-20` 的注释明确要求每环境设一次、**不得每次部署重新生成**。
3. 这些改动**未提交**。任何基于 `d850294` 的分支都看不到它们；任何新迁移的 `down_revision` 必须指向 `a3c7e1b9d402`（当前真 head），而不是 `e5f8a1c3d7b2`。

### 11.2 🔴 数据库迁移双轨

- **Alembic 是结构唯一权威**：`backend/migrations_alembic/versions/`，30 个版本，单一 head `a3c7e1b9d402`，`alembic.ini` 在仓库根
- **SQLite 运行时兼容桥**：`backend/core/migrations.py` 的 `run_sqlite_bridge_migrations()`，**dialect 守卫，只在 SQLite 上跑**
- **第三条**：`migrate_premium_balances()` **两种 dialect 都跑**

**红线**：新结构变更一律走 Alembic。往兼容桥里加结构 = PostgreSQL 上不存在该结构。

### 11.3 🔴 `create_all` 在生产也会执行 —— 模型/迁移漂移的静默通道

`backend/app.py:26` `Base.metadata.create_all(engine)` 在每次 startup 执行，**包括生产 PostgreSQL**。

对已存在的表是 no-op，但对"模型里有、Alembic 里没有"的**新表会直接在生产建出来**。于是：新增模型忘了写迁移，本地测试全绿、生产也能跑起来，只是这张表的结构从此不在迁移历史里——下一次有人写它的迁移就会撞上。

**红线**：共享模块的每张新表必须有对应 Alembic 迁移，并用 `scripts/pg_migration_check.py` 在真实 PG 上验过。

### 11.4 🔴 PostgreSQL 与 SQLite 的差异（已有生产事故）

`Demo/CLAUDE.md:86-89` 记录的事故：

> v4.2 Phase 2 的 `server_default=sa.text("1")` 在布尔列上通过了全部 SQLite 测试，却在生产部署时被 PostgreSQL 拒绝。**布尔列默认值一律用 `sa.true()`/`sa.false()`，不要用 `text("1")`。**

并且："SQLite 通过与离线 SQL 生成都**不足以**证明 PostgreSQL 可用：离线 SQL 只验证语法、不校验类型。"

闸门 = `python3 scripts/pg_migration_check.py`（需 Neon 凭据）。

补充发现：`backend/core/db.py:6` 的 `create_engine` 只设了 `check_same_thread`，**全库没有任何地方执行 `PRAGMA foreign_keys=ON`**（`grep -rn PRAGMA backend/` 的命中全部在 `core/migrations.py` 里，是 `PRAGMA table_info` 探列用的）。所以 **SQLite 下外键不强制、PG 下强制**，跨表删除行为在两个 dialect 下不一致。

### 11.5 🟠 序列化黑名单只有 15 行，而 90.5% 的端点绕过它

`backend/services/serialization.py` 全文 15 行：

```python
_EXCLUDED_COLUMNS = {"id_number", "id_number_hash", "id_number_cipher"}
```

注释记录了 H2/M1 事故（"保司端 review 接口即因此整列裸奔"）。`serialize()` 遍历 `obj.__table__.columns` 按列名过滤。

**问题**：231 个端点里只有 22 个用 `response_model`；绝大多数端点手工拼 dict，**完全绕过 `serialize()`，而且绕过时没有任何静态错误**。四个最大的 router（`insured.py`、`positions.py`、`enterprises.py`、`claims.py`）`response_model` 用量为零。

**红线**：共享模块一律用 `response_model`，不要手写 dict。

### 11.6 🟠 `_FRONTEND_ROUTES` 显式白名单

SPA 不走通配回退，`backend/app.py` 里的 `_FRONTEND_ROUTES` 是显式路由白名单（当前 30 条），配 `createWebHistory`。**新增 Web 路由必须同步加进白名单**，否则刷新页面 404。

实测当前 30 条与 `web/src/router/routes.ts` **零漂移**。

安全姿态同条：项目根/源码/`data.db`/`.env` 不得经 HTTP 触达；上传的岗位视频与理赔材料**不静态挂载**，只通过 `core/file_tokens.py` 的短时签名 URL 下载。

### 11.7 🟠 fail-open 的范围哨兵值（三处，语义一致但危险）

| 位置 | 哨兵 | 含义 |
|---|---|---|
| `services/openapi/auth.py:59-66` | `allowed_employer_ids` 为空 | 该企业**全部**实际用工单位 |
| `models/employment.py` `IntegrationApiKey` | 同上（注释明写） | 同上 |
| `services/employer_scopes.py:20-26` | 返回 `None` | **不限制** |

授权数据写坏或迁移漏数据，结果是"全开"而不是"全关"。共享模块应改为 fail-closed。

### 11.8 🟡 `miniprogram/` 不得随意改动

`Demo/CLAUDE.md:97`：未经用户对该次发布明确授权，**不上传或提交微信小程序**。`AI-DEVELOPMENT-PROTOCOL.md:71` 把"小程序全局认证、API 地址和上传版本"列为必须串行区域；`:110` 要求双方不得共用同一小程序上传版本。

### 11.9 🟡 分支与工作树陷阱

- `Demo/` 是**内嵌的独立 git 仓库**，与蓝图仓库的 git 状态无关。系统提示里看到的 `git status` 是蓝图仓库的，**不反映 Demo 的状态**——这就是 story-p3b 的飞行改动一开始不可见的原因。
- `.claude/worktrees/` 下有三个工作树（`billing-header-wrap`、`continuous-employee-add`、`wechat-pay-hardening`），它们的文件副本会污染所有 `find` / `grep` 统计。
- `AI-DEVELOPMENT-PROTOCOL.md:30` 明确："**不要把新工作树创建在仓库的 `.claude/`、`.codex/` 或其他子目录内**"——现存三个就是违反这条的遗留。

### 11.10 🟡 生产形态与 `render.yaml` 不一致

`render.yaml` 描述的是 Render 部署，但 `miniprogram/app.js:1-2` 写明生产跑在自建 VPS、Render 部署早已废弃。**`render.yaml` 不再描述生产环境**，不要据它推断生产配置。其中仍然有效的信息是那些注释记录的事故：

- `INTEGRATION_MODE` 曾写死 `value: mock`，导致每次 push 自动部署把面板上手动改的 `real` 冲回 `mock`（第三方对接反复"复发"回模拟模式），后改 `sync: false`（`:27-31`）
- Render 容器磁盘是临时的，上传文件必须走私有对象存储（R2/S3），否则每次部署丢文件（`:32-35`）
- `ID_ENCRYPTION_KEY` 必须每环境设一次、不得每次部署重新生成（`:16-20`）

### 11.11 🟡 外部服务默认 mock

`backend/providers.py` 统一封装保司 API、短信、邮件、支付；`INTEGRATION_MODE=mock|real` 切换，**默认 `mock`**（`.env.example:9`），不会向第三方发真实请求也不存密钥。

---

## 12. 测试现状

### 12.1 组织方式

`tests/` 下 **76 个独立脚本，没有 pytest**（`requirements.txt` 无 pytest；无 `conftest.py` / `pytest.ini` / `pyproject.toml`）。

每个文件**自带隔离的临时 SQLite**：在 import backend 之前先设 `os.environ["DATABASE_URL"]`（**48 个文件**这样做），所以 `python3 tests/xxx.py` 可以直接单跑。

三种驱动方式混用（实测）：

| 方式 | 文件数 |
|---|---|
| 直接 import backend 调函数 / 调 service | 47（`from backend.app import …`） |
| FastAPI `TestClient` | 12 |
| 起真实 uvicorn 子进程 | 6 |

**46 个测试文件引用 `startup`**（`from backend.app import startup; startup()`）—— `backend/app.py:21-24` 的注释把这一点声明为"测试契约的一部分"，**不可改动 `startup()` 的模块级可调用形态与四步次序**。（注释里写的"存量 ~70 个 smoke"是高估，实测 46；但结论不变。）

### 12.2 CLAUDE.md 推荐的五条基线

```bash
python3 tests/system_smoke.py             # 系统基线
python3 tests/security_smoke.py           # 安全/权限
python3 tests/participation_lock_smoke.py # 使用费锁定/待确认停保/保障期
python3 tests/recharge_smoke.py           # 充值账户
python3 tests/salesperson_portal_smoke.py # 业务员门户
```

### 12.3 覆盖了什么

重点覆盖：权限与越权反向测试（跨企业/跨实际用工单位/跨业务员）、使用费锁定与待确认停保、保障期生命周期、充值与账本、业务员门户与佣金、开放平台四期（签名、幂等、限流、申报、导出、webhook）、及时率引擎与归责、用工事实导入两阶段、身份证加密与脱敏。

`AI-DEVELOPMENT-PROTOCOL.md:125-133` 规定进入 `ready` 前的验证清单，包含"跨企业、跨实际工作单位、跨业务员的**越权反向测试**"和"导入模板与导出文件能够实际下载和打开"。

### 12.4 没覆盖什么（共享模块要注意）

- **没有 CI**：无 GitHub Actions / 无流水线配置。76 个脚本全靠人手跑或代理自觉跑。
- **没有统一 runner**：没有"一条命令跑全部"的入口，也没有覆盖率统计。
- **没有真 PostgreSQL 回归**：PG 只在 `scripts/pg_migration_check.py` 里验迁移，业务测试全在 SQLite 上。结合 §11.4 的事故与 §11.4 末尾的 `PRAGMA foreign_keys` 差异，**SQLite 全绿不代表 PG 可用**。
- **多个 router 零测试覆盖**（包括若干管理端 CRUD）。
- **前端**：只有 `vue-tsc -b` 类型检查当门槛，无单测、无 E2E。
- **Java 侧**：`mvn test` 存在，但 Java 已落后 4 个月（§1 发现四），其测试对当前结构无参考价值。

---

## 13. 证据索引

| 结论 | 证据 |
|---|---|
| FastAPI 单体，三端共用，开放平台独立挂载 | `backend/app.py`；`Demo/CLAUDE.md:9-15` |
| 依赖全不锁版本 | `Demo/requirements.txt`（13 行，仅 `boto3>=1.34` 有约束） |
| 实装版本 FastAPI 0.139.0 / SQLAlchemy 2.0.51 / Alembic 1.18.5 / pydantic 2.13.4 | `.venv/lib/*/site-packages/*.dist-info` |
| Vue 3.5.39 / Vite 8.1.1 / TS 6.0.2 / vue-router 5.1.0 | `web/package.json:11-31` |
| Java = Spring Boot + Java 21 + MyBatis 3.0.3 + Flyway + Security | `java-backend/pom.xml:9,22,23,38,42-47,59` |
| Java 有第二套迁移历史 | `java-backend/src/main/resources/db/migration/V1__baseline.sql`~`V4__add_recharge_accounts.sql` |
| 生产启动 = `alembic upgrade head && uvicorn` | `Dockerfile:27-29` |
| `create_all` 生产也跑 | `backend/app.py:26` |
| 启动四步次序不可变、是测试契约 | `backend/app.py:20-29`（注释 `:21-24`） |
| 50 张表 | `grep -rn "__tablename__" backend/models/` |
| 30 个 Alembic 迁移，head `a3c7e1b9d402` | `ls backend/migrations_alembic/versions/*.py`；第 30 个未跟踪 |
| 231 端点 / 22 个带 response_model（4 个文件） | `grep -rhoE '@router\.(get\|post\|put\|patch\|delete)' backend/routers` |
| 事务与审计边界在 router | `.commit()` 108:24；`audit()` 97:1 |
| 负向范围限定 | `backend/core/rbac.py:14-17`；98 处 `role == "enterprise"` 分支 |
| 代码库自述该陷阱 | `backend/core/security.py:14-21` |
| insurer 后缀白名单是刻意的 | `backend/core/security.py:50` `INSURER_ALLOWED_SUFFIXES = ("/insurer-flag",)` |
| 正向范围唯一样板 | `backend/services/employer_scopes.py:20-54,157-196` |
| 保司范围检查也是负向（但有声明） | `backend/services/insurer_scope.py:18-27` |
| 人员只有 14 个业务字段、无任何属性列 | `backend/models/insured.py:72-125`；grep 技能/证书/画像 零命中 |
| 人员职业字段是岗位副本 | `backend/routers/insured.py:212,327,445,546,548`；`routers/enroll_review.py:130`；`services/openapi/declarations.py:229-231` |
| 保障期权威是 PolicyMember，不得从 person.status 推断 | `backend/services/timeliness_recalc.py:116-118` |
| 岗位无要求描述 | `backend/models/position.py:10-25` |
| 两套职业类别词表 | `models/insured.py:84` / `schemas/insured.py:9` / `models/position.py:17` / `schemas/position.py:9,16` / `schemas/plan.py:6,7` / `models/plan.py:20,39` |
| `"3类"` 硬编码且不在任何 Literal 里 | `backend/services/openapi/declarations.py:223` |
| 查价静默兜底 | `backend/services/pricing.py:11-15` |
| 开发库已出现词表不匹配 | `data.db`：`plan_tiers` 仅 `4类`；`insured_people` 有 `超5类` |
| 定价三套相反角色黑名单 | `backend/services/pricing.py:61-74,81,86-90,92-96,98-101` |
| 匹配是身份对齐三级阶梯、ambiguous 即停 | `backend/services/employment_matching.py` |
| 用工事实 append-only 版本链 | `backend/models/employment.py`（`revision_no` / `previous_version_id` / status CHECK） |
| 用工事实开发库 0 行 | `data.db`：`employment_facts`、`employment_fact_matches` 均 0 |
| 及时率结果版本化 + 部分唯一索引 | `backend/models/timeliness.py:63-109`（`ux_result_current`） |
| outbox 单条在途 | `backend/models/timeliness.py:112-132`（`ux_outbox_live`） |
| 时区默认值分叉 | `core/business_time.py:6-9` vs `services/timeliness_rules.py:32,44` 与 `services/timeliness_recalc.py:111` |
| `BUSINESS_TIMEZONE` 未在部署配置设置 | `render.yaml:9-47`；`.env.example`（全文 35 行） |
| 无 ProductRuleVersion 表 | `grep -rn "class ProductRuleVersion" backend/` 零命中；规则在 `services/timeliness_rules.py:28,35-49` |
| 无 Redis / Celery / 独立 worker | `grep -ni "redis\|celery" requirements.txt` 零命中；`backend/app.py:39-41` |
| 开放平台 allowed_employer_ids 空=全开 | `backend/services/openapi/auth.py:59-66` |
| 序列化黑名单 15 行 | `backend/services/serialization.py:7` |
| 布尔默认值生产事故 | `Demo/CLAUDE.md:86-89` |
| 身份证明文列下线（未提交） | `backend/models/insured.py:17-69,80,96-118`；未跟踪迁移 `a3c7e1b9d402_p3b_drop_plaintext_id_number.py` |
| 必须串行的九个公共区域 | `docs/AI-DEVELOPMENT-PROTOCOL.md:62-72` |
| 迁移锁规则 | `docs/AI-DEVELOPMENT-PROTOCOL.md:84-91` |
| 后端过滤而非前端隐藏 | `docs/AI-DEVELOPMENT-PROTOCOL.md:96` |
| 76 个测试脚本、无 pytest、无 CI | `ls tests/*.py` = 76；无 `conftest.py`/`pytest.ini`/`pyproject.toml`；无 `.github/` 目录 |
| 测试驱动方式分布 46/47/12/6 | `grep -rl` over `tests/`（startup / from backend.app / TestClient / uvicorn） |
| SQLite 未开外键 | `backend/core/db.py:6`（`connect_args` 只设 `check_same_thread`，无 `PRAGMA foreign_keys`） |
| Java 生产 profile 指向同一个 DATABASE_URL 且 baseline-on-migrate | `java-backend/src/main/resources/application.yml:57-62` |
| `_FRONTEND_ROUTES` 30 条 | `backend/app.py`，与 `web/src/router/routes.ts` 零漂移 |
| 工作树污染统计 | `.claude/worktrees/{billing-header-wrap,continuous-employee-add,wechat-pay-hardening}` |
| 禁止在仓库子目录建工作树 | `docs/AI-DEVELOPMENT-PROTOCOL.md:30` |
| 小程序连生产 VPS、Render 已废弃 | `miniprogram/app.js:1-3` |
| INTEGRATION_MODE 曾被部署冲回 mock | `render.yaml:27-31` |

---

## 14. 本次测绘无法确定的事项

1. **生产库的真实数据量与分布。** 所有行数统计来自开发库 `data.db`。"用工事实 0 行""plan_tiers 只有一档"**只能说明开发库如此**，不能推断生产。接入前应在生产库上确认 `employment_facts` 是否有数据、`plan_tiers` 是否配全。
2. **生产库里 `occupation_class` 的实际取值分布。** §8.5 的词表问题严重度完全取决于此。如果生产里大量人员是 `"3类"`，则意味着大量保费正在走底价——这是一个需要立刻核对的财务口径问题，但本次测绘无权访问生产库。
3. **生产是否设置了 `BUSINESS_TIMEZONE`。** §1 发现二的影响取决于这一点。`render.yaml` 和 `.env.example` 都没有它，但生产已不在 Render（§11.10），自建 VPS 的环境变量本次无法查看。**这是接入前第一个要问运维的问题。**
4. **java-backend 的 Flyway 是否曾在生产库上执行过。** 若执行过，生产库里会有 `flyway_schema_history` 表，且部分 DDL 来源不在 Alembic 历史里。
5. **`docs/ai-handoffs/` 里 4 个 openapi 任务（p0~p3）与 story-p3b 的当前真实状态。** 文件 mtime 显示 openapi 四份是 11-22 更新，其余是 09-11；但状态字段与实际分支/工作树的对应关系需要跑 `scripts/ai_coordination_check.sh` 才能确认。本次测绘为只读，未执行该脚本（它会读取 git 状态但不改动，下次可以跑）。
6. **小程序 98 个源文件的具体业务覆盖面。** 本次只核对了 `app.js` 的全局认证与 API 地址，未逐页测绘。小程序属于必须串行区域，接入共享模块若涉及小程序端需单独测绘。
7. **`_FRONTEND_ROUTES` 之外是否还有其他前后端契约漂移点。** 本次只核对了路由白名单（零漂移），未系统比对 `web/src/types.ts` 与后端 schema。

---

## 15. 回答两个问题（300 字以内）

**最意外的发现**：一个被明确记录、明确修复、还在注释里警示后人的时区事故，在三个月后的新子系统里原样复发了。`core/business_time.py:6-9` 把默认时区从 `Australia/Melbourne` 改回 `Asia/Shanghai`，注释写明"相差约 10 小时"的事故经过；而 v4.2 及时率引擎另起的时区解析，默认值照抄了修复前的墨尔本（`timeliness_rules.py:32,44`、`timeliness_recalc.py:111` 硬编码），且 `BUSINESS_TIMEZONE` 在 `render.yaml` 和 `.env.example` 里都没设。结果是"应生效时刻"算错 2-3 小时，直接影响及时率判定与归责。

**人岗匹配最大的技术障碍**：不是技术栈，是**两边都没有可匹配的内容**。人员表 14 个字段全是身份+状态，`occupation`/`occupation_class` 是从岗位抄来的副本、每次参保被覆盖；岗位表也只有名字+职业类别+绑定方案。唯一"人和岗都有"的可比字段 `occupation_class` 还有两套互不兼容的词表（人侧默认 `"3类"` 不在任何 Literal 里、岗侧默认 `"待定"`），而 `plan_price_for_class` 对不上时**静默回落底价**。所以第一步不是建匹配算法，是先统一职业类别枚举并让查价改抛错。
