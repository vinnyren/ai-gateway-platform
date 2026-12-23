"""门户库 ORM 模型。术语见仓库根目录 CONTEXT.md。

P1：内控侧主体（部门、员工、项目、令牌）、审计、角色绑定与审批。
P2：价目表；客户组织、成员，令牌归属扩展为「部门＋员工」或「客户组织＋成员」；账本；套餐。
P3：渠道（合规等级、凭证密文、投影状态）；部门的内部实验权限。
白牌：客户组织联系手机、短信发件箱（兼发送记录）、手机验证码、短信限额计数与黑名单。
后台：员工账号、自定义角色（功能点、成员、数据范围）、部门上级（ADR-0022）。
"""

import enum
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from gw_domain.catalog import ComplianceLevel, ModelKind, Provider
from gw_domain.identity import SubjectType
from gw_sms import mask_phone


class Base(DeclarativeBase):
    pass


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class Timestamped:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DepartmentStatus(enum.StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class BudgetPeriod(enum.StrEnum):
    """取值即 LiteLLM budget_duration 的写法。"""

    DAILY = "1d"
    WEEKLY = "1w"
    MONTHLY = "1mo"


class Department(Timestamped, Base):
    __tablename__ = "department"
    __table_args__ = (
        CheckConstraint(
            "(budget_micros IS NULL) = (budget_period IS NULL)", name="budget_complete"
        ),
        CheckConstraint("budget_micros IS NULL OR budget_micros > 0", name="budget_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    issue_policy: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    # 上级部门（树形，ADR-0022 数据范围「本部门及下属」）；不允许成环，由接口校验
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("department.id"), index=True, default=None
    )
    status: Mapped[DepartmentStatus] = mapped_column(
        Enum(DepartmentStatus, name="department_status"), default=DepartmentStatus.ACTIVE
    )
    # LiteLLM team 投影的 id；由投影器确定性生成（dept-<uuid>），见 projection.py
    litellm_team_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    # 预算：周期内成本上限（微元）。两者同时为空表示不设预算；只能经审批修改
    budget_micros: Mapped[int | None] = mapped_column(BigInteger)
    budget_period: Mapped[BudgetPeriod | None] = mapped_column(
        Enum(BudgetPeriod, name="budget_period", values_callable=lambda e: [m.value for m in e])
    )
    # 调用内容留存（方案 5.13）：默认开启，只能经审批修改；投影为 team metadata.retain_content
    content_sample_percent: Mapped[int] = mapped_column(Integer, server_default="100", default=100)
    retain_content: Mapped[bool] = mapped_column(Boolean, server_default=true(), default=True)
    # 门户第二层配额（方案 5.4）：日对账发现周期花费超出预算时停用 team，下一周期或预算调高后恢复。
    # 只记录由对账任务发起的停用，恢复时不会解封人工封禁的 team
    budget_suspended: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    # 内部实验权限（ADR-0018）：开通后 team 白名单加 internal-experiment 组，可调用 exp/ 模型
    experiment_access: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)


class EmployeeStatus(enum.StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class Employee(Timestamped, Base):
    __tablename__ = "employee"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    department_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("department.id"), index=True)
    idp_subject: Mapped[str] = mapped_column(String(255), unique=True)
    display_name: Mapped[str] = mapped_column(String(100))
    status: Mapped[EmployeeStatus] = mapped_column(
        Enum(EmployeeStatus, name="employee_status"), default=EmployeeStatus.ACTIVE
    )

    directory_source: Mapped[str | None] = mapped_column(String(16))
    directory_version: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))


