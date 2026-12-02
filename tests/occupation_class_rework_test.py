"""occupation-class-unification 返工：代码评审坐实的三个高危缺陷（F1/F2/F3）。

这三条都不是"分档判错了"，而是"分档判对了之后，调用方拿这个 409 做了错事"：

- **F1** 严格档的 409 文案不含人员标识，而四个"遍历全部企业"的循环（投保单位主列表、
  总览、账户报表、欠费扫描）又把这个 409 原样抛出去——任意一行坏数据让整页 500/409，
  欠费扫描整体中断后**所有**企业都不再生成待停保。能定位到人的页面正好一个已死。
- **F2** 开票金额取的是宽松档的数字，把同一个返回体里的 `pricing_error` 丢了：该按最高
  档收的人回落到基准价，这个少收近一个数量级的金额预填进开票申请，`POST /invoices`
  再把它原样落库。读接口要活（管理员得找到那个人），写接口必须死。
- **F3** `add_plan_tier` 没有覆盖闸门。`pricing.py` 刻意区分"完全不分档（合法）"与
  "分档了但缺这一档（报错）"，于是给一个不分档产品加**第一条**分档价的那一刻，它从
  合法翻成分档不全，该产品在保的、类别不等于新加那一档的人全部开始在严格档 409。
  生产只读盘点：`plan_tiers` 现有 0 行，两个在售产品都处在"不分档"态——这是下一步必踩。

另外两条静态断言钉住 F4（红字标记必须接到三个页面）与 F6（展示区间选项已按生产读数裁剪）——
它们是源码形状，不需要起数据库。

每条断言都先在修复前跑过一遍并确认变红，详见 docs/ai-handoffs/occupation-class-unification.md。
"""
import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ID_BAD = "110101199002011235"
ID_GOOD = "110101199002021234"
ID_TIER_A = "110101199002031233"
ID_TIER_B = "110101199002041232"
ID_TIER_C = "110101199002051231"
ID_TIER_D = "110101199002061230"
ID_TIER_E = "110101199002071239"
ID_TIER_F = "110101199002081238"


ROOT = Path(__file__).resolve().parents[1]


def test_f4_pricing_error_is_rendered_everywhere() -> None:
    """F4：pricing_error 原来只有 1/3 处前端消费者。每个前端消费者都必须把它渲染出来。

    宽松档被允许回落基准价的唯一对价就是这个红字标记。后端返回了、前端不显示，等于
    回到了"静默少收"——只是这次是前端静默的。
    """
    # 2026-12-03 补第四个消费者：小程序的「资金与发票」页。原来这里只列了三个电脑端
    # 页面，小程序被漏在清单外——于是它把 null 余额渲染成 ¥0.00 一直没人发现。
    # 清单必须覆盖所有前端消费者，少一个就等于留一个静默少收的出口。
    required = {
        "web/src/views/insured/WorkersView.vue": ("参保人列表", "row.pricing_error"),
        "web/src/views/reports/ReportsView.vue": ("保费明细报表", "row.pricing_error"),
        "web/src/views/policies/PolicyListView.vue": ("保单列表", "row.pricing_error"),
        "miniprogram/pages/billing/billing.wxml": ("小程序资金与发票", "item.pricing_error"),
    }
    missing = [f"{path}（{label}）" for path, (label, token) in required.items()
               if token not in (ROOT / path).read_text(encoding="utf-8")]
    assert not missing, "这些页面没有消费后端返回的 pricing_error：" + "、".join(missing)
    print(f"  F4 {len(required)} 个前端消费者都渲染了 pricing_error")


