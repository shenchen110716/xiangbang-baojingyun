# 时效默认时区收敛到唯一来源

- **状态**：完成，已部署生产（2026-12-01 15:10，经用户明确授权）
- **提交**：`3e85b5e`
- **迁移**：无（纯代码改动，不涉及结构变更）

## 问题

`backend/services/timeliness_rules.py` 自带 `_DEFAULT_TIMEZONE = "Australia/Melbourne"`，
而 `backend/core/business_time.py` 的默认是 `Asia/Shanghai`——同一个系统里两套业务时钟，
**相差 10 小时**。

生产之所以没出事，纯粹是 `.env` 里设了 `BUSINESS_TIMEZONE=Asia/Shanghai` 把它兜住了。
也就是说这个洞**在生产看不见**，但任何没设该变量的环境（本地、CI、新装机器）算出来的
入离职时效判定都会差 10 小时。

更严重的一处：`timeliness_recalc.py` 的 `_rule_for()` **内联了一份自己的兜底规则 dict**，
里面硬编码 Melbourne 且**完全不读环境变量**。所以"没有冻结快照、也找不到产品"那条路径，
连 `.env` 都救不了它。

## 根因与修法

根因不是"有个常量写错了"，是**默认规则被抄成了两份**——`rule_snapshot()` 一份、
`_rule_for()` 一份，各写各的默认时区。只改 `timeliness_recalc.py:111` 是治标，
两份还会继续漂。

- `core/business_time.py` 导出 `BUSINESS_TIMEZONE_NAME`，成为时区名字的唯一来源
- `timeliness_rules._DEFAULT_TIMEZONE` 改为引用它
- 抽出 `default_rule_snapshot()`，`timeliness_recalc` 删掉内联副本改为复用
- `RULE_VERSION` 1 → 2：按该常量自身注释的约定（"算法口径变了就要 bump，
  让此前算出的结果变成可重算而不是悄悄过期"）

## 测试

3 个回归测试（`tests/timeliness_rules_test.py`），**都做了红→绿**：

| 红测 | 结果 |
|---|---|
| 把 `_DEFAULT_TIMEZONE` 改回 Melbourne | `test_default_timezone_is_the_business_clock_not_melbourne` 红 |
| 让 recalc 退回内联副本 | `test_recalc_uses_the_shared_fallback_not_its_own_copy` 红 |

> 注意：**只有静态守卫能抓住 recalc 重新长出自己的副本**。同源断言
> （`test_recalc_fallback_rule_cannot_drift_from_the_snapshot`）抓不住这一条——
> 它测的是共享函数，而共享函数本身一直是对的。两个测试覆盖不同的东西，不是重复。

门槛：Python **76/76**、`compileall` exit 0、`git diff --check` exit 0。
另已确认 Java 镜像、前端 `web/src`、小程序均**没有**第二份时区副本（§8 要求）。

## 部署记录

| 项 | 值 |
|---|---|
| 方式 | rsync `backend/`（`--exclude '.DS_Store'`）→ `systemctl restart` |
| 实际传输 | 恰好 3 个文件，无多余内容 |
| 中断 | ~4 秒（15:10:23 → 15:10:27） |
| 备份/回滚 | `tar xzf /root/backups/tzfix-predeploy-20261201-150939.code.tgz -C /opt/xbbzp-baojingyun/app && systemctl restart xbbzp-baojingyun.service`（763K，355 条目，已验证可读） |

**部署后对活目标的验证**——直接让线上那份代码自己把时区算出来：

```
BUSINESS_TIMEZONE_NAME = Asia/Shanghai
rule_snapshot 时区      = Asia/Shanghai
recalc 兜底规则时区      = Asia/Shanghai   <- 修复前是 Australia/Melbourne
两者一致                = True
RULE_VERSION           = 2
```

- 外部视角：`https://bx.xbbzp.com/` HTTP 200 且真的返回 SPA；
  `POST /api/auth/login` 错密码返回 **401 +「账号或密码错误」**（不是 500）。
- 数据与结构未受影响：`alembic=a3c7e1b9d402`、`enterprises=13`、`users=29`。
- 重启后 5 分钟日志错误命中 **0**，服务 `active`。

## 风险

生产影响为零：`participation_operations` / `employment_facts` /
`employment_timeliness_results` 当前均为 **0 行**，且生产本就设了
`BUSINESS_TIMEZONE=Asia/Shanghai`，**没有任何历史快照会被重新解释**。
`RULE_VERSION` 的 bump 因此也没有实际重算负担。
