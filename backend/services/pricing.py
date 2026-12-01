from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..core.business_time import business_now
from ..core.occupation import OCCUPATION_CLASSES, PENDING_OCCUPATION_CLASS
from ..models import AgentCommission, InsuredPerson, InsurancePlan, PlanTier, Policy, PolicyMember
from .serialization import amount, serialize

# 职业类别定价：三个公开函数共用下面这一次查询与这一张决策表。
#
# 这里曾经是本系统最贵的一行代码：
#     if occupation_class:  tier=...;  if tier: return tier.price
#     return float(plan.price or 0)
# 「不知道这个人是几类」和「这个产品不分档」被同一个 return 兜住了。于是未定级值、
# 空串、以及压根不存在的历史等级值都静默回落到套餐基准价——按本仓典型分档形状
# （基准价等于最低档价、最高档是它的 10 倍），该按最高档收的人按基准价收，少收近
# 一个数量级，而且页面、导出、日志里没有任何痕迹。
#
# 现在按规格 §D3 的决策表办，并且**只有这一份实现**（枚举字面量一律来自
# core.occupation，本文件不留任何等级字面量）：
#
#   occupation_class            产品有 active 分档价？   结果
#   ────────────────────────────────────────────────────────────
#   '' / None                   任意                     报错
#   PENDING_OCCUPATION_CLASS    任意                     报错
#   ∈ OCCUPATION_CLASSES        没有任何一条             plan.price（合法，产品就是不分档）
#   ∈ OCCUPATION_CLASSES        有，且命中               tier 价
#   ∈ OCCUPATION_CLASSES        有，但没命中             报错
#   其他任何值                  任意                     报错
#
# 为什么未定级/空值无条件报错、与产品有没有分档价无关：「不知道这个人是几类」和
# 「这个产品不分档」是两件事，不能用同一个默认兜住。前者必须有人去定类。


def _active_tier_price(session: Session, plan: InsurancePlan, occupation_class: str) -> Optional[float]:
    """命中的生效分档价，没命中返回 None。全仓唯一一次 PlanTier 定价查询（AC8b 守卫）。"""
    tier = session.scalar(
        select(PlanTier)
        .where(PlanTier.plan_id == plan.id, PlanTier.occupation_class == occupation_class,
               PlanTier.status == 'active')
        .order_by(PlanTier.id.desc())
    )
    return float(tier.price or 0) if tier else None


def _plan_has_active_tiers(session: Session, plan: InsurancePlan) -> bool:
    """该产品是否配了任何生效分档价。用来区分「不分档」与「分档了但缺这一档」。"""
    return session.scalar(
        select(PlanTier.id).where(PlanTier.plan_id == plan.id, PlanTier.status == 'active').limit(1)
    ) is not None


def _price_or_error(session: Session, plan: InsurancePlan, occupation_class: Optional[str]) -> tuple[float, str]:
    """决策表的唯一实现。返回 (价格, 错误文案)；错误文案非空时价格仅供非严格口径回退展示。"""
    base = float(plan.price or 0)
    value = (occupation_class or '').strip()
    if not value or value == PENDING_OCCUPATION_CLASS or value not in OCCUPATION_CLASSES:
        return base, f'职业类别未确定（当前值：{value or "空"}），无法按分档价定价，请先完成岗位定类'
    tier_price = _active_tier_price(session, plan, value)
    if tier_price is not None:
        return tier_price, ''
    if not _plan_has_active_tiers(session, plan):
        # 产品完全不分档：基准价就是它的价，这是合法形态，不报错。
        return base, ''
    return base, f'缺少分档价格：产品「{plan.name}」未配置「{value}」的生效分档价，请先补齐该档价格'


