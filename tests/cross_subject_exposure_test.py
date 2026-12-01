"""跨主体数据暴露回归（2026-12-01 安全审计 H2 / H1 / M2 / M1）。

四条「越过主体边界拿到不该拿的数据」的漏洞，各自钉一条红线：

- M1：企业端 /api/insured 列表/详情只返回脱敏身份证号，全号仅平台管理员
  （admin）可见；否则普通企业账号即可批量取全号，把 /insured/export?plaintext
  的 admin+审计 受控导出架空。
- H2：保司端 /api/insurer-portal/insured 核保视图只返回脱敏身份证号——保司
  是外部主体，此前 serialize(item) 把明文证件号整列裸奔给了保司账号。
- M2：/api/invoices/monthly-summary 必须先过角色白名单（admin/enterprise）。
  assert_enterprise_scope 对 insurer 角色是放行，单靠它保司账号可传任意
  enterprise_id 读到别家单位的当月保费/服务费账单。
- H1：开放平台密钥的 allowed_employer_ids（授权实际工作单位）必须在读/写路径
  真正生效——名单查询/单条直取/导出/参保申报/停保申报都要按授权单位过滤，
  否则限定单位 A 的 key 能读写整个企业（企业内 BOLA）。
"""
import os
import secrets
import sys
import tempfile
from pathlib import Path

os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mktemp(suffix='.db')}"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend.app import app, startup  # noqa: E402
from backend.core.db import SessionLocal  # noqa: E402
from backend.core.security import pwd  # noqa: E402
from backend.models import (  # noqa: E402
    ActualEmployer, Enterprise, Insurer, InsurancePlan, InsuredPerson, User, WorkPosition,
)

startup()
client = TestClient(app)

FULL_ID = "110101199001011234"


def _login(username, password, portal):
    resp = client.post("/api/auth/login", json={
        "username": username, "password": password, "portal": portal})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


# --------------------------------------------------------------------------
# M1：企业端列表全号脱敏，admin 才给全号
# --------------------------------------------------------------------------
def test_m1_enterprise_sees_masked_admin_sees_full():
    suffix = secrets.token_hex(4)
    with SessionLocal() as s:
        ent = Enterprise(name=f"M1企业-{suffix}"); s.add(ent); s.flush()
        s.add(User(username=f"m1_ent_{suffix}", password_hash=pwd.hash("test1234"),
                   name="企业主", role="enterprise", enterprise_id=ent.id, is_owner=True))
        s.add(User(username=f"m1_admin_{suffix}", password_hash=pwd.hash("test1234"),
                   name="平台管理员", role="admin"))
        person = InsuredPerson(enterprise_id=ent.id, name=f"张三{suffix}",
                               id_number=FULL_ID, status="active")
        s.add(person); s.commit()
        person_id = person.id

    def _find(rows):
        return next(r for r in rows if r["id"] == person_id)

    ent_headers = _login(f"m1_ent_{suffix}", "test1234", "enterprise")
    rows = client.get("/api/insured", headers=ent_headers).json()
    ent_id_number = _find(rows)["id_number"]
    assert ent_id_number != FULL_ID, "企业端绝不能看到完整身份证号"
    assert "*" in ent_id_number, f"企业端身份证号应脱敏，实际={ent_id_number}"

    admin_headers = _login(f"m1_admin_{suffix}", "test1234", "admin")
    rows = client.get("/api/insured", headers=admin_headers).json()
    assert _find(rows)["id_number"] == FULL_ID, "平台管理员应能看到完整身份证号"


