"""参保企业只能看到本单位数据（12-01 反馈：企业端账号/资金页不得跨单位可见）。

回归点：/operators（单位账号管理）与 /reports/billing（资金与发票）两个列表接口，
对 role=="enterprise" 的用户必须只返回其所属 enterprise_id 的数据，绝不跨租户泄露。
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def run():
    with tempfile.TemporaryDirectory(prefix="xbb-cross-tenant-") as folder:
        os.environ["DATABASE_URL"] = f"sqlite:///{Path(folder) / 'test.db'}"
        os.environ["ADMIN_PASSWORD"] = "admin123"
        os.environ["ENTERPRISE_PASSWORD"] = "enterprise123"

        from backend.app import startup
        from backend.core.db import SessionLocal
        from backend.models import Enterprise, User
        from backend.routers.operators import operators as list_operators
        from backend.routers.reports import billing

        startup()

        with SessionLocal() as session:
            ent_a = Enterprise(name="隔离测试企业A", kind="企业", contact="", phone="", status="active")
            ent_b = Enterprise(name="隔离测试企业B", kind="企业", contact="", phone="", status="active")
            session.add_all([ent_a, ent_b]); session.commit()
            session.refresh(ent_a); session.refresh(ent_b)

            def make_owner(username, ent):
                u = User(username=username, password_hash="x", name=username, role="enterprise",
                         enterprise_id=ent.id, is_owner=True, active=True, status="active")
                session.add(u); session.commit(); session.refresh(u)
                return u

            def make_operator(username, ent):
                u = User(username=username, password_hash="x", name=username, role="enterprise",
                         enterprise_id=ent.id, is_owner=False, active=True, status="active")
                session.add(u); session.commit()
                return u

            owner_a = make_owner("iso_owner_a", ent_a)
            owner_b = make_owner("iso_owner_b", ent_b)
            make_operator("iso_op_a1", ent_a)
            make_operator("iso_op_b1", ent_b)
            make_operator("iso_op_b2", ent_b)

            # /operators：企业A的 owner 只能看到企业A的账号，绝不能看到企业B的任何账号
            ops_seen_by_a = list_operators(owner_a, session)
            ent_ids = {row.get("enterprise_id") for row in ops_seen_by_a}
            assert ent_ids == {ent_a.id}, f"operators leaked across tenants: {ent_ids}"
            assert all(row.get("enterprise_id") != ent_b.id for row in ops_seen_by_a)

            # /reports/billing：企业A的 owner 的资金页只能出现本单位
            bill_seen_by_a = billing(owner_a, session)
            bill_ent_ids = {row.get("id") for row in bill_seen_by_a}
            assert bill_ent_ids == {ent_a.id}, f"billing leaked across tenants: {bill_ent_ids}"

            # 对称验证：企业B的 owner 同样只看到企业B
            ops_seen_by_b = list_operators(owner_b, session)
            assert {row.get("enterprise_id") for row in ops_seen_by_b} == {ent_b.id}
            bill_seen_by_b = billing(owner_b, session)
            assert {row.get("id") for row in bill_seen_by_b} == {ent_b.id}

        print("cross-tenant isolation test: PASS")


if __name__ == "__main__":
    run()
