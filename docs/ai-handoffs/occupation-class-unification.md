# 职业类别口径统一（occupation-class-unification）

- task_id: `occupation-class-unification`
- owner: `Claude Code`
- status: `review`
- branch: `main`（工作区未提交，等评审后由编排方统一提交）
- worktree: `Demo/`
- base_commit: `866f9c2`
- migration_owner: `yes`
- depends_on: `openapi-p3b-drop-plaintext`（head `a3c7e1b9d402`）
- last_updated: 2026-12-01

## 目标

把「职业类别」从散落 6 处的字面量 + 静默兜底，收口成一份词表 + 一张定价决策表：

1. 词表单一来源：后端 `backend/core/occupation.py`，前端镜像 `web/src/utils/occupation.ts`，
   两边由测试锁死。定价键只有 `1-3类 / 4类 / 5类 / 超5类`，`待定` 是状态值、永不作定价键；
   历史遗留的 `3类` 从代码和数据里彻底消灭。
2. 定价不再静默按底价算钱：定不出档时按「这个数字最终去哪里」分三档处理
   —— 落库/结算/对外发送 → 409；导出文件 → 回底价 + 文件里新增「定价异常」列；
   交互式 JSON 列表 → 回底价 + 行上 `pricing_error` + 前端红字。
3. 三张表加 CHECK 约束，脏值进不去；存量数据由迁移规范化。

## 范围

- 允许修改：`backend/core|models|schemas|services|routers`、`backend/migrations_alembic`、
  `web/src`、`tests/`、`docs/`、`knowledge/registry/db.md`
- 明确不修改：`miniprogram/`（含已有他人未提交改动的 `project.config.json`）、
  `java-backend/`（规格列为 out of scope，其 Flyway 分叉自行维护）
  ↑ **已被后续追加修正（2026-12-02）**：用户在主改动上线后另外点名要修 Java 孪生 bug，
  所以 `java-backend/` 后来还是改了。见文末「已补完（2026-12-02）」一节。

## 公共文件与模块

- 计划修改（均为串行类公共模块，本次独占）：`services/pricing.py`、`services/policies.py`、
  `services/commissions.py`、`services/insurer_settlement.py` 调用口径、`routers/reports.py`、
  `routers/insured.py`、`routers/enrollment.py`、`routers/positions.py`、Alembic 迁移
- 已确认与其他活动任务重叠：无
- 处理方式：n/a

## 数据库与 API

- 迁移：`b8f3c6d9e41a_occupation_class_unify.py`（down_revision `a3c7e1b9d402`，单一 head）
  - 数据规范化（三张表）：`'3类' → '1-3类'`；`work_positions` / `insured_people` 的
    NULL / 空串 / 未知值 → `'待定'`
  - `plan_tiers` 不允许 `待定`：规范化只做 `3类` 一项，**其余未知值一律中止迁移**
    （在线执行时 `RuntimeError` 列出 offending id），因为分档价是钱，不能替人猜档位
  - 三条 CHECK 经 `op.batch_alter_table` 添加（SQLite 不支持 ADD CONSTRAINT），
    约束文本与 model `__table_args__` 共用 `occupation_class_check()` 生成，不写两遍
  - 离线 SQLite 模式按仓内先例（`d5a4c12f7b91`）跳过 batch 改表并打印提示
  - `downgrade` 只删三条约束；数据规范化是单向的（无法还原「原来是空还是 3 类」），已在文件头注明
- API 契约：
  - 新增响应字段（新增，不改既有列序）：`GET /api/insured` 行、报表 JSON 行、`policy_dict`
    增加 `pricing_error: str`（正常为空串）
  - 导出文件新增**末列**「定价异常」：`GET /enrollment/export` CSV 与保单人员明细 xlsx，
    各自两份按角色分叉的表头都加（共 4 份）；另加在保费明细 xlsx（见下方「偏离」）
  - 新增 409：参保冻结、保司累计/月度结算、佣金计提、保费消耗、两个对外邮件端点
  - `POST /enrollment/email`、`/enrollment/email-aggregate` 改为**整批预检**：先把全批人员
    跑一遍严格定价，异常则一次性 409 并逐人列出（上限 20 人，超出附「等 N 人」），
    邮件要么全对要么不发
  - 岗位核保通过时新增 400 闸口：定不出价的类别不许「定类通过」
  - `PersonIn.occupation_class` 字段删除（原默认 `"3类"` 在 6 条路径里有 5 条是谎话；
    未开 `extra='forbid'`，老客户端继续传不会报错，只是被忽略）
