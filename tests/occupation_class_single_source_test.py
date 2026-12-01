"""职业等级词表的单一来源守卫（occupation-class-unification AC1–AC8）。

这个文件不碰数据库，纯静态断言。它存在的理由是本仓刚刚吃过一次同形状的事故
（docs/ai-handoffs/timeliness-timezone-single-source.md）：根因不是常量写错，
是"默认规则被抄成了两份"，两份各自漂移。所以这里锁死的不是某个值，而是
"只有一处可以写这些字面量"这件事本身：

- 后端唯一来源 = backend/core/occupation.py
- 前端唯一镜像 = web/src/utils/occupation.ts（编译期可检查，不走运行期下发）
- CHECK 约束文本由 occupation_class_check() 生成，model 与迁移必须逐字相同
- 严格/非严格两套定价口径各自只许出现在规格钉死的调用点上

照 tests/frontend_routes_test.py 的先例用 Python 读 web/src 文本做断言，
不为这一件事引入 node 侧测试框架。
"""
import os
import re
import sys
from pathlib import Path
from typing import get_args

os.environ.setdefault("ID_ENCRYPTION_KEY", "occupation-single-source-test")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BACKEND = ROOT / "backend"
WEB_SRC = ROOT / "web" / "src"
OCCUPATION_PY = BACKEND / "core" / "occupation.py"
OCCUPATION_TS = WEB_SRC / "utils" / "occupation.ts"

# AC3/AC4/AC5 的扫描范围：排除 Alembic 迁移（历史不可改写）、Java 废弃分叉与小程序。
_PY_SKIP_PARTS = {"migrations_alembic", "__pycache__"}


def _backend_py_files():
    for path in sorted(BACKEND.rglob("*.py")):
        if _PY_SKIP_PARTS & set(path.parts):
            continue
        yield path


def _web_files():
    for path in sorted(WEB_SRC.rglob("*")):
        if path.is_file() and path.suffix in {".ts", ".vue", ".tsx", ".js"}:
            yield path


