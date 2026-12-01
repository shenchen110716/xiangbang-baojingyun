"""职业类别定价：静默兜底改为当场报错（occupation-class-unification AC9–AC12）。

**被修掉的缺陷**：`plan_price_for_class` 原来是
`if occupation_class: tier=...; if tier: return tier.price` + `return plan.price`。
于是「这个人是几类我不知道」（`待定`、空串）和「这个产品没配这一档」两件完全不同的事，
都静默回落到套餐基准价。按本仓分档形状（基准 30 / `1-3类`=30 / `4类`=90 / `5类`=180 /
`超5类`=300），一个该收 180 的人被按 30 收——少收 6 倍，而且日志、页面、导出文件里
全都看不出任何异常。

修法按「这个数字最终去哪里」分三档（规格 §D3）：

- 持久化 / 结算 / 对外发送 → 严格，HTTPException(409)，绝不猜价；
- 落进人类当权威依据的文件 → 可回基准价，但文件必须多一列「定价异常」把话说明白；
- 只渲染在交互式列表里 → 可回基准价 + 行上 `pricing_error`，页面还能用，错价依然可见。

本文件逐条钉死这三档，外加两个前置闸门（定类时就拦住坏状态、对外邮件发送前整批预检）。
"""
import asyncio
import inspect
import io
import json
import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ID_A = "110101199001011230"
ID_B = "110101199001021239"
ID_C = "110101199001031238"
ID_D = "110101199001041237"
ID_E = "110101199001051236"


async def _drain(response):
    return b"".join([chunk async for chunk in response.body_iterator])


def body_of(response) -> bytes:
    return asyncio.run(_drain(response))


def expect_409(label, fn, *args, **kwargs) -> str:
    from fastapi import HTTPException

    try:
        result = fn(*args, **kwargs)
    except HTTPException as error:
        assert error.status_code == 409, f"{label}: 期望 409，实得 {error.status_code}"
        assert isinstance(error.detail, str) and error.detail, f"{label}: detail 必须是非空文案"
        return error.detail
    raise AssertionError(f"{label}: 必须抛 409，却返回了 {result!r}（静默兜底又回来了）")


def expect_400(label, fn, *args, **kwargs) -> str:
    from fastapi import HTTPException

    try:
        result = fn(*args, **kwargs)
    except HTTPException as error:
        assert error.status_code == 400, f"{label}: 期望 400，实得 {error.status_code}"
        return str(error.detail)
    raise AssertionError(f"{label}: 必须抛 400，却返回了 {result!r}")


class CountingEmailProvider:
    """统计 send_email 调用次数的假 provider。AC11b 的核心断言是「零次调用」——
    错价邮件一旦发给保司就撤不回来，所以不能只断言返回码。"""

    def __init__(self):
        self.calls = []

    def __call__(self):
        return self

    def send_email(self, to, subject, body, attachments=None):
        self.calls.append({"to": to, "subject": subject, "attachments": attachments})

        class _Result:
            ok = True
            request_id = "mock-email-request-id"
            message = "ok"
            data: dict = {}

        return _Result()