- 兼容性：`/openapi/v1` 的 409 由既有信封映射成 `E_BIZ=42200`，未新增 handler；
  无新依赖、无新环境变量

## 提交

- 未提交（按编排方要求，评审通过后统一提交）

## 验证

- `[x]` Python 测试：`for f in tests/*.py; do python3 "$f"; done` → `total=80 failed=0`
  （新增 4 个文件：`occupation_class_single_source_test.py`、
  `occupation_class_pricing_test.py`、`occupation_class_constraint_test.py`、
  返工新增的 `occupation_class_rework_test.py`，76 → 80）
- `[x]` Web 构建：`cd web && npm run build` exit 0（`vue-tsc -b && vite build`）
- `[x]` 红→绿（前端镜像）：把 `occupation.ts` 的 `超5类` 改成 `超五类` → 守卫测试报
  「前后端职业等级词表不一致」；还原 → 全绿
- `[x]` 红→绿（核心计费缺陷）：把 `_price_or_error` 换回「定不出档就静默回落底价」→
  `occupation_class_pricing_test.py` 报「必须抛 409，却返回了 50.0（静默兜底又回来了）」；
  还原 → 全绿
- `[x]` `python3 -m compileall -q backend`、`git diff --check` 均干净
- `[x]` `alembic heads` 仍是单一 head `b8f3c6d9e41a`
- `[x]` 离线 SQL：`alembic upgrade --sql a3c7e1b9d402:head` 在 SQLite 与 PostgreSQL
  两种 URL 下均 exit 0；PG 口径下生成三条 `ALTER TABLE ... ADD CONSTRAINT`
- `[x]` 带数据的 SQLite 真实 upgrade：`tests/openapi_compliance_smoke.py` 的存量库塞进
  代表性脏值（`3类` / NULL / 空串 / 未知值 / `待定`），断言逐行规范化结果 + CHECK 落地
- `[ ]` **真实 PostgreSQL 执行（硬门槛，未做）**：按 Demo/CLAUDE.md，新迁移合并前必须在真实
  PG 上跑一次带数据的 upgrade。本次由编排方在本地 PG 16 容器执行，不属本实现步骤
- `[x]` Java 测试：`mvn -B test` 25/25 绿（2026-12-02 补完 Java 孪生 bug 后）
- `[ ]` 小程序检查/预览：未跑（`miniprogram/` 未改动，且其 `project.config.json`
  有他人未提交改动，本次完全未碰）
- `[ ]` 权限反向测试：沿用既有 security/openapi smoke（未新增权限面）

## 返工（评审 changes_requested → F1–F6）

评审在 `.orchestrate/verify/step-5-attempt-1.log` 里核实了 6 条缺陷，本次代码修完（无新迁移）：

- **F1 严格档 409 打死全企业循环、文案不指名**：`services/pricing.py` 新增
  `pricing_subject_for_person()`（人员标识前缀，唯一一份），四个手里有 person 的严格档
  调用点（`policies.py`、`commissions.py`、`insurer_settlement.py` x2）一律传
  `subject=`；`services/policies.py` 新增 `premium_account_view_or_error()` 把失败
  局部化到一家企业，四个遍历全部企业的调用点（`routers/enterprises.py`、
  `routers/dashboard.py`、`routers/reports.py::billing`、`services/termination_scan.py`）
  改用它。三个读接口出「金额不可用（null）+ pricing_error」，**不拿 0 冒充余额**；
  欠费扫描跳过这家企业（不拿不可信的数字自动停保），异常挂在
  `ShortfallScanResult.pricing_errors` 上（list 子类，老调用点完全透明）。
- **F2 开票静默少收**：`routers/invoices.py` 抽出 `_premium_month_total()`，
  `GET /invoices/monthly-summary` 的 `premium` 下返回 `pricing_errors`；
  `POST /invoices` 在 `account='premium'` 时服务端复核并 409；前端
  `FinanceView.vue` 显示异常并禁用「提交申请」。
