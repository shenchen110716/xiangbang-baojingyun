"""unify occupation_class vocabulary: normalize legacy values, add CHECK constraints

Revision ID: b8f3c6d9e41a
Revises: a3c7e1b9d402
Create Date: 2026-12-01

职业类别词表收口（规格 docs/specs/occupation-class-unification.md §D7）。

两步，顺序不可交换：**先规范化存量数据，再加约束**。

规范化规则：
  work_positions / insured_people（业务表，允许"未定级"）
    - 历史值 '3类'  → 最低档（语义上 3 类落在最低档的区间内）
    - NULL / '' / 任何不在「四档 + 未定级」里的值 → 未定级
  plan_tiers（定价表，不允许"未定级"）
    - 历史值 '3类'  → 最低档
    - 其余任何不在四档里的值 → **中止迁移并打印行 id**。
      为什么不猜：plan_tiers 的每一行都是一笔价格。把一个不认识的等级猜成某一档，
      等于悄悄替人定了价。中止比猜错便宜得多。

CHECK 文本一律由 backend.core.occupation.occupation_class_check() 生成，本文件不手抄
任何枚举字面量——词表只有一个来源，改词表时迁移和 model 不会各自漂移。

本迁移不含任何布尔列、不设 server_default，因此 `sa.true()/sa.false()` 条款被平凡满足。
"""

import sqlalchemy as sa
from alembic import op

from backend.core.occupation import (
    ASSIGNABLE_OCCUPATION_CLASSES,
    OCCUPATION_CLASSES,
    PENDING_OCCUPATION_CLASS,
    occupation_class_check,
    sql_quoted_classes,
)

revision = "b8f3c6d9e41a"
down_revision = "a3c7e1b9d402"
branch_labels = None
depends_on = None

# 历史遗留值：从来不在任何枚举里，是 models/insured.py 的旧默认值和前端旧默认值。
# 刻意写成字面量——它**不是**词表成员，不该出现在 core/occupation.py 里。
LEGACY_UNGRADED = "3类"

_LOWEST_TIER = OCCUPATION_CLASSES[0]

# 三条约束：业务表允许未定级，定价表不允许。
_CHECKS = (
    ("work_positions", "ck_work_positions_occupation_class", True),
    ("insured_people", "ck_insured_people_occupation_class", True),
    ("plan_tiers", "ck_plan_tiers_occupation_class", False),
)


def _quoted(values) -> str:
    # 转义逻辑只有 core.occupation.sql_quoted_classes 一份实现（复审 L3）。
    return sql_quoted_classes(values)


def upgrade() -> None:
    context = op.get_context()
    offline = context.as_sql

    assignable = _quoted(ASSIGNABLE_OCCUPATION_CLASSES)
    pricing_keys = _quoted(OCCUPATION_CLASSES)

    # ---- 1. 业务表规范化 ----
    for table in ("work_positions", "insured_people"):
        op.execute(
            f"UPDATE {table} SET occupation_class = '{_LOWEST_TIER}' "
            f"WHERE occupation_class = '{LEGACY_UNGRADED}'"
        )
        op.execute(
            f"UPDATE {table} SET occupation_class = '{PENDING_OCCUPATION_CLASS}' "
            f"WHERE occupation_class IS NULL OR occupation_class NOT IN ({assignable})"
        )

    # ---- 2. 定价表规范化（不猜，不认识就中止）----
    op.execute(
        f"UPDATE plan_tiers SET occupation_class = '{_LOWEST_TIER}' "
        f"WHERE occupation_class = '{LEGACY_UNGRADED}'"
    )
    if offline:
        # 离线 SQL 只是诊断产物，拿不到连接、查不了行。真实执行（在线 SQLite /
        # 生产 PostgreSQL）一定会走下面的扫描。
        print(
            "[occupation_class_unify] 离线模式：跳过 plan_tiers 未知等级扫描。"
            "真实执行时未知等级会中止迁移。"
        )
    else:
        rows = op.get_bind().execute(
            sa.text(
                "SELECT id, occupation_class FROM plan_tiers "
                f"WHERE occupation_class IS NULL OR occupation_class NOT IN ({pricing_keys})"
            )
        ).fetchall()
        if rows:
            detail = "; ".join(f"id={row[0]} occupation_class={row[1]!r}" for row in rows)
            raise RuntimeError(
                "plan_tiers 存在无法识别的职业类别，迁移中止（每一行都是一笔价格，"
                "不猜）。请人工判定后改为合法等级再重跑：" + detail
            )

    # ---- 3. 加约束 ----
    for table, name, allow_pending in _CHECKS:
        text = occupation_class_check("occupation_class", allow_pending=allow_pending)
        if context.dialect.name == "sqlite" and offline:
            # SQLite 的 batch 模式要求活表反射，离线 SQL 做不到；见
            # d5a4c12f7b91 的同一处理。在线 SQLite 与生产 PostgreSQL 照常加约束。
            print(f"[occupation_class_unify] 离线 SQLite：跳过 {name}（{text}）")
            continue
        with op.batch_alter_table(table) as batch_op:
            batch_op.create_check_constraint(name, text)


def downgrade() -> None:
    context = op.get_context()
    for table, name, _ in reversed(_CHECKS):
        if context.dialect.name == "sqlite" and context.as_sql:
            print(f"[occupation_class_unify] 离线 SQLite：跳过 drop {name}")
            continue
        with op.batch_alter_table(table) as batch_op:
            batch_op.drop_constraint(name, type_="check")
    # 数据规范化**不回退**：'3类' 不会被还原。规格明示的单向性——真要回退数据，
    # 只能从部署前的库备份恢复。