def run():
    with tempfile.TemporaryDirectory(prefix="xbb-occupation-pricing-") as folder:
        os.environ["DATABASE_URL"] = f"sqlite:///{Path(folder) / 'test.db'}"
        os.environ.setdefault("ID_ENCRYPTION_KEY", "occupation-pricing-test-key")
        os.environ["ADMIN_PASSWORD"] = "admin123"
        os.environ["ENTERPRISE_PASSWORD"] = "enterprise123"
        os.environ["INTEGRATION_MODE"] = "mock"

        import openpyxl
        from sqlalchemy import select

        from backend.app import startup
        from backend.core.business_time import business_now, business_today
        from backend.core.db import SessionLocal
        from backend.core.occupation import OCCUPATION_CLASSES, PENDING_OCCUPATION_CLASS
        from backend.core.security import pwd
        from backend.models import (
            ActualEmployer, AgentCommission, Enterprise, EnrollmentEmail, InsurancePlan,
            Insurer, InsuredPerson, PlanTier, Policy, PolicyMember, PositionVideo, User,
            WorkPosition,
        )
        from backend.routers import enrollment as enrollment_router
        from backend.routers.enrollment import enrollment_email, enrollment_email_aggregate, enrollment_export
        from backend.routers.insured import insured as insured_list
        from backend.routers.positions import review_position
        from backend.routers.reports import export_policy, export_premium_details, premium_details
        from backend.schemas import PositionReviewIn
        from backend.services.commissions import commission_accrual
        from backend.services.insurer_settlement import _policy_cumulative_premium, insurer_monthly_premium_rows
        from backend.services.policies import policy_dict, policy_premium_consumed
        from backend.services.policy_members import activate_person_policy
        from backend.services.pricing import plan_price_for_class, plan_price_for_class_display

        startup()
        today = business_today()
        now = business_now()

        with SessionLocal() as session:
            admin = session.scalar(select(User).where(User.role == "admin"))

            insurer = Insurer(name="甲保司", status="active")
            session.add(insurer)
            session.flush()

            # 基准 30，四档 30/90/180/300——线上就是这个形状，6 倍少收的那一档是 超5类。
            tiered = InsurancePlan(name="分档产品", insurer="甲保司", insurer_id=insurer.id,
                                   insurer_email="underwriting@example.com", price=30.0,
                                   commission_rate=0, profit_amount=0, status="active",
                                   billing_mode="monthly", effective_mode="immediate")
            # 零分档产品：按规格 §D3，合法走基准价，闸门不得误拦。
            flat = InsurancePlan(name="未分档产品", insurer="甲保司", insurer_id=insurer.id,
                                 insurer_email="underwriting@example.com", price=30.0,
                                 commission_rate=0, profit_amount=0, status="active",
                                 billing_mode="monthly", effective_mode="immediate")
            # 只配了 4类 一档：定 超5类 的人在这里必须报错，而不是回落到 50。
            partial = InsurancePlan(name="半档产品", insurer="甲保司", insurer_id=insurer.id,
                                    insurer_email="underwriting@example.com", price=50.0,
                                    commission_rate=0, profit_amount=0, status="active",
                                    billing_mode="monthly", effective_mode="immediate")
            enterprise = Enterprise(name="定价测试企业", usage_balance=100000.0)
            session.add_all([tiered, flat, partial, enterprise])
            session.commit()

            session.add_all([
                PlanTier(plan_id=tiered.id, occupation_class="1-3类", price=30.0, status="active"),
                PlanTier(plan_id=tiered.id, occupation_class="4类", price=90.0, status="active"),
                PlanTier(plan_id=tiered.id, occupation_class="5类", price=180.0, status="active"),
                PlanTier(plan_id=tiered.id, occupation_class="超5类", price=300.0, status="active"),
                PlanTier(plan_id=partial.id, occupation_class="4类", price=90.0, status="active"),
            ])
            session.commit()

            # ---------------- AC9：决策表逐行 ----------------
            signature = inspect.signature(plan_price_for_class)
            assert signature.parameters["occupation_class"].default is inspect.Parameter.empty, (
                "plan_price_for_class 不得保留 occupation_class 默认值——默认值本身就是静默兜底的入口"
            )

            assert plan_price_for_class(session, tiered, "5类") == 180.0
            assert plan_price_for_class(session, tiered, "超5类") == 300.0
            assert plan_price_for_class(session, tiered, "1-3类") == 30.0
            # 零分档产品走基准价，合法，不抛
            assert plan_price_for_class(session, flat, "4类") == 30.0
            # 有分档但没命中 → 报错，绝不回落到 50
            detail_missing = expect_409("有档未命中", plan_price_for_class, session, partial, "超5类")
            # 词表外的值 / 未定级 / 空值 → 一律报错
            detail_unknown = expect_409("词表外值", plan_price_for_class, session, tiered, "3类")
            detail_pending = expect_409("未定级", plan_price_for_class, session, tiered, PENDING_OCCUPATION_CLASS)
            detail_empty = expect_409("空串", plan_price_for_class, session, tiered, "")
            detail_none = expect_409("None", plan_price_for_class, session, tiered, None)
            print("  AC9 决策表 6 行逐行通过")

            # ---------------- AC10(a)(b)(c)：错误形态 ----------------
            for label, detail in (("待定", detail_pending), ("空串", detail_empty), ("None", detail_none),
                                  ("词表外值", detail_unknown)):
                assert detail.startswith("职业类别未确定"), f"{label} 应走「职业类别未确定」，实得：{detail}"
            assert PENDING_OCCUPATION_CLASS in detail_pending, detail_pending
            assert "3类" in detail_unknown, "必须回显当前值，运维才知道库里是什么"
            assert detail_missing.startswith("缺少分档价格"), detail_missing
            assert partial.name in detail_missing and "超5类" in detail_missing, (
                f"缺档文案必须回显产品名与类别，实得：{detail_missing}")
            print("  AC10(a)(b)(c) 错误形态可断言")

            # 非严格口径：同样的输入不抛，返回 (基准价, 非空文案)
            price, error = plan_price_for_class_display(session, partial, "超5类")
            assert price == 50.0 and error.startswith("缺少分档价格"), (price, error)
            price_ok, error_ok = plan_price_for_class_display(session, tiered, "5类")
            assert price_ok == 180.0 and error_ok == "", (price_ok, error_ok)

            # ---------------- AC10(d)：开放平台信封（按接线断言，不是按端点）----------------
            # 规格 AC10(d) 原文要求「经 /openapi/v1 时信封为 code=42200」。但 /openapi/v1
            # 现有端点里**没有任何一个会算价**——申报走 declarations（只建人、不定价），
            # 导出任务走异步队列。所以那条断言在当前代码上不可能被触发，不是实现漏了。
            # 这里退一步断言**真正起作用的那段接线**：409 → E_BIZ 的映射与 err() 的包形状。
            # 将来某个 /openapi/v1 端点开始定价，它会自动落到这条映射上，无需额外接线。
            import json as _json
            import re as _re

            from backend.routers.openapi.common import E_BIZ, _http_code, err

            assert _http_code(409) == E_BIZ, _http_code(409)
            envelope_response = err(_http_code(409), detail_pending, None, 409)
            assert envelope_response.status_code == 409
            envelope = _json.loads(envelope_response.body)
            assert envelope["code"] == 42200, envelope
            assert envelope["message"] == detail_pending, envelope
            assert envelope["data"] is None, envelope
            assert _re.fullmatch(r"[0-9a-f]{32}", envelope["request_id"]), envelope
            print("  AC10(d) 409→E_BIZ=42200 信封接线 ok（无定价端点，按接线断言）")

            # ---------------- 夹具：人、岗位、保单 ----------------
            employer = ActualEmployer(enterprise_id=enterprise.id, name="实际用工单位", credit_code="91310000MA1K3AAA1A")
            session.add(employer)
            session.commit()

            def make_position(name, plan, occupation_class, status="approved"):
                item = WorkPosition(enterprise_id=enterprise.id, actual_employer_id=employer.id,
                                    actual_employer=employer.name, name=name, plan_id=plan.id,
                                    occupation_class=occupation_class, status=status)
                session.add(item)
                session.commit()
                return item

            pos_ok = make_position("正常岗位", tiered, "5类")
            # 坏状态：岗位已定到产品上但等级仍是未定级。库约束允许（待定是合法状态值），
            # 定价时必须当场拒绝——这正是本次要暴露的那种人。
            pos_pending = make_position("未定级岗位", tiered, PENDING_OCCUPATION_CLASS)
            pos_missing = make_position("缺档岗位", partial, "超5类")

            def make_person(name, id_number, position, occupation_class, status="active"):
                person = InsuredPerson(enterprise_id=enterprise.id, name=name, id_number=id_number,
                                       position_id=position.id, occupation_class=occupation_class,
                                       status=status, created_at=now)
                session.add(person)
                session.commit()
                return person

            person_ok = make_person("正常人员", ID_A, pos_ok, "5类")
            person_pending = make_person("未定级人员", ID_B, pos_pending, PENDING_OCCUPATION_CLASS)
            person_missing = make_person("缺档人员", ID_C, pos_missing, "超5类")

            # ---------------- AC11 档位一：严格 7 处 ----------------
            # 1) policy_members.py:132 —— 价格的落库点，错价在这里被永久固化
            before = session.scalar(select(PolicyMember.id).order_by(PolicyMember.id.desc()))
            member_count_before = len(list(session.scalars(select(PolicyMember.id))))
            expect_409("参保冻结(待定)", activate_person_policy, session, person_pending)
            session.rollback()
            expect_409("参保冻结(缺档)", activate_person_policy, session, person_missing)
            session.rollback()
            member_count_after = len(list(session.scalars(select(PolicyMember.id))))
            assert member_count_after == member_count_before, (
                f"409 之后绝不允许落下 PolicyMember：{member_count_before} -> {member_count_after}")
            assert session.scalar(select(PolicyMember.id).order_by(PolicyMember.id.desc())) == before
            # 正常人照常参保成功（证明严格没把正常流程打死）
            member_ok = activate_person_policy(session, person_ok)
            session.commit()
            assert member_ok is not None
            snapshot_ok = json.loads(member_ok.rate_snapshot_json)
            assert snapshot_ok["insurance_base_price"] == 180.0, snapshot_ok["insurance_base_price"]
            print("  AC11-1 参保冻结：409 且不落 PolicyMember；正常人冻结价=180")

            # 构造"存量脏数据"：绕过参保闸门直接插 PolicyMember，模拟修复前就已经
            # 带着坏等级在保的人——下面 4 个结算/佣金口径必须在他们身上 409。
            policy_bad = Policy(policy_no="POL-BAD-0001", enterprise_id=enterprise.id, plan_id=tiered.id,
                                status="active", start_date=today.isoformat())
            session.add(policy_bad)
            session.flush()
            member_bad = PolicyMember(policy_id=policy_bad.id, person_id=person_pending.id,
                                      rate_snapshot_json="{}", effective_at=now - timedelta(days=5),
                                      status="active")
            session.add(member_bad)
            person_pending.policy_id = policy_bad.id
            session.commit()

            # 2) insurer_settlement.py:60 保司累计应收
            expect_409("保司累计应收", _policy_cumulative_premium, session, policy_bad, tiered)
            # 3) insurer_settlement.py:141 保司月度明细行
            expect_409("保司月度明细", insurer_monthly_premium_rows, session, insurer.id, today.year, today.month)
            # 5) policies.py:60 保费已消耗（会驱动待停保扫描建记录，是状态而非展示）
            expect_409("保费已消耗", policy_premium_consumed, policy_bad, session)
            # 4) commissions.py:40 佣金计提（冻结快照缺键时的重算分支）
            relation = AgentCommission(agent_id=admin.id, enterprise_id=enterprise.id, plan_id=tiered.id,
                                       mode="rebate", rate=0.0, status="active")
            session.add(relation)
            session.commit()
            expect_409("佣金计提", commission_accrual, session, relation)
            print("  AC11-2..5 结算/佣金/消耗四处均 409")

            # ---------------- AC11e：空串收口 ----------------
            # 必须挂在 flat 上、而不是 tiered：commission_accrual 按
            # (enterprise_id, plan_id) 选成员、再按 PolicyMember.id 升序遍历，挂在 tiered
            # 上就会先撞到上面那个未定级的人，抛出的是定价 409、不是孤儿分支的 409，
            # 于是 commissions.py 的孤儿分支零覆盖而测试照样绿。flat 上这是唯一的保单。
            orphan_policy = Policy(policy_no="POL-ORPHAN-01", enterprise_id=enterprise.id, plan_id=flat.id,
                                   status="active", start_date=today.isoformat())
            session.add(orphan_policy)
            session.flush()
            orphan_member = PolicyMember(policy_id=orphan_policy.id, person_id=999999,
                                         rate_snapshot_json="{}", effective_at=now - timedelta(days=3),
                                         status="active")
            session.add(orphan_member)
            orphan_relation = AgentCommission(agent_id=admin.id, enterprise_id=enterprise.id, plan_id=flat.id,
                                              mode="rebate", rate=0.0, status="active")
            session.add(orphan_relation)
            session.commit()
            # 佣金：参保人记录已不存在且无冻结快照 → 不兜底，409 专属文案（这是钱）
            orphan_detail = expect_409("佣金·参保人不存在", commission_accrual, session, orphan_relation)
            # 断言专属文案，不只断言"抛了 409"：否则换成任何别的 409 都看不出来。
            assert f"PolicyMember {orphan_member.id}" in orphan_detail and "参保人记录已不存在" in orphan_detail, orphan_detail
            # policy_premium_consumed：person 为 None 时跳过该成员，与 insurer_settlement 一致
            consumed = policy_premium_consumed(orphan_policy, session)
            assert consumed == 0.0, f"参保人记录不存在的成员应被跳过，实得 {consumed}"
            print(f"  AC11e 空串收口：佣金 409（{orphan_detail[:24]}…），保费消耗跳过缺失人员")

            # ---------------- AC11b：对外邮件整批预检 ----------------
            counting = CountingEmailProvider()
            original_provider = enrollment_router.email_provider
            enrollment_router.email_provider = counting
            try:
                date_value = now.strftime("%Y-%m-%d")
                emails_before = len(list(session.scalars(select(EnrollmentEmail.id))))
                # 当批 3 个异常人员（含两种错因），detail 必须一次列全
                person_pending_2 = make_person("未定级人员乙", ID_D, pos_pending, PENDING_OCCUPATION_CLASS)
                person_pending_3 = make_person("未定级人员丙", ID_E, pos_pending, PENDING_OCCUPATION_CLASS)
                detail = expect_409("对外邮件·单位", enrollment_email, enterprise.id, tiered.id,
                                    "enrollment", date_value, admin, session)
                for name in ("未定级人员", "未定级人员乙", "未定级人员丙"):
                    assert name in detail, f"detail 必须一次列出全部异常人员，缺 {name}：{detail}"
                assert counting.calls == [], "定价异常时 send_email 必须零次调用"
                assert len(list(session.scalars(select(EnrollmentEmail.id)))) == emails_before, (
                    "409 时不得新增 EnrollmentEmail 记录")

                detail_aggregate = expect_409("对外邮件·汇总", enrollment_email_aggregate, tiered.id,
                                              "enrollment", date_value, admin, session)
                assert "未定级人员丙" in detail_aggregate, detail_aggregate
                assert counting.calls == [], "汇总发送同样必须零调用"
                assert len(list(session.scalars(select(EnrollmentEmail.id)))) == emails_before

                # 全批正常 → 照常 200 且恰好发一次（证明预检没把正常发送打死）
                for bad in (person_pending, person_pending_2, person_pending_3, person_missing):
                    session.delete(bad)
                session.commit()
                result = enrollment_email(enterprise.id, tiered.id, "enrollment", date_value, admin, session)
                assert result["ok"] is True and result["people_count"] == 1, result
                assert len(counting.calls) == 1, f"全批正常时应恰好发一次，实得 {len(counting.calls)}"
                assert len(list(session.scalars(select(EnrollmentEmail.id)))) == emails_before + 1
            finally:
                enrollment_router.email_provider = original_provider
            print("  AC11b 对外邮件：异常零发送、detail 列全 3 人、正常批照常 1 次")

            # 异常人员重新放回来，供导出/列表用例使用
            person_pending = make_person("未定级人员", ID_B, pos_pending, PENDING_OCCUPATION_CLASS)
            person_missing = make_person("缺档人员", ID_C, pos_missing, "超5类")

            # ---------------- AC11c：文件导出自带「定价异常」列 ----------------
            expected_enterprise_prefix = ["投保单位", "实际工作单位", "岗位", "姓名", "身份证号", "职业类别",
                                          "保费", "状态", "日期"]
            expected_internal_prefix = ["投保单位", "实际工作单位", "岗位", "姓名", "身份证号", "职业类别",
                                        "保险原价", "保司结算底价", "平台利润", "销售最低价", "实际销售价",
                                        "总返佣金额", "业务员佣金", "状态", "日期"]
            # 必须是企业主管（owner）：allowed_employer_ids 只放行 admin / owner /
            # 带授权范围的 project_manager，普通 enterprise 账号连导出都进不去。
            enterprise_user = User(username="occupation_ent", password_hash=pwd.hash("ent12345"),
                                   name="企业管理员", role="enterprise", enterprise_id=enterprise.id,
                                   enterprise_role="owner", is_owner=True)
            session.add(enterprise_user)
            session.commit()
            session.refresh(enterprise_user)

            for label, actor, expected_prefix in (("内部角色", admin, expected_internal_prefix),
                                                  ("企业角色", enterprise_user, expected_enterprise_prefix)):
                response = enrollment_export("enrollment", now.strftime("%Y-%m-%d"), None, actor, session)
                assert response.status_code == 200, f"{label} CSV 导出必须仍是 200"
                text = body_of(response).decode("utf-8-sig")
                lines = [line for line in text.splitlines() if line.strip()]
                header = lines[0].split(",")
                assert header[:-1] == expected_prefix, f"{label} 既有列序/列数被改动：{header}"
                assert header[-1] == "定价异常", f"{label} 表头末列必须是「定价异常」，实得 {header[-1]}"
                by_name = {line.split(",")[3]: line.split(",") for line in lines[1:]}
                assert by_name["正常人员"][-1] == "", f"{label} 正常人员该列必须为空：{by_name['正常人员']}"
                assert "职业类别未确定" in by_name["未定级人员"][-1], by_name["未定级人员"]
                assert "缺少分档价格" in by_name["缺档人员"][-1], by_name["缺档人员"]
            print("  AC11c CSV：两份表头各带末列「定价异常」，列序未变")

            # 保单人员明细 xlsx。注意保单导出的定价口径是**保单自己的产品**，不是人员
            # 岗位上那个产品——所以"缺档"必须用一张挂在半档产品上的保单来构造，
            # 把 缺档人员 挂到全档产品的保单上他是能定出价的（这正是 attempt 的一个坑）。
            policy_partial = Policy(policy_no="POL-PARTIAL-01", enterprise_id=enterprise.id,
                                    plan_id=partial.id, status="active", start_date=today.isoformat())
            session.add(policy_partial)
            session.flush()
            session.add_all([
                PolicyMember(policy_id=policy_bad.id, person_id=person_pending.id, rate_snapshot_json="{}",
                             effective_at=now - timedelta(days=2), status="active"),
                PolicyMember(policy_id=policy_bad.id, person_id=person_ok.id, rate_snapshot_json="{}",
                             effective_at=now - timedelta(days=2), status="active"),
                PolicyMember(policy_id=policy_partial.id, person_id=person_missing.id, rate_snapshot_json="{}",
                             effective_at=now - timedelta(days=2), status="active"),
            ])
            session.commit()
            expected_policy_enterprise = ["保单号", "投保单位", "实际用工单位", "岗位", "职业类别", "被保险人",
                                          "身份证号", "保险公司", "保险方案", "实际销售价", "开始日期",
                                          "结束日期", "保单状态"]
            expected_policy_internal = ["保单号", "投保单位", "实际用工单位", "岗位", "职业类别", "被保险人",
                                        "身份证号", "保险公司", "保险方案", "保险原价", "总返佣比例",
                                        "总返佣金额", "保司结算底价", "平台利润", "销售最低价", "实际销售价",
                                        "业务员佣金", "开始日期", "结束日期", "保单状态"]
            for label, actor, expected_prefix in (("内部角色", admin, expected_policy_internal),
                                                  ("企业角色", enterprise_user, expected_policy_enterprise)):
                response = export_policy(policy_bad.id, actor, session, False)
                book = openpyxl.load_workbook(io.BytesIO(body_of(response)), data_only=True)
                sheet = book.active
                header = [cell.value for cell in sheet[1]]
                assert header[:-1] == expected_prefix, f"{label} xlsx 既有列被改动：{header}"
                assert header[-1] == "定价异常", f"{label} xlsx 末列必须是「定价异常」，实得 {header[-1]}"
                rows = {row[5]: row for row in sheet.iter_rows(min_row=2, values_only=True)}
                assert rows["正常人员"][-1] in (None, ""), rows["正常人员"]
                assert "职业类别未确定" in str(rows["未定级人员"][-1]), rows["未定级人员"]
                book.close()

                # 半档产品那张保单：同一列必须写出"缺少分档价格"
                response = export_policy(policy_partial.id, actor, session, False)
                book = openpyxl.load_workbook(io.BytesIO(body_of(response)), data_only=True)
                sheet = book.active
                assert [cell.value for cell in sheet[1]][-1] == "定价异常"
                rows = {row[5]: row for row in sheet.iter_rows(min_row=2, values_only=True)}
                assert "缺少分档价格" in str(rows["缺档人员"][-1]), rows["缺档人员"]
                book.close()
            print("  AC11c xlsx：两份表头各带末列「定价异常」，列序未变")

            # ---------------- AC11d：交互式列表宽松 ----------------
            rows = insured_list("", 0, admin, session)
            by_name = {row["name"]: row for row in rows}
            assert by_name["正常人员"].get("pricing_error", "") == "", by_name["正常人员"].get("pricing_error")
            assert "职业类别未确定" in by_name["未定级人员"]["pricing_error"], by_name["未定级人员"]
            assert "缺少分档价格" in by_name["缺档人员"]["pricing_error"], by_name["缺档人员"]
            assert by_name["未定级人员"]["sale_price"] == 30.0, "宽松档仍给基准价，页面不至于空白"

            detail_payload = premium_details((today - timedelta(days=10)).isoformat(), today.isoformat(),
                                             None, "", None, admin, session)
            report_rows = {row["person_name"]: row for row in detail_payload["rows"]}
            assert "职业类别未确定" in report_rows["未定级人员"]["pricing_error"], report_rows["未定级人员"]
            assert report_rows["正常人员"].get("pricing_error", "") == ""

            policy_payload = policy_dict(policy_bad, session)
            assert policy_payload["pricing_error"], "保单聚合行必须把定价异常显式带出来"
            print("  AC11d 交互式列表：200 + 行上 pricing_error，页面可用")

            # 报表 xlsx 同样带列（规格 §D3 原则②：落进文件的价格必须自带错误列）
            response = export_premium_details((today - timedelta(days=10)).isoformat(), today.isoformat(),
                                              None, "", None, admin, session)
            book = openpyxl.load_workbook(io.BytesIO(body_of(response)), data_only=True)
            header = [cell.value for cell in book.active[1]]
            assert header[-1] == "定价异常", header
            book.close()

            # ---------------- AC12：定类前置闸门 ----------------
            gate_position = make_position("待定类岗位", partial, PENDING_OCCUPATION_CLASS, status="pending")
            session.add(PositionVideo(position_id=gate_position.id, name="核保视频", url="positions/x.mp4",
                                      status="pending"))
            session.commit()
            gate_detail = expect_400(
                "定类闸门·缺档", review_position, gate_position.id,
                PositionReviewIn(occupation_class="超5类", status="approved", plan_id=partial.id, review_note=""),
                admin, session)
            assert "超5类" in gate_detail and partial.name in gate_detail, gate_detail
            session.rollback()
            # 零分档产品定任意合法类别 → 放行（零分档走基准价是合法的，闸门不得误拦）
            ok_result = review_position(gate_position.id,
                                        PositionReviewIn(occupation_class="超5类", status="approved",
                                                         plan_id=flat.id, review_note=""),
                                        admin, session)
            assert ok_result["occupation_class"] == "超5类" and ok_result["plan_id"] == flat.id, ok_result
            # 命中档位 → 放行
            hit_result = review_position(gate_position.id,
                                         PositionReviewIn(occupation_class="4类", status="approved",
                                                          plan_id=partial.id, review_note=""),
                                         admin, session)
            assert hit_result["occupation_class"] == "4类", hit_result
            print(f"  AC12 定类闸门：缺档 400（{gate_detail[:30]}…），零分档与命中档放行")

            assert set(OCCUPATION_CLASSES) == {"1-3类", "4类", "5类", "超5类"}

    print("occupation class pricing test passed")


if __name__ == "__main__":
    run()