- **F3「0 档 → 1 档」覆盖闸门**：`services/pricing.py::assert_tier_insert_keeps_coverage()`，
  由 `routers/plans.py::add_plan_tier` 调用。**只管 0 档产品加第一档**（已有分档价的
  产品再加档只会缩小缺口，一律放行），缺档时 409 列出缺哪些类别、各影响几人。
  生产当前 `plan_tiers`=0 行、在保人=0，这道闸门今天挡不住任何人。
- **F7 闸门的出路（自查补做）**：F3 第一版的报错让管理员「一并补齐这些类别」，而
  `POST /plan-tiers` 当时只收单条——0 档产品若有两个以上在保类别，第一档永远加不进去，
  报错指示的动作做不到。现在该接口同时收单条与数组（`PlanTierIn | list[PlanTierIn]`，
  返回形状跟请求形状走，单条契约与 `/openapi/v1` 一字未动），闸门按**本次新增类别的并集**
  一次性校验，整批在一个事务里落库（半截落库等于造出它刚拦下的那种缺档）。
  数组路径的 400：空表、混不同 `plan_id`、同一类别重复。前端
  `PlansAdminView.vue` 的「类别价格」弹窗把单行表单改成可增删的待提交表
  （「+ 再加一档」/「移除」），档位选项仍只来自 `utils/occupation.ts`。
  注意 `pricing.py` 里这个参数叫 `incoming_classes` 而非复数的类别区间字段名——
  AC8(d) 用全文子串断言禁止那个词进 pricing.py，同名会让人把展示标签当成定价键。

### 第二轮独立复审（step 8）坐实并修掉的

- **H1 待生效人员对覆盖闸门隐身**（`services/pricing.py`）：闸门原来按
  `PolicyMember.effective_at <= now` 统计在保类别，而**次日生效是默认承保模式**
  （`policy_members.earliest_effective_at` 在 `next_day` 下返回次日零点）。于是今天入保
  的人今天对闸门不可见：闸门放行 → 次日该人生效 → 定不出价，这家企业的保费账户、
  发票、欠费扫描一起变不可用。修法：去掉 `effective_at` 条件，只排除「已停保完的」。
  待生效的人同样是必须能定出价的人。
- **H2 换岗 = 事后改类别，这条路上一个校验都没有**（`routers/insured.py::update_person`）：
  岗位审核的 `_assert_class_priceable` 保证的是「岗位在**它自己的产品**下可定价」。
  把一个在保的人指到另一个已审批岗位，他的既有 `PolicyMember` 仍挂在原产品上，于是
  产生「原产品定不出这个新类别」的组合。**触发者是企业端 HR，而补分档价只有总后台有**
  ——企业把自己账户弄坏后无法自救，这个不对称是把它定成 400（输入错误）的理由。
  新守卫 `services/policies.py::assert_class_change_keeps_pricing`，同样不按
  `effective_at` 过滤。批量导入的复用行够不到这个洞：那条路要求 `existing.status=='stopped'`。
- **M1 `subject=` 漏了第五处**（`services/policy_members.py`）：批量导入 apply 循环与
  `PATCH /insured/{id}/status` 共用这条路，不带人员标识的 409 在 N 行文件里找不到是谁。
