"""职业类别 CHECK 约束在新建库上生效（occupation-class-unification AC18）。

为什么这个文件存在：CHECK 约束写在 Alembic 迁移里，而 76 个既有 smoke 走的是
`Base.metadata.create_all`——两条完全不同的建库路径。约束只写进迁移的话，测试库
拿不到它，于是"本地全绿"不构成约束生效的任何证据。所以同一份约束文本必须同时
挂在 model 的 `__table_args__` 上，由 `create_all` 建出来，并由本文件在**真实建出来的
库**上断言（读 `sqlite_master.sql`，不是读 Python 对象）。

一个必须说清的局限：**已存在**的本地 `data.db` 拿不到约束——SQLite 加约束要重建表，
而 `backend/core/migrations.py` 的运行时兼容桥只做 ALTER/补列。生产 PostgreSQL 的
约束由迁移保证，证据在 docs/ai-handoffs/occupation-class-unification.md（AC16）。
本文件证明的是：从今天起**新建**的库一定带约束。
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ID_F = "110101199001061235"


def expect_rejected(label: str, fn) -> None:
    """断言某次写入被数据库拒绝（而不是悄悄写进去）。"""
    from sqlalchemy.exc import IntegrityError

    try:
        fn()
    except IntegrityError as exc:
        assert "occupation_class" in str(exc) or "CHECK" in str(exc).upper(), (
            f"{label} 被拒了，但不是 occupation_class 的 CHECK 拒的：{exc}")
        return
    raise AssertionError(f"{label} 必须被 CHECK 约束拒绝，实际写入成功")


def run():
    with tempfile.TemporaryDirectory(prefix="xbb-occupation-check-") as folder:
        os.environ["DATABASE_URL"] = f"sqlite:///{Path(folder) / 'test.db'}"
        os.environ.setdefault("ID_ENCRYPTION_KEY", "occupation-check-test-key")
        os.environ["ADMIN_PASSWORD"] = "admin123"
        os.environ["ENTERPRISE_PASSWORD"] = "enterprise123"
        os.environ["INTEGRATION_MODE"] = "mock"

        from sqlalchemy import select, text

        from backend.app import startup
        from backend.core.db import SessionLocal
        from backend.core.occupation import (
            OCCUPATION_CLASSES, PENDING_OCCUPATION_CLASS, occupation_class_check,
        )
        from backend.models import (
            ActualEmployer, Enterprise, InsurancePlan, Insurer, InsuredPerson, PlanTier,
            WorkPosition,
        )

        startup()

        # ---- AC18(a)：三张表的建表 SQL 各含一条 occupation_class CHECK ----
        with SessionLocal() as session:
            for table in ("work_positions", "insured_people", "plan_tiers"):
                ddl = session.scalar(
                    text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:name")
                    .bindparams(name=table))
                assert ddl, f"{table} 没建出来"
                assert "occupation_class IN (" in ddl, (
                    f"{table} 的建表 SQL 里没有 occupation_class CHECK：\n{ddl}")
            # 定价表与业务表的约束文本必须不同：定价表不收"未定级"
            business = occupation_class_check("occupation_class", allow_pending=True)
            pricing = occupation_class_check("occupation_class", allow_pending=False)
            assert business != pricing and PENDING_OCCUPATION_CLASS in business
            assert PENDING_OCCUPATION_CLASS not in pricing
            print("  AC18(a) 新建库三张表都带 occupation_class CHECK ok")

        # ---- 准备最小依赖数据 ----
        with SessionLocal() as session:
            insurer = Insurer(name="约束保司")
            session.add(insurer)
            enterprise = Enterprise(name="约束企业", contact="张三", phone="13800000000",
                                    status="active")
            session.add_all([insurer, enterprise])
            session.commit()
            employer = ActualEmployer(enterprise_id=enterprise.id, name="约束工作单位",
                                      credit_code="91310000MA1K35R02C", status="active")
            plan = InsurancePlan(insurer="约束保司", insurer_id=insurer.id, name="约束方案",
                                 price=30, commission_rate=0, profit_amount=0)
            session.add_all([employer, plan])
            session.commit()
            enterprise_id, employer_id, plan_id = enterprise.id, employer.id, plan.id

        # ---- AC18(b)：plan_tiers 拒收"未定级" ----
        with SessionLocal() as session:
            def write_pending_tier():
                session.add(PlanTier(plan_id=plan_id, occupation_class=PENDING_OCCUPATION_CLASS,
                                     price=30, status="active"))
                session.commit()

            expect_rejected("plan_tiers 写入未定级值", write_pending_tier)
            session.rollback()
            # 合法档位照常写得进去，证明上面拒的是值、不是整条写路径
            session.add(PlanTier(plan_id=plan_id, occupation_class=OCCUPATION_CLASSES[-1],
                                 price=300, status="active"))
            session.commit()
            assert session.scalar(select(PlanTier.id).where(PlanTier.plan_id == plan_id))
            print("  AC18(b) plan_tiers 拒收未定级值、接受合法档位 ok")

        # ---- AC18(c)：insured_people 接受"未定级" ----
        with SessionLocal() as session:
            person = InsuredPerson(enterprise_id=enterprise_id, name="未定级员工",
                                   id_number=ID_F, occupation="",
                                   occupation_class=PENDING_OCCUPATION_CLASS, status="draft")
            session.add(person)
            session.commit()
            session.refresh(person)
            assert person.occupation_class == PENDING_OCCUPATION_CLASS
            # 默认值也必须是未定级（旧默认是一个压根不存在的等级）
            defaulted = InsuredPerson(enterprise_id=enterprise_id, name="默认员工",
                                      id_number="110101199001071234", occupation="",
                                      status="draft")
            session.add(defaulted)
            session.commit()
            session.refresh(defaulted)
            assert defaulted.occupation_class == PENDING_OCCUPATION_CLASS, defaulted.occupation_class
            print("  AC18(c) insured_people 接受未定级值，且默认值就是它 ok")

        # ---- AC18(d)：work_positions 拒收词表外的值 ----
        with SessionLocal() as session:
            def write_bogus_position():
                session.add(WorkPosition(enterprise_id=enterprise_id,
                                         actual_employer_id=employer_id,
                                         actual_employer="约束工作单位", name="越界岗位",
                                         occupation_class="9类", status="pending"))
                session.commit()

            expect_rejected("work_positions 写入词表外的等级", write_bogus_position)
            session.rollback()
            # 新岗位的默认值必须是未定级
            position = WorkPosition(enterprise_id=enterprise_id,
                                    actual_employer_id=employer_id,
                                    actual_employer="约束工作单位", name="正常岗位",
                                    status="pending")
            session.add(position)
            session.commit()
            session.refresh(position)
            assert position.occupation_class == PENDING_OCCUPATION_CLASS, position.occupation_class
            print("  AC18(d) work_positions 拒收词表外等级，默认未定级 ok")

        print("occupation_class CHECK 约束 smoke 全部通过")


if __name__ == "__main__":
    run()
