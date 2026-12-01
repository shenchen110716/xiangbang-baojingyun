from datetime import date

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..core.business_time import business_now, business_today
from ..models import AgentCommission, Enterprise, InsurancePlan, InsuredPerson, Policy, PolicyMember
from .accruals import billable_date_range, period_amount
from .pricing import (
    PricingUnavailable, plan_price_class_error, plan_price_for_class,
    plan_price_for_class_display, pricing_snapshot, pricing_subject_for_person,
)
from .serialization import amount, serialize


def policy_dict(policy:Policy,session:Session,scope_person_ids:set[int]|None=None) -> dict:
    enterprise=session.get(Enterprise,policy.enterprise_id);plan=session.get(InsurancePlan,policy.plan_id);relation=session.scalar(select(AgentCommission).where(AgentCommission.enterprise_id==policy.enterprise_id,AgentCommission.plan_id==policy.plan_id,AgentCommission.status=='active').order_by(AgentCommission.id.desc()))
    # 当前自然月的结算区间：即使某人在本月中途停保，只要在本月有过在保天数，
    # 也要按比例计入本次结算金额，不能因为已停保就整段丢弃（反馈条目 8）。
    today=business_today();period_start=date(today.year,today.month,1)
    members=list(session.scalars(select(PolicyMember).where(PolicyMember.policy_id==policy.id)))
    if scope_person_ids is not None: members=[member for member in members if member.person_id in scope_person_ids]
    billed_people:list[tuple[InsuredPerson,float]]=[]
    billed_person_ids=set()
    for member in members:
        billable=billable_date_range(member,period_start,today)
        if billable is None: continue
        start,end=billable
        person=session.get(InsuredPerson,member.person_id)
        if not person: continue
        ratio=period_amount(1.0,plan.billing_mode if plan else 'monthly',start,end)
        billed_people.append((person,ratio))
        billed_person_ids.add(person.id)
    snapshots_ratio=[]
    # 档位三（交互式展示）：定价异常不打死整张保单列表，回基准价 + 行上显式报错，
    # 否则管理员就失去了"找到那个人再去修"的唯一入口。
    pricing_errors:list[str]=[]
    if plan:
        for person,ratio in billed_people:
            base_price,pricing_error=plan_price_for_class_display(session,plan,person.occupation_class)
            if pricing_error: pricing_errors.append(f'{person.name}：{pricing_error}')
            snapshots_ratio.append((pricing_snapshot(plan,relation,base_price),ratio))
        if not snapshots_ratio: snapshots_ratio=[(pricing_snapshot(plan,relation),1.0)]
    total=lambda key:amount(sum(float(row.get(key,0))*ratio for row,ratio in snapshots_ratio))
    calculated=total('sale_price') if billed_people else (0.0 if scope_person_ids is not None else float(policy.premium or 0))
    unit=snapshots_ratio[0][0] if snapshots_ratio else {}
    return {**serialize(policy),'premium_original':amount(policy.premium),'premium':amount(calculated),'calculated_premium':amount(calculated),'insured_count':len(billed_person_ids),'enterprise_name':enterprise.name if enterprise else '', 'insurer':plan.insurer if plan else '', 'plan_name':plan.name if plan else '', 'billing_mode':plan.billing_mode if plan else 'monthly','effective_mode':plan.effective_mode if plan else 'next_day',**unit,'insurance_base_total':total('insurance_base_price') if billed_people else unit.get('insurance_base_price',0),'policy_floor_total':total('policy_floor_price') if billed_people else unit.get('policy_floor_price',0),'minimum_sale_total':total('minimum_sale_price') if billed_people else unit.get('minimum_sale_price',0),'sale_total':total('sale_price') if billed_people else unit.get('sale_price',0),'total_commission_total':total('total_commission_amount') if billed_people else unit.get('total_commission_amount',0),'agent_commission_total':total('agent_commission_amount') if billed_people else unit.get('agent_commission_amount',0),'pricing_error':'；'.join(pricing_errors)}


def policy_premium_consumed(policy: Policy, session: Session) -> float:
    """某保单从各在保人保障期生效日累计至今的已产生保费（按客户 sale_price、按天/按月
    折算）。口径与 policy_dict 的当月计费一致，只是区间取全生命周期而非当前自然月。"""
    plan = session.get(InsurancePlan, policy.plan_id)
    if not plan:
        return 0.0
    relation = session.scalar(select(AgentCommission).where(
        AgentCommission.enterprise_id == policy.enterprise_id,
        AgentCommission.plan_id == policy.plan_id,
        AgentCommission.status == 'active').order_by(AgentCommission.id.desc()))
    today = business_today()
    total = 0.0
    for member in session.scalars(select(PolicyMember).where(PolicyMember.policy_id == policy.id)):
        billable = billable_date_range(member, member.effective_at.date(), today)
        if billable is None:
            continue
        start, end = billable
        person = session.get(InsuredPerson, member.person_id)
        # 参保人记录已不存在的保障期间直接跳过，与 insurer_settlement.py 的同类处理一致。
        # 这条改完，空串就彻底没有调用者了——决策表里「空串无条件报错」不会打断任何现存流程。
        if not person:
            continue
        snapshot = pricing_snapshot(plan, relation, plan_price_for_class(
            session, plan, person.occupation_class, subject=pricing_subject_for_person(person)))
        total += period_amount(float(snapshot.get('sale_price', 0)), plan.billing_mode, start, end)
    return amount(total)