- **M3 定价文案把姓名带进了范围收窄不严的两个接口**（`routers/enterprises.py`、
  `routers/reports.py`）：`GET /api/enterprises` 与 `GET /api/billing` 只做了
  `if user.role == "enterprise" and user.enterprise_id` 的范围收窄，**路由上没有
  `require_role`**。余额泄漏是既存问题；但 F1 新增的 `参保人「张三」(id=1)` 把泄漏面
  扩大到了他人企业的参保人姓名——这是本次改动造成的，本次自己收掉：
  `services/policies.py::pricing_error_for_viewer` 只对总后台和本企业给姓名，
  其他看不到这家单位的账号看通用文案。

  ⚠️ **复审给的可达性前提是错的，step 9 冒烟用真实 HTTP 否证了它。** 复审（以及我
  照它写的那条回归测试，因为是直接调函数、绕过了依赖链）说「业务员/保司登录后拿到的是
  全部企业的行」。实际上 `core/security.py:61-62` 在 `current_user` 里用全局白名单把这
  两个角色整体挡在这两个接口之外（`SALESPERSON_ALLOWED_PATHS` /
  `INSURER_ALLOWED_PATHS` 都不含 `/api/enterprises`、`/api/billing`），真实请求拿到的是
  403「业务员账号仅可访问业务员工作台相关接口」。**真正可达的路只有一条**：角色为
  `enterprise` 但 `enterprise_id` 为空的账号——收窄条件带了 `and user.enterprise_id`，
  它为假就不加 `where`，于是看到全部企业的行。这条已在 step 9 用真实 HTTP 双向验过
  （该账号拿通用文案、总后台拿点名全文），见
  `.orchestrate/verify/step-9-attempt-1.log` flow 6 / 6b。

  **刻意没做的事**：没给这两个接口补 `require_role`，也没动那个 `and user.enterprise_id`
  收窄条件。把它改成「enterprise 角色一律按自己企业收窄（空就返回空）」是正确方向，但那是
  既有的权限语义，会影响在用页面，须由人拍板，不该由一次定价返工顺手改掉。
- **M4 降级吞的是「任意 409」**（`services/policies.py`）：逐企业降级原来捕
  `status_code==409`。今天只有定价会抛 409 所以行为正确，但将来谁在同一条链上加一个
  别的 409，会被贴上「定价异常」标签、三个金额置 None，真正的原因被改写。新增可判定
  标记 `services/pricing.py::PricingUnavailable`，降级只捕这一类。
- **M5 联合体从未被真的 POST 过**：`occupation_class_rework_test.py` 是把
  `add_plan_tier(...)` 当普通函数直接调的，FastAPI 的请求体联合解析在测试里一次没执行。
  新增 `tests/plan_tiers_http_contract_test.py`（5 个用例，走 TestClient 发真请求）。
  同时钉住一笔**刻意接受的形状变化**：联合体让单对象的 422 `detail` 从 1 条变 2 条、
  `loc` 里多出分支名（`PlanTierIn` / `list[PlanTierIn]`）。本仓唯一客户端
  （`web/src/api/client.ts:25`）整体取 `data.detail` 从不读 `loc`，`/openapi/v1` 下也
  不存在这个端点，所以没有真实消费者；测试里有一条断言会在前端开始读 `loc` 时变红。
- **L2 使用费账户行缺 `pricing_error` 键**（`routers/reports.py`）：同一数组里行形状不一致，
  将来 `row.pricing_error` 做判定会踩空。补 `""`。
- **L3 约束文本的转义有两份实现**：`core/occupation.py` 直接 f-string 拼单引号、迁移脚本
  的 `_quoted()` 按 SQL 规则双写。今天词表里没有引号所以结果相同，但与「唯一来源」的
  声明相悖。收敛成 `core/occupation.py::sql_quoted_classes`，迁移脚本复用它。

### ✅ 已补完（2026-12-02）：Java 重写里那份同一个 bug 的副本

**原状**（`java-backend/.../plan/PricingService.java:23-29`）：

```java
public double planPriceForClass(InsurancePlan plan, String occupationClass) {
    if (occupationClass != null && !occupationClass.isBlank()) {
        PlanTier tier = planTierMapper.findActiveTier(plan.getId(), occupationClass);
        if (tier != null) return tier.getPrice();
    }
    return plan.getPrice();      // ← 查不到分档价就静默回落基准价
}
```

这正是 Python 侧修掉的那个计费错误，一行不差。`java-backend` 是**并行的 Java 重写、
未上线**，所以它从来不是生产计费错误；但只要有人把 Java 切上生产，错误就原样回来。
2026-12-02 已按 Python 的口径补完，不再留给下一个人。

**照搬了 Python 的「一张决策表、三个入口」**（`backend/services/pricing.py` 是权威）：

| 入口 | 行为 | 用在哪 |
| --- | --- | --- |
| `planPriceForClass(plan, cls, subject)` | 严格：定不出价就抛 `PricingUnavailableException`（409） | 会落库 / 结算 / 对外发出的钱 |
| `planPriceForClassDisplay(...)` | 返回 `PriceOrError`，逐行降级不炸整页 | 后台列表、导出 |
| `planPriceClassError(...)` | 只要错误文案，不要价格 | 前置校验闸口 |

