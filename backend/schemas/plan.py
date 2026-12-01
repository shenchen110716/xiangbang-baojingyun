from typing import Literal, Optional

from pydantic import BaseModel, Field

from ..core.occupation import OccupationClass


# PlanTierIn.occupation_class 是**定价键**：唯一参与算钱的职业类别字段，取值锁死在
# core.occupation.OCCUPATION_CLASSES。下面 PlanIn/PlanUpdate 的复数
# occupation_classes 是**展示字段**（自由文本区间标签，如「1-4类」），永不是定价键——
# 两者单复数只差一个字母但语义无关，不要互相赋值、不要拿它去查分档价。
class PlanTierIn(BaseModel): plan_id: int; occupation_class: OccupationClass; price: float = Field(ge=0); coverage: str = ""
class PlanIn(BaseModel): insurer: str; insurer_email: str = ""; name: str; coverage: str = ""; occupation_classes: str = "1-4类"; price: float = Field(ge=0); commission_rate: float = Field(default=0, ge=0, le=1); profit_amount: float = Field(default=0,ge=0); payment_mode: str = "企业直投"; billing_mode: Literal["monthly","daily"] = "monthly"; effective_mode: Literal["next_day","immediate"] = "next_day"
class PlanUpdate(BaseModel): insurer: Optional[str] = None; insurer_email: Optional[str] = None; name: Optional[str] = None; coverage: Optional[str] = None; occupation_classes: Optional[str] = None; price: Optional[float] = Field(default=None, ge=0); commission_rate: Optional[float] = Field(default=None, ge=0, le=1); profit_amount: Optional[float] = Field(default=None,ge=0); payment_mode: Optional[str] = None; billing_mode: Optional[Literal["monthly","daily"]] = None; effective_mode: Optional[Literal["next_day","immediate"]] = None
