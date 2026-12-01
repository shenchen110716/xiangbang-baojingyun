"""Versioned product timing rules (v4.2 §8, §10).

This module is the only date algorithm in the system: 前端、报表和 Java 镜像
不得各自复制日期算法 (§8). If a second implementation ever appears, these
assertions are what it must match — and the reason it should not exist.

The snapshot exists so a later product edit cannot silently rewrite history:
the rule in force at the moment of an operation is frozen alongside it.
"""
import os
import sys
from datetime import datetime as D
from pathlib import Path

os.environ.setdefault("ID_ENCRYPTION_KEY", "rules-test-key")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.core.business_time import BUSINESS_TIMEZONE_NAME
from backend.models import InsurancePlan
from backend.services.timeliness_rules import (
    RULE_VERSION,
    default_rule_snapshot,
    feedback_deadline,
    normalize_enrollment,
    normalize_termination,
    rule_snapshot,
)


def plan(**kwargs) -> InsurancePlan:
    values = dict(name="测试产品", insurer="测试保司", price=30,
                  billing_mode="monthly", effective_mode="next_day")
    values.update(kwargs)
    return InsurancePlan(**values)


def test_snapshot_freezes_grace_by_billing_mode():
    """§20.3 月保单入离职反馈允许 24 小时宽限；按天产品不设宽限。"""
    assert rule_snapshot(plan(billing_mode="monthly"))["feedback_grace_seconds"] == 86400
    assert rule_snapshot(plan(billing_mode="daily"))["feedback_grace_seconds"] == 0


def test_snapshot_carries_the_rule_version():
    snap = rule_snapshot(plan())
    assert snap["rule_version"] == RULE_VERSION
    assert isinstance(RULE_VERSION, int)


def test_snapshot_records_business_timezone():
    # §8 时区是版本化规则的一部分，不能依赖进程级全局值来解释历史。
    assert rule_snapshot(plan())["business_timezone"]


def test_default_timezone_is_the_business_clock_not_melbourne():
    """默认业务时区必须跟 core.business_time 同源。

    回归：本模块曾自带 _DEFAULT_TIMEZONE = "Australia/Melbourne"，而
    business_time 的默认是 Asia/Shanghai——同一个系统里两套业务时钟，相差
    10 小时。生产靠 BUSINESS_TIMEZONE 环境变量兜住了，所以这个洞在生产看不见，
    任何没设该变量的环境（本地、CI、新机器）都会算出差 10 小时的时效判定。
    """
    assert rule_snapshot(plan())["business_timezone"] == BUSINESS_TIMEZONE_NAME
    assert "Melbourne" not in rule_snapshot(plan())["business_timezone"]


def test_recalc_fallback_rule_cannot_drift_from_the_snapshot():
    """兜底规则与 rule_snapshot 必须给出同一个业务时区。

    回归：timeliness_recalc._rule_for 过去内联了一份自己的默认 dict，里面
    硬编码 Australia/Melbourne 且完全不读环境变量。于是"没有冻结快照、也找不到
    产品"的那条路径会用另一个时区算时效——两份副本各写各的，改一处必然漏另一处。
    现在两者同源，这条断言就是防它再分叉的闸。
    """
    fallback = default_rule_snapshot()
    assert fallback["business_timezone"] == rule_snapshot(plan())["business_timezone"]
    assert fallback["rule_version"] == RULE_VERSION
    # 兜底是月保单口径，宽限与 rule_snapshot 的月保单一致
    assert fallback["feedback_grace_seconds"] == \
        rule_snapshot(plan(billing_mode="monthly"))["feedback_grace_seconds"]


def test_recalc_uses_the_shared_fallback_not_its_own_copy():
    """静态保证：recalc 模块里不许再出现自己的时区字面量。"""
    from pathlib import Path as _P
    src = (_P(__file__).resolve().parents[1]
           / "backend" / "services" / "timeliness_recalc.py").read_text()
    code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
    assert "Melbourne" not in code, "recalc 又自带时区字面量了"
    assert "default_rule_snapshot" in code, "recalc 应复用共享兜底规则"


def test_normalize_termination_monthly_is_next_business_midnight():
    r = rule_snapshot(plan(billing_mode="monthly"))
    assert normalize_termination(D(2026, 3, 31, 17, 0), r) == D(2026, 4, 1, 0, 0)


def test_normalize_termination_daily_is_exact():
    r = rule_snapshot(plan(billing_mode="daily"))
    assert normalize_termination(D(2026, 3, 31, 17, 0), r) == D(2026, 3, 31, 17, 0)


def test_normalize_enrollment_next_day_mode():
    r = rule_snapshot(plan(effective_mode="next_day"))
    assert normalize_enrollment(D(2026, 3, 1, 9, 0), r) == D(2026, 3, 2, 0, 0)


def test_normalize_enrollment_immediate_mode():
    r = rule_snapshot(plan(effective_mode="immediate"))
    assert normalize_enrollment(D(2026, 3, 1, 9, 0), r) == D(2026, 3, 1, 9, 0)


def test_feedback_deadline_applies_grace_only_for_monthly():
    assert feedback_deadline("enrollment", D(2026, 3, 1, 9, 0),
                             rule_snapshot(plan(billing_mode="monthly"))) == D(2026, 3, 2, 9, 0)
    assert feedback_deadline("enrollment", D(2026, 3, 1, 9, 0),
                             rule_snapshot(plan(billing_mode="daily"))) == D(2026, 3, 1, 9, 0)


def test_feedback_deadline_grace_applies_to_termination_too():
    # 已确认口径：月保单入职、离职反馈均允许 24 小时宽限。
    assert feedback_deadline("termination", D(2026, 3, 1, 9, 0),
                             rule_snapshot(plan(billing_mode="monthly"))) == D(2026, 3, 2, 9, 0)


def test_min_coverage_floor_is_respected():
    """§10 最短保障周期由 normalize_termination 统一处理。"""
    r = {**rule_snapshot(plan(billing_mode="daily")), "min_coverage_seconds": 7 * 86400}
    assert normalize_termination(D(2026, 3, 3), r, coverage_started_at=D(2026, 3, 1)) == D(2026, 3, 8)


def test_min_coverage_does_not_pull_termination_earlier():
    # 已满足最短周期时，不得把停保时间往前拉。
    r = {**rule_snapshot(plan(billing_mode="daily")), "min_coverage_seconds": 2 * 86400}
    assert normalize_termination(D(2026, 3, 20), r, coverage_started_at=D(2026, 3, 1)) == D(2026, 3, 20)


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"  {name} ok")
    print(f"timeliness rules tests passed ({len(tests)})")
