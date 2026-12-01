import base64
import io
import secrets
import tempfile
from pathlib import Path
from typing import Literal, Optional

import qrcode
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..core import storage
from ..core.audit import audit
from ..core.config import PUBLIC_BASE_URL
from ..core.credit_code import is_valid_credit_code
from ..core.db import db
from ..core.occupation import PENDING_OCCUPATION_CLASS
from ..core.enroll_tokens import make_enroll_token
from ..core.file_tokens import make_download_token, verify_download_token
from ..core.rbac import require_role
from ..core.security import current_user
from ..models import ActualEmployer, Enterprise, InsurancePlan, InsuredPerson, PositionVideo, User, WorkPosition
from ..schemas import (
    ActualEmployerIn, ActualEmployerUpdate, PositionIn,
    PositionReviewIn, PositionVideoIn, PositionVideoReviewIn,
)
from ..services import (
    allowed_employer_ids,
    assert_employer_access,
    assert_plan_belongs_to_insurer,
    enterprise_selectable_plan_ids,
    insurer_plan_ids,
    is_enterprise_owner,
    plan_price_class_error,
    serialize,
)

router = APIRouter(prefix="/api", tags=["positions"])

VIDEO_SUFFIXES = {'.mp4', '.mov', '.m4v'}
VIDEO_SUFFIX_BY_CONTENT_TYPE = {
    'video/mp4': '.mp4',
    'video/quicktime': '.mov',
    'video/x-m4v': '.m4v',
    'video/m4v': '.m4v',
}
MAX_VIDEO_BYTES = 100 * 1024 * 1024


def _video_dict(item: PositionVideo) -> dict:
    token, expires = make_download_token(f"position-video:{item.id}")
    return {**serialize(item), "url": f"/api/positions/{item.position_id}/videos/{item.id}/download?token={token}&expires={expires}"}


def _position_employer_access(
    session: Session, user: User, position: WorkPosition
) -> None:
    if position.actual_employer_id is not None:
        assert_employer_access(session, user, position.actual_employer_id)
        return
    if user.role == "enterprise":
        if position.enterprise_id != user.enterprise_id:
            raise HTTPException(403, "无权访问其他企业岗位")
        if not is_enterprise_owner(user):
            raise HTTPException(403, "历史岗位未关联实际工作单位，项目负责人无权访问")
    elif user.role != "admin":
        raise HTTPException(403, "无权访问岗位")


def _position_insurer_read_access(session: Session, user: User, position: WorkPosition) -> None:
    """role='insurer' 读取某岗位（及其视频）的权限：已分派到自己名下方案的
    岗位放行；尚未被任何一方认领的待审核岗位（plan_id 为空、status='pending'）
    同样放行——这类岗位就是保司核保队列的来源，核保依据（视频）必须能看到，
    不能等分派到自己名下之后才有权限看。分派到了别的保司方案，或已经审核完
    但非本保司名下的，一律拒绝。直接用 assert_plan_belongs_to_insurer 在这里
    会因为 plan_id 为空而先 403，所以未认领的情况单独放行。"""
    if not user.insurer_id:
        raise HTTPException(403, "保司账号未绑定保险公司，无法查看岗位")
    if position.plan_id is None:
        if position.status != "pending":
            raise HTTPException(403, "无权访问其他保险公司的方案")
        return
    assert_plan_belongs_to_insurer(session, user, position.plan_id)


def _require_employer_master_manager(user: User, enterprise_id: int) -> None:
    if user.role == "admin":
        return
    if not is_enterprise_owner(user) or user.enterprise_id != enterprise_id:
        raise HTTPException(403, "仅企业主管可管理实际工作单位")


def _position_has_active_people(session: Session, position_id: int) -> bool:
    """在保/待生效才算"有参保员工"；已停保的历史记录不应该继续锁定岗位信息。"""
    return session.scalar(select(InsuredPerson.id).where(
        InsuredPerson.position_id == position_id, InsuredPerson.status.in_(["active", "pending"]),
    ).limit(1)) is not None


def _employer_has_active_people(session: Session, employer_id: int) -> bool:
    return session.scalar(select(InsuredPerson.id).join(
        WorkPosition, InsuredPerson.position_id == WorkPosition.id,
    ).where(
        WorkPosition.actual_employer_id == employer_id, InsuredPerson.status.in_(["active", "pending"]),
    ).limit(1)) is not None