关键一条：**产品完全没配分档价**（`countActiveTiers == 0`）是合法形态，走基准价；
**配了分档价但缺这一档**才是错误。这一条区分就是旧实现缺的东西。

新增：`common/OccupationClass.java`（Java 侧词表唯一来源，对齐
`backend/core/occupation.py`）、`common/PricingUnavailableException.java`、
`PlanTierMapper.countActiveTiers`、`InsuredPerson.pricingError`（序列化为
`pricing_error`，与 `web/src/api/types.ts` 已有字段对齐）。

8 个调用点逐个按 Python 的孪生位置定级，没有一刀切全严格——全严格会让一行坏数据打死
整个后台列表页，正是 Python 刻意避开的那种失败。其中
`EnrollmentController.rowFor` 定为严格，因为它喂的是 `/enrollment/email`，那是发给保司的件。

**验证**：`mvn -B test` 25/25 绿（新增 `OccupationClassPricingTest` 11 条）。做过
红→绿反验：把决策表第 4 行换成静默回落后，5 条测试立刻失败，其中
`missingTierMustNotSilentlyReturnBasePrice` 报「缺分档价时竟然算出了价格 100.0」。

**⚠️ 关于「把三条 CHECK 补进 Flyway」这条旧建议 —— 原文的说法要改正：**
不能照字面做。生产的 Flyway **故意是关掉的**（`application.yml` prod profile
`spring.flyway.enabled: false`，commit db49f19），生产那三条 CHECK 是 Alembic
`b8f3c6d9e41a` 建的，已经在跑。所以新增的
`V6__occupation_class_unify.sql` **只服务 dev profile 的本地 H2**，文件头已写明这件事。
结构权威仍然只有 Python/Alembic 一个。

V6 做了实跑验证（证据：`.orchestrate/verify/step-13-java-twin-flyway.log`）：
全新库 V1→V6 全量通过；既有库到 V5 + 灌脏数据后增量跑 V6，`'3类'`→`'1-3类'`、
野值与空值→`'待定'`、合法值不动，三条 CHECK 就位且确实拦得住 `'3类'`/`'待定'` 进定价表。

**顺带修掉的既有问题**：`V5__p3b_id_number_crypto.sql` 的注释里写了 Flyway 占位符
写法（美元号加花括号）。Flyway 的占位符替换在解析之前执行、**不跳过注释**，所以从 V5
进来那天（commit 9cf57d9）起，dev profile 跑到 V5 就直接 `FlywayException` 挂掉——
只是没人在那之后起过 Java 应用，所以一直没暴露。本次改掉注释措辞（纯注释，SQL 语义不变）。

**原记的口径差已补完（2026-12-03）**：当初记的是「Python 有
`premium_account_view_or_error` 那种逐企业降级包装，Java 没有对应物」。补的时候发现
**不能原样搬**：Java 的 `RechargeService.PremiumAccountRow` 只有 `balance`，从不算
consumed/available，所以它根本不调定价、也不可能 409 —— 把那个包装函数搬过来就是一段
死代码。真正会 409 的是 `DashboardController` 自己那层 per-policy `calculatedPremium`
循环，和 `ReportsController.memberPrices` 的现算分支。所以做的是逐个站点对照：

| Java 站点 | 处置 | Python 对照 |
|---|---|---|
| `DashboardController` 逐企业保费燃烧率 | **逐企业降级**：`PolicyPricingService.enterprisePricingError()` 先把这家的在保保单过一遍，有异常就不出这家的保费账户行、不汇总余额，文案挂到 `DashboardData.premiumPricingErrors` | `routers/dashboard.py:50` |
| `DashboardController.screenProducts` 方案汇总 | **保持严格** | `dashboard.py:107` 同样严格 |
| `ReportsController.memberPrices` / `premiumDetails` | **逐行降级**：现算分支走 `PolicyPricingService.pricingForDisplay()`，`PremiumDetailRow` 末尾加 `pricingError`，xlsx 导出末列加「定价异常」 | `reports.py:55` `_member_prices`、`:233-241` 导出列 |
| `PolicyController` 保单列表 | **保持严格** | `reports.py:199` 同样严格 |

两处要注意的实现细节：

