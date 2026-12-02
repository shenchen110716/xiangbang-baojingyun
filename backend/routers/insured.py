import csv
import io
from datetime import datetime
from typing import Literal

import openpyxl
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..core.audit import audit
from ..core.business_time import as_business_time, business_now
from ..core.db import db
from ..core.business_time import business_today
from ..core.id_number import age_on, birth_date_from_id, id_hash, is_valid_id_number, mask_id_number

MIN_INSURE_AGE = 16


def _assert_min_age(id_number: str) -> None:
    """不满 16 周岁不得参保（保经云问题 7.15 第 2 条：未满 16 周岁不能上班）。"""
    birth = birth_date_from_id(id_number)
    if birth is None or age_on(birth, business_today()) < MIN_INSURE_AGE:
        raise HTTPException(400, f"被保险人未满 {MIN_INSURE_AGE} 周岁，不可参保")


def _assert_id_number_matches_name(session: Session, id_number: str, name: str, exclude_person_id: int | None = None) -> None:
    """姓名和身份证号的对应关系应该唯一，不该有错误，避免后期出工伤理赔时对不上（用户
    反馈 2026-07-28 第 3 条，2026-07-29 澄清范围）：这不是"同一人不能重复参保"的排他
    检查——灵活用工场景下同一人同一单位可以同时参加不同险种加大保额，也可以同一天在
    不同单位兼职、同时处于在保/待生效状态，这些都是正常业务，不能拦。真正要拦的是数据
    质量问题：同一个身份证号如果在系统里（不分单位、不分状态）对应过不同的姓名，大概率
    是身份证号或姓名有一处打错了，放过去将来出工伤时可能对不上人。"""
    # story-p3-compliance AC3：等值检索走 hash 列（带索引），不碰明文列。
    stmt = select(InsuredPerson.name).where(
        InsuredPerson.id_number_hash == id_hash(id_number),
        InsuredPerson.name != name,
    )
    if exclude_person_id is not None:
        stmt = stmt.where(InsuredPerson.id != exclude_person_id)
    existing_name = session.scalar(stmt.limit(1))
    if existing_name is None:
        return
    raise HTTPException(409, f"该身份证号在系统里已登记为「{existing_name}」，与本次填写的姓名「{name}」不一致，请核对是否有一方录入错误")


from ..core.rbac import require_role
from ..core.security import current_user
from ..models import ActualEmployer, AgentCommission, Claim, Enterprise, InsurancePlan, InsuredPerson, ParticipationOperation, Policy, PolicyMember, User, WorkPosition
from ..schemas import BatchEnrollIn, BulkPersonIn, InsurerFlagIn, PersonIn, PersonUpdate
from ..services import activate_person_policy, allowed_employer_ids, assert_class_change_keeps_pricing, assert_employer_access, assert_status_transition, correct_person_policy_dates, effective_person_status, is_enterprise_owner, plan_price_for_class_display, pricing_snapshot, require_usage_funded, serialize, strip_internal_pricing, terminate_person_policy
from ..services.insurer_scope import assert_plan_belongs_to_insurer
from ..services.openapi.declarations import apply_person_status
from ..services.spreadsheet import MAX_IMPORT_FILE_BYTES, read_import_rows
from ..services.timeliness_recalc import record_operation

router = APIRouter(prefix="/api", tags=["insured"])


def _parse_business_time(raw: str | None, label: str) -> datetime | None:
    if raw is None or not raw.strip():
        return None
    try:
        value = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(400, f"{label}时间格式不正确，应为 yyyy-MM-dd") from exc
    return as_business_time(value)


def _coverage_dates(session: Session, person_id: int) -> tuple[datetime | None, datetime | None]:
    member = session.scalar(select(PolicyMember).where(PolicyMember.person_id == person_id).order_by(PolicyMember.id.desc()))
    return (member.effective_at, member.terminated_at) if member else (None, None)


def _person_payload(session: Session, item: InsuredPerson, user: User) -> dict:
    payload = serialize(item)
    # 展示读：明文只能从密文列解出（story-p3b 已 DROP 明文列，无回退）。
    # security-audit M1：列表/详情默认脱敏——只有平台管理员（admin）在界面上看全号；
    # 企业端看到的是脱敏号，要全号必须走 /insured/export?plaintext（admin + 审计）的
    # 受控路径，否则普通企业账号即可批量取全号，把 export 的受控拖库管控架空。
    plain = item.decrypted_id_number()
    payload["id_number"] = plain if user.role == "admin" else mask_id_number(plain)
    effective_at, terminated_at = _coverage_dates(session, item.id)
    payload["effective_at"], payload["terminated_at"] = effective_at, terminated_at
    payload["status"] = effective_person_status(item, terminated_at)
    return payload


def _person_employer_access(
    session: Session, user: User, person: InsuredPerson
) -> WorkPosition | None:
    position = session.get(WorkPosition, person.position_id) if person.position_id else None
    if position and position.actual_employer_id is not None:
        assert_employer_access(session, user, position.actual_employer_id)
        return position
    if user.role == "enterprise":
        if person.enterprise_id != user.enterprise_id:
            raise HTTPException(403, "无权访问其他企业员工")
        if not is_enterprise_owner(user):
            raise HTTPException(403, "员工未关联实际工作单位，项目负责人无权访问")
    elif user.role != "admin":
        raise HTTPException(403, "无权访问参保员工")
    return position