@router.get("/positions")
def positions(user: User = Depends(current_user), session: Session = Depends(db)):
    stmt=select(WorkPosition).order_by(WorkPosition.id.desc())
    if user.role == "enterprise" and user.enterprise_id:
        stmt=stmt.where(WorkPosition.enterprise_id==user.enterprise_id)
        allowed=allowed_employer_ids(session,user)
        if allowed is not None: stmt=stmt.where(WorkPosition.actual_employer_id.in_(allowed))
    elif user.role == "insurer":
        # 保司既能看到已经分派到自己名下方案的岗位，也能看到尚未被任何一方
        # 认领的待审核岗位（plan_id 为空、status='pending'）——review_position()
        # 允许 role='insurer' 审核，审核时通过 assert_plan_belongs_to_insurer
        # 强制保司只能把岗位分派到自己名下的方案，谁先审核谁认领，平台和保司
        # 共享同一批待审核队列。已审核（approved/rejected/supplement）但分派
        # 到了别的保司方案的岗位依然不可见。
        if not user.insurer_id:
            # 保司账号理论上不该出现 insurer_id 为空（创建入口固定会绑定），但
            # 这里不能把它当"没有自己的方案"处理——那样会退化成放行整个未认领
            # 待审核队列，等于给一个没有保司归属的账号看到全平台待审内容。
            raise HTTPException(403, "保司账号未绑定保险公司，无法查看岗位")
        plan_ids = insurer_plan_ids(session, user.insurer_id)
        unclaimed = (WorkPosition.plan_id.is_(None)) & (WorkPosition.status == "pending")
        stmt = stmt.where(or_(WorkPosition.plan_id.in_(plan_ids), unclaimed)) if plan_ids else stmt.where(unclaimed)
    elif user.role != "admin": raise HTTPException(403,"无权查看岗位")
    result=[]
    for x in session.scalars(stmt):
        item=serialize(x);em=session.get(ActualEmployer,x.actual_employer_id) if x.actual_employer_id else None;plan=session.get(InsurancePlan,x.plan_id) if x.plan_id else None;creator=session.get(User,x.created_by) if x.created_by else None;videos=session.scalars(select(PositionVideo).where(PositionVideo.position_id==x.id).order_by(PositionVideo.id.desc())).all();item['actual_employer_name']=em.name if em else x.actual_employer;item['plan_name']=plan.name if plan else '';item['creator_name']=creator.name if creator else '';item['video_count']=len(videos);item['latest_video_status']=videos[0].status if videos else 'missing';item['review_note']=videos[0].review_note if videos else '';item['has_active_people']=_position_has_active_people(session,x.id);result.append(item)
    return result

@router.get("/actual-employers")
def actual_employers(user:User=Depends(current_user),session:Session=Depends(db)):
    stmt=select(ActualEmployer).order_by(ActualEmployer.id.desc())
    if user.role=='enterprise' and user.enterprise_id:
        stmt=stmt.where(ActualEmployer.enterprise_id==user.enterprise_id)
        allowed=allowed_employer_ids(session,user)
        if allowed is not None: stmt=stmt.where(ActualEmployer.id.in_(allowed))
    elif user.role!='admin': raise HTTPException(403,'无权查看实际工作单位')
    result=[]
    for x in session.scalars(stmt):
        item=serialize(x);item['has_active_people']=_employer_has_active_people(session,x.id);result.append(item)
    return result

@router.post("/actual-employers")
def add_actual_employer(data:ActualEmployerIn,user:User=Depends(current_user),session:Session=Depends(db)):
    eid=user.enterprise_id if user.role=='enterprise' else data.enterprise_id
    if not eid or not session.get(Enterprise,eid): raise HTTPException(400,'请指定有效投保单位')
    _require_employer_master_manager(user,eid)
    # 校验企业名称及信用代码的准确性（用户反馈 2026-07-30 第 2 条）：名称非空/
    # 最短长度已经在 schema 里管了，这里补统一社会信用代码的校验位——格式对
    # 但校验位算错的假代码，之前直接原样落库，没人拦。
    if not is_valid_credit_code(data.credit_code): raise HTTPException(400,'统一社会信用代码格式或校验位不正确')
    item=ActualEmployer(enterprise_id=eid,name=data.name,credit_code=data.credit_code,contact=data.contact,phone=data.phone);session.add(item);session.commit();session.refresh(item);audit(session,user,'create','actual_employer',str(item.id));return serialize(item)