class Project(Timestamped, Base):
    """部门之下的成本归集标签，不持有预算。"""

    __tablename__ = "project"
    __table_args__ = (UniqueConstraint("department_id", "name"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    department_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("department.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))


class ProjectApplication(Base):
    __tablename__ = "project_application"
    __table_args__ = (UniqueConstraint("project_id", "name"), UniqueConstraint("project_id", "id"))
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("project.id"))
    name: Mapped[str] = mapped_column(String(100))


class CustomerOrgStatus(enum.StrEnum):
    PENDING = "pending"  # 已注册，尚未开户（实名未通过或开户开关关闭）
    ACTIVE = "active"
    FROZEN = "frozen"  # 内容违规冻结，解冻须审批（方案 5.12）
    OVERDUE_SUSPENDED = "overdue_suspended"  # 月结逾期（方案 5.9）
    CLOSED = "closed"


class BillingMode(enum.StrEnum):
    PREPAID = "prepaid"
    POSTPAID = "postpaid"


class KycStatus(enum.StrEnum):
    NONE = "none"
    PENDING = "pending"
    VERIFIED = "verified"
    REJECTED = "rejected"


class ProductAccess:
    """NULL 继承，空数组停用全部产品。版本用于防止并发覆盖。"""

    product_models: Mapped[list[str] | None] = mapped_column(ARRAY(String(200)))
    product_version: Mapped[int] = mapped_column(default=0, server_default="0")


class CustomerOrg(ProductAccess, Timestamped, Base):
    """客户组织（方案 5.1）：外部付费方。个人开发者是只有一名成员的客户组织。"""

    __tablename__ = "customer_org"
    __table_args__ = (
        CheckConstraint("credit_limit_micros >= 0", name="credit_limit_non_negative"),
        CheckConstraint("payment_terms_days BETWEEN 0 AND 180", name="payment_terms_valid"),
        CheckConstraint(
            "low_balance_threshold_micros IS NULL OR low_balance_threshold_micros >= 0",
            name="low_balance_threshold_non_negative",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(100))
    status: Mapped[CustomerOrgStatus] = mapped_column(
        Enum(
            CustomerOrgStatus,
            name="customer_org_status",
            values_callable=lambda e: [m.value for m in e],
        ),
        default=CustomerOrgStatus.PENDING,
    )
    billing_mode: Mapped[BillingMode] = mapped_column(
        Enum(BillingMode, name="billing_mode", values_callable=lambda e: [m.value for m in e]),
        default=BillingMode.PREPAID,
    )
    attribution_alias: Mapped[str | None] = mapped_column(String(100), unique=True)
    content_sample_percent: Mapped[int] = mapped_column(Integer, server_default="100", default=100)
    sample_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    local_traces_only: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    require_attribution: Mapped[bool] = mapped_column(Boolean, server_default=false())
    # 价格等级名，须存在于当前价目表的 tiers 中；投影为 team metadata.price_tier
    price_tier: Mapped[str] = mapped_column(String(50), default="standard")
    # 授信额度：余额可透支到的下限（微元）；预付费为 0，只能经审批修改（方案 5.9）
    credit_limit_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    # 月结账单出账后多少天内付款；逾期停用时把授信额度记在 suspended_credit_limit_micros，核销后恢复
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=15, server_default="15")
    suspended_credit_limit_micros: Mapped[int | None] = mapped_column(BigInteger)
    # 最近一次解除冻结的时间：之前的内容安全命中不再计入自动冻结
    moderation_cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kyc_status: Mapped[KycStatus] = mapped_column(
        Enum(KycStatus, name="kyc_status", values_callable=lambda e: [m.value for m in e]),
        default=KycStatus.NONE,
    )
    # LiteLLM team 投影：org-<uuid>，开户时建立
    litellm_team_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 联系手机（短信验证码验证后写入）：出账、逾期停用、违规冻结等通知发到这里
    contact_phone: Mapped[str | None] = mapped_column(String(20))
    contact_phone_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 余额提醒阈值（组织管理员自设）：空用平台默认，0 不提醒。只对没有授信的组织生效
    low_balance_threshold_micros: Mapped[int | None] = mapped_column(BigInteger)
    # 已发出的余额不足、授信将用尽提醒；回到阈值以上时清空，下次跌破再提醒（notify-alerts）
    low_balance_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    credit_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def contact_phone_masked(self) -> str | None:
        return mask_phone(self.contact_phone) if self.contact_phone else None


class CustomerTeam(ProductAccess, Base):
    """门户可选团队。LiteLLM 的顶层 Team 仍对应客户组织。"""

    __tablename__ = "customer_team"
    __table_args__ = (
        UniqueConstraint("customer_org_id", "code"),
        UniqueConstraint("customer_org_id", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"))
    code: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(100))

    quality_feed: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    incident_feed: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    routes_since: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class CustomerBudgetVersion(Base):
    """按组织、团队、成员或计费标签设置预算。只追加版本，期中重置保留旧账单边界。"""

    __tablename__ = "customer_budget_version"

    customer_org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customer_org.id"), primary_key=True
    )
    subject_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tag: Mapped[str | None] = mapped_column(String(64))
    is_team: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    version: Mapped[int] = mapped_column(primary_key=True)
    period: Mapped[str] = mapped_column(String(10))
    cap_micros: Mapped[int | None] = mapped_column(BigInteger)
    cap_centipoints: Mapped[int | None] = mapped_column(BigInteger)
    rpm: Mapped[int | None]
    tpm: Mapped[int | None]
    webhook: Mapped[bool]
    reset_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    operation_id: Mapped[uuid.UUID] = mapped_column(unique=True)


class MemberRole(enum.StrEnum):
    ORG_ADMIN = "org_admin"
    ORG_MEMBER = "org_member"


class MemberStatus(enum.StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class Member(ProductAccess, Timestamped, Base):
    """客户组织的成员，身份来自 customer realm。一个 customer realm 账号只属于一个客户组织。"""

    __tablename__ = "member"
    __table_args__ = (
        UniqueConstraint("customer_org_id", "attribution_alias"),
        ForeignKeyConstraint(
            ["customer_org_id", "customer_team_id"],
            ["customer_team.customer_org_id", "customer_team.id"],
        ),
    )
    attribution_alias: Mapped[str | None] = mapped_column(String(100))
    customer_team_id: Mapped[uuid.UUID | None]
    joined_team_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"), index=True)
    idp_subject: Mapped[str] = mapped_column(String(255), unique=True)
    display_name: Mapped[str] = mapped_column(String(100))
    role: Mapped[MemberRole] = mapped_column(
        Enum(MemberRole, name="member_role", values_callable=lambda e: [m.value for m in e]),
        default=MemberRole.ORG_MEMBER,
    )
    status: Mapped[MemberStatus] = mapped_column(
        Enum(MemberStatus, name="member_status", values_callable=lambda e: [m.value for m in e]),
        default=MemberStatus.ACTIVE,
    )
    # customer realm 已验证的邮箱，登录时（GET /me）从令牌同步；组织管理员的邮箱收通知邮件
    email: Mapped[str | None] = mapped_column(String(320))
    # 站内信已读水位：此刻之前的通知对该成员算已读
    notifications_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PlatformFlag(Base):
    """平台级开关。customer_onboarding：客户组织开户开关，由合规角色持有（方案 13.2）。"""

    __tablename__ = "platform_flag"

    name: Mapped[str] = mapped_column(String(50), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_by: Mapped[str] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ComplianceSignoff(Base):
    """合规确认单的一项签字（方案 13.2）。没有行表示未签；撤销即删除，历史在审计里。

    确认项清单在 portal_api.compliance 里写死；全部签字后合规才能打开开户开关。
    """

    __tablename__ = "compliance_signoff"
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    item: Mapped[str] = mapped_column(String(50), primary_key=True)
    # 证照编号、备案号、协议版本或合同编号
    reference: Mapped[str] = mapped_column(String(200))
    # 数值型确认项（留存期限，月）
    value: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str] = mapped_column(Text, default="", server_default="")
    signed_by: Mapped[str] = mapped_column(String(255))
    signed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class KycSubmissionStatus(enum.StrEnum):
    PENDING = "pending"  # 核验接口不可用或未接入，等合规人工审核
    VERIFIED = "verified"
    REJECTED = "rejected"


class KycSubmission(Base):
    """一次实名提交（方案 5.10、7.1）。证件号只存脱敏、HMAC 摘要与主密钥加密的密文。

    同一证件只能为一个客户组织实名（摘要在已通过的提交里唯一）：防止一人多开组织套取赠送余额。
    """

    __tablename__ = "kyc_submission"
    __table_args__ = (
        Index(
            "uq_kyc_submission_verified_digest",
            "id_digest",
            unique=True,
            postgresql_where=text("status = 'verified'"),
        ),
        Index(
            "uq_kyc_submission_org_pending",
            "customer_org_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_kyc_submission_org_created", "customer_org_id", "created_at"),
        Index("ix_kyc_submission_status_created", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"))
    subject_type: Mapped[SubjectType] = mapped_column(
        Enum(
            SubjectType,
            name="kyc_subject_type",
            values_callable=lambda e: [m.value for m in e],
        )
    )
    # 个人姓名或企业名称；企业另填法定代表人姓名
    subject_name: Mapped[str] = mapped_column(String(100))
    legal_rep_name: Mapped[str | None] = mapped_column(String(50))
    id_masked: Mapped[str] = mapped_column(String(32))
    id_digest: Mapped[str] = mapped_column(String(64))
    id_kek: Mapped[str] = mapped_column(String(32))
    id_sealed: Mapped[bytes] = mapped_column(LargeBinary)
    status: Mapped[KycSubmissionStatus] = mapped_column(
        Enum(
            KycSubmissionStatus,
            name="kyc_submission_status",
            values_callable=lambda e: [m.value for m in e],
        )
    )
    provider: Mapped[str] = mapped_column(String(32))
    provider_ref: Mapped[str] = mapped_column(String(100), default="", server_default="")
    reason: Mapped[str] = mapped_column(String(200), default="", server_default="")
    submitted_by: Mapped[str] = mapped_column(String(255))
    decided_by: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TokenStatus(enum.StrEnum):
    PENDING = "pending"  # 已落库，尚未投影到 LiteLLM
    ACTIVE = "active"
    REVOKED = "revoked"
    FAILED = "failed"  # 投影失败，由对账任务处理


class ApiToken(Timestamped, Base):
    """令牌。只保存 LiteLLM 的 key 哈希，从不保存明文。

    归属二选一：部门＋员工或项目服务账号，或客户组织＋成员（不挂项目），由数据库约束保证。
    """

    __tablename__ = "api_token"
    __table_args__ = (
        CheckConstraint(
            "(department_id IS NOT NULL AND (employee_id IS NOT NULL OR project_id IS NOT NULL)"
            " AND customer_org_id IS NULL AND member_id IS NULL)"
            " OR (department_id IS NULL AND employee_id IS NULL AND project_id IS NULL"
            " AND customer_org_id IS NOT NULL AND member_id IS NOT NULL)",
            name="api_token_one_owner",
        ),
        *(
            CheckConstraint(f"{c} > 0", name=f"api_token_{c}_positive")
            for c in ("limit_daily_micros", "limit_monthly_micros", "limit_total_micros")
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    department_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("department.id"), index=True)
    employee_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("employee.id"), index=True)
    customer_org_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("customer_org.id"), index=True
    )
    member_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("member.id"), index=True)
    project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("project.id"))
    application_id: Mapped[uuid.UUID | None] = mapped_column()
    alias: Mapped[str] = mapped_column(String(100))
    models: Mapped[list[str]] = mapped_column(ARRAY(String(200)), default=list)
    # 来源 IP 白名单（方案 5.17，规范化后的网段，见 gw_domain.network）；空表示不限来源。
    # 投影到 key metadata.allowed_cidrs，由网关插件在 pre-call 最先校验
    allowed_cidrs: Mapped[list[str]] = mapped_column(
        ARRAY(String(50)), server_default="{}", default=list
    )
    status: Mapped[TokenStatus] = mapped_column(
        Enum(TokenStatus, name="token_status"), default=TokenStatus.PENDING
    )
    previous_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("api_token.id"), index=True)
    portal_policy: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    litellm_key_hash: Mapped[str | None] = mapped_column(String(128), unique=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 有效期（方案 6）：随 key 下发到 LiteLLM，到期由网关拒绝；为空表示长期有效
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 令牌限额（方案 5.7，仅客户令牌）：日、月、累计消费上限，微元，空为不限
    limit_daily_micros: Mapped[int | None] = mapped_column(BigInteger)
    limit_monthly_micros: Mapped[int | None] = mapped_column(BigInteger)
    limit_total_micros: Mapped[int | None] = mapped_column(BigInteger)
    # 已清理的 usage_record 中本令牌的消费（方案 11.3），累计限额计数要加回
    pruned_spend_micros: Mapped[int] = mapped_column(BigInteger, server_default="0", default=0)

    @property
    def environment(self) -> str | None:
        return (self.portal_policy or {}).get("environment")

    @property
    def group_name(self) -> str | None:
        return (self.portal_policy or {}).get("group_name")

    @property
    def temporary(self) -> bool:
        return (self.portal_policy or {}).get("temporary") == "true"


class RoleBinding(Timestamped, Base):
    """部门域内的角色授予（部门管理员）。平台级角色来自 IdP 令牌。"""

    __tablename__ = "role_binding"
    __table_args__ = (UniqueConstraint("employee_id", "department_id", "role"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    employee_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("employee.id"), index=True)
    department_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("department.id"), index=True)
    role: Mapped[str] = mapped_column(String(50))


class ApprovalStatus(enum.StrEnum):
    PENDING = "pending"
    APPROVED = "approved"  # 已批准、门户侧已生效，网关侧尚未确认生效
    APPLIED = "applied"  # 网关侧也已生效
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class Approval(Base):
    """maker-checker 审批单（方案 5.10）。发起人与复核人必须不同，由数据库约束兜底。"""

    __tablename__ = "approval"
    reviewers: Mapped[int] = mapped_column(Integer, server_default="1")
    review_hours: Mapped[int] = mapped_column(Integer, server_default="48")
    first_checker: Mapped[str | None] = mapped_column(String(255))
    first_note: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        CheckConstraint("checker IS NULL OR checker <> maker", name="maker_is_not_checker"),
        # 同一对象同一类型同时只能有一张待审单
        Index(
            "uq_approval_one_pending",
            "type",
            "target_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    type: Mapped[str] = mapped_column(String(50))
    target_type: Mapped[str] = mapped_column(String(50))
    target_id: Mapped[str] = mapped_column(String(100))
    # 权限域：部门管理员只能看到本部门的审批单；平台级审批（如价目表）为空
    department_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("department.id"), index=True)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB)
    # 发起时目标的状态快照，复核人据此看清「从什么改成什么」
    current: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[ApprovalStatus] = mapped_column(
        Enum(
            ApprovalStatus, name="approval_status", values_callable=lambda e: [m.value for m in e]
        ),
        default=ApprovalStatus.PENDING,
    )
    maker: Mapped[str] = mapped_column(String(255))
    checker: Mapped[str | None] = mapped_column(String(255))
    decision_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditLog(Base):
    """append-only 审计表，行间以 SHA-256 哈希链连接（方案 5.11）。"""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor: Mapped[str] = mapped_column(String(255))
    realm: Mapped[str] = mapped_column(String(50))
    action: Mapped[str] = mapped_column(String(100))
    resource_type: Mapped[str] = mapped_column(String(50))
    resource_id: Mapped[str] = mapped_column(String(100))
    before: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    request_id: Mapped[str | None] = mapped_column(String(100))
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)
    note: Mapped[str | None] = mapped_column(Text)