@router.get("/insured")
def insured(q: str = "", policy_id: int = 0, user: User = Depends(current_user), session: Session = Depends(db)):
    stmt = select(InsuredPerson).order_by(InsuredPerson.id.desc())
    if user.role=='enterprise' and user.enterprise_id:
        stmt=stmt.where(InsuredPerson.enterprise_id==user.enterprise_id)
        allowed=allowed_employer_ids(session,user)
        if allowed is not None:
            stmt=stmt.join(WorkPosition,InsuredPerson.position_id==WorkPosition.id).where(WorkPosition.actual_employer_id.in_(allowed))
    elif user.role!='admin': raise HTTPException(403,'无权查看参保员工')
    if policy_id:
        # InsuredPerson.policy_id 会在停保/续保时被清空或指向别的保单，不是"这份保单挂了谁"的
        # 权威来源，PolicyMember 才是（同 services/policies.py:policy_dict、本文件导出接口的口径）。
        member_person_ids=set(session.scalars(select(PolicyMember.person_id).where(PolicyMember.policy_id==policy_id)))
        stmt=stmt.where(InsuredPerson.id.in_(member_person_ids)) if member_person_ids else stmt.where(InsuredPerson.id.is_(None))
    if q: stmt = stmt.where(or_(InsuredPerson.name.contains(q), InsuredPerson.phone.contains(q)))
    result=[]
    for x in session.scalars(stmt):
        item=_person_payload(session,x,user)
        # x.policy_id is cleared the moment a stop is scheduled (even a
        # future-dated 临时日结 auto-expiry) — once effective_person_status
        # has decided the person is still actually active, fall back to the
        # still-open PolicyMember's policy_id so 保险产品/保单号 don't go
        # blank while the row still says 在保.
        policy_id=x.policy_id
        if policy_id is None and item['status']=='active':
            latest_member=session.scalar(select(PolicyMember).where(PolicyMember.person_id==x.id).order_by(PolicyMember.id.desc()))
            policy_id=latest_member.policy_id if latest_member else None
        enterprise=session.get(Enterprise,x.enterprise_id);position=session.get(WorkPosition,x.position_id) if x.position_id else None;employer=session.get(ActualEmployer,position.actual_employer_id) if position and position.actual_employer_id else None;plan=session.get(InsurancePlan,position.plan_id) if position and position.plan_id else None;policy=session.get(Policy,policy_id) if policy_id else None
        relation=session.scalar(select(AgentCommission).where(AgentCommission.enterprise_id==x.enterprise_id,AgentCommission.plan_id==plan.id,AgentCommission.status=='active').order_by(AgentCommission.id.desc())) if plan else None
        # 列表是管理员发现问题的入口，不是收钱的地方：定不出分档价时价格回落到
        # 基准价、同时把 pricing_error 挂在行上让前端标红，而不是 409 把整页打挂。
        # 真正要收钱/发邮件/落快照的路径走严格口径（services.plan_price_for_class）。
        base_price,pricing_error=plan_price_for_class_display(session,plan,x.occupation_class) if plan else (0.0,'')
        item.update(enterprise_name=enterprise.name if enterprise else '',position_name=position.name if position else x.occupation,actual_employer_name=employer.name if employer else (position.actual_employer if position else ''),policy_id=policy_id,plan_id=plan.id if plan else None,plan_name=plan.name if plan else '',insurer=plan.insurer if plan else '',policy_no=policy.policy_no if policy else '',policy_status=policy.status if policy else '',effective_mode=plan.effective_mode if plan else '',billing_mode=plan.billing_mode if plan else '',pricing_error=pricing_error,**(pricing_snapshot(plan,relation,base_price) if plan else {}))
        result.append(strip_internal_pricing(item,user))
    return result

