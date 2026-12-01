from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..core.db import Base
from ..core.occupation import occupation_class_check


class InsurancePlan(Base):
    __tablename__ = "insurance_plans"
    id: Mapped[int] = mapped_column(primary_key=True)
    insurer: Mapped[str] = mapped_column(String(100))
    # 迁移时按 insurer 字符串精确匹配回填；insurer 字符串字段保留不删，作为
    # 展示层过渡（见 2026-07-24 保司工作台设计）。
    insurer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("insurers.id"), nullable=True)
    insurer_email: Mapped[str] = mapped_column(String(160), default="")
    name: Mapped[str] = mapped_column(String(160))
    coverage: Mapped[str] = mapped_column(Text, default="")
    # occupation_classes（复数）是保司条款里的承保区间，纯展示字段（如「1-4类」
    # 「指定岗位核保」）。它不是定价键，任何定价逻辑都不许读它——定价只认
    # PlanTier.occupation_class（单数，core/occupation.py 四档之一）。
    occupation_classes: Mapped[str] = mapped_column(String(100), default="1-4类")
    price: Mapped[float] = mapped_column(Float, default=0)
    commission_rate: Mapped[float] = mapped_column(Float, default=0)
    profit_amount: Mapped[float] = mapped_column(Float, default=0)
    payment_mode: Mapped[str] = mapped_column(String(30), default="企业直投")
    billing_mode: Mapped[str] = mapped_column(String(20), default="monthly")
    effective_mode: Mapped[str] = mapped_column(String(20), default="next_day")
    status: Mapped[str] = mapped_column(String(30), default="active")
    # 方案图片（保障彩页）：跟 Invoice/Policy 的 document_url/document_name 同一形状，
    # 存 storage key 不静态挂载，查看/下载一律走短时签名 URL。
    image_url: Mapped[str] = mapped_column(Text, default="")
    image_name: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))


class PlanTier(Base):
    __tablename__ = "plan_tiers"
    # 定价表不接受未定级：分档价里出现它，等于挂了一个永远查不中的价格。
    __table_args__ = (
        CheckConstraint(
            occupation_class_check("occupation_class", allow_pending=False),
            name="ck_plan_tiers_occupation_class",
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("insurance_plans.id"))
    # 单数：这一行就是定价键本身，取值必须是 OCCUPATION_CLASSES 的四档之一。
    occupation_class: Mapped[str] = mapped_column(String(30))
    price: Mapped[float] = mapped_column(Float, default=0)
    coverage: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(30), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))