- **降级只能跳保费那一段，不能 `continue` 整家企业。** Python 的平台使用费预警在
  `account_rows` 循环之外，降级时照常产出；Java 原来是一个 for 循环贯穿两件事，
  用 `continue` 会把使用费预警一起吞掉。现在是把空列表喂给那一个循环。
- **文案分级在 Java 比 Python 更紧，是刻意的。** Python 的 `/dashboard` 带
  `require_role("admin","enterprise")`，所以那边直接上浮原文就已经安全；Java 的
  `DashboardController.dashboard` **没有** `Rbac.requireRole`（既存口径差，不是这次引入的），
  业务员/保司登录后也能打到。所以 Java 这条路一律过新增的 `common/PricingErrors.java`：
  admin 与本单位用户拿到的文案与 Python 逐字一致，Python 根本不放进来的角色拿到的是
  不含姓名的通用文案。只会更紧，不会更松。逐行那条刻意**不**分级，与 Python 一致 ——
  那句话本身不含姓名，而行里本来就有「被保险人」列。

证据：`.orchestrate/verify/step-15-java-per-enterprise-degrade.log`。
`mvn -B test` 37/37 绿（门槛从 25 升到 37），三个守卫逐个做过红→绿变异自检。
`web/` 不用改：Jackson 全局 SNAKE_CASE 产出的 `premium_pricing_errors` /
`pricing_error` 正是 `web/src/api/types.ts:478` 与
`web/src/views/dashboard/HomeView.vue:217` 已经在消费的字段名。

**补的时候新发现的一个独立缺口（记账，未修，与定价无关）**：Java 的账务报表
（`ReportsController` 的 billing 路径）完全没有 consumed / available 概念 ——
Python 的 `reports.py:263-269` 会按企业算出已消耗与可用余额并在定价异常时整行出 null，
Java 侧没有这部分功能。这不是定价 bug，是 Java 重写本身没做完。Java 切流前要补。

**另外**：`java-backend/data/baojing.mv.db`（7 月的本地 dev 库）停在 V3，且 V1 的
checksum 与当前 V1 文件不符（V1 后来被改过），已无法增量迁移。谁要在本地起 Java 应用，
先删掉这个文件重建。属本地残留，未动原文件。

### 复审提了、本次刻意不修的（留给人的决定 / 记账）

- **M2 佣金页没有逐行降级**（`services/commissions.py`）。账务侧有
  `premium_account_view_or_error` 的逐企业降级，佣金页没有同等待遇：一行坏数据打死整页。
  但 `commission_accrual` 只在冻结快照缺 `total_commission_amount` /
  `agent_commission_amount` 时才重算，而 `activate_person_policy` 写的快照是完整的——
  只有历史脏行或孤儿 `PolicyMember` 能触发。**生产当前在保人=0**，今天不可达。
  要修的话：复刻 `premium_account_view_or_error` 的形状。
- **M3 的另一半：`enterprise` 角色但 `enterprise_id` 为空的账号能看到全部企业的余额行**
  （`GET /api/enterprises`、`GET /api/billing`）。业务员/保司够不到这两个接口（全局白名单
  403，见上），所以范围比复审说的小，但这一条是真的、且已用真实 HTTP 复现。既存问题，不是
  本次引入；本次只把自己带进去的姓名收掉了，数字仍然可见。建议的修法是把收窄条件改成
  `if user.role == "enterprise":`（去掉 `and user.enterprise_id`，没绑企业就返回空），
  但这改的是既有权限语义，须人拍板。
- **L1 `待定` 是单向的**：业务表的 CHECK 允许 `待定`，但所有 Pydantic Literal 都禁止它，
  所以没有任何 API 路径能把一个已定级的岗位**退回**待定，只能走迁移或改库。这很可能
  是有意的（定类不可逆），但规格没写明，在此补记，免得下一个人当 bug 修。
- **L4 `PositionIn.occupation_class` 有默认值**：PATCH 岗位时省略该字段，模型会填成最低档
  `1-3类`，于是岗位被静默重分类，而 AC12 的闸门校验的正是这个被填出来的值。改动前的
  默认值是 `'3类'`，本次只换了值没换形状，所以不算新缺陷——但 AC12 建在这个形状上。