class PriceBookVersion(Base):
    """已发布的价目表版本（方案 5.6）。只能经审批发布，发布即不可变（数据库触发器兜底）。

    content 的格式与校验见 gw_domain.price_book；每笔结算引用一个版本号即可复算。
    """

    __tablename__ = "price_book"
    __table_args__ = (
        CheckConstraint("version > 0", name="price_book_version_positive"),
        CheckConstraint("checker <> maker", name="price_book_maker_is_not_checker"),
    )

    version: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    content: Mapped[dict[str, object]] = mapped_column(JSONB)
    approval_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("approval.id"), unique=True)
    maker: Mapped[str] = mapped_column(String(255))
    checker: Mapped[str] = mapped_column(String(255))
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LedgerTxnKind(enum.StrEnum):
    TOP_UP = "top_up"  # 真实付款入账（P2-6）
    GIFT = "gift"  # 发放赠送余额（P2-6）
    CONSUMPTION = "consumption"  # 调用结算（P2-4）
    ADJUSTMENT = "adjustment"  # 手工调账，经审批
    PLAN_PURCHASE = "plan_purchase"  # 购买套餐（P2-5），不可退
    REFUND = "refund"  # 退款的冻结、驳回释放与退回（P2-6）
    STATEMENT_SETTLE = "statement_settle"  # 核销月结账单（P2-7）