@router.patch("/actual-employers/{item_id}")
def update_actual_employer(item_id:int,data:ActualEmployerUpdate,user:User=Depends(current_user),session:Session=Depends(db)):
    item=session.get(ActualEmployer,item_id)
    if not item: raise HTTPException(404,'实际工作单位不存在')
    _require_employer_master_manager(user,item.enterprise_id)
    if user.role=='enterprise' and _employer_has_active_people(session,item.id): raise HTTPException(400,"该实际用工单位下已有参保员工，不能修改，如需变更请联系平台")
    if data.credit_code is not None and not is_valid_credit_code(data.credit_code): raise HTTPException(400,'统一社会信用代码格式或校验位不正确')
    for key,value in data.model_dump(exclude_unset=True).items():
        if value is not None: setattr(item,key,value.strip() if isinstance(value,str) else value)
    for position in session.scalars(select(WorkPosition).where(WorkPosition.actual_employer_id==item.id)):
        position.actual_employer=item.name
    session.commit();audit(session,user,'update','actual_employer',str(item.id));return serialize(item)

@router.delete("/actual-employers/{item_id}")
def delete_actual_employer(item_id:int,user:User=Depends(current_user),session:Session=Depends(db)):
    item=session.get(ActualEmployer,item_id)
    if not item: raise HTTPException(404,'实际工作单位不存在')
    _require_employer_master_manager(user,item.enterprise_id)
    if session.scalar(select(WorkPosition.id).where(WorkPosition.actual_employer_id==item_id).limit(1)): raise HTTPException(409,'该工作单位已关联岗位，不能删除；可先暂停使用')
    session.delete(item);session.commit();audit(session,user,'delete','actual_employer',str(item_id));return {'ok':True}

@router.patch("/actual-employers/{item_id}/status")
def actual_employer_status(item_id:int,status_value:Literal['active','paused']=Query(...,alias='status'),user:User=Depends(current_user),session:Session=Depends(db)):
    item=session.get(ActualEmployer,item_id)
    if not item: raise HTTPException(404,'实际用工单位不存在')
    _require_employer_master_manager(user,item.enterprise_id)
    item.status=status_value;session.commit();audit(session,user,'status_change','actual_employer',str(item.id),status_value);return serialize(item)

@router.get("/positions/{item_id}/videos")
def position_videos(item_id:int,user:User=Depends(current_user),session:Session=Depends(db)):
    pos=session.get(WorkPosition,item_id)
    if not pos: raise HTTPException(404,'岗位不存在')
    # 保司核保依据是岗位视频，需要读权限；用和 review_position 一致的
    # plan.insurer_id 归属检查（同时放行尚未认领的待审核岗位），而不是
    # _position_employer_access（那个只认企业/管理员，会把保司角色一律拒绝）。
    if user.role=='insurer': _position_insurer_read_access(session,user,pos)
    else: _position_employer_access(session,user,pos)
    return [_video_dict(x) for x in session.scalars(select(PositionVideo).where(PositionVideo.position_id==item_id).order_by(PositionVideo.id.desc()))]

@router.post("/positions/{item_id}/videos")
def add_position_video(item_id:int,data:PositionVideoIn,user:User=Depends(current_user),session:Session=Depends(db)):
    pos=session.get(WorkPosition,item_id)
    if not pos: raise HTTPException(404,'岗位不存在')
    _position_employer_access(session,user,pos)
    item=PositionVideo(position_id=item_id,**data.model_dump());session.add(item);pos.status='pending';pos.occupation_class=PENDING_OCCUPATION_CLASS;pos.plan_id=None;session.commit();session.refresh(item);audit(session,user,'upload','position_video',str(item.id));return _video_dict(item)