- **L5 本地已存在的 `data.db` 拿不到三条 CHECK**：`core/migrations.py` 未改，
  `create_all` 只建缺失的表。生产与 CI 都走 Alembic，影响只限本地开发会出现
  「我本地写得进去、线上拒」的困惑。
- **F4 `pricing_error` 只渲染了 1/3 处**：补 `views/reports/ReportsView.vue`（保费明细行）
  与 `views/policies/PolicyListView.vue`（保单列表），沿用 `WorkersView.vue` 的
  `.pricing-error` 红字样式。
- **F5 两处测试缺陷**：`occupation_class_pricing_test.py` 的 AC11e 改挂在 `flat` 产品上
  （原来与 AC11-2..5 共用 `tiered` 关系，409 来自别的路径，`commissions.py` 的孤儿分支
  零覆盖），并断言专属文案；删掉恒真的 `InsuredPerson.id.is_(None)` 断言。
  `occupation_class_single_source_test.py` 的 `test_ac8a` 去掉无意义的
  `replace("occupation_class_check", "")`（减的是函数名），改为扫全部四档 + 未定级值。
- **F6 结清 AC14**：见上方「生产只读盘点」；另把前端越权字面量扫描从两个值扩到全部
  四档（带引号匹配，未定级值不扫——它是常见中文词，会误报提示文案），实测零误报。

新增测试：`tests/occupation_class_rework_test.py`（F1/F2/F3 的行为验收，红→绿证据见
编排方步骤日志）。测试总数 79 → 80，仍 `failed=0`；`cd web && npm run build` exit 0。

## 风险、阻塞与下一动作

- **风险 1（最高）：存量数据里被规范化成 `待定` 的在保人员会让严格档 409。**
  规格刻意把 `待定` 定成「无条件报错，与产品有没有分档价无关」，而
  `policy_premium_consumed`（→ 企业保费账户 `available` → `termination_scan` 建待确认停保）
  属严格档。所以生产库里若有 `occupation_class` 为空、且在活跃保单里的人员，
  迁移后这条读路径会 409。上线前应先跑一次盘点：
  `SELECT p.id, p.name FROM insured_people p JOIN policy_members m ON m.person_id = p.id
   WHERE m.status = 'active' AND (p.occupation_class IS NULL OR p.occupation_class IN ('', '待定'));`
  有命中就先补定类再升级。
- 风险 2：`plan_tiers` 若有 4 档之外的未知值，迁移会**主动中止**（设计如此）。
  需要先看一眼 `SELECT DISTINCT occupation_class FROM plan_tiers;`。
- ~~风险 3：AC14 要求「若生产无产品使用 `1-3类` 这个展示区间，则删掉该下拉选项」，
  要不要真删由编排方按生产读数决定。~~ **已结清（返工 F6）**：编排方做了生产只读盘点，
  读数见下方「生产只读盘点」，无任何方案使用该展示区间，故已从
  `PLAN_OCCUPATION_RANGE_OPTIONS` 删除该选项，`PlansAdminView.vue` 的两处表单默认值
  改引 `PLAN_OCCUPATION_RANGE_OPTIONS[0]`，前端不再留任何手写区间字面量。

### 生产只读盘点（2026-12-01，编排方 ssh + psql，只读 SELECT）

| 对象 | 读数 |
| --- | --- |
| `insurance_plans` | id=1 雇主责任险 `occupation_classes='1-4类'`；id=2 蓝勤日结保 `occupation_classes='1-4类'` |
| `plan_tiers` | **0 行**（两个在售产品都处在「不分档、按基准价」的合法形态） |
| `work_positions` | `'1-3类'` x2（定价键，与上面的展示区间无关） |
| `insured_people` | 0 行；活跃保单 0 张 |

两条推论，直接决定了返工的优先级：
- 在保参保人为 0 → 严格档 409 今天的影响面为零（风险 1 暂不会发生）。
- `plan_tiers` 为 0 行 → 「0 档 → 1 档」那次跃迁是下一步必然踩到的雷，已在返工 F3 加闸门。
- 阻塞：无
- 下一动作（编排方）：① 本地 PG 16 容器上带数据跑一次 upgrade + downgrade；
  ② 按风险 1、2 的两条 SQL 盘点生产；③ 评审通过后统一提交。
