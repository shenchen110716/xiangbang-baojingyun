"""POST /api/plan-tiers 的 HTTP 层契约：单条与整批走的是 FastAPI 的联合体解析。

为什么必须有这一个文件：`occupation_class_rework_test.py` 是把 `add_plan_tier(...)`
当普通 Python 函数直接调的，`PlanTierIn | list[PlanTierIn]` 的请求体解析**从未被执行**
过——那条路在测试里走的一直是旁门。能不能真的 POST 一个数组进去、单对象的返回形状
有没有被联合体改掉、422 的形状变成了什么样，只有发真请求才知道（复审 M5）。

顺带钉住一个已知的、刻意接受的形状变化：联合体让单对象的 422 `detail` 从 1 条变成
2 条，`loc` 里多出联合分支名。本仓唯一的客户端（web/src/api/client.ts:25）整体取
`data.detail` 从不读 `loc`，`/openapi/v1` 下也不存在这个端点，所以没有真实消费者；
但把它写成断言，将来谁想按 `loc` 做字段级报错时能当场看见这笔账。
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mktemp(suffix='.db')}"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from backend.app import app, startup  # noqa: E402
from backend.core.db import SessionLocal  # noqa: E402
from backend.core.occupation import OCCUPATION_CLASSES  # noqa: E402
from backend.core.security import pwd  # noqa: E402
from backend.models import InsurancePlan, Insurer, PlanTier, User  # noqa: E402

startup()
client = TestClient(app)

LOW, MID, HIGH = OCCUPATION_CLASSES[0], OCCUPATION_CLASSES[1], OCCUPATION_CLASSES[2]


def _setup() -> tuple[dict, int, int]:
    with SessionLocal() as s:
        insurer = Insurer(name="分档契约保司", status="active")
        s.add(insurer); s.flush()
        plan_a = InsurancePlan(name="契约产品A", insurer=insurer.name, insurer_id=insurer.id,
                               insurer_email="u@example.com", price=30.0, commission_rate=0,
                               profit_amount=0, status="active", billing_mode="monthly",
                               effective_mode="immediate")
        plan_b = InsurancePlan(name="契约产品B", insurer=insurer.name, insurer_id=insurer.id,
                               insurer_email="u@example.com", price=40.0, commission_rate=0,
                               profit_amount=0, status="active", billing_mode="monthly",
                               effective_mode="immediate")
        s.add_all([plan_a, plan_b]); s.flush()
        if not s.query(User).filter(User.username == "tier_contract_admin").first():
            s.add(User(username="tier_contract_admin", password_hash=pwd.hash("admin1234"),
                       name="契约后台", role="admin"))
        s.commit()
        plan_a_id, plan_b_id = plan_a.id, plan_b.id
    login = client.post("/api/auth/login", json={"username": "tier_contract_admin",
                                                 "password": "admin1234", "portal": "admin"})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}, plan_a_id, plan_b_id


def _tier_count(plan_id: int) -> int:
    with SessionLocal() as s:
        return s.query(PlanTier).filter(PlanTier.plan_id == plan_id).count()


def test_single_object_returns_an_object() -> None:
    headers, plan_a, _ = _setup()
    resp = client.post("/api/plan-tiers", headers=headers,
                       json={"plan_id": plan_a, "occupation_class": LOW, "price": 30})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, dict), f"单对象请求必须返回对象，实得 {type(body)}"
    assert body["occupation_class"] == LOW
    print("  单对象 -> 对象 ok")


def test_array_returns_an_array_and_persists_all_rows() -> None:
    headers, _, plan_b = _setup()
    before = _tier_count(plan_b)
    resp = client.post("/api/plan-tiers", headers=headers,
                       json=[{"plan_id": plan_b, "occupation_class": LOW, "price": 30},
                             {"plan_id": plan_b, "occupation_class": HIGH, "price": 180}])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body, list) and len(body) == 2, f"数组请求必须返回 2 元数组，实得 {body!r}"
    assert {row["occupation_class"] for row in body} == {LOW, HIGH}
    assert _tier_count(plan_b) == before + 2, "两档必须都落库"
    print("  数组 -> 数组，两行都落库 ok")


def test_bad_batches_are_rejected_without_persisting() -> None:
    headers, plan_a, plan_b = _setup()
    before_a, before_b = _tier_count(plan_a), _tier_count(plan_b)
    cases = {
        "空数组": ([], 400),
        "混产品": ([{"plan_id": plan_a, "occupation_class": LOW, "price": 1},
                  {"plan_id": plan_b, "occupation_class": LOW, "price": 1}], 400),
        "重复档": ([{"plan_id": plan_a, "occupation_class": MID, "price": 1},
                  {"plan_id": plan_a, "occupation_class": MID, "price": 2}], 400),
        "非法类别": ([{"plan_id": plan_a, "occupation_class": "3类", "price": 1}], 422),
        "产品不存在": ([{"plan_id": 10 ** 7, "occupation_class": MID, "price": 1}], 404),
        "负价": ([{"plan_id": plan_a, "occupation_class": MID, "price": -1}], 422),
    }
    for label, (payload, expected) in cases.items():
        resp = client.post("/api/plan-tiers", headers=headers, json=payload)
        assert resp.status_code == expected, f"{label}: 期望 {expected}，实得 {resp.status_code} {resp.text}"
    assert (_tier_count(plan_a), _tier_count(plan_b)) == (before_a, before_b), \
        "任何被拒的请求都不许留下分档价"
    print("  空数组/混产品/重复档/非法类别/产品不存在/负价 全部被拒且零落库 ok")


def test_union_changed_the_422_shape_and_nothing_consumes_it() -> None:
    headers, plan_a, _ = _setup()
    resp = client.post("/api/plan-tiers", headers=headers,
                       json={"plan_id": plan_a, "occupation_class": "不存在的类", "price": 1})
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    # 联合体的代价：单对象的字段错误现在报两条（对象分支 + 数组分支各一条），
    # loc 里带上了分支名。这是刻意接受的——见模块 docstring。
    assert isinstance(detail, list) and len(detail) == 2, f"期望 2 条校验错误，实得 {detail!r}"
    branches = {entry["loc"][1] for entry in detail}
    assert branches == {"PlanTierIn", "list[PlanTierIn]"}, f"分支名变了：{branches}"
    client_source = (Path(__file__).resolve().parents[1] / "web/src/api/client.ts").read_text(encoding="utf-8")
    assert "data?.detail" in client_source and ".loc" not in client_source, \
        "前端开始读 422 的 loc 了：联合体多出的分支名会让字段级报错错位，需要重新设计请求体"
    print("  422 形状变化已钉住，且前端仍不读 loc ok")


def test_openapi_v1_has_no_plan_tiers_endpoint() -> None:
    """对外开放平台没有这个端点，所以联合体不触及任何外部契约。"""
    schema = client.get("/openapi/v1/openapi.json")
    assert schema.status_code == 200, schema.text
    paths = schema.json().get("paths", {})
    assert not [p for p in paths if "plan-tier" in p], f"开放平台出现了分档价端点：{list(paths)}"
    print("  /openapi/v1 下无分档价端点 ok")


def run() -> None:
    test_single_object_returns_an_object()
    test_array_returns_an_array_and_persists_all_rows()
    test_bad_batches_are_rejected_without_persisting()
    test_union_changed_the_422_shape_and_nothing_consumes_it()
    test_openapi_v1_has_no_plan_tiers_endpoint()
    print("plan tiers http contract test passed")


if __name__ == "__main__":
    run()