@router.post("/positions/{item_id}/videos/upload")
async def upload_position_video(item_id:int,file:UploadFile=File(...),file_ext:str=Form(''),user:User=Depends(current_user),session:Session=Depends(db)):
    pos=session.get(WorkPosition,item_id)
    if not pos: raise HTTPException(404,'岗位不存在')
    _position_employer_access(session,user,pos)
    suffix=Path(file.filename or '').suffix.lower()
    requested_suffix=f'.{file_ext.strip().lower().lstrip(".")}' if file_ext.strip() else ''
    if suffix not in VIDEO_SUFFIXES:
        suffix=VIDEO_SUFFIX_BY_CONTENT_TYPE.get((file.content_type or '').split(';',1)[0].lower(), requested_suffix)
    if suffix not in VIDEO_SUFFIXES: raise HTTPException(400,'无法识别视频格式，请选择 MP4、MOV 或 M4V 视频')
    stored=f'{secrets.token_hex(8)}{suffix}'
    size=0
    spool=tempfile.SpooledTemporaryFile(max_size=8*1024*1024)
    try:
        while chunk:=await file.read(1024*1024):
            size+=len(chunk)
            if size>MAX_VIDEO_BYTES: raise HTTPException(400,'岗位视频不能超过 100MB')
            spool.write(chunk)
        if size==0: raise HTTPException(400,'视频文件为空，请重新选择')
        url=storage.save_fileobj(f'positions/{item_id}/{stored}',spool)
    finally:
        spool.close()
    item=PositionVideo(position_id=item_id,name=file.filename or stored,url=url,status='pending');session.add(item);pos.status='pending';pos.occupation_class=PENDING_OCCUPATION_CLASS;pos.plan_id=None;session.commit();session.refresh(item);audit(session,user,'upload','position_video',str(item.id));return _video_dict(item)

@router.get("/positions/{item_id}/videos/{video_id}/download")
def download_position_video(item_id:int,video_id:int,token:str,expires:int,session:Session=Depends(db)):
    # Short-lived signed link (see core/file_tokens.py) — intentionally not
    # behind Depends(current_user): the token itself, minted only for an
    # already-authenticated request to GET /positions/{id}/videos, is the
    # credential, so plain <video src> / wx.downloadFile work unchanged.
    if not verify_download_token(f"position-video:{video_id}", expires, token):
        raise HTTPException(403, "下载链接无效或已过期")
    video=session.get(PositionVideo,video_id)
    if not video or video.position_id!=item_id: raise HTTPException(404,'岗位视频不存在')
    resolved=storage.resolve(video.url)
    if not resolved: raise HTTPException(404,'文件不存在')
    kind,ref=resolved
    return RedirectResponse(ref) if kind=='redirect' else FileResponse(ref)

@router.patch("/position-videos/{item_id}/review", dependencies=[Depends(require_role("admin", detail="仅平台端可审核岗位视频"))])
def review_position_video(item_id:int,data:PositionVideoReviewIn,user:User=Depends(current_user),session:Session=Depends(db)):
    item=session.get(PositionVideo,item_id)
    if not item: raise HTTPException(404,'岗位视频不存在')
    item.status=data.status;item.review_note=data.review_note;session.commit();audit(session,user,'review','position_video',str(item.id),data.status);return serialize(item)

@router.delete("/position-videos/{item_id}", dependencies=[Depends(require_role("admin", detail="仅平台端可删除岗位视频"))])
def delete_position_video(item_id:int,user:User=Depends(current_user),session:Session=Depends(db)):
    item=session.get(PositionVideo,item_id)
    if not item: raise HTTPException(404,'岗位视频不存在')
    storage.delete(item.url)
    position=session.get(WorkPosition,item.position_id)
    session.delete(item);session.flush()
    remaining=session.scalar(select(PositionVideo.id).where(PositionVideo.position_id==item.position_id).limit(1))
    if position and not remaining:
        position.status='pending';position.occupation_class=PENDING_OCCUPATION_CLASS;position.plan_id=None
    session.commit();audit(session,user,'delete','position_video',str(item_id));return {'ok':True}

def _assert_class_priceable(session: Session, plan_id: Optional[int], occupation_class: Optional[str]) -> None:
    """AC12 前置闸门：定类的那一刻就不许产生「这个岗位定了类但这个产品没有这一档」的状态。

    严格定价（services.plan_price_for_class）会在参保/结算时对这种状态 409。闸门把它
    提前到定类这一步——此刻还没人参保、没钱过账，改一个下拉或补一条分档价就能修好；
    等到 HR 批量参保时才炸，代价高得多。
    返回 400 而不是 409：这里是**请求本身**在要求一个不可定价的组合，是输入问题。
    复用 plan_price_class_error 而不自己查 PlanTier：全仓只许有一处分档价查询（AC8b）。
    """
    if plan_id is None:
        return
    plan = session.get(InsurancePlan, plan_id)
    if plan is None:
        return  # 产品存在性由各调用点自己的 400 负责，这里不抢它的文案
    error = plan_price_class_error(session, plan, occupation_class)
    if error:
        raise HTTPException(400, f"无法完成定类：{error}")