# --------------------------------------------------------------------------
# H2：保司核保视图全号脱敏
# --------------------------------------------------------------------------
def test_h2_insurer_portal_masks_id_number():
    suffix = secrets.token_hex(4)
    with SessionLocal() as s:
        insurer = Insurer(name=f"H2保司-{suffix}"); s.add(insurer); s.flush()
        plan = InsurancePlan(insurer=f"H2保司-{suffix}", name="方案", insurer_id=insurer.id)
        s.add(plan); s.flush()
        ent = Enterprise(name=f"H2企业-{suffix}"); s.add(ent); s.flush()
        pos = WorkPosition(enterprise_id=ent.id, name="岗位", plan_id=plan.id, status="approved")
        s.add(pos); s.flush()
        person = InsuredPerson(enterprise_id=ent.id, name=f"李四{suffix}",
                               id_number=FULL_ID, status="active", position_id=pos.id)
        s.add(person); s.flush()
        s.add(User(username=f"h2_insurer_{suffix}", password_hash=pwd.hash("test1234"),
                   name="保司账号", role="insurer", insurer_id=insurer.id))
        s.commit()
        person_id = person.id

    headers = _login(f"h2_insurer_{suffix}", "test1234", "insurer")
    rows = client.get("/api/insurer-portal/insured", headers=headers).json()
    row = next(r for r in rows if r["id"] == person_id)
    assert row["id_number"] != FULL_ID, "保司端绝不能看到完整身份证号"
    assert "*" in row["id_number"], f"保司端身份证号应脱敏，实际={row['id_number']}"


# --------------------------------------------------------------------------
# M2：保司不能读任意单位的当月账单
# --------------------------------------------------------------------------
def test_m2_insurer_cannot_read_other_enterprise_monthly_summary():
    suffix = secrets.token_hex(4)
    with SessionLocal() as s:
        insurer = Insurer(name=f"M2保司-{suffix}"); s.add(insurer); s.flush()
        ent = Enterprise(name=f"M2别家企业-{suffix}"); s.add(ent); s.flush()
        s.add(User(username=f"m2_insurer_{suffix}", password_hash=pwd.hash("test1234"),
                   name="保司账号", role="insurer", insurer_id=insurer.id))
        s.commit()
        ent_id = ent.id

    headers = _login(f"m2_insurer_{suffix}", "test1234", "insurer")
    resp = client.get(f"/api/invoices/monthly-summary?enterprise_id={ent_id}", headers=headers)
    assert resp.status_code == 403, f"保司不应读到别家单位账单，实际 status={resp.status_code} body={resp.text}"


# --------------------------------------------------------------------------
# H1：开放平台 allowed_employer_ids 在读/写路径真正生效
# --------------------------------------------------------------------------
def _h1_setup():
    from backend.models import InsurancePlan as _Plan  # 避免与上面闭包混淆
    suffix = secrets.token_hex(4)
    with SessionLocal() as s:
        ent = Enterprise(name=f"H1企业-{suffix}"); s.add(ent); s.flush()
        emp_a = ActualEmployer(enterprise_id=ent.id, name=f"用工单位A-{suffix}", status="active")
        emp_b = ActualEmployer(enterprise_id=ent.id, name=f"用工单位B-{suffix}", status="active")
        s.add_all([emp_a, emp_b]); s.flush()
        pos_a = WorkPosition(enterprise_id=ent.id, name="岗位A", status="approved",
                             actual_employer_id=emp_a.id)
        pos_b = WorkPosition(enterprise_id=ent.id, name="岗位B", status="approved",
                             actual_employer_id=emp_b.id)
        s.add_all([pos_a, pos_b]); s.flush()
        person_a = InsuredPerson(enterprise_id=ent.id, name="甲", id_number="110101199001011234",
                                 status="active", position_id=pos_a.id)
        person_b = InsuredPerson(enterprise_id=ent.id, name="乙", id_number="110101199202022345",
                                 status="active", position_id=pos_b.id)
        s.add_all([person_a, person_b]); s.commit()
        return {
            "enterprise_id": ent.id,
            "emp_a": emp_a.id, "emp_b": emp_b.id,
            "pos_a": pos_a.id, "pos_b": pos_b.id,
            "person_a": person_a.id, "person_b": person_b.id,
            "idnum_a": "110101199001011234", "idnum_b": "110101199202022345",
        }