@router.get("/insured/export")
def insured_export(ids: str = Query(..., description="逗号分隔的参保员工 id"), user: User = Depends(current_user), session: Session = Depends(db), plaintext: bool = False):
    # story-p3-compliance AC4/AC5：默认脱敏；明文仅 admin + 显式参数 + 审计。
    if plaintext and user.role != 'admin':
        raise HTTPException(403, '仅平台管理员可明文导出身份证号')
    # 小程序/网页端筛选（搜索关键字 + 状态 chip + 岗位）都是在已经拿到的
    # /insured 全量列表上本地过滤的，不是每次筛选都单独打接口——所以导出
    # 直接收当前筛选结果的 id 列表，而不是重新收 q/status/position_id 在
    # 后端再筛一遍一份。这样导出内容和屏幕上看到的永远一致，不用在两处
    # 分别维护"待生效 = pending 状态 + 已通过但 effective_at 还没到"这类
    # 判断逻辑，也不会因为两边筛选口径漂移而导出和列表对不上。
    id_list = sorted({int(x) for x in ids.split(',') if x.strip().isdigit()})
    if not id_list: raise HTTPException(400, "请提供要导出的员工 id")
    stmt = select(InsuredPerson).where(InsuredPerson.id.in_(id_list)).order_by(InsuredPerson.id.asc())
    if user.role=='enterprise' and user.enterprise_id:
        stmt=stmt.where(InsuredPerson.enterprise_id==user.enterprise_id)
        allowed=allowed_employer_ids(session,user)
        if allowed is not None:
            stmt=stmt.join(WorkPosition,InsuredPerson.position_id==WorkPosition.id).where(WorkPosition.actual_employer_id.in_(allowed))
    elif user.role!='admin': raise HTTPException(403,'无权导出参保员工')
    book=openpyxl.Workbook();sheet=book.active;sheet.title='参保员工'
    sheet.append(['姓名','身份证号','手机号','状态','投保单位','实际用工单位','岗位','保险公司','保险方案','生效时间','停保时间'])
    status_label={'pending':'待生效','active':'在保','stopped':'已停保','draft':'未参保'}
    for x in session.scalars(stmt):
        item=_person_payload(session,x,user)
        # 和小程序 employees.js 的 isPendingEffective() 同一条判断：已通过
        # （active）但 effective_at 还没到的人也算"待生效"，不能只看
        # status==='pending'，不然导出的状态列会和列表页面对不上。
        pending_bucket = item['status']=='pending' or (item['status']=='active' and item['effective_at'] and as_business_time(item['effective_at']) > business_now())
        status_display = 'pending' if pending_bucket else item['status']
        position=session.get(WorkPosition,x.position_id) if x.position_id else None;employer=session.get(ActualEmployer,position.actual_employer_id) if position and position.actual_employer_id else None;enterprise=session.get(Enterprise,x.enterprise_id);plan=session.get(InsurancePlan,position.plan_id) if position and position.plan_id else None
        id_display = x.decrypted_id_number() if plaintext else mask_id_number(x.decrypted_id_number())
        sheet.append([
            x.name, id_display, x.phone or '', status_label.get(status_display, status_display),
            enterprise.name if enterprise else '', employer.name if employer else (position.actual_employer if position else ''), position.name if position else x.occupation,
            plan.insurer if plan else '', plan.name if plan else '',
            item['effective_at'].strftime('%Y-%m-%d %H:%M') if item['effective_at'] else '',
            item['terminated_at'].strftime('%Y-%m-%d %H:%M') if item['terminated_at'] else '',
        ])
    for row_number in range(2, sheet.max_row+1): sheet.cell(row_number, 2).number_format='@'
    for column in sheet.columns: sheet.column_dimensions[column[0].column_letter].width=min(32,max(10,max(len(str(cell.value or '')) for cell in column)+2))
    output=io.BytesIO();book.save(output);output.seek(0)
    if plaintext:
        # AC5：明文导出每请求一条独立审计（who/when/范围），detail 不含明文。
        audit(session, user, "export_plaintext", "insured_person", ",".join(str(i) for i in id_list),
              f"管理员明文导出参保员工身份证号（{len(id_list)} 人）")
    else:
        audit(session, user, "export", "insured_person", ",".join(str(i) for i in id_list))
    return StreamingResponse(output,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename=insured-export.xlsx'})

@router.post("/insured")
def add_person(data: PersonIn, user: User = Depends(current_user), session: Session = Depends(db)):
    enterprise = session.get(Enterprise, data.enterprise_id)
    if not enterprise: raise HTTPException(404, "企业不存在")
    if user.role=="enterprise" and user.enterprise_id!=data.enterprise_id: raise HTTPException(403,"无权操作该单位")
    # 使用费门禁只拦"参保"这个动作；enroll=False 只是把人收进名单（未参保、
    # 不产生任何费用），不该被余额挡住——门禁挪到 batch-enroll 那一步再过。
    if data.enroll: require_usage_funded(session, enterprise, user)
    if not is_valid_id_number(data.id_number): raise HTTPException(400,'身份证号格式不正确')
    _assert_min_age(data.id_number)
    # 同一单位内允许同一人同时参加不同险种加大保额，不按 enterprise_id 排他；
    # 只查身份证号对应的姓名是否前后矛盾，真正拦的是打错字的数据质量问题。
    _assert_id_number_matches_name(session, data.id_number, data.name)
    effective_at = _parse_business_time(data.effective_at, "生效")
    terminated_at = _parse_business_time(data.terminated_at, "停保")
    payload=data.model_dump(exclude={"effective_at", "terminated_at", "enroll"})
    if data.position_id:
        position=session.get(WorkPosition,data.position_id)
        if not position or position.enterprise_id!=data.enterprise_id or position.status!='approved': raise HTTPException(400,"只能选择本单位已审核通过的有效岗位")
        if position.actual_employer_id is None:
            if user.role=='enterprise' and not is_enterprise_owner(user): raise HTTPException(403,'岗位未关联实际工作单位，项目负责人无权操作')
        else: assert_employer_access(session,user,position.actual_employer_id)
        payload['occupation']=position.name; payload['occupation_class']=position.occupation_class
    elif user.role=='enterprise' and not is_enterprise_owner(user):
        raise HTTPException(403,'项目负责人新增员工必须选择授权范围内的岗位')
    if not data.enroll:
        # 只收名单：status='draft' 未参保，不建保障期、不记参保操作（及时率
        # 从"参保"那一刻起算才公平），后续 batch-enroll 时才走这些。
        payload['status']='draft'
        item = InsuredPerson(**payload); session.add(item); session.commit(); session.refresh(item)
        audit(session, user, "create", "insured_person", str(item.id), "draft")
        return _person_payload(session, item, user)
    item = InsuredPerson(**payload); session.add(item); session.flush()
    member = correct_person_policy_dates(session, item, effective_at, terminated_at)
    # review-p2 M2：状态翻转统一走 apply_person_status（新人无申报项，钩子为 no-op，语义不变）。
    if member is not None: apply_person_status(session, item, "stopped" if member.terminated_at is not None else "active", enforce_transition=False)
    record_operation(session, user=user, person=item, operation_type="enrollment")
    if member is not None and member.terminated_at is not None:
        record_operation(session, user=user, person=item, operation_type="termination")
    session.commit(); session.refresh(item); audit(session, user, "create", "insured_person", str(item.id)); return _person_payload(session, item, user)


@router.post("/insured/batch-enroll")
def batch_enroll(data: BatchEnrollIn, user: User = Depends(current_user), session: Session = Depends(db)):
    """把 draft（未参保）人员批量转为正式参保。使用费门禁在这里过——
    添加名单不拦，真要参保（开始产生费用）才判断余额。"""
    results = []
    success = 0
    gated_enterprises: dict[int, bool] = {}
    for person_id in data.ids:
        person = session.get(InsuredPerson, person_id)
        if not person:
            results.append({"id": person_id, "ok": False, "error": "人员不存在"}); continue
        if user.role == "enterprise" and person.enterprise_id != user.enterprise_id:
            results.append({"id": person_id, "ok": False, "error": "无权操作该人员"}); continue
        if user.role not in ("admin", "enterprise"):
            raise HTTPException(403, "无权批量参保")
        if person.status != "draft":
            results.append({"id": person_id, "ok": False, "error": "该人员不是未参保状态"}); continue
        if person.enterprise_id not in gated_enterprises:
            enterprise = session.get(Enterprise, person.enterprise_id)
            try:
                require_usage_funded(session, enterprise, user)
                gated_enterprises[person.enterprise_id] = True
            except HTTPException:
                gated_enterprises[person.enterprise_id] = False
        if not gated_enterprises[person.enterprise_id]:
            results.append({"id": person_id, "ok": False, "error": "使用费余额不足，请先充值后再参保"}); continue
        if person.position_id:
            position = session.get(WorkPosition, person.position_id)
            if not position or position.status != 'approved':
                results.append({"id": person_id, "ok": False, "error": "关联岗位不存在或未审核通过"}); continue
            if position.actual_employer_id is not None:
                try: assert_employer_access(session, user, position.actual_employer_id)
                except HTTPException as exc:
                    results.append({"id": person_id, "ok": False, "error": exc.detail}); continue
        # 与常规添加（不带日期）完全同一套参保语义：pending 待生效 + 参保操作记录
        person.status = "pending"
        record_operation(session, user=user, person=person, operation_type="enrollment")
        session.commit()
        audit(session, user, "enroll", "insured_person", str(person.id), "batch")
        results.append({"id": person_id, "ok": True, "error": ""})
        success += 1
    return {"success": success, "failed": len(results) - success, "results": results}

@router.delete("/insured/{item_id}")
def delete_person(item_id: int, user: User = Depends(current_user), session: Session = Depends(db)):
    """删除人员——只允许删「未参保」（draft）的名单记录。

    参保过的人（含待生效/在保/已停保）挂着保障期、计费人天、参停保
    及时率操作和理赔记录，物理删除会破坏账务与合规链路，一律拒绝并
    引导走停保。draft 按两步参保的构造不产生这些关联，但仍逐一校验
    兜底（防止历史数据或旁路写入的意外）。"""
    item = session.get(InsuredPerson, item_id)
    if not item: raise HTTPException(404, "人员不存在")
    if user.role == "enterprise":
        if item.enterprise_id != user.enterprise_id: raise HTTPException(403, "无权操作该人员")
        if item.position_id:
            position = session.get(WorkPosition, item.position_id)
            if position and position.actual_employer_id is not None:
                assert_employer_access(session, user, position.actual_employer_id)
            elif not is_enterprise_owner(user):
                raise HTTPException(403, "岗位未关联实际工作单位，项目负责人无权操作")
        elif not is_enterprise_owner(user):
            raise HTTPException(403, "项目负责人只能操作授权岗位下的人员")
    elif user.role != "admin":
        raise HTTPException(403, "无权删除人员")
    if item.status != "draft":
        raise HTTPException(400, "只有「未参保」人员可以删除；已参保人员请使用停保")
    if session.scalar(select(PolicyMember.id).where(PolicyMember.person_id == item_id).limit(1)):
        raise HTTPException(409, "该人员存在保障期记录，不能删除")
    if session.scalar(select(ParticipationOperation.id).where(ParticipationOperation.person_id == item_id).limit(1)):
        raise HTTPException(409, "该人员存在参停保操作记录，不能删除")
    if session.scalar(select(Claim.id).where(Claim.person_id == item_id).limit(1)):
        raise HTTPException(409, "该人员存在理赔记录，不能删除")
    session.delete(item); session.commit()
    audit(session, user, "delete", "insured_person", str(item_id), "draft")
    return {"ok": True, "deleted_id": item_id}


@router.patch("/insured/{item_id}")
def update_person(item_id:int,data:PersonUpdate,user:User=Depends(current_user),session:Session=Depends(db)):
    item=session.get(InsuredPerson,item_id)
    if not item: raise HTTPException(404,'参保员工不存在')
    _person_employer_access(session,user,item)
    require_usage_funded(session, session.get(Enterprise, item.enterprise_id), user)
    values=data.model_dump(exclude_unset=True)
    if 'id_number' in values and values['id_number']!=item.id_number:
        # 非 admin 在 _person_payload（:83）拿到的是脱敏号，编辑表单里能回填的就只有它。
        # 原样提交回来语义上是「没改证件号」，不是「改成了一个烂号」——不认这一点，
        # 企业账号连只改手机号都会被下面的校验位挡死（HTTP 400 身份证号格式不正确），
        # 而报错还让用户去核对一个他根本看不到的号码。证据与复现见
        # .orchestrate/verify/step-17-miniprogram-gap-review.log。
        # 放在这一处而不是各客户端：网页端、小程序、第三方客户端都只能看到脱敏值，
        # 服务端认下这个等价关系才是唯一不会漏端的修法；且脱敏值不可能用来改坏数据。
        if item.id_number and values['id_number']==mask_id_number(item.id_number):
            values.pop('id_number')
        else:
            if not is_valid_id_number(values['id_number']): raise HTTPException(400,'身份证号格式不正确')
            _assert_min_age(values['id_number'])
            _assert_id_number_matches_name(session, values['id_number'], values.get('name', item.name), exclude_person_id=item.id)
    if 'position_id' in values:
        position=session.get(WorkPosition,values['position_id'])
        if not position or position.enterprise_id!=item.enterprise_id or position.status!='approved': raise HTTPException(400,'只能选择本单位已审核通过的有效岗位')
        if position.actual_employer_id is None:
            if user.role=='enterprise' and not is_enterprise_owner(user): raise HTTPException(403,'岗位未关联实际工作单位，项目负责人无权操作')
        else: assert_employer_access(session,user,position.actual_employer_id)
        # 换岗会改写 occupation_class，而这个人可能已经在保：先确认新类别在他
        # 既有在保产品和目标岗位的产品上都定得出价，再落地（见守卫的 docstring）。
        if position.occupation_class != item.occupation_class:
            assert_class_change_keeps_pricing(session, item, position.occupation_class,
                                              extra_plan_ids=(position.plan_id,))
        item.position_id=position.id;item.occupation=position.name;item.occupation_class=position.occupation_class
    for key in ('name','phone','id_number'):
        if key in values and values[key] is not None: setattr(item,key,values[key])
    effective_at = _parse_business_time(values.get('effective_at'), '生效') if 'effective_at' in values else None
    terminated_at = _parse_business_time(values.get('terminated_at'), '停保') if 'terminated_at' in values else None
    if effective_at is not None or terminated_at is not None:
        member = correct_person_policy_dates(session, item, effective_at, terminated_at)
        # review-p2 M2：状态翻转统一走 apply_person_status（钩子收敛），不再
        # 直接赋值绕过开放平台申报项翻转；enforce_transition=False 保留本路径
        # 既有语义（日期修正可隐式复保/停保，不收紧状态机）。
        if member is not None: apply_person_status(session, item, 'stopped' if member.terminated_at is not None else 'active', enforce_transition=False)
        record_operation(session, user=user, person=item,
                         operation_type='termination' if terminated_at is not None else 'enrollment')
    session.commit();audit(session,user,'update','insured_person',str(item.id));return _person_payload(session,item,user)

@router.patch("/insured/{item_id}/status")
def insured_status(item_id:int,status_value:Literal["active","stopped","pending"]=Query(...,alias="status"),user:User=Depends(current_user),session:Session=Depends(db)):
    item=session.get(InsuredPerson,item_id)
    if not item: raise HTTPException(404,"参保员工不存在")
    _person_employer_access(session,user,item)
    require_usage_funded(session, session.get(Enterprise, item.enterprise_id), user)
    previous_status=item.status
    # 状态机防护（story-p2-write AC9）：非法流转 400；same→same 放行（幂等）。
    # 放在余额门禁之后——locked 时先报 403（participation_lock_smoke 的既有语义）。
    assert_status_transition(previous_status, status_value)
    if status_value=="active" and previous_status!="active":
        activate_person_policy(session,item)
        record_operation(session, user=user, person=item, operation_type="enrollment")
    elif previous_status=="active" and status_value!="active":
        terminate_person_policy(session,item)
        record_operation(session, user=user, person=item, operation_type="termination")
    # 状态赋值 + 开放平台申报项终态翻转 + webhook 事件（AC6/AC7）走统一入口
    # （review-p2 M2），与状态变更同一事务；状态机断言已在上面做（必须先于
    # activate/terminate 的保障期操作），这里不重复 enforce。
    apply_person_status(session, item, status_value, enforce_transition=False)
    session.commit();audit(session,user,"status_change","insured_person",str(item.id),status_value);return _person_payload(session,item,user)

@router.patch("/insured/{item_id}/insurer-flag", dependencies=[Depends(require_role("insurer", detail="仅保司账号可标注参停保异常"))])
def flag_insured_person(item_id:int,data:InsurerFlagIn,user:User=Depends(current_user),session:Session=Depends(db)):
    """保司只能标注异常原因，不能触碰参保状态本身——见 2026-07-24 设计文档
    "范围边界"：不是参停保的责任方，只是发现问题后标注、推动企业/平台处理。"""
    item=session.get(InsuredPerson,item_id)
    if not item: raise HTTPException(404,'参保员工不存在')
    position=session.get(WorkPosition,item.position_id) if item.position_id else None
    assert_plan_belongs_to_insurer(session,user,position.plan_id if position else None)
    reason=data.reason.strip()
    item.insurer_flag_reason=reason
    item.insurer_flagged_at=datetime.now() if reason else None
    item.insurer_flagged_by=user.id if reason else None
    session.commit();audit(session,user,'update','insured_person_flag',str(item.id),reason or 'cleared')
    return _person_payload(session,item,user)

@router.get("/insured/{item_id}/policy-members")
def insured_policy_members(item_id: int, user: User = Depends(current_user), session: Session = Depends(db)):
    item = session.get(InsuredPerson, item_id)
    if not item: raise HTTPException(404, "参保员工不存在")
    _person_employer_access(session,user,item)
    rows = session.scalars(select(PolicyMember).where(PolicyMember.person_id == item_id).order_by(PolicyMember.id.desc()))
    result = []
    for pm in rows:
        policy = session.get(Policy, pm.policy_id)
        plan = session.get(InsurancePlan, policy.plan_id) if policy else None
        entry = serialize(pm)
        entry.update(policy_no=policy.policy_no if policy else "", insurer=plan.insurer if plan else "", plan_name=plan.name if plan else "", effective_mode=plan.effective_mode if plan else "")
        result.append(entry)
    return result

@router.get("/insured/import-template")
def insured_import_template(user:User=Depends(current_user)):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = '批量导入模板'
    sheet.append(['姓名', '身份证号', '手机号', '投保单位', '实际工作单位', '岗位名称', '生效日期', '停保日期'])
    sheet.append(['张三', '340123199001011234', '13800000000', '', '', '', '2026-01-01', ''])
    for cell in sheet[1]:
        cell.font = openpyxl.styles.Font(bold=True)
        cell.fill = openpyxl.styles.PatternFill('solid', fgColor='DCE6FF')
    for column, width in {'A': 14, 'B': 23, 'C': 16, 'D': 24, 'E': 24, 'F': 20, 'G': 16, 'H': 16}.items():
        sheet.column_dimensions[column].width = width
    for row in range(2, sheet.max_row + 1):
        sheet.cell(row, 2).number_format = '@'
        sheet.cell(row, 3).number_format = '@'
    output = io.BytesIO()
    book.save(output)
    book.close()
    filename = 'insured-import-template.xlsx'
    media_type = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return StreamingResponse(iter([output.getvalue()]), media_type=media_type, headers={'Content-Disposition': f'attachment; filename={filename}'})


def _read_import_rows(content: bytes, filename: str) -> list[list[str]]:
    # Shared with the employment-fact import; see services/spreadsheet.py.
    return read_import_rows(content, filename)

@router.post("/insured/bulk")
def bulk_add_people(data:BulkPersonIn,user:User=Depends(current_user),session:Session=Depends(db)):
    if user.role=='enterprise' and user.enterprise_id!=data.enterprise_id: raise HTTPException(403,'无权操作该单位')
    enterprise=session.get(Enterprise,data.enterprise_id)
    if not enterprise: raise HTTPException(404,'投保单位不存在')
    require_usage_funded(session, enterprise, user)
    position=session.get(WorkPosition,data.position_id)
    if not position or position.enterprise_id!=data.enterprise_id or position.status!='approved': raise HTTPException(400,'只能选择本单位已审核通过的岗位')
    if position.actual_employer_id is None:
        if user.role=='enterprise' and not is_enterprise_owner(user): raise HTTPException(403,'岗位未关联实际工作单位，项目负责人无权操作')
    else: assert_employer_access(session,user,position.actual_employer_id)
    errors=[];created=[];seen=set()
    for index,row in enumerate(data.rows,start=2):
        identity=row.id_number.strip();name=row.name.strip()
        if not name or not identity: errors.append({'row':index,'message':'姓名和身份证号必填'});continue
        # 批量添加之前只查了姓名-身份证号一致性，没查校验位和年龄——单个添加和
        # 表格导入两条路径都查了，这条路径漏了，同一个假身份证号能从这里混进来
        # （用户反馈 2026-07-30 第 4 条：姓名和身份证号需要校验准确性及真实性）。
        if not is_valid_id_number(identity): errors.append({'row':index,'message':'身份证号格式或校验位不正确'});continue
        try: _assert_min_age(identity)
        except HTTPException as exc: errors.append({'row':index,'message':exc.detail});continue
        if identity in seen: errors.append({'row':index,'message':'表格内身份证号重复'});continue
        try: _assert_id_number_matches_name(session, identity, name)
        except HTTPException as exc: errors.append({'row':index,'message':exc.detail});continue
        seen.add(identity);item=InsuredPerson(enterprise_id=data.enterprise_id,position_id=position.id,name=name,id_number=identity,phone=row.phone.strip(),occupation=position.name,occupation_class=position.occupation_class,status='pending');session.add(item);created.append(item)
    if errors: session.rollback();return {'ok':False,'created':0,'errors':errors}
    session.flush()
    for item in created:
        record_operation(session, user=user, person=item, operation_type='enrollment')
    session.commit()
    for item in created: session.refresh(item)
    audit(session,user,'bulk_create','insured_person',','.join(str(x.id) for x in created),f'count={len(created)}')
    return {'ok':True,'created':len(created),'errors':[],'ids':[x.id for x in created]}

@router.post("/insured/import-file")
async def import_insured_file(kind:Literal['enrollment','termination']=Form(...),enterprise_id:int=Form(...),position_id:int=Form(0),file:UploadFile=File(...),user:User=Depends(current_user),session:Session=Depends(db)):
    if user.role=='enterprise' and user.enterprise_id!=enterprise_id: raise HTTPException(403,'无权操作该单位')
    primary_enterprise=session.get(Enterprise,enterprise_id)
    if not primary_enterprise: raise HTTPException(404,'投保单位不存在')
    require_usage_funded(session, primary_enterprise, user)
    default_position=None
    if kind=='enrollment' and position_id:
        default_position=session.get(WorkPosition,position_id)
        if not default_position or default_position.enterprise_id!=enterprise_id or default_position.status!='approved': raise HTTPException(400,'批量参保必须选择本单位已审核通过的岗位')
        if default_position.actual_employer_id is None:
            if user.role=='enterprise' and not is_enterprise_owner(user): raise HTTPException(403,'岗位未关联实际工作单位，项目负责人无权操作')
        else: assert_employer_access(session,user,default_position.actual_employer_id)
    if file.size is not None and file.size > MAX_IMPORT_FILE_BYTES: raise HTTPException(413,'单个导入文件不能超过 10MB，请拆分后重试')
    content=await file.read();raw=_read_import_rows(content,file.filename or '')
    if len(raw)<2: raise HTTPException(400,'电子表格没有可导入的数据')
    headers={x.replace(' ',''):i for i,x in enumerate(raw[0])}
    name_col=headers.get('姓名');id_col=headers.get('身份证号');phone_col=headers.get('手机号')
    # 三列可选：留空则沿用上传时选择的默认投保单位/岗位（兼容旧模板和小程序端），
    # 填写则按名称匹配，用于单次导入多个不同单位/岗位的名单（见反馈条目 5）。
    enterprise_col=headers.get('投保单位');employer_col=headers.get('实际工作单位');position_col=headers.get('岗位名称')
    effective_col=headers.get('生效日期');terminated_col=headers.get('停保日期')
    if id_col is None or (kind=='enrollment' and name_col is None): raise HTTPException(400,'模板必须包含姓名、身份证号；停保模板至少包含身份证号')

    def cell(row,col):
        return row[col].strip() if col is not None and col<len(row) else ''

    enterprise_cache: dict[str,Enterprise|None]={}
    def resolve_enterprise(raw_name:str) -> tuple[int|None,str|None]:
        if not raw_name: return enterprise_id,None
        if raw_name not in enterprise_cache:
            enterprise_cache[raw_name]=session.scalar(select(Enterprise).where(Enterprise.name==raw_name))
        found=enterprise_cache[raw_name]
        if not found: return None,f'投保单位"{raw_name}"不存在'
        if user.role=='enterprise' and found.id!=user.enterprise_id: return None,'无权为其他投保单位导入数据'
        if found.usage_balance<=0: return None,f'投保单位"{raw_name}"使用费余额不足，请先充值'
        return found.id,None

    errors=[];pending=[];seen=set()
    for row_no,row in enumerate(raw[1:],start=2):
        identity=cell(row,id_col);person_name=cell(row,name_col);phone=cell(row,phone_col)
        row_enterprise_name=cell(row,enterprise_col);row_employer_name=cell(row,employer_col);row_position_name=cell(row,position_col)
        effective_raw=cell(row,effective_col);terminated_raw=cell(row,terminated_col)
        if not identity: errors.append({'row':row_no,'message':'身份证号必填'});continue
        if not is_valid_id_number(identity): errors.append({'row':row_no,'message':'身份证号格式不正确'});continue
        if identity in seen: errors.append({'row':row_no,'message':'表格内身份证号重复'});continue
        seen.add(identity)
        row_enterprise_id,err=resolve_enterprise(row_enterprise_name)
        if err: errors.append({'row':row_no,'message':err});continue
        try:
            effective_at=_parse_business_time(effective_raw,'生效') if effective_raw else None
            terminated_at=_parse_business_time(terminated_raw,'停保') if terminated_raw else None
        except HTTPException as exc:
            errors.append({'row':row_no,'message':exc.detail});continue
        existing=session.scalar(select(InsuredPerson).where(InsuredPerson.enterprise_id==row_enterprise_id,InsuredPerson.id_number_hash==id_hash(identity)))
        if kind=='enrollment':
            if not person_name: errors.append({'row':row_no,'message':'姓名必填'});continue
            if existing and existing.status!='stopped': errors.append({'row':row_no,'message':'该员工已在保或待审核'});continue
            # 表格导入这条路径本来就查了身份证号校验位（上面 378 行），但漏了
            # 年龄——跟单个添加/批量添加统一补齐（用户反馈 2026-07-30 第 4 条）。
            try: _assert_min_age(identity)
            except HTTPException as exc: errors.append({'row':row_no,'message':exc.detail});continue
            try: _assert_id_number_matches_name(session, identity, person_name)
            except HTTPException as exc: errors.append({'row':row_no,'message':exc.detail});continue
            row_position=default_position if row_enterprise_id==enterprise_id and not (row_employer_name or row_position_name) else None
            if row_position is None:
                employer=session.scalar(select(ActualEmployer).where(ActualEmployer.enterprise_id==row_enterprise_id,ActualEmployer.name==row_employer_name)) if row_employer_name else None
                if row_employer_name and not employer: errors.append({'row':row_no,'message':f'实际工作单位"{row_employer_name}"不存在'});continue
                position_query=select(WorkPosition).where(WorkPosition.enterprise_id==row_enterprise_id,WorkPosition.name==row_position_name,WorkPosition.status=='approved')
                if employer: position_query=position_query.where(WorkPosition.actual_employer_id==employer.id)
                row_position=session.scalar(position_query) if row_position_name else None
                if not row_position: errors.append({'row':row_no,'message':'未找到匹配的已审核岗位，请填写实际工作单位与岗位名称，或先在岗位管理中创建并完成审核'});continue
            try:
                if row_position.actual_employer_id is None:
                    if user.role=='enterprise' and not is_enterprise_owner(user): raise HTTPException(403,'岗位未关联实际工作单位，项目负责人无权操作')
                else: assert_employer_access(session,user,row_position.actual_employer_id)
            except HTTPException as exc:
                errors.append({'row':row_no,'message':exc.detail});continue
            if effective_at is not None and terminated_at is not None and terminated_at<=effective_at: errors.append({'row':row_no,'message':'停保日期必须晚于生效日期'});continue
            pending.append(('create',row_enterprise_id,row_position,person_name,identity,phone,effective_at,terminated_at,existing))
        else:
            if not existing: errors.append({'row':row_no,'message':'未找到该单位参保员工'});continue
            if existing.status=='stopped': errors.append({'row':row_no,'message':'该员工已停保'});continue
            try: _person_employer_access(session,user,existing)
            except HTTPException as exc: errors.append({'row':row_no,'message':exc.detail});continue
            pending.append(('stop',row_enterprise_id,None,person_name,identity,phone,None,terminated_at,existing))
    if errors: return {'ok':False,'kind':kind,'success':0,'errors':errors}
    affected=[]
    for action,row_enterprise_id,row_position,person_name,identity,phone,effective_at,terminated_at,existing in pending:
        if action=='create':
            if existing:
                existing.name=person_name;existing.phone=phone;existing.position_id=row_position.id;existing.occupation=row_position.name;existing.occupation_class=row_position.occupation_class;existing.status='pending';item=existing
            else:
                item=InsuredPerson(enterprise_id=row_enterprise_id,position_id=row_position.id,name=person_name,id_number=identity,phone=phone,occupation=row_position.name,occupation_class=row_position.occupation_class,status='pending');session.add(item);session.flush()
            if effective_at is not None:
                member=correct_person_policy_dates(session,item,effective_at,terminated_at)
                # review-p2 M2：统一走状态翻转入口（复用行可能挂着开放平台申报项）。
                if member is not None: apply_person_status(session,item,'stopped' if member.terminated_at is not None else 'active',enforce_transition=False)
            record_operation(session, user=user, person=item, operation_type='enrollment')
        else:
            item=existing
            if item.status=='active': terminate_person_policy(session,item,terminated_at)
            # review-p2 M2：统一走状态翻转入口（停保事件/申报项终态同事务落库）。
            apply_person_status(session,item,'stopped',enforce_transition=False)
            record_operation(session, user=user, person=item, operation_type='termination')
        affected.append(item)
    session.commit();audit(session,user,'bulk_enrollment' if kind=='enrollment' else 'bulk_termination','insured_person','',f'count={len(affected)};file={file.filename}')
    return {'ok':True,'kind':kind,'success':len(affected),'errors':[]}
