"""脱敏证件号往返回归（2026-12-03）。

b49ee55 把 /api/insured 的证件号对非 admin 收成脱敏值（M1，这是对的），但两个
客户端都把读回的值回填进编辑表单、再无条件提交回来：

    web/src/views/insured/EmployeeEditorDialog.vue:96,217
    miniprogram/pages/employee-edit/employee-edit.js:104,331

后端此前把「脱敏值 != 明文」当成「用户改了证件号」，于是走校验位校验并 400。
结果：企业账号连只改手机号都保存不了，报错还是「身份证号校验位不正确，请核对」。
当时的回归测试只验了「读到的是脱敏值」，没验「把读到的值提交回去会怎样」，所以漏网。

这条红线钉的是那次往返，同时钉住修复不能把证件号校验放松掉。
"""
import os
import secrets
import sys
import tempfile
from pathlib import Path

os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mktemp(suffix='.db')}"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from backend.app import app, startup  # noqa: E402
from backend.core.db import SessionLocal  # noqa: E402
from backend.core.id_number import mask_id_number  # noqa: E402
from backend.core.security import pwd  # noqa: E402
from backend.models import Enterprise, InsuredPerson, User  # noqa: E402

startup()
client = TestClient(app)

# 两个号码的校验位都是真算过的（GB 11643），否则后端在「真的改号」那条分支上
# 会因为号码本身非法而 400，测不到这条红线想测的东西。
FULL_ID = "110101199001011237"
OTHER_ID = "110101199202022346"
BROKEN_ID = "110101199001011230"  # FULL_ID 末位校验位改错


def _fixture():
    suffix = secrets.token_hex(4)
    with SessionLocal() as s:
        ent = Enterprise(name=f"脱敏往返-{suffix}", status="active", usage_balance=999999.0)
        s.add(ent)
        s.flush()
        s.add(User(username=f"mid_ent_{suffix}", password_hash=pwd.hash("test1234"),
                   name="企业主", role="enterprise", enterprise_id=ent.id, is_owner=True))
        s.add(User(username=f"mid_adm_{suffix}", password_hash=pwd.hash("test1234"),
                   name="平台管理员", role="admin"))
        person = InsuredPerson(enterprise_id=ent.id, name=f"张三{suffix}",
                               id_number=FULL_ID, status="pending")
        s.add(person)
        s.commit()
        return suffix, person.id


def _login(username, portal):
    resp = client.post("/api/auth/login", json={
        "username": username, "password": "test1234", "portal": portal})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _stored(person_id):
    with SessionLocal() as s:
        return s.get(InsuredPerson, person_id).decrypted_id_number()


def _row(headers, person_id):
    rows = client.get("/api/insured", headers=headers).json()
    return next(r for r in rows if r["id"] == person_id)


def test_echoing_the_masked_number_counts_as_unchanged():
    """企业账号把表单里回填的脱敏号原样交回来 —— 这是「没改」，不是「改坏了」。"""
    suffix, person_id = _fixture()
    headers = _login(f"mid_ent_{suffix}", "enterprise")
    row = _row(headers, person_id)
    assert "*" in row["id_number"], f"前提不成立：企业端应拿到脱敏号，实际={row['id_number']}"

    # 网页端 :217 与小程序 :331 提交的同一份 payload（用户只想改手机号）
    resp = client.patch(f"/api/insured/{person_id}", headers=headers, json={
        "name": row["name"], "id_number": row["id_number"], "phone": "13800000000"})
    assert resp.status_code == 200, f"企业账号应能保存，实际 {resp.status_code} {resp.text}"
    assert resp.json()["phone"] == "13800000000", "手机号没改上"
    assert _stored(person_id) == FULL_ID, "库里的真实证件号被脱敏值覆盖了（数据损坏）"


def test_a_genuinely_broken_number_is_still_rejected():
    """修复不能把校验位放松掉：真的烂号还得 400。"""
    suffix, person_id = _fixture()
    headers = _login(f"mid_ent_{suffix}", "enterprise")
    resp = client.patch(f"/api/insured/{person_id}", headers=headers, json={
        "id_number": BROKEN_ID})
    assert resp.status_code == 400, f"烂号应被拒，实际 {resp.status_code} {resp.text}"
    assert _stored(person_id) == FULL_ID, "被拒之后不该留下任何写入"


def test_a_real_new_number_still_goes_through():
    """真的要改证件号（admin 看得到全号，能填出一个新的全号）仍然改得动。"""
    suffix, person_id = _fixture()
    headers = _login(f"mid_adm_{suffix}", "admin")
    resp = client.patch(f"/api/insured/{person_id}", headers=headers, json={
        "name": f"张三{suffix}", "id_number": OTHER_ID})
    assert resp.status_code == 200, f"合法新号应写入，实际 {resp.status_code} {resp.text}"
    assert _stored(person_id) == OTHER_ID, "合法新号没写进去"


def test_masked_echo_cannot_be_used_to_wipe_the_number():
    """另一种形状的脱敏串（不是本人号码的脱敏形式）不能蒙混过关。"""
    suffix, person_id = _fixture()
    headers = _login(f"mid_ent_{suffix}", "enterprise")
    foreign_mask = mask_id_number(OTHER_ID)
    assert foreign_mask != mask_id_number(FULL_ID), "前提不成立：两个脱敏串应不同"
    resp = client.patch(f"/api/insured/{person_id}", headers=headers, json={
        "id_number": foreign_mask})
    assert resp.status_code == 400, f"别人号码的脱敏串应被拒，实际 {resp.status_code}"
    assert _stored(person_id) == FULL_ID, "库里号码被改动了"


def run():
    test_echoing_the_masked_number_counts_as_unchanged()
    print("企业账号回交脱敏号 = 未修改，保存成功: OK")
    test_a_genuinely_broken_number_is_still_rejected()
    print("真的烂号仍然 400: OK")
    test_a_real_new_number_still_goes_through()
    print("合法新号仍然写得进去: OK")
    test_masked_echo_cannot_be_used_to_wipe_the_number()
    print("别人号码的脱敏串不能蒙混过关: OK")
    print("\nAll masked id_number round-trip tests: PASS")


if __name__ == "__main__":
    run()