def test_h1_principal_is_employer_allowed():
    from backend.services.openapi.auth import OpenApiPrincipal
    scoped = OpenApiPrincipal(client_id=1, key_id="k", enterprise_id=1, env="prod",
                              scopes=frozenset(), allowed_employer_ids=frozenset({7}))
    assert scoped.is_employer_allowed(7) is True
    assert scoped.is_employer_allowed(8) is False
    assert scoped.is_employer_allowed(None) is False, "无归属单位不得被授权范围放行"
    unrestricted = OpenApiPrincipal(client_id=1, key_id="k", enterprise_id=1, env="prod",
                                    scopes=frozenset(), allowed_employer_ids=None)
    assert unrestricted.is_employer_allowed(999) is True
    assert unrestricted.is_employer_allowed(None) is True


def test_h1_query_filters_by_employer_scope():
    from backend.services.openapi.serializers import insured_persons_query
    ctx = _h1_setup()
    with SessionLocal() as s:
        scoped = insured_persons_query(s, ctx["enterprise_id"],
                                       employer_ids=frozenset({ctx["emp_a"]})).all()
        ids = {p.id for p in scoped}
        assert ids == {ctx["person_a"]}, f"限定单位A的 key 只应读到甲，实际={ids}"
        unrestricted = insured_persons_query(s, ctx["enterprise_id"], employer_ids=None).all()
        unrestricted_ids = {p.id for p in unrestricted}
        assert {ctx["person_a"], ctx["person_b"]} <= unrestricted_ids, "不限范围应能读到全部"


def test_h1_enrollment_position_gate():
    from backend.services.openapi.declarations import _position_or_422
    ctx = _h1_setup()
    with SessionLocal() as s:
        allowed = frozenset({ctx["emp_a"]})
        # 授权范围内岗位：放行
        assert _position_or_422(s, ctx["enterprise_id"], ctx["pos_a"], allowed) is not None
        # 范围外岗位：422（与"不属本企业"同口径）
        try:
            _position_or_422(s, ctx["enterprise_id"], ctx["pos_b"], allowed)
            assert False, "限定单位A的 key 不应能给单位B的岗位写参保"
        except HTTPException as exc:
            assert exc.status_code == 422
        # 不限范围：放行单位B
        assert _position_or_422(s, ctx["enterprise_id"], ctx["pos_b"], None) is not None


def test_h1_termination_target_gate():
    from backend.services.openapi.declarations import _find_termination_target
    ctx = _h1_setup()
    with SessionLocal() as s:
        allowed = frozenset({ctx["emp_a"]})
        # 按 person_id：范围外返回 None（与不存在同口径）
        assert _find_termination_target(s, ctx["enterprise_id"], ctx["person_b"], "", allowed) is None
        got = _find_termination_target(s, ctx["enterprise_id"], ctx["person_a"], "", allowed)
        assert got is not None and got.id == ctx["person_a"]
        # 按身份证号：范围外返回 None，范围内命中
        assert _find_termination_target(s, ctx["enterprise_id"], None, ctx["idnum_b"], allowed) is None
        got2 = _find_termination_target(s, ctx["enterprise_id"], None, ctx["idnum_a"], allowed)
        assert got2 is not None and got2.id == ctx["person_a"]


def run():
    test_m1_enterprise_sees_masked_admin_sees_full()
    print("M1 企业端脱敏 / admin 全号: OK")
    test_h2_insurer_portal_masks_id_number()
    print("H2 保司核保视图脱敏: OK")
    test_m2_insurer_cannot_read_other_enterprise_monthly_summary()
    print("M2 保司不得读别家账单: OK")
    test_h1_principal_is_employer_allowed()
    print("H1 principal.is_employer_allowed: OK")
    test_h1_query_filters_by_employer_scope()
    print("H1 名单查询按授权单位过滤: OK")
    test_h1_enrollment_position_gate()
    print("H1 参保申报岗位越权 422: OK")
    test_h1_termination_target_gate()
    print("H1 停保申报越权不可见: OK")
    print("\nAll cross-subject exposure tests: PASS")


if __name__ == "__main__":
    run()
