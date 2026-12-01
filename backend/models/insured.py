import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..core.business_time import business_default
from ..core.db import Base
from ..core.id_number import id_decrypt, id_encrypt, id_hash
from ..core.occupation import PENDING_OCCUPATION_CLASS, occupation_class_check

logger = logging.getLogger(__name__)
# review-p3 m1：解密失败只告警一次（按进程去重），避免批量导出刷屏。
_decrypt_failure_warned = False


class _IdNumberAccessor:
    """story-p3b：明文证件号不再有数据库列，本描述符是它唯一的读写入口。

    为什么是描述符而不是直接改 5 个写路径：既有写路径（管理端新增/修改、
    批量导入、报名审核、开放平台申报）里有两处是 `InsuredPerson(**payload)`
    把 Pydantic schema 整个展开，改签名会把「漏掉一处」变成一个静默的
    「证件号没存上」。保留 `person.id_number = x` 这个写法，让它当场算出
    hash + cipher 落到派生列——明文只在内存里停留这一瞬，不进任何列、
    不出现在 INSERT/UPDATE 语句里，拖库再也拿不到全号。

    类级访问（`InsuredPerson.id_number`）故意不抛 AttributeError：
    SQLAlchemy 的声明式构造器用 `hasattr(cls, k)` 校验关键字参数，抛了
    `InsuredPerson(id_number=...)` 会直接变成 TypeError。改为返回描述符
    本身，再让比较/匹配操作显式报错——因为它过去是 Column，
    `InsuredPerson.id_number == x` 是合法查询；若放任返回一个普通对象，
    同样的表达式会**静默**求值成 False，查询悄悄查不到任何人。
    静默查不到比报错危险得多，所以这里宁可炸。
    """

    _QUERY_HINT = (
        "InsuredPerson.id_number 已不是数据库列（story-p3b 删除了明文列）。"
        "按证件号查人请用 InsuredPerson.id_number_hash == id_hash(明文)；"
        "取明文请用实例方法 person.decrypted_id_number()。")

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        return obj.decrypted_id_number()

    def __set__(self, obj, value) -> None:
        plain = (value or "").strip()
        if not plain:
            obj.id_number_hash = ""
            obj.id_number_cipher = ""
            return
        obj.id_number_hash = id_hash(plain)
        obj.id_number_cipher = id_encrypt(plain)

    # 过去可用的查询写法一律改为显式报错，而不是静默 False。
    # 覆盖面与 tests/openapi_compliance_smoke.py 的明文等值静态扫描一致。
    def __eq__(self, other):
        raise TypeError(self._QUERY_HINT)

    def __ne__(self, other):
        raise TypeError(self._QUERY_HINT)

    def _unsupported(self, *args, **kwargs):
        raise TypeError(self._QUERY_HINT)

    like = ilike = in_ = startswith = contains = _unsupported
    # __eq__ 一旦自定义，Python 会把 __hash__ 置 None；显式还原，
    # 否则任何把描述符放进 set/dict 的内省代码（如测试里的列清点）会炸。
    __hash__ = object.__hash__