def assert_tier_insert_keeps_coverage(session: Session, plan: InsurancePlan,
                                      incoming_classes) -> None:
    """新增分档价的覆盖闸门：只管「这个产品从 0 档变成 1 档」那一次跃迁。

    为什么偏偏是这一次：决策表用 _plan_has_active_tiers 区分「不分档（合法，按基准价）」
    与「分档了但缺这一档（报错）」。所以配上第一条分档价的那一瞬间，这个产品在保的、
    类别不等于新增那一档的人**全部**从合法变成定不出价——而这不是谁改错了数据，是
    后台点了一次「新增类别价格」的副作用，页面上没有任何提示。

    为什么已有分档价的产品一律放行：那种状态下再加一档只会缩小缺口，不会扩大。把
    「插入后仍有缺口就拒绝」套在所有插入上，反而会把正在补齐缺口的人挡在门外。

    :param incoming_classes: 本次要新增的全部类别。名字刻意不叫复数的那个
        「类别区间」字段名——同名会让读这里的人把保司展示标签当成定价键。整批提交时一次性校验并集——
        闸门拒绝时给出的指示（「把这些档一起提交」）必须是做得到的事，所以接口收整批、
        这里也按整批算。单条提交就是一元的那种情形，没有第二条代码路径。
    """
    if _plan_has_active_tiers(session, plan):
        return
    incoming = {(value or '').strip() for value in incoming_classes}
    now = business_now()
    rows = session.execute(
        select(InsuredPerson.occupation_class, func.count(func.distinct(InsuredPerson.id)))
        .join(PolicyMember, PolicyMember.person_id == InsuredPerson.id)
        .join(Policy, Policy.id == PolicyMember.policy_id)
        # 刻意不加 effective_at <= now：次日生效是默认承保模式，「今天入保的人」
        # 生效时间是次日零点。按 now 过滤会让他们在今天对闸门隐身，闸门放行、
        # 次日该人生效即定不出价——这正是闸门要防的那件事。待生效的人同样是
        # 必须能定出价的人，所以只排除「已经停保完的」。
        .where(Policy.plan_id == plan.id, Policy.status == 'active',
               or_(PolicyMember.terminated_at.is_(None), PolicyMember.terminated_at > now))
        .group_by(InsuredPerson.occupation_class)
    ).all()
    gaps: dict[str, int] = {}
    for value, count in rows:
        value = (value or '').strip()
        # 未定级/非法值的人本来就定不出价，与有没有分档价无关（决策表第 1、2 行），
        # 不是这道闸门要解决的问题；算进来只会让第一档永远加不上。
        if value not in OCCUPATION_CLASSES or value in incoming:
            continue
        gaps[value] = int(count)
    if gaps:
        missing = '、'.join(f'{k}（{v} 人）' for k, v in
                            sorted(gaps.items(), key=lambda kv: OCCUPATION_CLASSES.index(kv[0])))
        raise HTTPException(409, f'产品「{plan.name}」当前按基准价不分档承保，只配一部分档会让在保人员定不出价。'
                                 f'缺少生效分档价的类别：{missing}。请把这些类别的分档价和本次这档'
                                 f'一起提交（新增类别价格支持一次提交多行）')


class PricingUnavailable(HTTPException):
    """定价 409 的可判定标记。

    为什么需要一个类而不是靠 status_code==409 判断：账务侧的逐企业降级
    （policies.premium_account_view_or_error）要把「这家企业定不出价」变成一行红字而不是
    整页报错。如果它捕任意 409，将来谁在同一条链上抛一个别的 409（账户状态异常之类），
    就会被贴上「定价异常」的标签、三个金额被置 None，而真正的原因被改写成另一回事。
    """

    def __init__(self, detail: str) -> None:
        super().__init__(409, detail)


def pricing_subject_for_person(person) -> str:
    """定价报错文案的人员标识前缀，全仓唯一一份。

    严格档的四个调用点都在「遍历全部保单 / 全部保障期间」的循环里。不带标识的 409 只说
    「有人定不出价」，不说是谁——而唯一能把人找出来的那两个页面，正好也被同一个 409
    打死（见 premium_account_view 的逐企业降级）。前缀在这里生成、不在调用点各拼一遍，
    理由和决策表只有一份实现一样：文案也会漂移。
    """
    return f'参保人「{person.name}」(id={person.id})：'


def plan_price_for_class(session: Session, plan: InsurancePlan, occupation_class: Optional[str],
                         *, subject: str = '') -> float:
    """严格口径：价格会被持久化、用于结算、或对外发送时用这个。失败当场 409。

    没有默认参数——默认参数本身就是静默兜底的入口，调用方必须说清这个人是几类。
    409 而不是 400/422：请求本身合法，冲突在服务端的定价配置状态；且 409 已被开放平台
    信封预先映射到 E_BIZ=42200（routers/openapi/common.py），无需新增接线。

    :param subject: 可选的人员标识前缀，由 pricing_subject_for_person() 生成。手里有
        person 的调用方必须传——否则运维拿到 409 也不知道去改谁。
    """
    price, error = _price_or_error(session, plan, occupation_class)
    if error:
        raise PricingUnavailable(f'{subject}{error}')
    return price


def plan_price_for_class_display(session: Session, plan: InsurancePlan,
                                 occupation_class: Optional[str]) -> tuple[float, str]:
    """非严格口径：返回 (价格, 错误文案)，失败时价格回退到基准价、文案非空。

    只许用在「管理员定位问题的入口」上：交互式列表（行上挂 pricing_error）和
    带「定价异常」列的导出文件。调用点被 AC8(c) 静态守卫钉死为 5 处——**绝不包括
    对保司发邮件的那两个端点**，那里错价发出去就撤不回来了。
    """
    return _price_or_error(session, plan, occupation_class)


def plan_price_class_error(session: Session, plan: InsurancePlan, occupation_class: Optional[str]) -> str:
    """只要错误文案，不要价格。给「发送前整批预检」和「定类前置闸门」用：
    它们需要在不产生任何价格的前提下，提前知道这个人/这个岗位会不会炸。"""
    return _price_or_error(session, plan, occupation_class)[1]