def test_ac1_module_shape() -> None:
    """AC1：唯一来源模块存在、导出齐全，且不依赖 ORM 层（避免循环导入）。"""
    import ast

    source = OCCUPATION_PY.read_text(encoding="utf-8")
    tree = ast.parse(source)
    names = {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    names |= {
        node.target.id
        for node in tree.body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
    }
    names |= {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    required = {
        "OCCUPATION_CLASSES", "PENDING_OCCUPATION_CLASS",
        "ASSIGNABLE_OCCUPATION_CLASSES", "OccupationClass",
        "occupation_class_check",
    }
    missing = required - names
    assert not missing, f"backend/core/occupation.py 缺少导出：{sorted(missing)}"
    # 横切常量模块不得 import ORM 层；AC1 的证伪命令就是这一条子串断言。
    assert "models" not in source, "core/occupation.py 不得引用 ORM 层（会产生循环导入）"
    print("  AC1 单一来源模块形状 ok")


def test_ac2_literal_and_type_are_locked() -> None:
    """AC2：Literal 的 4 个字面量与元组逐字相等（Literal 不接受变量展开）。"""
    from backend.core.occupation import (
        ASSIGNABLE_OCCUPATION_CLASSES, OCCUPATION_CLASSES,
        OccupationClass, PENDING_OCCUPATION_CLASS,
    )

    assert OCCUPATION_CLASSES == ("1-3类", "4类", "5类", "超5类"), OCCUPATION_CLASSES
    assert get_args(OccupationClass) == OCCUPATION_CLASSES, get_args(OccupationClass)
    assert PENDING_OCCUPATION_CLASS == "待定", PENDING_OCCUPATION_CLASS
    assert PENDING_OCCUPATION_CLASS not in OCCUPATION_CLASSES, "待定 是状态值，绝不是定价键"
    assert ASSIGNABLE_OCCUPATION_CLASSES == OCCUPATION_CLASSES + (PENDING_OCCUPATION_CLASS,)
    print("  AC2 Literal 与元组锁死 ok")


def test_ac3_backend_literals_live_in_one_file() -> None:
    """AC3：枚举字面量与未定级值只允许出现在 core/occupation.py。

    两道检查，刻意分开：
    1. 规格 AC3 那条 grep 的等价实现——歧义为零的三个串（最低档、最高档、未定级值）
       整行子串命中即算违规，注释里也不许写。
    2. 四个枚举值作为**带引号的字符串字面量**出现即算违规。为什么第 2 条要求带引号：
       `4类` / `5类` 是复数展示标签（`InsurancePlan.occupation_classes`，形如区间文本）
       的子串，裸子串匹配会把那个完全合法的展示字段默认值误报成定价键。引号把
       「这是一个等级枚举值」和「这是一段区间文本」区分开。
    """
    from backend.core.occupation import OCCUPATION_CLASSES, PENDING_OCCUPATION_CLASS

    # 只挑没有子串歧义的三个：最低档、最高档、未定级值。中间两档是展示标签的子串。
    unambiguous = (OCCUPATION_CLASSES[0], OCCUPATION_CLASSES[-1], PENDING_OCCUPATION_CLASS)
    quoted = [f"'{value}'" for value in OCCUPATION_CLASSES] + [f'"{value}"' for value in OCCUPATION_CLASSES]
    quoted += [f"'{PENDING_OCCUPATION_CLASS}'", f'"{PENDING_OCCUPATION_CLASS}"']

    offenders = []
    for path in _backend_py_files():
        if path == OCCUPATION_PY:
            continue
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            hits = [value for value in unambiguous if value in line]
            hits += [token for token in quoted if token in line]
            if hits:
                offenders.append(f"{path.relative_to(ROOT)}:{lineno} {sorted(set(hits))}")
    assert not offenders, (
        "这些后端文件直接写了职业等级字面量，必须改成引用 core/occupation.py：\n"
        + "\n".join(offenders)
    )
    print("  AC3 后端字面量单点化 ok")


def test_ac4_class_three_is_gone() -> None:
    """AC4：'3类' 作为独立等级值在后端与前端源码里零命中。"""
    pattern = re.compile(r"""['"]3类['"]""")
    offenders = []
    for path in list(_backend_py_files()) + list(_web_files()):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if pattern.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{lineno}")
    assert not offenders, f"'3类' 不是合法职业等级，仍有残留：{offenders}"
    print("  AC4 '3类' 已消灭 ok")


def test_ac5_frontend_mirror_is_the_only_copy() -> None:
    """AC5/AC6：前端镜像存在，且枚举字面量只出现在镜像文件里；两份必须一致。

    这就是 AC6 要求的那条会变红的断言：改掉 occupation.ts 任一字面量，
    下面的 `ts_values == backend_values` 立刻失败并打印出不一致项。
    """
    from backend.core.occupation import OCCUPATION_CLASSES, PENDING_OCCUPATION_CLASS

    source = OCCUPATION_TS.read_text(encoding="utf-8")
    block = re.search(r"OCCUPATION_CLASSES\s*=\s*\[([^\]]*)\]", source)
    assert block, "web/src/utils/occupation.ts 必须导出数组常量 OCCUPATION_CLASSES"
    ts_values = tuple(re.findall(r"'([^']+)'", block.group(1)))
    assert ts_values == OCCUPATION_CLASSES, (
        "前后端职业等级词表不一致——"
        f"occupation.ts={list(ts_values)}，core/occupation.py={list(OCCUPATION_CLASSES)}，"
        f"差异={sorted(set(ts_values) ^ set(OCCUPATION_CLASSES))}"
    )
    pending = re.search(r"PENDING_OCCUPATION_CLASS\s*=\s*'([^']+)'", source)
    assert pending, "occupation.ts 必须导出 PENDING_OCCUPATION_CLASS"
    assert pending.group(1) == PENDING_OCCUPATION_CLASS, (
        f"前后端'待定'不一致：occupation.ts={pending.group(1)!r}，"
        f"core/occupation.py={PENDING_OCCUPATION_CLASS!r}"
    )

    offenders = []
    for path in _web_files():
        if path == OCCUPATION_TS:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            # 四个档位全扫、且只认带引号的形态：裸子串会把合法的展示区间标签（如
            # 「1-4类」里的 4类）误报，引号则把「这是枚举值」和「这是区间文本」分开。
            # 未定级值不在此列——它是个常见中文词，会误报注释与提示文案。
            hits = [v for v in OCCUPATION_CLASSES if f"'{v}'" in line or f'"{v}"' in line]
            if hits:
                offenders.append(f"{path.relative_to(ROOT)}:{lineno} {hits}")
    assert not offenders, (
        "这些前端文件自带了一份枚举副本，必须 import @/utils/occupation：\n"
        + "\n".join(offenders)
    )
    print("  AC5/AC6 前端镜像一致性 ok")


def test_ac8a_check_text_is_generated_once() -> None:
    """AC8(a)：model __table_args__ 与迁移里的 CHECK 文本都由生成器产出，逐字相等。"""
    from backend.core.occupation import OCCUPATION_CLASSES, PENDING_OCCUPATION_CLASS, occupation_class_check
    from backend.models import InsuredPerson, PlanTier, WorkPosition

    expected = {
        "ck_work_positions_occupation_class": (
            WorkPosition, occupation_class_check("occupation_class", allow_pending=True)),
        "ck_insured_people_occupation_class": (
            InsuredPerson, occupation_class_check("occupation_class", allow_pending=True)),
        "ck_plan_tiers_occupation_class": (
            PlanTier, occupation_class_check("occupation_class", allow_pending=False)),
    }
    for name, (orm_class, text) in expected.items():
        found = [
            constraint for constraint in orm_class.__table__.constraints
            if getattr(constraint, "name", None) == name
        ]
        assert found, f"{orm_class.__tablename__} 的 __table_args__ 缺少 {name}"
        actual = str(found[0].sqltext)
        assert actual == text, f"{name} 文本漂移：model={actual!r} 生成器={text!r}"

    versions = ROOT / "backend" / "migrations_alembic" / "versions"
    migrations = sorted(versions.glob("*occupation_class_unify*.py"))
    assert len(migrations) == 1, f"期望恰好一个 occupation_class_unify 迁移，实得 {migrations}"
    migration_text = migrations[0].read_text(encoding="utf-8")
    for name, (_, text) in expected.items():
        assert name in migration_text, f"迁移里缺少约束 {name}"
    # 迁移必须调用生成器而不是手抄 SQL 文本
    assert "occupation_class_check(" in migration_text, "迁移必须用 occupation_class_check() 生成 CHECK 文本"
    # 原来这里写的是 migration_text.replace("occupation_class_check", "")——那是个函数名，
    # 里面不含任何等级字面量，减掉它等于什么都没减。直接扫全文，并且扫全部四个等级
    # 与未定级值（迁移里确实出现的 LEGACY_UNGRADED 不属于本词表，不在此列）。
    for value in (*OCCUPATION_CLASSES, PENDING_OCCUPATION_CLASS):
        for quoted in (f"'{value}'", f'"{value}"'):
            assert quoted not in migration_text, (
                f"迁移不得手写枚举字面量 {value}，必须经 occupation_class_check()")
    print("  AC8(a) CHECK 文本单点生成 ok")


def test_ac8b_tier_query_lives_in_pricing_only() -> None:
    """AC8(b)：select(PlanTier) 只许出现在 services/pricing.py 与 routers/plans.py。"""
    allowed = {Path("backend/services/pricing.py"), Path("backend/routers/plans.py")}
    offenders = []
    for path in _backend_py_files():
        rel = path.relative_to(ROOT)
        if rel in allowed:
            continue
        if "select(PlanTier" in path.read_text(encoding="utf-8"):
            offenders.append(str(rel))
    assert not offenders, f"分档价查询长出了第二份实现：{offenders}"
    print("  AC8(b) 分档价查询单点化 ok")


def test_ac8c_display_pricing_has_exactly_five_call_sites() -> None:
    """AC8(c)：非严格口径只许出现在规格钉死的 5 个调用点。

    特别是不得出现在 routers/enrollment.py 的两个邮件端点里——错价邮件发给
    保司是本次最不可逆的后果，attempt 1 曾把它们误分到非严格档。
    """
    expected = {
        Path("backend/routers/enrollment.py"): 1,   # GET /enrollment/export（CSV）
        Path("backend/routers/reports.py"): 2,      # 报表行 JSON + 保单人员明细 xlsx
        Path("backend/routers/insured.py"): 1,      # GET /api/insured 列表行
        Path("backend/services/policies.py"): 1,    # policy_dict 保费聚合
    }
    actual = {}
    for path in _backend_py_files():
        rel = path.relative_to(ROOT)
        text = path.read_text(encoding="utf-8")
        # 定义处与 __init__ 再导出不算调用点
        if rel in {Path("backend/services/pricing.py"), Path("backend/services/__init__.py")}:
            continue
        count = len(re.findall(r"plan_price_for_class_display\(", text))
        if count:
            actual[rel] = count
    assert actual == expected, f"非严格口径调用点漂移：期望 {expected}，实得 {actual}"
    assert sum(actual.values()) == 5, sum(actual.values())

    email_block = (BACKEND / "routers" / "enrollment.py").read_text(encoding="utf-8")
    # 两个邮件端点必须走严格口径 + 发送前整批预检
    assert "_assert_batch_priceable" in email_block, "邮件端点必须有发送前整批预检"
    print("  AC8(c) 非严格口径 5 个调用点 ok")


def test_ac8d_pricing_never_touches_the_plural_field() -> None:
    """AC8(d)：services/pricing.py 全文不含 occupation_classes（复数展示字段）。"""
    text = (BACKEND / "services" / "pricing.py").read_text(encoding="utf-8")
    assert "occupation_classes" not in text, (
        "occupation_classes 是展示用区间标签，永远不是定价键，不许进 pricing.py")
    print("  AC8(d) 复数字段与定价隔离 ok")


def test_ac14_plural_field_is_documented_as_display_only() -> None:
    """AC14：复数字段在 model/schema 两侧都有"展示字段、非定价键"的注释。"""
    for rel in ("backend/models/plan.py", "backend/schemas/plan.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "展示" in text and "定价键" in text, f"{rel} 缺少复数字段的展示用途注释"
    plans_view = (WEB_SRC / "views" / "plans" / "PlansAdminView.vue").read_text(encoding="utf-8")
    assert "展示用区间" in plans_view, "PlansAdminView.vue 的复数字段 label 必须标明是展示用区间"
    assert "定价职业类别" in plans_view, "PlansAdminView.vue 的 tier 弹窗 label 必须标明是定价键"
    print("  AC14 复数字段去相撞 ok")


def test_ac13_position_review_form_defaults_to_empty() -> None:
    """AC13：审核弹窗默认值为空 + 前端必填校验（修掉"不动下拉直接提交 → 422"）。"""
    text = (WEB_SRC / "views" / "positions" / "PositionsView.vue").read_text(encoding="utf-8")
    assert "occupation_class: ''" in text, "审核表单默认值必须是空串，不许预填一个等级"
    assert "请选择职业类别" in text, "审核通过而未选类别时必须前端拦下"
    print("  AC13 岗位审核弹窗默认值与校验 ok")


def run() -> None:
    test_ac1_module_shape()
    test_ac2_literal_and_type_are_locked()
    test_ac3_backend_literals_live_in_one_file()
    test_ac4_class_three_is_gone()
    test_ac5_frontend_mirror_is_the_only_copy()
    test_ac8a_check_text_is_generated_once()
    test_ac8b_tier_query_lives_in_pricing_only()
    test_ac8c_display_pricing_has_exactly_five_call_sites()
    test_ac8d_pricing_never_touches_the_plural_field()
    test_ac14_plural_field_is_documented_as_display_only()
    test_ac13_position_review_form_defaults_to_empty()
    print("occupation class single source test passed")


if __name__ == "__main__":
    run()