def test_f6_plan_range_options_match_production() -> None:
    """F6：展示区间下拉按生产盘点裁剪，且表单默认值不再手写字面量。

    生产两个在售方案的 occupation_classes 都是「1-4类」，无一使用与定价键同形的那个
    区间标签；它留在下拉框里只会让人把展示区间和定价键看成一回事。
    """
    import re

    from backend.core.occupation import OCCUPATION_CLASSES

    source = (ROOT / "web/src/utils/occupation.ts").read_text(encoding="utf-8")
    block = re.search(r"PLAN_OCCUPATION_RANGE_OPTIONS\s*=\s*\[([^\]]*)\]", source)
    assert block, "occupation.ts 必须导出 PLAN_OCCUPATION_RANGE_OPTIONS"
    options = re.findall(r"'([^']+)'", block.group(1))
    assert OCCUPATION_CLASSES[0] not in options, (
        f"展示区间选项里仍留着与定价键同形的 {OCCUPATION_CLASSES[0]}：{options}")
    assert options, options
    plans_admin = (ROOT / "web/src/views/plans/PlansAdminView.vue").read_text(encoding="utf-8")
    for quoted in (f"'{options[0]}'", f'"{options[0]}"'):
        assert quoted not in plans_admin, (
            f"PlansAdminView 仍手写了默认区间 {options[0]}，应引 PLAN_OCCUPATION_RANGE_OPTIONS[0]")
    print(f"  F6 展示区间选项 {options} 与生产读数一致，表单默认值不再手写")


def expect_409(label, fn, *args, **kwargs) -> str:
    from fastapi import HTTPException

    try:
        result = fn(*args, **kwargs)
    except HTTPException as error:
        assert error.status_code == 409, f"{label}: 期望 409，实得 {error.status_code}"
        assert isinstance(error.detail, str) and error.detail, f"{label}: detail 必须是非空文案"
        return error.detail
    raise AssertionError(f"{label}: 必须抛 409，却返回了 {result!r}")


