"""职业等级（occupation class）的唯一来源。

**为什么这个文件必须存在**：职业等级是本系统的定价键——保费按它查分档价
（`plan_tiers.occupation_class`）。在它被收口之前，这套词表在仓里有五份副本
（岗位表默认值、参保人表默认值、两个 Pydantic Literal、前端两个 Vue 组件各一份
数组），而且五份并不相同：参保人默认 `3类`，岗位默认 `待定`，分档价表里真实存在
`1-3类`。结果是 `3类` 这种"看起来合法、实际查不中任何分档"的值一路写进库，
定价时静默回落到套餐基准价，按线上数据是 6 倍少收。

所以这里钉死三件事，任何一处想再写一遍都应该被 tests/occupation_class_single_source_test.py 拦下：

1. **四个定价档位** `OCCUPATION_CLASSES`——唯一能查分档价的键，顺序即风险递增顺序。
2. **`待定`** 是**状态**不是档位：岗位/参保人可以处于"还没定级"，但它永远不能用来定价。
   它不在 `OCCUPATION_CLASSES` 里，这个"不在"就是不变量。
3. **CHECK 约束文本由 `occupation_class_check()` 生成**，ORM 层 `__table_args__` 与
   Alembic 迁移调用同一个函数。手抄 SQL 文本会漂移，而漂移出来的库约束和启动期
   `create_all` 建出来的约束不一致时，测试全绿、生产报错。

这是 `backend/core/` 下的横切常量模块：只依赖标准库，不碰 ORM 层、不碰 session，
这样任何一层（schema / ORM / 迁移 / service / router）都能引它而不产生循环导入。
"""
from typing import Literal, get_args

#: 四个定价档位。只有这四个值能在 plan_tiers 里出现，也只有它们能查出分档价。
OCCUPATION_CLASSES: tuple[str, ...] = ("1-3类", "4类", "5类", "超5类")

#: 尚未定级。岗位待审核、参保人岗位还没批下来时用它占位。
#: 它是流程状态，不是定价键——拿它定价必须报错，绝不能回落到基准价。
PENDING_OCCUPATION_CLASS: str = "待定"

#: 可以写进"岗位/参保人"两张业务表的全部取值（档位 + 未定级）。
ASSIGNABLE_OCCUPATION_CLASSES: tuple[str, ...] = OCCUPATION_CLASSES + (PENDING_OCCUPATION_CLASS,)

#: Pydantic / 类型标注用。
#: `Literal` 不接受变量或元组展开（`Literal[*OCCUPATION_CLASSES]` 是语法错误），
#: 所以这四个字面量不得不写第二遍——下面那条 assert 就是为此存在的：
#: 两份一旦不同步，导入这个模块的任何进程（含每个测试、每次启动）立刻崩。
OccupationClass = Literal["1-3类", "4类", "5类", "超5类"]
assert get_args(OccupationClass) == OCCUPATION_CLASSES, (
    "OccupationClass 与 OCCUPATION_CLASSES 不同步："
    f"{get_args(OccupationClass)} != {OCCUPATION_CLASSES}"
)


def occupation_class_check(column_name: str, *, allow_pending: bool) -> str:
    """生成职业等级列的 CHECK 约束 SQL 文本。

    ORM 层 `__table_args__` 与 Alembic 迁移都调这个函数，保证两边逐字相同：
    启动期 `Base.metadata.create_all`（本地 SQLite、全部测试）建出来的约束，
    和生产 PostgreSQL 上迁移建出来的约束，必须是同一条。

    :param column_name: 列名，调用方自己的列名（三张表都叫 occupation_class）。
    :param allow_pending: 业务表（岗位 / 参保人）给 True——允许"未定级"；
        分档价表给 False——定价表里出现未定级意味着一个永远查不中的分档。
    """
    values = ASSIGNABLE_OCCUPATION_CLASSES if allow_pending else OCCUPATION_CLASSES
    return f"{column_name} IN ({sql_quoted_classes(values)})"


def sql_quoted_classes(values) -> str:
    """把词表渲染成 SQL 字符串字面量列表，单引号按 SQL 规则双写转义。

    今天的词表里没有单引号，所以转义与否结果相同——但这个函数是「约束文本只有一处
    实现」的那一处，迁移脚本也调它。两份代码对同一件事有两种做法（一处转义、一处不转）
    与「唯一来源」的声明相悖，且会在有人往词表里加带引号的值时变成注入面。
    """
    return ", ".join("'" + value.replace("'", "''") + "'" for value in values)