def premium_account_view(session: Session, enterprise) -> list[dict]:
    """企业各保司分账户口径，三端展示与待停保扫描统一以此为准：
    充值总额 recharged = EnterprisePremiumAccount.balance（只增记录，等于累计充值），
    已消耗 consumed = 该账户对应保司的在保保单全生命周期累计保费，
    可用余额 available = 充值总额 − 已消耗。"""
    from .recharge import premium_accounts_for_enterprise
    accounts = premium_accounts_for_enterprise(session, enterprise.id)
    active_policies = list(session.scalars(select(Policy).where(
        Policy.enterprise_id == enterprise.id, Policy.status == 'active')))
    result = []
    for acc in accounts:
        insurer_set = set(acc['insurers'])
        consumed = 0.0
        for policy in active_policies:
            plan = session.get(InsurancePlan, policy.plan_id)
            if not plan or plan.insurer not in insurer_set:
                continue
            consumed += policy_premium_consumed(policy, session)
        recharged = float(acc['balance'])
        result.append({**acc, 'recharged': amount(recharged), 'consumed': amount(consumed), 'available': amount(recharged - consumed)})
    return result


def premium_account_view_or_error(session: Session, enterprise) -> tuple[list[dict], str]:
    """premium_account_view 的逐企业降级包装。返回 (账户口径, 定价异常文案)。

    为什么必须有这一层：premium_account_view 是严格档（累计保费会驱动待停保、落账），
    而它的四个调用方——投保单位主列表、总览、账户报表、欠费扫描——**都在遍历全部企业**。
    一家企业有一个人定不出价，原来会让整页报错、让整轮欠费扫描中断，于是**所有**企业
    都不再生成待停保。把失败局部化到这一家：其余企业照常。

    返回空列表 + 非空文案时，这家企业的账务数字是**不可知**，不是 0。调用方必须把它
    渲染成「不可用」（None / null），绝不能拿 0 当真实余额——0 既像"没充过钱"也像
    "刚好用完"，正是本次要消灭的那种看起来正常的错数字。
    """
    try:
        return premium_account_view(session, enterprise), ''
    except PricingUnavailable as error:
        # 只捕定价不可用这一类。别的 409（将来可能有）照常抛出去，不许被贴上
        # 「定价异常」的标签并把三个金额置 None——那等于把真正的原因改写掉。
        return [], str(error.detail)


def assert_class_change_keeps_pricing(session: Session, person: InsuredPerson, new_class: str,
                                      *, extra_plan_ids=()) -> None:
    """换岗等于事后改这个人的职业类别——而他身上可能已经有在保保单。

    岗位审核时 positions.py::_assert_class_priceable 保证的是「这个岗位在**它自己的
    产品**下可定价」。把一个在保的人指到另一个岗位，他的既有 PolicyMember 仍挂在原
    产品上，于是出现「原产品定不出这个新类别」的组合，而岗位侧的闸门看不到这件事。

    为什么必须在这一刻拦（400 而不是让它过）：触发者是企业端 HR，后果是这家企业的
    保费账户、发票、欠费扫描一起变「不可用」；而修复手段（补分档价）只有总后台有。
    企业自己把账户弄坏，然后只能等平台救——这个不对称是把它定为输入错误的理由。

    与覆盖闸门一致地**不**按 effective_at 过滤：次日生效的待生效成员同样是必须能定
    出价的人。
    """
    now = business_now()
    plan_ids = set(session.scalars(
        select(Policy.plan_id)
        .join(PolicyMember, PolicyMember.policy_id == Policy.id)
        .where(PolicyMember.person_id == person.id, Policy.status == 'active',
               or_(PolicyMember.terminated_at.is_(None), PolicyMember.terminated_at > now))
    ).all())
    plan_ids.update(plan_id for plan_id in extra_plan_ids if plan_id)
    errors: list[str] = []
    for plan_id in sorted(plan_id for plan_id in plan_ids if plan_id):
        plan = session.get(InsurancePlan, plan_id)
        if plan is None:
            continue
        error = plan_price_class_error(session, plan, new_class)
        if error and error not in errors:
            errors.append(error)
    if errors:
        raise HTTPException(400, f'无法把「{person.name}」改为「{new_class}」：' + '；'.join(errors))


GENERIC_PRICING_ERROR = '该单位存在定价异常，账务数字暂不可用，请联系平台处理'


def pricing_error_for_viewer(error: str, user, enterprise_id: int) -> str:
    """定价异常文案按看的人分级：姓名只给能修它的人和这个人自己的单位。

    文案里嵌着「参保人「张三」(id=1)」是 F1 刻意加的——不带标识的 409 让运维无从下手。
    但消费这个字段的两个列表接口（GET /enterprises、GET /reports/billing）只做了
    role=="enterprise" 的范围收窄，**没有 require_role**：业务员/保司登录后拿到的是全部
    企业的行。余额泄漏是本次之前就有的既存问题，不在这次范围内；但把姓名也放进同一个
    返回体，是本次改动新增的泄漏面，所以本次必须自己收掉。

    不在这里补 require_role：收紧这两个接口的可见范围是产品/安全决策，会影响业务员与
    保司端已在用的页面，须由人拍板，不该由一次定价返工顺手改掉。
    """
    if not error:
        return ''
    role = getattr(user, 'role', '')
    if role == 'admin':
        return error
    if role == 'enterprise' and getattr(user, 'enterprise_id', None) == enterprise_id:
        return error
    return GENERIC_PRICING_ERROR