@router.patch("/positions/{item_id}/review", dependencies=[Depends(require_role("admin", "insurer", detail="仅平台或保司端可确定岗位职业类别"))])
def review_position(item_id:int,data:PositionReviewIn,user:User=Depends(current_user),session:Session=Depends(db)):
    item=session.get(WorkPosition,item_id)
    if not item: raise HTTPException(404,'岗位不存在')
    # 保司只能把岗位分派到自己名下的方案；管理员不受此限制。
    assert_plan_belongs_to_insurer(session,user,data.plan_id)
    videos=session.scalars(select(PositionVideo).where(PositionVideo.position_id==item_id).order_by(PositionVideo.id.desc())).all()
    if data.status=='approved' and not videos: raise HTTPException(400,'岗位视频上传后才能完成定类')
    if data.status=='approved' and not data.occupation_class: raise HTTPException(400,'请选择岗位职业类别')
    if data.status in {'supplement','rejected'} and not data.review_note.strip(): raise HTTPException(400,'补件或驳回时必须填写审核意见')
    if data.plan_id is not None and not session.get(InsurancePlan,data.plan_id): raise HTTPException(400,'投保方案不存在')
    if data.status=='approved': _assert_class_priceable(session,data.plan_id,data.occupation_class)
    if data.occupation_class: item.occupation_class=data.occupation_class
    item.plan_id=data.plan_id;item.status=data.status
    if videos:
        videos[0].status=data.status;videos[0].review_note=data.review_note
    session.commit();audit(session,user,'review','position',str(item.id),f'{data.status}:{item.occupation_class}');return serialize(item)

def _enterprise_position_plan_id(session: Session, enterprise_id: int, plan_id: Optional[int]) -> Optional[int]:
    """企业新增/编辑岗位时可以直接选定意向保司产品——职业类别仍然由保司审核
    时依据核保视频确定（企业端不改），但产品不再像过去那样被后端强行清空成
    None。校验用和 GET /plans 给企业端返回的产品列表同一份口径（见
    enterprise_selectable_plan_ids），企业不能凭空指定一个自己不可见的方案。"""
    if plan_id is None:
        return None
    if plan_id not in enterprise_selectable_plan_ids(session, enterprise_id):
        raise HTTPException(400, "请选择本企业可用的保险产品")
    return plan_id


@router.post("/positions")
def add_position(data: PositionIn, user: User = Depends(current_user), session: Session = Depends(db)):
    target_enterprise = user.enterprise_id if user.role == "enterprise" else data.enterprise_id
    if not target_enterprise or not session.get(Enterprise, target_enterprise): raise HTTPException(400,"请先绑定有效投保单位")
    employer=session.get(ActualEmployer,data.actual_employer_id) if data.actual_employer_id else None
    if not employer or employer.enterprise_id!=target_enterprise: raise HTTPException(400,"请选择本企业添加的有效实际工作单位")
    assert_employer_access(session,user,employer.id)
    if employer.status!='active': raise HTTPException(400,"该工作单位已暂停，不能新增岗位")
    plan_id = _enterprise_position_plan_id(session, target_enterprise, data.plan_id) if user.role == 'enterprise' else data.plan_id
    item=WorkPosition(enterprise_id=target_enterprise,actual_employer_id=employer.id,actual_employer=employer.name,name=data.name,occupation_class=PENDING_OCCUPATION_CLASS if user.role=='enterprise' else data.occupation_class,plan_id=plan_id,status='pending',created_by=user.id,enable_personal_pay=bool(data.enable_personal_pay),enable_employer_pay=bool(data.enable_employer_pay))
    session.add(item);session.commit();session.refresh(item);audit(session,user,"create","position",str(item.id));return serialize(item)

