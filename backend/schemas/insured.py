from typing import Optional

from pydantic import BaseModel, Field


# enroll=False：只收名单不参保（status='draft' 未参保），不过使用费门禁、不记参保
# 操作、不产生任何费用；之后用 POST /insured/batch-enroll 批量参保，门禁挪到那一步
# （2026-09-20 用户反馈：添加和参保分两步，参保时再判断费用，体验更好）。
#
# PersonIn 故意**没有** occupation_class：职业类别只有一个权威来源，就是岗位
# （position.occupation_class，由保司审核核保视频后确定）。5 条带岗位的建人路径
# 都会用岗位值覆盖请求值，所以这个字段在绝大多数请求里是个谎；唯一真正生效的
# 场景是「不带岗位建人」，而那恰恰是静默错价的洞。删掉以后无岗位建人拿到 model
# 默认的未定级值，参保时当场 409，而不是按最低档静默少收。
# 兼容性：PersonIn 没有 extra='forbid'，仍在发该字段的旧客户端不会 422，字段被忽略。
class PersonIn(BaseModel): enterprise_id: int; name: str; phone: str = ""; id_number: str = Field(min_length=6); occupation: str = ""; position_id: Optional[int] = None; effective_at: Optional[str] = None; terminated_at: Optional[str] = None; enroll: bool = True
class BatchEnrollIn(BaseModel): ids: list[int] = Field(min_length=1, max_length=1000)
class PersonUpdate(BaseModel): name: Optional[str] = None; phone: Optional[str] = None; id_number: Optional[str] = Field(default=None, min_length=6); position_id: Optional[int] = None; effective_at: Optional[str] = None; terminated_at: Optional[str] = None
class BulkPersonRow(BaseModel): name: str; id_number: str = Field(min_length=6); phone: str = ""
class BulkPersonIn(BaseModel): enterprise_id: int; position_id: int; rows: list[BulkPersonRow] = Field(min_length=1, max_length=1000)
class InsurerFlagIn(BaseModel): reason: str = ""