def pricing_snapshot(plan:InsurancePlan,relation:Optional[AgentCommission]=None,base_price:Optional[float]=None) -> dict:
    insurance_base=float(plan.price if base_price is None else base_price)
    total_rate=float(plan.commission_rate or 0)
    total_commission=insurance_base*total_rate
    floor=insurance_base-total_commission
    profit=float(plan.profit_amount or 0)
    minimum=floor+profit
    mode='price' if relation and relation.mode in {'price','markup'} else 'rebate'
    ratio=float(relation.rate or 0) if relation else 0
    if mode=='price':
        configured=float(relation.sale_price or 0) if relation else 0
        if configured<=0 and relation: configured=minimum+float(relation.markup_amount or 0)
        sale=max(minimum,configured or minimum)
        agent_commission=max(0,sale-minimum)
    else:
        sale=minimum
        agent_commission=insurance_base*ratio
    return {
        'insurance_base_price':amount(insurance_base),
        'total_commission_rate':round(total_rate,6),
        'total_commission_amount':amount(total_commission),
        'policy_floor_price':amount(floor),
        'insurer_settlement_price':amount(floor),
        'profit_amount':amount(profit),
        'minimum_sale_price':amount(minimum),
        'commission_mode':mode,
        'agent_commission_rate':round(ratio,6) if mode=='rebate' else 0,
        'agent_commission_amount':amount(agent_commission),
        'sale_price':amount(sale),
        'platform_margin_amount':amount(max(0,profit-agent_commission) if mode=='rebate' else profit),
    }

def plan_dict(plan:InsurancePlan,relation:Optional[AgentCommission]=None) -> dict:
    d = {**serialize(plan),**pricing_snapshot(plan,relation)}
    # 内部存储 key 不出 API；前端只需要"有没有图"来决定是否展示查看入口，
    # 真正的访问走 /plans/{id}/image-link 换短时签名 URL。
    d["has_image"] = bool(d.pop("image_url", ""))
    return d

# Internal cost/margin figures: insurer settlement price, commission, and
# platform profit. Enterprise-role callers (miniprogram end users, company
# HR accounts) should only ever see the actual premium they're charged, not
# the platform's cost basis — mirrors the split already used in the Excel
# export (reports.py: enterprise_export branch).
_INTERNAL_PRICING_FIELDS = {
    'insurance_base_price', 'total_commission_rate', 'total_commission_amount',
    'policy_floor_price', 'insurer_settlement_price', 'profit_amount',
    'commission_mode', 'agent_commission_rate', 'agent_commission_amount',
    'platform_margin_amount', 'insurance_base_total', 'policy_floor_total',
    'total_commission_total', 'agent_commission_total',
    # raw InsurancePlan columns duplicating the same cost basis under
    # different names (plan.price == insurance_base_price, plan.commission_rate
    # == total_commission_rate) once plan_dict() merges serialize(plan) in.
    'price', 'commission_rate',
    # the platform's floor/reference price — enterprise and miniprogram UIs
    # only ever display the actual charged price (sale_price/sale_total).
    'minimum_sale_price', 'minimum_sale_total',
}

# A salesperson browses the whole catalogue and needs the platform minimum sale
# price to quote from (SYSTEM-DESIGN-V4.2 5.1), but must never see the cost
# basis behind it. Same cut as the enterprise set, minus the floor price they
# are allowed to quote.
_AGENT_VISIBLE_PRICING_FIELDS = {'minimum_sale_price', 'minimum_sale_total'}
_AGENT_INTERNAL_PRICING_FIELDS = _INTERNAL_PRICING_FIELDS - _AGENT_VISIBLE_PRICING_FIELDS

# 保司能看到结算价/保费（这正是他们的收款依据），但不能看到平台的返佣、利润、
# 差价——这是和 enterprise/salesperson 两份黑名单相反方向的裁剪：那两份藏起
# 平台的成本基准，这份藏起平台的"赚了多少"。见 2026-07-24 设计文档"范围边界"。
_INSURER_HIDDEN_PRICING_FIELDS = {
    'profit_amount', 'commission_mode', 'agent_commission_rate', 'agent_commission_amount',
    'platform_margin_amount', 'total_commission_rate', 'total_commission_amount',
    'total_commission_total', 'agent_commission_total', 'commission_rate',
}

_HIDDEN_PRICING_FIELDS_BY_ROLE = {
    'enterprise': _INTERNAL_PRICING_FIELDS,
    'salesperson': _AGENT_INTERNAL_PRICING_FIELDS,
    'insurer': _INSURER_HIDDEN_PRICING_FIELDS,
}

def strip_internal_pricing(data:dict,user) -> dict:
    hidden = _HIDDEN_PRICING_FIELDS_BY_ROLE.get(getattr(user, 'role', None))
    if not hidden: return data
    return {k:v for k,v in data.items() if k not in hidden}

def validate_commission_price(data,plan:InsurancePlan):
    mode='price' if data.mode in {'price','markup'} else 'rebate'
    minimum=pricing_snapshot(plan)['minimum_sale_price']
    if mode=='rebate' and float(data.rate or 0)>float(plan.commission_rate or 0): raise HTTPException(400,'业务员返佣比例不能超过产品总返佣比例')
    sale=float(getattr(data,'sale_price',0) or 0)
    if mode=='price' and sale<=0: sale=minimum+float(getattr(data,'markup_amount',0) or 0)
    if mode=='price' and sale<minimum: raise HTTPException(400,f'销售价格不能低于销售最低价 ¥{minimum:.2f}')
    return mode,sale