@router.patch("/positions/{item_id}")
def update_position(item_id:int,data:PositionIn,user:User=Depends(current_user),session:Session=Depends(db)):
    item=session.get(WorkPosition,item_id)
    if not item: raise HTTPException(404,"岗位不存在")
    _position_employer_access(session,user,item)
    # 已经有在保/待生效员工的岗位企业端不能再改，否则会被下面的逻辑静默清空职业类别、
    # 打回未定级状态，参保记录和保司对接都可能被打乱；如需变更须走平台后台。空岗位（哪怕已定类）
    # 允许继续调整，不属于"有参保员工"的锁定范围。
    if user.role=='enterprise' and _position_has_active_people(session,item.id): raise HTTPException(400,"该岗位已有参保员工，不能修改实际用工单位/岗位信息，如需变更请联系平台")
    employer=session.get(ActualEmployer,data.actual_employer_id) if data.actual_employer_id else None
    if not employer or employer.enterprise_id!=item.enterprise_id: raise HTTPException(400,"请选择本企业添加的有效实际工作单位")
    assert_employer_access(session,user,employer.id)
    item.actual_employer_id=employer.id;item.actual_employer=employer.name;item.name=data.name
    if data.enable_personal_pay is not None: item.enable_personal_pay=data.enable_personal_pay
    if data.enable_employer_pay is not None: item.enable_employer_pay=data.enable_employer_pay
    if user.role=='enterprise':
        # 职业类别始终由保司审核视频后确定，企业端不改；但意向产品是企业自己
        # 选的，审核通过前应该能一直改——不能像以前那样一律清空成 None，那样
        # 企业刚选完产品，随手改个岗位名称就把选择弄丢了。
        item.occupation_class=PENDING_OCCUPATION_CLASS;item.plan_id=_enterprise_position_plan_id(session,item.enterprise_id,data.plan_id);item.status='pending'
    else:
        # 平台/保司端在这里同时落职业类别与产品，等价于一次定类，走同一道闸门。
        if data.plan_id is not None: _assert_class_priceable(session,data.plan_id,data.occupation_class)
        item.occupation_class=data.occupation_class;item.plan_id=data.plan_id
    session.commit();audit(session,user,"update","position",str(item.id));return serialize(item)

@router.delete("/positions/{item_id}")
def delete_position(item_id:int,user:User=Depends(current_user),session:Session=Depends(db)):
    item=session.get(WorkPosition,item_id)
    if not item: raise HTTPException(404,"岗位不存在")
    _position_employer_access(session,user,item)
    if user.role=='enterprise' and _position_has_active_people(session,item.id): raise HTTPException(400,"该岗位已有参保员工，不能删除，如需变更请联系平台")
    if session.scalar(select(InsuredPerson.id).where(InsuredPerson.position_id==item_id).limit(1)): raise HTTPException(409,'该岗位已关联参保员工，不能删除')
    for video in session.scalars(select(PositionVideo).where(PositionVideo.position_id==item_id)):
        session.delete(video)
    session.delete(item);session.commit();audit(session,user,"delete","position",str(item_id));return {"ok":True}

def _enroll_link(item: WorkPosition, mode: str) -> str:
    token = make_enroll_token(item.id, mode, item.enroll_token_version)
    return f"{PUBLIC_BASE_URL}/enroll/{item.id}/{mode}/{token}"

def _qr_base64(url: str) -> str:
    img = qrcode.make(url)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()

@router.get("/positions/{item_id}/enroll-qr")
def position_enroll_qr(item_id:int,user:User=Depends(current_user),session:Session=Depends(db)):
    item=session.get(WorkPosition,item_id)
    if not item: raise HTTPException(404,"岗位不存在")
    _position_employer_access(session,user,item)
    result={}
    for mode,enabled in (("personal",item.enable_personal_pay),("employer",item.enable_employer_pay)):
        if not enabled: result[mode]={"enabled":False,"url":None,"qr_base64":None}; continue
        url=_enroll_link(item,mode)
        result[mode]={"enabled":True,"url":url,"qr_base64":_qr_base64(url)}
    return result

@router.post("/positions/{item_id}/enroll-qr/regenerate")
def regenerate_position_enroll_qr(item_id:int,user:User=Depends(current_user),session:Session=Depends(db)):
    # 老二维码贴出去可能收不回来了：不删数据，只把版本号加一，旧签名对不上就自动失效。
    item=session.get(WorkPosition,item_id)
    if not item: raise HTTPException(404,"岗位不存在")
    _position_employer_access(session,user,item)
    item.enroll_token_version+=1
    session.commit();audit(session,user,"regenerate","position_enroll_qr",str(item.id))
    return position_enroll_qr(item_id,user,session)