def run():
    with tempfile.TemporaryDirectory(prefix="xbb-occupation-rework-") as folder:
        os.environ["DATABASE_URL"] = f"sqlite:///{Path(folder) / 'test.db'}"
        os.environ.setdefault("ID_ENCRYPTION_KEY", "occupation-rework-test-key")
        os.environ["ADMIN_PASSWORD"] = "admin123"
        os.environ["ENTERPRISE_PASSWORD"] = "enterprise123"
        os.environ["INTEGRATION_MODE"] = "mock"

        from sqlalchemy import func, select

        from backend.app import startup
        from backend.core.business_time import business_now, business_today
        from backend.core.db import SessionLocal
        from backend.core.occupation import OCCUPATION_CLASSES, PENDING_OCCUPATION_CLASS
        from backend.models import (
            AgentCommission, Enterprise, EnterprisePremiumAccount, InsurancePlan, Insurer,
            InsuredPerson, InsurerAccount, InsurerAccountLink, PendingTermination, PlanTier,
            Policy, PolicyMember, User, WorkPosition,
        )
        from backend.routers.dashboard import dashboard
        from backend.routers.enterprises import enterprises as enterprises_endpoint
        from backend.routers.invoices import create_invoice, invoice_monthly_summary
        from backend.routers.insured import update_person
        from backend.routers.plans import add_plan_tier
        from backend.routers.reports import billing
        from backend.schemas import InvoiceIn, PlanTierIn
        from backend.schemas.insured import PersonUpdate
        from backend.services.commissions import commission_accrual
        from backend.services.insurer_settlement import (
            _policy_cumulative_premium, insurer_monthly_premium_rows,
        )
        from backend.services.policies import policy_premium_consumed, premium_account_view
        from backend.services.termination_scan import scan_premium_shortfalls

        startup()
        today = business_today()
        now = business_now()
        low, mid, high = OCCUPATION_CLASSES[0], OCCUPATION_CLASSES[1], OCCUPATION_CLASSES[2]

        with SessionLocal() as session:
            admin = session.scalar(select(User).where(User.role == "admin"))

            insurer_name = "返工保司"
            insurer = Insurer(name=insurer_name, status="active")
            session.add(insurer)
            session.flush()
            # 保费账户：premium_account_view 只对"账户映射的保司"下的在保保单算累计保费，
            # 所以这条映射必须和下面产品的 insurer 同名，否则 409 根本不会被触发。
            account = InsurerAccount(label="返工测试账户", bank_name="", account_no="",
                                     account_holder="", status="active")
            session.add(account)
            session.flush()
            session.add(InsurerAccountLink(insurer=insurer_name, account_id=account.id))

            # 基准 30、四档 30/90/180/300——线上就是这个形状。
            plan_full = InsurancePlan(name="全档产品", insurer=insurer_name, insurer_id=insurer.id,
                                      insurer_email="underwriting@example.com", price=30.0,
                                      commission_rate=0, profit_amount=0, status="active",
                                      billing_mode="monthly", effective_mode="immediate")
            session.add(plan_full)
            session.commit()
            session.add_all([
                PlanTier(plan_id=plan_full.id, occupation_class=low, price=30.0, status="active"),
                PlanTier(plan_id=plan_full.id, occupation_class=mid, price=90.0, status="active"),
                PlanTier(plan_id=plan_full.id, occupation_class=high, price=180.0, status="active"),
            ])
            session.commit()

            # ent_bad 先建：它在所有"遍历全部企业"的循环里排在前面，一旦没被降级，
            # 后面的 ent_good 就永远走不到——这正是要证伪的那个形状。
            ent_bad = Enterprise(name="坏数据企业", kind="企业", status="active", usage_balance=1000.0)
            ent_good = Enterprise(name="正常企业", kind="企业", status="active", usage_balance=1000.0)
            ent_tiers = Enterprise(name="分档闸门企业", kind="企业", status="active", usage_balance=1000.0)
            session.add_all([ent_bad, ent_good, ent_tiers])
            session.commit()

            def in_force_person(enterprise, plan, name, id_number, occupation_class, policy_no):
                position = WorkPosition(enterprise_id=enterprise.id, name=f"{name}岗位",
                                        plan_id=plan.id, occupation_class=occupation_class,
                                        status="approved")
                session.add(position)
                session.flush()
                policy = Policy(policy_no=policy_no, enterprise_id=enterprise.id, plan_id=plan.id,
                                status="active", start_date=today.isoformat())
                session.add(policy)
                session.flush()
                person = InsuredPerson(enterprise_id=enterprise.id, name=name, id_number=id_number,
                                       position_id=position.id, policy_id=policy.id,
                                       occupation_class=occupation_class, status="active",
                                       created_at=now)
                session.add(person)
                session.flush()
                # 绕过参保闸门直接插 PolicyMember：模拟修复前就带着坏等级在保的存量数据。
                session.add(PolicyMember(policy_id=policy.id, person_id=person.id,
                                         rate_snapshot_json="{}",
                                         effective_at=now - timedelta(days=5), status="active"))
                session.commit()
                return person, policy

            person_bad, policy_bad = in_force_person(ent_bad, plan_full, "坏数据员工", ID_BAD,
                                                     PENDING_OCCUPATION_CLASS, "REWORK-BAD-01")
            person_good, policy_good = in_force_person(ent_good, plan_full, "正常员工", ID_GOOD,
                                                       high, "REWORK-GOOD-01")
            session.add_all([
                EnterprisePremiumAccount(enterprise_id=ent_bad.id, account_id=account.id, balance=1000.0),
                # 余额为负：欠费扫描必须给这家建待停保——即使 ent_bad 在它前面炸了。
                EnterprisePremiumAccount(enterprise_id=ent_good.id, account_id=account.id, balance=-10.0),
            ])
            session.commit()

            # ---------------- F1(a)：严格档 409 必须点出是谁 ----------------
            subject_marks = (person_bad.name, f"id={person_bad.id}")
            strict_details = {
                "保费已消耗": expect_409("保费已消耗", policy_premium_consumed, policy_bad, session),
                "保司累计应收": expect_409("保司累计应收", _policy_cumulative_premium, session,
                                           policy_bad, plan_full),
                "保司月度明细": expect_409("保司月度明细", insurer_monthly_premium_rows, session,
                                           insurer.id, today.year, today.month),
            }
            relation = AgentCommission(agent_id=admin.id, enterprise_id=ent_bad.id, plan_id=plan_full.id,
                                       mode="rebate", rate=0.0, status="active")
            session.add(relation)
            session.commit()
            strict_details["佣金计提"] = expect_409("佣金计提", commission_accrual, session, relation)
            for label, detail in strict_details.items():
                for mark in subject_marks:
                    assert mark in detail, f"{label} 的 409 必须点出是谁（缺 {mark}）：{detail}"
            # 严格档本身没退化：定得出价的人照常出价，不是把所有人都挡住。
            assert policy_premium_consumed(policy_good, session) > 0
            print("  F1(a) 四处严格档 409 均带人员标识（姓名 + id）")

            # ---------------- F1(b)：遍历全部企业的循环逐企业降级 ----------------
            expect_409("premium_account_view 本身仍是严格档", premium_account_view, session, ent_bad)

            rows = enterprises_endpoint("", None, admin, session)
            by_name = {row["name"]: row for row in rows}
            assert set(by_name) >= {ent_bad.name, ent_good.name}, sorted(by_name)
            bad_row, good_row = by_name[ent_bad.name], by_name[ent_good.name]
            assert person_bad.name in (bad_row.get("pricing_error") or ""), bad_row.get("pricing_error")
            # 账务三个数字必须是"不可用"，不能是 0——0 会被前端当成真实余额。
            for key in ("premium_balance_total", "premium_recharged", "premium_consumed"):
                assert bad_row[key] is None, f"{key} 不得用 0 冒充真实数字：{bad_row[key]!r}"
            assert not good_row.get("pricing_error"), good_row.get("pricing_error")
            # 正常企业的三个数字必须都是真数字（这家账户故意留了负余额，用来验证
            # 欠费扫描仍然为它生成待停保，所以这里只断言「是数」而不是具体值）。
            for key in ("premium_balance_total", "premium_recharged", "premium_consumed"):
                assert isinstance(good_row[key], float), f"{key}={good_row[key]!r}"
            assert good_row["premium_consumed"] > 0, good_row

            summary = dashboard(admin, session)
            assert any(person_bad.name in text for text in summary["premium_pricing_errors"]), summary[
                "premium_pricing_errors"]

            billing_rows = billing(admin, session)
            bad_billing = [r for r in billing_rows
                           if r["enterprise_name"] == ent_bad.name and r.get("account_type") == "premium"]
            assert bad_billing, [r["enterprise_name"] for r in billing_rows]
            assert person_bad.name in (bad_billing[0].get("pricing_error") or ""), bad_billing[0]
            assert bad_billing[0]["balance"] is None and bad_billing[0]["available"] is None, bad_billing[0]
            good_billing = [r for r in billing_rows
                            if r["enterprise_name"] == ent_good.name and r.get("account_type") == "premium"]
            assert good_billing and not good_billing[0].get("pricing_error"), good_billing

            scanned = scan_premium_shortfalls(session)
            assert any(person_bad.name in text for text in scanned.pricing_errors), scanned.pricing_errors
            good_pending = session.scalar(select(PendingTermination).where(
                PendingTermination.enterprise_id == ent_good.id, PendingTermination.status == "pending"))
            assert good_pending is not None, "一家企业定价异常，不得让其余企业全都不生成待停保"
            bad_pending = session.scalar(select(PendingTermination).where(
                PendingTermination.enterprise_id == ent_bad.id))
            assert bad_pending is None, "不可信的数字绝不许自动生成停保"
            print("  F1(b) 四个全企业循环：坏企业单独降级，其余企业照常")

            # ---------------- F2：开票读得到、写不出去 ----------------
            bad_summary = invoice_monthly_summary(ent_bad.id, admin, session)
            assert any(person_bad.name in text for text in bad_summary["premium"]["pricing_errors"]), bad_summary
            good_summary = invoice_monthly_summary(ent_good.id, admin, session)
            assert good_summary["premium"]["pricing_errors"] == [], good_summary

            invoice_detail = expect_409(
                "开票·保费账户", create_invoice,
                InvoiceIn(enterprise_id=ent_bad.id, account="premium", amount=30.0,
                          title="坏数据企业", tax_no="91310000MA1K3AAA1A"), admin, session)
            assert person_bad.name in invoice_detail, invoice_detail
            session.rollback()
            # 服务费账户与定价无关，不得被这道闸门误拦
            usage_invoice = create_invoice(
                InvoiceIn(enterprise_id=ent_bad.id, account="usage", amount=10.0,
                          title="坏数据企业", tax_no="91310000MA1K3AAA1A"), admin, session)
            assert usage_invoice["account"] == "usage", usage_invoice
            # 正常企业照常开票
            good_invoice = create_invoice(
                InvoiceIn(enterprise_id=ent_good.id, account="premium", amount=180.0,
                          title="正常企业", tax_no="91310000MA1K3AAA1B"), admin, session)
            assert good_invoice["account"] == "premium", good_invoice
            print("  F2 开票：读接口带出异常、保费账户写入 409、服务费与正常单位不受影响")

            # ---------------- F3：0 档 → 1 档的覆盖闸门 ----------------
            plan_empty = InsurancePlan(name="零分档产品", insurer="闸门保司", insurer_id=insurer.id,
                                       price=50.0, commission_rate=0, profit_amount=0,
                                       status="active", billing_mode="monthly", effective_mode="immediate")
            plan_idle = InsurancePlan(name="无人在保产品", insurer="闸门保司", insurer_id=insurer.id,
                                      price=50.0, commission_rate=0, profit_amount=0,
                                      status="active", billing_mode="monthly", effective_mode="immediate")
            plan_partial = InsurancePlan(name="缺一档产品", insurer="闸门保司", insurer_id=insurer.id,
                                         price=50.0, commission_rate=0, profit_amount=0,
                                         status="active", billing_mode="monthly", effective_mode="immediate")
            session.add_all([plan_empty, plan_idle, plan_partial])
            session.commit()
            in_force_person(ent_tiers, plan_empty, "零分档在保员工", ID_TIER_A, high, "REWORK-TIER-01")
            in_force_person(ent_tiers, plan_partial, "缺一档在保员工", ID_TIER_B, high, "REWORK-TIER-02")
            session.add(PlanTier(plan_id=plan_partial.id, occupation_class=mid, price=90.0, status="active"))
            session.commit()

            tiers_before = len(list(session.scalars(select(PlanTier.id))))
            # (i) 0→1：在保人员落在别的档上 → 409，并说清缺哪些档、各影响几人
            gate_detail = expect_409("0→1 覆盖闸门", add_plan_tier,
                                     PlanTierIn(plan_id=plan_empty.id, occupation_class=mid, price=90.0),
                                     admin, session)
            assert high in gate_detail and "1 人" in gate_detail, gate_detail
            assert plan_empty.name in gate_detail, gate_detail
            session.rollback()
            assert len(list(session.scalars(select(PlanTier.id)))) == tiers_before, "409 之后不得落下分档价"

            # (ii) 0→1：这个产品没人在保 → 放行（闸门不得把正常配置流程打死）
            idle_tier = add_plan_tier(PlanTierIn(plan_id=plan_idle.id, occupation_class=mid, price=90.0),
                                      admin, session)
            assert idle_tier["occupation_class"] == mid, idle_tier

            # (iii) 补齐最后一个缺档 → 放行（闸门绝不能挡住"把漏洞修好"这个动作）
            fix_tier = add_plan_tier(PlanTierIn(plan_id=plan_partial.id, occupation_class=high, price=180.0),
                                     admin, session)
            assert fix_tier["occupation_class"] == high, fix_tier
            print(f"  F3 分档覆盖闸门：0→1 缺档 409（{gate_detail[:34]}…），无人在保与补齐缺档放行")

            # ---------------- F7：整批配置，让 F3 闸门的指示真的做得到 ----------------
            # F3 的 409 说「请一并补齐这些类别」，但接口只收单条时这句话是做不到的：
            # 一个 0 档产品若有两个在保类别，任何单档插入都被拒，不存在可行的配置路径。
            plan_two = InsurancePlan(name="两档在保产品", insurer="闸门保司", insurer_id=insurer.id,
                                     price=50.0, commission_rate=0, profit_amount=0,
                                     status="active", billing_mode="monthly", effective_mode="immediate")
            session.add(plan_two)
            session.commit()
            in_force_person(ent_tiers, plan_two, "低档在保员工", ID_TIER_C, low, "REWORK-TIER-03")
            in_force_person(ent_tiers, plan_two, "高档在保员工", ID_TIER_D, high, "REWORK-TIER-04")

            before = len(list(session.scalars(select(PlanTier.id))))
            # (i) 整批只盖了一半 → 仍 409，且**一行都不许落**（全有或全无）
            half_detail = expect_409("整批缺档", add_plan_tier,
                                     [PlanTierIn(plan_id=plan_two.id, occupation_class=low, price=30.0)],
                                     admin, session)
            assert high in half_detail, half_detail
            session.rollback()
            assert len(list(session.scalars(select(PlanTier.id)))) == before, "整批 409 之后不得落下任何分档价"

            # (ii) 两档一起提交 → 放行（这就是原来走不通、现在走得通的那条路）
            both = add_plan_tier([PlanTierIn(plan_id=plan_two.id, occupation_class=low, price=30.0),
                                  PlanTierIn(plan_id=plan_two.id, occupation_class=high, price=180.0)],
                                 admin, session)
            assert isinstance(both, list) and len(both) == 2, both
            assert {row["occupation_class"] for row in both} == {low, high}, both
            assert len(list(session.scalars(select(PlanTier.id)))) == before + 2, "两档应当都落库"

            # (iii) 单条提交的行为与返回形状完全不变（OpenAPI 与既有前端都依赖它）
            single = add_plan_tier(PlanTierIn(plan_id=plan_two.id, occupation_class=mid, price=90.0),
                                  admin, session)
            assert isinstance(single, dict) and single["occupation_class"] == mid, single

            # (iv) 整批里混了不同产品、或同一档重复提交 → 400（不是 409：这是请求本身不合法）
            def expect_400(label, fn, *args, **kwargs):
                from fastapi import HTTPException
                try:
                    result = fn(*args, **kwargs)
                except HTTPException as error:
                    assert error.status_code == 400, f"{label}: 期望 400，实得 {error.status_code}"
                    return str(error.detail)
                raise AssertionError(f"{label}: 必须抛 400，却返回了 {result!r}")

            mixed = expect_400("整批混产品", add_plan_tier, [PlanTierIn(plan_id=plan_two.id, occupation_class=low, price=30.0),
                                          PlanTierIn(plan_id=plan_idle.id, occupation_class=low, price=30.0)], admin, session)
            dup = expect_400("整批重复档", add_plan_tier, [PlanTierIn(plan_id=plan_idle.id, occupation_class=high, price=30.0),
                                        PlanTierIn(plan_id=plan_idle.id, occupation_class=high, price=40.0)], admin, session)
            empty = expect_400("整批空列表", add_plan_tier, [], admin, session)
            print(f"  F7 整批配置：只盖一半仍 409 且零落库，两档同交放行，单条形状不变，混产品/重复档/空表 400")

            # ---- H1（复审 high）：待生效的人对覆盖闸门隐身 ----
            # 次日生效是默认承保模式，所以「今天入保的人」在今天对闸门不可见。
            # 闸门放行后，次日该人生效，这家企业的保费账户/发票/欠费扫描一起变不可用。
            plan_next = InsurancePlan(name="次日生效零分档产品", insurer=insurer_name, insurer_id=insurer.id,
                                      insurer_email="underwriting@example.com", price=30.0,
                                      commission_rate=0, profit_amount=0, status="active",
                                      billing_mode="monthly", effective_mode="next_day")
            session.add(plan_next)
            session.commit()
            pos_next = WorkPosition(enterprise_id=ent_tiers.id, name="次日生效岗位", plan_id=plan_next.id,
                                    occupation_class=high, status="approved")
            session.add(pos_next); session.flush()
            policy_next = Policy(policy_no="REWORK-NEXT-01", enterprise_id=ent_tiers.id,
                                 plan_id=plan_next.id, status="active", start_date=today.isoformat())
            session.add(policy_next); session.flush()
            person_next = InsuredPerson(enterprise_id=ent_tiers.id, name="明日生效员工",
                                        id_number=ID_TIER_E, position_id=pos_next.id,
                                        policy_id=policy_next.id, occupation_class=high,
                                        status="active", created_at=now)
            session.add(person_next); session.flush()
            # 今天激活、次日零点生效——earliest_effective_at 在 next_day 下就是这个值。
            session.add(PolicyMember(policy_id=policy_next.id, person_id=person_next.id,
                                     rate_snapshot_json="{}", status="active",
                                     effective_at=now + timedelta(days=1)))
            session.commit()
            before_next = session.scalar(select(func.count(PlanTier.id)).where(PlanTier.plan_id == plan_next.id))
            h1 = expect_409("H1 待生效人员必须计入闸门",
                            add_plan_tier, PlanTierIn(plan_id=plan_next.id, occupation_class=low, price=30.0),
                            admin, session)
            assert high in h1, f"H1：409 必须点出缺的是 {high}，实得 {h1}"
            session.rollback()
            assert session.scalar(select(func.count(PlanTier.id)).where(PlanTier.plan_id == plan_next.id)) == before_next, \
                "H1：被拦下时不许有分档价落库"
            print(f"  H1 待生效（次日零点）人员已计入覆盖闸门：{h1[:40]}…")

            # ---- H2（复审 high）：换岗等于事后改类别，这条路上没有可定价校验 ----
            # 触发者是企业端 HR，而补分档价只有总后台能做——企业把自己账户弄成
            # 「不可用」后无法自救。所以这里必须在改岗那一刻就 400。
            plan_one = InsurancePlan(name="单档在保产品", insurer=insurer_name, insurer_id=insurer.id,
                                     insurer_email="underwriting@example.com", price=30.0,
                                     commission_rate=0, profit_amount=0, status="active",
                                     billing_mode="monthly", effective_mode="immediate")
            session.add(plan_one); session.commit()
            session.add(PlanTier(plan_id=plan_one.id, occupation_class=low, price=30.0, status="active"))
            session.commit()
            person_swap, policy_swap = in_force_person(ent_tiers, plan_one, "换岗员工", ID_TIER_F,
                                                       low, "REWORK-SWAP-01")
            # 目标岗位：已审核通过，且在它自己的产品下可定价（所以 AC12 的定类闸门放过它）。
            plan_target = InsurancePlan(name="换岗目标产品", insurer=insurer_name, insurer_id=insurer.id,
                                        insurer_email="underwriting@example.com", price=50.0,
                                        commission_rate=0, profit_amount=0, status="active",
                                        billing_mode="monthly", effective_mode="immediate")
            session.add(plan_target); session.commit()
            pos_target = WorkPosition(enterprise_id=ent_tiers.id, name="高危岗位", plan_id=plan_target.id,
                                      occupation_class=high, status="approved")
            session.add(pos_target); session.commit()
            consumed_before = policy_premium_consumed(policy_swap, session)
            swap_err = expect_400("H2 换岗产生不可定价组合",
                                  update_person, person_swap.id,
                                  PersonUpdate(position_id=pos_target.id), admin, session)
            assert high in swap_err, f"H2：400 必须点出新类别 {high}，实得 {swap_err}"
            session.rollback()
            assert session.get(InsuredPerson, person_swap.id).occupation_class == low, \
                "H2：被拦下时不许改动人员类别"
            assert policy_premium_consumed(policy_swap, session) == consumed_before, \
                "H2：被拦下后保费口径不许变化"
            # 换到同样可定价的岗位必须照常放行，闸门不许把正常改岗一起堵死。
            pos_ok = WorkPosition(enterprise_id=ent_tiers.id, name="同档岗位", plan_id=plan_one.id,
                                  occupation_class=low, status="approved")
            session.add(pos_ok); session.commit()
            update_person(person_swap.id, PersonUpdate(position_id=pos_ok.id), admin, session)
            assert session.get(InsuredPerson, person_swap.id).position_id == pos_ok.id, \
                "H2：同档换岗必须放行"
            print(f"  H2 换岗闸门：产生不可定价组合时 400 且零改动，同档换岗照常放行")

            # ---- M3（复审 medium）：定价异常文案带着参保人姓名，而范围收窄不严 ----
            # GET /api/enterprises 与 GET /api/billing 的收窄条件是
            # `if user.role == "enterprise" and user.enterprise_id`——**带了 and**。所以
            # 角色为 enterprise 但 enterprise_id 为空的账号不加 where，看到全部企业的行。
            # 余额泄漏是既存问题，但本次新增的 pricing_error 把泄漏面从金额扩大到了他人
            # 企业的参保人姓名。姓名只给总后台和本企业，其他人看通用文案。
            #
            # ⚠️ 别照复审原文理解这条：复审说「业务员/保司登录后拿到的是全部企业的行」，
            # 这是错的。core/security.py:61-62 在 current_user 里用全局白名单把这两个角色
            # 整体挡在这两个接口外（真实请求是 403），step 9 冒烟已用真实 HTTP 否证
            # （见 .orchestrate/verify/step-9-attempt-1.log flow 6b）。下面这个测试是直接调
            # 函数的，**绕过了那道门**——所以主用例必须用真正够得到的那个主体：未绑企业的
            # 企业账号。业务员那一行留着当纵深防御，但它证明的只是函数本身，不是可达性。
            unbound = User(username="rework_unbound", password_hash="x", name="未绑企业账号",
                           role="enterprise", enterprise_id=None)
            seller = User(username="rework_seller", password_hash="x", name="越界业务员",
                          role="salesperson")
            session.add_all([unbound, seller]); session.commit()
            for label, endpoint, call in (("投保单位列表", "enterprises", lambda u: enterprises_endpoint("", None, u, session)),
                                          ("账户报表", "billing", lambda u: billing(u, session))):
                admin_rows = call(admin)
                admin_text = " ".join(str(r.get("pricing_error") or "") for r in admin_rows)
                assert person_bad.name in admin_text, \
                    f"M3 {label}：总后台必须仍能看到人名，否则他无从下手修（实得 {admin_text!r}）"
                for who, viewer in (("未绑企业的企业账号", unbound), ("业务员（纵深防御）", seller)):
                    rows = call(viewer)
                    text = " ".join(str(r.get("pricing_error") or "") for r in rows)
                    assert text.strip(), f"M3 {label}：{who} 仍要知道这家有定价异常"
                    assert person_bad.name not in text, \
                        f"M3 {label}：{who} 不许看到他人企业的参保人姓名（实得 {text!r}）"
                    assert str(person_bad.id) not in text, \
                        f"M3 {label}：{who} 不许看到参保人 id（实得 {text!r}）"
            # L2：同一数组里每行形状必须一致，否则将来 row.pricing_error 做判定会踩空。
            missing_key = [r.get("account") for r in billing(admin, session)
                           if "pricing_error" not in r]
            assert not missing_key, f"L2 账户报表这些行缺 pricing_error 键：{missing_key}"
            print(f"  M3 定价异常文案：总后台见人名，够不到这家单位的账号只见通用文案；L2 每行都有 pricing_error 键")

    print("occupation class rework test passed")


if __name__ == "__main__":
    test_f4_pricing_error_is_rendered_everywhere()
    test_f6_plan_range_options_match_production()
    run()