class InsuredPerson(Base):
    __tablename__ = "insured_people"
    # 同 work_positions：职业等级是定价键，库层守住取值（见 core/occupation.py）。
    __table_args__ = (
        CheckConstraint(
            occupation_class_check("occupation_class", allow_pending=True),
            name="ck_insured_people_occupation_class",
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    enterprise_id: Mapped[int] = mapped_column(ForeignKey("enterprises.id"))
    name: Mapped[str] = mapped_column(String(80))
    phone: Mapped[str] = mapped_column(String(30), default="")
    # story-p3b：明文列已 DROP。只剩两个派生列落库——hash 用于查重/等值检索，
    # cipher 用于展示/导出解密。明文走下面的 id_number 描述符，不落任何列。
    id_number = _IdNumberAccessor()
    id_number_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    id_number_cipher: Mapped[str] = mapped_column(Text, default="")
    occupation: Mapped[str] = mapped_column(String(80), default="")
    # 默认未定级，而不是某个具体档位：参保人的等级跟随岗位，岗位没批下来之前它就是未知的。
    # 旧默认值 `3类` 压根不在词表里，查不中任何分档价，会被静默按基准价收费——本次收口的根因。
    occupation_class: Mapped[str] = mapped_column(String(20), default=PENDING_OCCUPATION_CLASS)
    position_id: Mapped[Optional[int]] = mapped_column(ForeignKey("work_positions.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="pending")
    # 保司标注的异常原因（"参保/停保信息有问题"），空字符串表示当前没有标注。
    # 只能由 role='insurer' 通过 PATCH /insured/{id}/insurer-flag 写入/清空，
    # 企业端和平台端的参保状态本身不受影响——见 2026-07-24 设计文档"范围边界"。
    insurer_flag_reason: Mapped[str] = mapped_column(Text, default="")
    insurer_flagged_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    insurer_flagged_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    policy_id: Mapped[Optional[int]] = mapped_column(ForeignKey("policies.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=business_default)

    def decrypted_id_number(self) -> str:
        """展示/导出用明文：解密 cipher 列。无密文或解不开则返回空串。

        story-p3b：明文列已删除，这里**没有回退通道了**。因此密钥错配
        不再是「降级读明文」而是「数据读不出来」——日志级别相应从
        warning 提到 error（仍不含明文/密文本体，每进程只打一次，
        避免批量导出刷屏）。运维看到这条就必须立刻核对
        ID_ENCRYPTION_KEY，否则证件号对全系统等同丢失。
        """
        if not self.id_number_cipher:
            return ""
        try:
            return id_decrypt(self.id_number_cipher)
        except Exception:
            global _decrypt_failure_warned
            if not _decrypt_failure_warned:
                _decrypt_failure_warned = True
                logger.error(
                    "insured_person id=%s 身份证密文解密失败，且明文列已删除"
                    "（story-p3b），证件号无法读出——请立即核对 "
                    "ID_ENCRYPTION_KEY；本告警每进程只打一次",
                    self.id)
            return ""


# story-p3b：原先挂在 before_insert/before_update 上的 _sync_id_number_crypto
# 已删除。它的职责是「从明文列反推 hash+cipher」，而明文列已经不存在了；
# 现在 _IdNumberAccessor.__set__ 在赋值当场就把两个派生列写好，比 flush 期
# 的事件更早、更不容易被绕过（全部写入都走 ORM 实例，已静态核实无裸 INSERT）。


class Policy(Base):
    __tablename__ = "policies"
    id: Mapped[int] = mapped_column(primary_key=True)
    policy_no: Mapped[str] = mapped_column(String(80), unique=True)
    enterprise_id: Mapped[int] = mapped_column(ForeignKey("enterprises.id"))
    plan_id: Mapped[int] = mapped_column(ForeignKey("insurance_plans.id"))
    premium: Mapped[float] = mapped_column(Float, default=0)
    status: Mapped[str] = mapped_column(String(30), default="active")
    start_date: Mapped[str] = mapped_column(String(20), default="")
    end_date: Mapped[str] = mapped_column(String(20), default="")
    # 保司出具的真实保单文件（PDF/图片），由平台端手工导入，与系统自动生成的
    # policy_no（内部编号）是两回事——见反馈条目 4「平台端要有保单导入功能」。
    document_url: Mapped[str] = mapped_column(Text, default="")
    document_name: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=business_default)


class PolicyMember(Base):
    # SYSTEM-DESIGN-V4.md v4.1 section 7.4 — carries the coverage-period
    # semantics that were originally going to be a separate CoveragePeriod
    # entity before that got merged into PolicyMember during the design
    # brainstorm. tenant_id and enrollment_request_id from the doc's full
    # shape are intentionally omitted: there's no Tenant table (LedgerEntry
    # made the same call) and no EnrollmentRequest table this round (that's
    # the full state-machine rewrite, deferred — see plan doc).
    __tablename__ = "policy_members"
    id: Mapped[int] = mapped_column(primary_key=True)
    policy_id: Mapped[int] = mapped_column(ForeignKey("policies.id"))
    person_id: Mapped[int] = mapped_column(ForeignKey("insured_people.id"), index=True)
    rate_snapshot_json: Mapped[str] = mapped_column(Text, default="")
    effective_at: Mapped[datetime] = mapped_column(DateTime, default=business_default)
    terminated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    endorsement_no: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=business_default)