class LedgerAccount(Base):
    """账本科目（方案 5.8）。客户组织科目每个组织一行，平台科目 customer_org_id 为空。

    balance_micros 是分录合计的缓存（借方为正），只由分录插入触发器更新；
    reconcile-ledger 定期核对它与分录合计。
    """

    __tablename__ = "ledger_account"
    __table_args__ = (
        UniqueConstraint(
            "code",
            "customer_org_id",
            name="ledger_account_code_org",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "(code IN ('org_paid', 'org_gifted', 'org_receivable', 'org_refunding'))"
            " = (customer_org_id IS NOT NULL)",
            name="ledger_account_org_scope",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    code: Mapped[str] = mapped_column(String(40))
    customer_org_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("customer_org.id"))
    balance_micros: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))


class LedgerTxn(Base):
    """一笔借贷平衡的交易。只增不改（触发器兜底），分录合计为零在提交时由约束触发器校验。

    idempotency_key 唯一：同一业务事件（一次调用、一张支付单、一张审批单）只入账一次。
    """

    __tablename__ = "ledger_txn"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    kind: Mapped[LedgerTxnKind] = mapped_column(
        Enum(LedgerTxnKind, name="ledger_txn_kind", values_callable=lambda e: [m.value for m in e])
    )
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True)
    customer_org_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("customer_org.id"), index=True
    )
    approval_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("approval.id"))
    actor: Mapped[str] = mapped_column(String(255))
    memo: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LedgerEntry(Base):
    """分录：借方为正、贷方为负（微元）。只增不改。"""

    __tablename__ = "ledger_entry"
    __table_args__ = (CheckConstraint("amount_micros <> 0", name="ledger_entry_nonzero"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    txn_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ledger_txn.id"), index=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("ledger_account.id"), index=True)
    amount_micros: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class UsageRecord(Base):
    """客户组织调用的结算记录（方案 5.5、6），由 portal_worker 写入。

    settle_key 是结算幂等键（usage:<预扣 id>），与账本交易的幂等键相同；bill_micros 按
    price_version 的价目表与 price_tier 复算，unpriced 表示结算时模型未上架（不计费、告警）。
    近 90 天明细在 PG，历史在 ClickHouse usage_event（清理见 retention.py）。
    """

    __tablename__ = "usage_record"
    __table_args__ = (
        CheckConstraint("bill_micros >= 0", name="usage_record_bill_non_negative"),
        Index("ix_usage_record_org_occurred", "customer_org_id", "occurred_at"),
        Index("ix_usage_record_plan_bucket", "plan_bucket_id", "plan_field"),
        Index("ix_usage_record_token_day", "token_id", "spend_day"),
        Index("ix_usage_record_occurred", "occurred_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    settle_key: Mapped[str] = mapped_column(String(200), unique=True)
    call_id: Mapped[str] = mapped_column(String(200))
    hold_id: Mapped[str | None] = mapped_column(String(64))
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"))
    token_id: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(200))
    channel_id: Mapped[str] = mapped_column(String(200))
    usage: Mapped[dict[str, int]] = mapped_column(JSONB)
    usage_source: Mapped[str] = mapped_column(String(20))
    succeeded: Mapped[bool] = mapped_column(Boolean)
    price_version: Mapped[int | None] = mapped_column()
    price_tier: Mapped[str] = mapped_column(String(50))
    unpriced: Mapped[bool] = mapped_column(Boolean, server_default=false())
    bill_micros: Mapped[int] = mapped_column(BigInteger)
    cost_micros: Mapped[int | None] = mapped_column(BigInteger)
    response_cost_micros: Mapped[int | None] = mapped_column(BigInteger)
    ledger_txn_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ledger_txn.id"))
    # 套餐覆盖的调用：bill_micros 为 0，用量记在额度桶的窗口字段上
    plan_bucket_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("entitlement_bucket.id"))
    plan_field: Mapped[str | None] = mapped_column(String(20))
    plan_units: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    budget_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    budget_team_id: Mapped[uuid.UUID | None]
    billing_tags: Mapped[list[str]] = mapped_column(
        ARRAY(String), default=list, server_default="{}"
    )
    point_quote: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    spend_day: Mapped[date | None] = mapped_column(Date)  # 令牌限额计数所属的自然日（北京时间）
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Plan(Base):
    """套餐定义（方案 5.7）：经审批发布，发布后内容不可改，只能下架；下架不影响已购订阅。"""

    __tablename__ = "plan"
    __table_args__ = (
        CheckConstraint("price_micros >= 0", name="plan_price_non_negative"),
        CheckConstraint("duration_days > 0", name="plan_duration_positive"),
        CheckConstraint("status IN ('active', 'retired')", name="plan_status_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    price_micros: Mapped[int] = mapped_column(BigInteger)
    duration_days: Mapped[int] = mapped_column()
    buckets: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), server_default="active")
    approval_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("approval.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PlanSubscription(Base):
    """客户组织购买的一份套餐：有效期 [starts_at, expires_at)，额度桶复制自购买时的套餐定义。"""

    __tablename__ = "plan_subscription"
    __table_args__ = (
        CheckConstraint("expires_at > starts_at", name="plan_subscription_period_valid"),
        Index("ix_plan_subscription_org_expires", "customer_org_id", "expires_at"),
        UniqueConstraint("customer_org_id", "purchase_key", name="plan_subscription_org_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"))
    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plan.id"))
    purchase_key: Mapped[str | None] = mapped_column(String(128))
    price_micros: Mapped[int] = mapped_column(BigInteger)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ledger_txn_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ledger_txn.id"))
    created_by: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # 到期提醒已发（notify-alerts），每份订阅只提醒一次
    expiry_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EntitlementBucket(Base):
    """订阅里的一个额度桶。"""

    __tablename__ = "entitlement_bucket"
    __table_args__ = (
        CheckConstraint("limit_value > 0", name="entitlement_bucket_limit_positive"),
        UniqueConstraint("subscription_id", "position"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    subscription_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plan_subscription.id"))
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"))
    position: Mapped[int] = mapped_column()
    models: Mapped[list[str]] = mapped_column(ARRAY(String(200)))
    unit: Mapped[str] = mapped_column(String(20))
    limit_value: Mapped[int] = mapped_column(BigInteger)
    window: Mapped[str] = mapped_column(String(20))


class PendingVoucher(Base):
    """上传前独立登记，支付单提交时原子移除；异常中断则由 poll-payments 清理。"""

    __tablename__ = "pending_voucher"

    key: Mapped[str] = mapped_column(String(300), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )


class PaymentOrder(Base):
    """支付单（方案 5.8、7.3）：线上支付与对公转账共用，状态单向前进（gw_domain.payments）。

    out_trade_no 唯一保证同一笔钱只入账一次；ledger_txn_id 与 credited 状态互为充要（数据库约束）。
    """

    __tablename__ = "payment_order"
    __table_args__ = (
        CheckConstraint(
            "amount_micros > 0 AND amount_micros % 10000 = 0", name="payment_order_amount_valid"
        ),
        CheckConstraint(
            "channel IN ('alipay', 'wechat', 'bank_transfer', 'sandbox')",
            name="payment_order_channel_valid",
        ),
        CheckConstraint(
            "status IN ('created', 'submitted', 'paid', 'credited', 'suspended', 'closed',"
            " 'rejected')",
            name="payment_order_status_valid",
        ),
        CheckConstraint(
            "refunded_micros >= 0 AND refunded_micros <= "
            "COALESCE(paid_amount_micros, amount_micros)",
            name="payment_order_refund_bounded",
        ),
        CheckConstraint(
            "(status = 'credited') = (ledger_txn_id IS NOT NULL)",
            name="payment_order_credited_has_txn",
        ),
        UniqueConstraint("channel", "provider_trade_no", name="payment_order_provider_trade"),
        Index("ix_payment_order_status_created", "status", "created_at"),
        Index("ix_payment_order_org_created", "customer_org_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    out_trade_no: Mapped[str] = mapped_column(String(64), unique=True)
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"))
    channel: Mapped[str] = mapped_column(String(20))
    amount_micros: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20))
    provider_trade_no: Mapped[str | None] = mapped_column(String(128))
    paid_amount_micros: Mapped[int | None] = mapped_column(BigInteger)
    refunded_micros: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    voucher_key: Mapped[str | None] = mapped_column(String(300))
    payer_note: Mapped[str | None] = mapped_column(Text)
    ledger_txn_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ledger_txn.id"), unique=True
    )
    approval_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("approval.id"))
    created_by: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    credited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_queried_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RedeemBatch(Base):
    """兑换码批次：资金性质（paid 售卖 → 实付余额；gifted 活动 → 赠送余额）、面额、数量、有效期。

    码在首次（也是唯一一次）导出时生成，库里只存哈希。
    """

    __tablename__ = "redeem_batch"
    __table_args__ = (
        CheckConstraint("fund_nature IN ('paid', 'gifted')", name="redeem_batch_nature_valid"),
        CheckConstraint("face_value_micros > 0", name="redeem_batch_face_positive"),
        CheckConstraint("quantity BETWEEN 1 AND 10000", name="redeem_batch_quantity_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    fund_nature: Mapped[str] = mapped_column(String(10))
    face_value_micros: Mapped[int] = mapped_column(BigInteger)
    quantity: Mapped[int] = mapped_column()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    memo: Mapped[str] = mapped_column(String(500))
    approval_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("approval.id"))
    exported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exported_by: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RedeemCode(Base):
    __tablename__ = "redeem_code"
    __table_args__ = (
        CheckConstraint(
            "(used_at IS NULL) = (used_by_org IS NULL)"
            " AND (used_at IS NULL) = (ledger_txn_id IS NULL)",
            name="redeem_code_use_consistent",
        ),
        Index("ix_redeem_code_batch", "batch_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    batch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("redeem_batch.id"))
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    used_by_org: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("customer_org.id"))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ledger_txn_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ledger_txn.id"))


class RefundOrder(Base):
    """退款单（方案 5.8）：申请时即从实付余额冻结（org_refunding），批准后退回、驳回则释放。"""

    __tablename__ = "refund_order"
    __table_args__ = (
        CheckConstraint(
            "amount_micros > 0 AND amount_micros % 10000 = 0", name="refund_order_amount_valid"
        ),
        CheckConstraint("route IN ('original', 'bank_transfer')", name="refund_order_route_valid"),
        CheckConstraint(
            "(route = 'original') = (payment_order_id IS NOT NULL)",
            name="refund_order_original_has_order",
        ),
        CheckConstraint(
            "status IN ('requested', 'approved', 'refunded', 'rejected')",
            name="refund_order_status_valid",
        ),
        Index("ix_refund_order_status", "status", "created_at"),
        Index("ix_refund_order_completed", "completed_at"),
        Index("ix_refund_order_retry", "status", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"))
    amount_micros: Mapped[int] = mapped_column(BigInteger)
    route: Mapped[str] = mapped_column(String(20))
    payment_order_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("payment_order.id"))
    bank_account: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20))
    requested_by: Mapped[str] = mapped_column(String(200))
    freeze_txn_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ledger_txn.id"))
    settle_txn_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ledger_txn.id"))
    approval_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("approval.id"))
    provider_refund_no: Mapped[str | None] = mapped_column(String(128))
    last_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PlatformSetting(Base):
    """平台级可调参数（整数），如逾期宽限天数；修改入审计。"""

    __tablename__ = "platform_setting"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[int] = mapped_column(BigInteger)
    updated_by: Mapped[str] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class MonthlyStatement(Base):
    """月结账单（方案 5.9、7.4）。金额按累计应收推出，见 gw_domain.statements。"""

    __tablename__ = "monthly_statement"
    __table_args__ = (
        CheckConstraint(
            "amount_due_micros >= 0 AND amount_due_micros % 10000 = 0",
            name="monthly_statement_due_valid",
        ),
        CheckConstraint(
            "paid_micros >= 0 AND paid_micros <= amount_due_micros",
            name="monthly_statement_paid_bounded",
        ),
        CheckConstraint("status IN ('issued', 'settled')", name="monthly_statement_status_valid"),
        CheckConstraint(
            "(status = 'settled') = (paid_micros = amount_due_micros)",
            name="monthly_statement_settled_when_paid",
        ),
        UniqueConstraint("customer_org_id", "period", name="monthly_statement_org_period"),
        Index("ix_monthly_statement_status_due", "status", "due_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"))
    period: Mapped[str] = mapped_column(String(7))
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    charges_micros: Mapped[int] = mapped_column(BigInteger)  # 本期新增应收
    cumulative_micros: Mapped[int] = mapped_column(BigInteger)  # 截至期末的累计应收
    total_micros: Mapped[int] = mapped_column(BigInteger)  # 累计应收 − 此前各期应付
    amount_due_micros: Mapped[int] = mapped_column(BigInteger)
    paid_micros: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    issue_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20))
    waived_until: Mapped[date | None] = mapped_column(Date)
    # 出账时按模型的调用汇总 [{model, calls, bill_micros}]；明细过了留存期也能导出
    usage_summary: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StatementPayment(Base):
    """一笔账单核销：对公转账到账，经财务复核冲减应收。"""

    __tablename__ = "statement_payment"
    __table_args__ = (
        CheckConstraint(
            "amount_micros > 0 AND amount_micros % 10000 = 0",
            name="statement_payment_amount_valid",
        ),
        Index("ix_statement_payment_statement", "statement_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    statement_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("monthly_statement.id"))
    amount_micros: Mapped[int] = mapped_column(BigInteger)
    bank_reference: Mapped[str] = mapped_column(String(128), unique=True)
    ledger_txn_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ledger_txn.id"), unique=True)
    approval_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("approval.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ModerationEvent(Base):
    """内容安全命中（方案 5.12）：网关发出、worker 落库，不含正文。门户据此计数与自动冻结。"""

    __tablename__ = "moderation_event"
    __table_args__ = (
        CheckConstraint("stage IN ('input', 'output')", name="moderation_event_stage_valid"),
        Index("ix_moderation_event_org_occurred", "customer_org_id", "occurred_at"),
        Index("ix_moderation_event_occurred", "occurred_at"),
    )

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    call_id: Mapped[str] = mapped_column(String(128))
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"))
    token_id: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(200))
    stage: Mapped[str] = mapped_column(String(10))
    labels: Mapped[list[str]] = mapped_column(ARRAY(String(64)))
    provider: Mapped[str] = mapped_column(String(32))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ModerationTerm(Base):
    """运营维护的内容安全关键词（补充厂商审核）；worker 同步到 Valkey 供网关读取。"""

    __tablename__ = "moderation_term"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    term: Mapped[str] = mapped_column(String(200), unique=True)
    label: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


MODEL_CAPABILITIES = ("chat", "vision", "tools", "reasoning", "json", "embedding", "audio")


class ModelListing(Base):
    """模型广场的展示信息（运营维护）。价格不在这里：广场的价格一律取当前价目表（方案 5.6）。

    新模型以目录发布版本为准。迁移前的在架模型可继续使用展示资料，隐藏不撤销令牌。
    """

    __tablename__ = "model_listing"
    __table_args__ = (
        CheckConstraint(
            "context_tokens IS NULL OR context_tokens > 0", name="model_listing_context_positive"
        ),
    )

    model: Mapped[str] = mapped_column(String(200), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(200))
    vendor: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, server_default="")
    context_tokens: Mapped[int | None] = mapped_column()
    capabilities: Mapped[list[str]] = mapped_column(ARRAY(String(32)), server_default="{}")
    hidden: Mapped[bool] = mapped_column(Boolean, server_default=false())
    sort_order: Mapped[int] = mapped_column(server_default=text("0"))
    updated_by: Mapped[str] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ChannelStatus(enum.StrEnum):
    ACTIVE = "active"  # 投影进 LiteLLM
    DISABLED = "disabled"  # 从 LiteLLM 移除，可恢复
    ARCHIVED = "archived"  # 永久下线，不可恢复


def _values(e: type[enum.Enum]) -> list[str]:
    return [str(m.value) for m in e]


class Channel(Base):
    """渠道（cleanroom/channels.md）。name、model、compliance_level 创建后不可改（ADR-0018）。

    name 即 LiteLLM 部署的 model_info.id、用量事件的 channel_id、价目表 channels 的键。
    凭证用渠道主密钥环加密（附加数据绑定渠道 id），任何接口都不回显。
    """

    __tablename__ = "channel"
    personal_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("provider_connection.id")
    )
    secret_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    secret_version: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    __table_args__ = (
        CheckConstraint(
            "model_kind IN ('large_chat', 'small_chat', 'embedding', 'rerank', "
            "'image_generation', 'transcription')",
            name="channel_model_kind",
        ),
        CheckConstraint("rpm IS NULL OR (rpm BETWEEN 1 AND 10000000)", name="channel_rpm_range"),
        CheckConstraint("tpm IS NULL OR (tpm BETWEEN 1 AND 2000000000)", name="channel_tpm_range"),
        CheckConstraint(
            "timeout_seconds IS NULL OR (timeout_seconds BETWEEN 1 AND 600)",
            name="channel_timeout_seconds_range",
        ),
        CheckConstraint(
            "max_retries IS NULL OR (max_retries BETWEEN 0 AND 5)", name="channel_max_retries_range"
        ),
        CheckConstraint(
            "context_tokens IS NULL OR (context_tokens BETWEEN 1 AND 10000000)",
            name="channel_context_tokens_range",
        ),
        CheckConstraint(
            "dimensions IS NULL OR (model_kind = 'embedding' AND dimensions BETWEEN 1 AND 65536)",
            name="channel_dimensions_range",
        ),
        CheckConstraint(
            "max_documents IS NULL OR (model_kind = 'rerank' AND max_documents BETWEEN 1 "
            "AND 10000)",
            name="channel_max_documents_range",
        ),
        CheckConstraint("weight BETWEEN 1 AND 1000", name="channel_weight_range"),
        CheckConstraint("priority BETWEEN 0 AND 100", name="channel_priority_range"),
        CheckConstraint(
            "(secret_kek IS NULL) = (secret_sealed IS NULL)", name="channel_secret_complete"
        ),
        # 与 gw_domain.catalog.check_channel 相同的规则，在库里再守一道
        CheckConstraint(
            "(compliance_level = 'internal_experiment') = (model LIKE 'exp/%')",
            name="channel_experiment_prefix",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(63), unique=True)
    model: Mapped[str] = mapped_column(String(128), index=True)
    compliance_level: Mapped[ComplianceLevel] = mapped_column(
        Enum(ComplianceLevel, name="compliance_level", values_callable=_values)
    )
    provider: Mapped[Provider] = mapped_column(
        Enum(Provider, name="channel_provider", values_callable=_values)
    )
    model_kind: Mapped[ModelKind] = mapped_column(
        Enum(ModelKind, native_enum=False, length=16, values_callable=_values),
        server_default="large_chat",
        default=ModelKind.LARGE_CHAT,
    )
    rpm: Mapped[int | None] = mapped_column()
    tpm: Mapped[int | None] = mapped_column()
    timeout_seconds: Mapped[int | None] = mapped_column()
    max_retries: Mapped[int | None] = mapped_column()
    context_tokens: Mapped[int | None] = mapped_column()
    dimensions: Mapped[int | None] = mapped_column()
    max_documents: Mapped[int | None] = mapped_column()
    upstream_model: Mapped[str] = mapped_column(String(200))
    base_url: Mapped[str | None] = mapped_column(String(500))
    secret_kek: Mapped[str | None] = mapped_column(String(64))
    secret_sealed: Mapped[bytes | None] = mapped_column(LargeBinary)
    weight: Mapped[int] = mapped_column(server_default=text("1"), default=1)
    priority: Mapped[int] = mapped_column(server_default=text("0"), default=0)
    status: Mapped[ChannelStatus] = mapped_column(
        Enum(ChannelStatus, name="channel_status", values_callable=_values),
        default=ChannelStatus.ACTIVE,
    )
    projected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    projection_error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ---- 短信（白牌交付：gw_sms，sms4j 的 Python 移植）----


class SmsStatus(enum.StrEnum):
    PENDING = "pending"  # 待发（发件箱）
    SENT = "sent"
    FAILED = "failed"  # 重试用尽
    SKIPPED = "skipped"  # 被拦截（黑名单、超限额）或短信未配置


class SmsMessage(Timestamped, Base):
    """短信发件箱兼发送记录。通知在业务事务里写入（与状态变更同生共死），send-sms 任务投递；
    验证码同步发送，只记录结果、不存验证码。终态后号码只留脱敏值。"""

    __tablename__ = "sms_message"
    __table_args__ = (
        Index(
            "ix_sms_message_pending", "next_attempt_at", postgresql_where=text("status = 'pending'")
        ),
        Index("ix_sms_message_org", "customer_org_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    customer_org_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("customer_org.id"))
    notification_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("customer_notification.id")
    )
    # 业务模板名（verify_code、statement_issued…），各厂商在配置里换算成自己的模板 ID
    template: Mapped[str] = mapped_column(String(50))
    # 投递完成后清空，只留 phone_masked
    phone: Mapped[str | None] = mapped_column(String(20))
    phone_masked: Mapped[str] = mapped_column(String(20))
    params: Mapped[dict[str, str]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(10), default=SmsStatus.PENDING.value)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    config_id: Mapped[str | None] = mapped_column(String(64))  # 实际发送的厂商配置
    result_code: Mapped[str | None] = mapped_column(String(100))
    error: Mapped[str | None] = mapped_column(String(500))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CustomerNotification(Timestamped, Base):
    """站内信：发给客户组织的业务通知（出账、逾期停用、违规冻结）。与业务状态同一事务写入，
    组织全体成员可见；已读按成员的水位（member.notifications_read_at）算。"""

    __tablename__ = "customer_notification"
    __table_args__ = (Index("ix_customer_notification_org", "customer_org_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"))
    # 通知类别，与短信业务模板同名：statement_issued、overdue_suspended、frozen
    kind: Mapped[str] = mapped_column(String(50))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)


class EmailStatus(enum.StrEnum):
    PENDING = "pending"  # 待发（发件箱）
    SENT = "sent"
    FAILED = "failed"  # 重试用尽
    SKIPPED = "skipped"  # 邮件未配置或组织管理员都没有已验证邮箱


class EmailMessage(Timestamped, Base):
    """通知邮件发件箱兼发送记录：与站内信同一事务写入，send-email 任务投递。
    收件人在投递时取组织当前在职管理员的已验证邮箱；终态后只留脱敏地址。"""

    __tablename__ = "email_message"
    __table_args__ = (
        Index(
            "ix_email_message_pending",
            "next_attempt_at",
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_email_message_org", "customer_org_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"))
    notification_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_notification.id"))
    kind: Mapped[str] = mapped_column(String(50))
    recipients_masked: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    # 已了结的收件人（已送达或被永久拒收）的 SHA-256 摘要：重试时不再重复发给他们
    done_recipients: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    # 被永久拒收（5xx）的收件人，脱敏地址＋应答码
    refused_masked: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    status: Mapped[str] = mapped_column(String(10), default=EmailStatus.PENDING.value)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    error: Mapped[str | None] = mapped_column(String(500))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PhoneVerification(Timestamped, Base):
    """手机验证码：只存摘要；过期、用过或错误次数用尽即作废。"""

    __tablename__ = "phone_verification"
    __table_args__ = (Index("ix_phone_verification_org", "customer_org_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    customer_org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customer_org.id"))
    phone: Mapped[str] = mapped_column(String(20))
    code_digest: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SmsCounter(Base):
    """短信限额计数（gw_sms SmsDao 的 PostgreSQL 实现）：键过期后下次自增从 1 重新计。"""

    __tablename__ = "sms_counter"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    value: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SmsSetMember(Base):
    """短信黑名单等集合（gw_sms SmsDao 的集合操作）。"""

    __tablename__ = "sms_set_member"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(String(50), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# ---- 后台权限（ADR-0022）----


class DataScope(enum.StrEnum):
    """自定义角色在部门域权限上的生效范围（参考 foundation-platform 的数据范围）。"""

    ALL = "all"
    DEPARTMENT_TREE = "department_tree"
    DEPARTMENT = "department"


class StaffAccount(Timestamped, Base):
    """员工侧登录门户的身份：首次调用门户时登记，可停用、可授予自定义角色。"""

    __tablename__ = "staff_account"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    idp_subject: Mapped[str] = mapped_column(String(255), unique=True)
    username: Mapped[str | None] = mapped_column(String(255))
    # 最近一次登录时令牌里的内置角色（只用于展示；授权以每次请求的令牌为准）
    idp_roles: Mapped[list[str]] = mapped_column(
        ARRAY(String(50)), server_default=text("'{}'"), default=list
    )
    # 门户内停用：停用后该账号在门户里没有任何角色（内置角色也不认）
    disabled: Mapped[bool] = mapped_column(Boolean, server_default=false(), default=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StaffRole(Timestamped, Base):
    """自定义角色。内置角色不入此表（来自 IdP，权限见 policy.csv）。"""

    __tablename__ = "staff_role"
    __table_args__ = (
        CheckConstraint(
            "data_scope IN ('all', 'department_tree', 'department')", name="data_scope_known"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    code: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    remark: Mapped[str | None] = mapped_column(String(500))
    data_scope: Mapped[str] = mapped_column(String(20), default=DataScope.ALL.value)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class StaffRolePermission(Base):
    __tablename__ = "staff_role_permission"

    role_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("staff_role.id", ondelete="CASCADE"), primary_key=True
    )
    # 功能点 obj:act，取值限定在 console_menu 的可授予功能点
    permission: Mapped[str] = mapped_column(String(100), primary_key=True)


class StaffRoleMember(Timestamped, Base):
    __tablename__ = "staff_role_member"

    role_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("staff_role.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("staff_account.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    granted_by: Mapped[str] = mapped_column(String(255))


class GovernanceInvoiceLine(Base):
    __tablename__ = "governance_invoice_line"

    month: Mapped[str] = mapped_column(String(7), primary_key=True)
    supplier: Mapped[str] = mapped_column(String(100), primary_key=True)
    contract_version: Mapped[str] = mapped_column(String(80), primary_key=True)
    currency: Mapped[str] = mapped_column(String(3), primary_key=True)
    line_no: Mapped[str] = mapped_column(String(80), primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("audit_log.id"), primary_key=True)
    detail: Mapped[dict[str, object]] = mapped_column(JSONB)


class GovernanceReceipt(Base):
    __tablename__ = "governance_receipt"
    __table_args__ = (
        CheckConstraint(
            "(reverses IS NULL AND amount_micros > 0) OR "
            "(reverses IS NOT NULL AND amount_micros < 0)",
            name="governance_receipt_sign",
        ),
        Index(
            "governance_receipt_post",
            "month",
            unique=True,
            postgresql_where=text("reverses IS NULL"),
        ),
        Index(
            "governance_receipt_reverse",
            "month",
            unique=True,
            postgresql_where=text("reverses IS NOT NULL"),
        ),
    )

    receipt_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    month: Mapped[str] = mapped_column(String(7))
    event_id: Mapped[int] = mapped_column(ForeignKey("audit_log.id"))
    reverses: Mapped[str | None] = mapped_column(ForeignKey("governance_receipt.receipt_id"))
    amount_micros: Mapped[int] = mapped_column(BigInteger)
    request_hash: Mapped[str] = mapped_column(String(64))


class AccessReview(Base):
    __tablename__ = "access_review"
    month: Mapped[date] = mapped_column(primary_key=True)
    internal: Mapped[bool] = mapped_column(primary_key=True)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    rows: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)


class PortalSession(Base):
    __tablename__ = "portal_session"
    __table_args__ = (Index("ix_portal_session_user", "realm", "subject", "expires_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    realm: Mapped[str] = mapped_column(String(24))
    subject: Mapped[str] = mapped_column(String(255))
    stable: Mapped[bool]
    device: Mapped[str] = mapped_column(String(180))
    peer: Mapped[str] = mapped_column(String(128))
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    trusted: Mapped[bool] = mapped_column(Boolean, server_default=false())
    changed: Mapped[bool] = mapped_column(Boolean, server_default=false())
    revoked: Mapped[bool] = mapped_column(Boolean, server_default=false())


class RecoveryGrant(Base):
    __tablename__ = "recovery_grant"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    requester: Mapped[str] = mapped_column(String(255))
    applicant_session: Mapped[str] = mapped_column(ForeignKey("portal_session.id"), index=True)
    checker: Mapped[str | None] = mapped_column(String(255))
    checker_session: Mapped[str | None] = mapped_column(ForeignKey("portal_session.id"))
    reason: Mapped[str] = mapped_column(String(300))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked: Mapped[bool] = mapped_column(Boolean, server_default=false())
