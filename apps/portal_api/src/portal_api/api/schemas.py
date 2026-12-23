import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from gw_domain.catalog import (
    EXPERIMENT_GROUP,
    MODEL_NAME,
    PUBLIC_GROUP,
    ComplianceLevel,
    ModelKind,
    Provider,
)
from gw_domain.identity import SubjectType
from gw_domain.network import MAX_CIDRS, CidrError, normalize_cidrs
from gw_domain.points import PointQuote
from portal_api.models import ApprovalStatus, DataScope
from portal_api.price_book import PriceWindow
from portal_api.team_alerts import Notice


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class DepartmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class DepartmentOut(_Out):
    id: uuid.UUID
    name: str
    parent_id: uuid.UUID | None = None
    status: str
    litellm_team_id: str | None
    budget_micros: int | None
    budget_period: str | None
    retain_content: bool
    content_sample_percent: int = 100
    budget_suspended: bool  # 门户对账发现本周期超额而停用
    experiment_access: bool  # 可调用 exp/ 内部实验模型（ADR-0018）


class EmployeeIn(BaseModel):
    idp_subject: str = Field(min_length=1, max_length=255)
    display_name: str = Field(min_length=1, max_length=100)


class EmployeeOut(_Out):
    id: uuid.UUID
    department_id: uuid.UUID
    idp_subject: str
    display_name: str
    status: str


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class ProjectOut(_Out):
    id: uuid.UUID
    department_id: uuid.UUID
    name: str


class ApplicationIn(ProjectIn):
    project_id: uuid.UUID


class ApplicationOut(_Out):
    id: uuid.UUID
    name: str
    project_id: uuid.UUID


class DepartmentWorkspace(BaseModel):
    permissions: list[str]
    applications: list[ApplicationOut]
    notices: list[Notice]


class RoleBindingIn(BaseModel):
    employee_id: uuid.UUID
    role: str = Field(pattern="^dept_admin$")


class RoleBindingOut(_Out):
    id: uuid.UUID
    employee_id: uuid.UUID
    department_id: uuid.UUID
    role: str


def _cidrs(values: list[str]) -> list[str]:
    try:
        return normalize_cidrs(values)
    except CidrError as exc:
        raise ValueError(str(exc)) from exc


# 来源 IP 白名单：IPv4/IPv6 地址或网段，最多 MAX_CIDRS 条；空列表表示不限来源
AllowedCidrs = Annotated[list[str], Field(max_length=MAX_CIDRS), AfterValidator(_cidrs)]

# 令牌有效期：至少 1 小时后、至多 10 年内；为空表示长期有效
TOKEN_MIN_LIFETIME = timedelta(hours=1)
TOKEN_MAX_LIFETIME = timedelta(days=3650)


def _expires_at(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    now = datetime.now(UTC)
    if value < now + TOKEN_MIN_LIFETIME:
        raise ValueError("有效期至少为 1 小时")
    if value > now + TOKEN_MAX_LIFETIME:
        raise ValueError("有效期最长 10 年")
    return value


ExpiresAt = Annotated[AwareDatetime | None, AfterValidator(_expires_at)]


class _TokenStatusOut(_Out):
    """令牌到期后网关即拒绝（LiteLLM key 的 expires）；对外把到期的有效令牌显示为 expired。"""

    environment: str | None = None
    group_name: str | None = None
    temporary: bool | None = None

    status: str
    expires_at: datetime | None = None

    @model_validator(mode="after")
    def _expired(self) -> "_TokenStatusOut":
        expired = self.expires_at is not None and self.expires_at <= datetime.now(UTC)
        if self.status == "active" and expired:
            self.status = "expired"
        return self


class TokenCidrsIn(BaseModel):
    allowed_cidrs: AllowedCidrs


class TokenOptions(BaseModel):
    models: list[str] = Field(default_factory=list, max_length=50)
    expires_at: ExpiresAt = None
    ttl_minutes: int | None = Field(default=None, ge=1, le=60)
    environment: Literal["test", "prod"] | None = None
    group_name: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,40}$")

    @model_validator(mode="after")
    def short_term(self) -> "TokenOptions":
        if self.ttl_minutes and (self.expires_at or not self.models):
            raise ValueError("临时凭证须指定模型，不可同时设置普通有效期")
        reserved = {PUBLIC_GROUP, EXPERIMENT_GROUP, "all-team-models", "all-proxy-models"}
        if self.ttl_minutes and any(
            not MODEL_NAME.fullmatch(model) or model.lower() in reserved for model in self.models
        ):
            raise ValueError("须指定单个模型 ID，不能包含通配符或模型组")
        return self

    def metadata(self) -> dict[str, Any]:
        policy: dict[str, Any] = {}
        if self.environment:
            policy["environment"] = self.environment
        if self.group_name:
            policy["group_name"] = self.group_name
        if self.ttl_minutes:
            policy["temporary"] = "true"
        return policy


class TokenIn(TokenOptions):
    alias: str = Field(min_length=1, max_length=100)
    allowed_cidrs: AllowedCidrs = Field(default_factory=list)
    project_id: uuid.UUID | None = None
    application_id: uuid.UUID | None = None
    # 为空表示给自己签发；给他人签发需要 token:manage
    employee_id: uuid.UUID | None = None


class TokenOut(_TokenStatusOut):
    """部门令牌带 department_id / employee_id，客户组织令牌带 customer_org_id / member_id。"""

    id: uuid.UUID
    department_id: uuid.UUID | None
    employee_id: uuid.UUID | None
    customer_org_id: uuid.UUID | None = None
    member_id: uuid.UUID | None = None
    project_id: uuid.UUID | None
    application_id: uuid.UUID | None
    alias: str
    models: list[str]
    allowed_cidrs: list[str] = Field(default_factory=list)
    created_at: datetime
    revoked_at: datetime | None


class IssuedTokenOut(TokenOut):
    key: str = Field(description="明文密钥，只在签发时返回这一次")


class MeOut(BaseModel):
    subject: str
    realm: str
    platform_roles: list[str]
    employee: EmployeeOut | None
    member: "MemberOut | None" = None
    # 员工侧：内置、部门域与自定义角色的功能点并集（obj:act），用于渲染菜单与按钮（ADR-0022）
    permissions: list[str] = []
    global_permissions: list[str] = []
    account_disabled: bool = False


class AnchorReportOut(BaseModel):
    ok: bool
    checked: int  # 核对过的锚点个数
    latest_key: str | None
    latest_tail_id: int | None
    problems: list[str]


class ChainReportOut(BaseModel):
    ok: bool  # 链本身完整，且（配置了锚点存储时）所有锚点都对得上
    checked: int
    first_bad_id: int | None
    tail_hash: str
    anchors: AnchorReportOut | None = None  # 未配置锚点存储时为空


class BudgetRequestIn(BaseModel):
    amount_micros: int | None = Field(default=None, gt=0, description="周期内成本上限，整数微元")
    period: str | None = Field(
        default=None, description="1d / 1w / 1mo；与金额同时为空表示取消预算"
    )
    reason: str = Field(min_length=1, max_length=2000)


class ApprovalOut(_Out):
    reviewers: int
    review_hours: int
    first_checker: str | None
    first_note: str | None
    id: uuid.UUID
    type: str
    target_type: str
    target_id: str
    department_id: uuid.UUID | None
    payload: dict[str, object]
    current: dict[str, object] | None
    reason: str
    status: str
    maker: str
    checker: str | None
    decision_note: str | None
    created_at: datetime
    decided_at: datetime | None
    applied_at: datetime | None


class DecisionIn(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class RejectIn(BaseModel):
    note: str = Field(min_length=1, max_length=2000)


class PriceBookRequestIn(BaseModel):
    release: PriceWindow | None = None
    content: dict[str, object] = Field(description="完整的新价目表，格式见 gw_domain.price_book")
    reason: str = Field(min_length=1, max_length=2000)


class PriceBookVersionOut(_Out):
    active: bool | None = None
    version: int
    approval_id: uuid.UUID
    maker: str
    checker: str
    published_at: datetime


class PriceBookOut(PriceBookVersionOut):
    content: dict[str, object]


class UsageIn(BaseModel):
    input_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)


class QuoteIn(BaseModel):
    """按某个价目表版本试算一次调用：给 model 算售价，给 channel 算成本价，可同时给。"""

    usage: UsageIn
    started_at: AwareDatetime | None = None
    succeeded: bool = True
    model: str | None = None
    tier: str = "standard"
    customer_org_id: str | None = None
    channel: str | None = None


class QuoteOut(BaseModel):
    points: PointQuote | None = None
    version: int
    sell_micros: int | None
    cost_micros: int | None


# ---- 客户组织 ----


class SignupIn(BaseModel):
    org_name: str = Field(min_length=1, max_length=100)
    display_name: str = Field(min_length=1, max_length=100)


class CustomerOrgOut(_Out):
    id: uuid.UUID
    name: str
    status: str
    billing_mode: str
    price_tier: str
    credit_limit_micros: int
    payment_terms_days: int
    suspended_credit_limit_micros: int | None
    moderation_cleared_at: datetime | None = None
    kyc_status: str
    litellm_team_id: str | None
    opened_at: datetime | None
    created_at: datetime
    # 联系手机（脱敏）与验证时间：通知短信发到这里
    contact_phone_masked: str | None = None
    contact_phone_verified_at: datetime | None = None


class MemberIn(BaseModel):
    idp_subject: str = Field(min_length=1, max_length=255)
    display_name: str = Field(min_length=1, max_length=100)
    role: Literal["org_admin", "org_member"] = "org_member"


class MemberOut(_Out):
    id: uuid.UUID
    customer_org_id: uuid.UUID
    idp_subject: str
    # IdP 已验证的邮箱（登录时同步）；组织管理员的邮箱收通知邮件
    email: str | None = None
    display_name: str
    role: str
    status: str


class NoteIn(BaseModel):
    note: str = Field(min_length=1, max_length=2000)


class OnboardingIn(NoteIn):
    enabled: bool


class OnboardingOut(BaseModel):
    enabled: bool


class PriceTierIn(NoteIn):
    tier: str = Field(min_length=1, max_length=50)


class CustomerTokenIn(TokenOptions):
    alias: str = Field(min_length=1, max_length=100)
    allowed_cidrs: AllowedCidrs = Field(default_factory=list)
    # 为空表示给自己签发；给其他成员签发需要 token:manage
    member_id: uuid.UUID | None = None


class CustomerTokenOut(_TokenStatusOut):
    id: uuid.UUID
    customer_org_id: uuid.UUID
    member_id: uuid.UUID
    alias: str
    models: list[str]
    allowed_cidrs: list[str] = Field(default_factory=list)
    created_at: datetime
    revoked_at: datetime | None
    limit_daily_micros: int | None = None
    limit_monthly_micros: int | None = None
    limit_total_micros: int | None = None


class IssuedCustomerTokenOut(CustomerTokenOut):
    key: str  # 明文只在签发时返回一次


class PlanRequestIn(BaseModel):
    plan: dict[str, Any]
    reason: str = Field(min_length=1, max_length=2000)


class PlanOut(_Out):
    code: str
    name: str
    price_micros: int
    duration_days: int
    buckets: list[dict[str, Any]]
    status: str
    created_at: datetime


class PlanPurchaseIn(BaseModel):
    plan_code: str = Field(min_length=1, max_length=64)


class BucketOut(_Out):
    id: uuid.UUID
    models: list[str]
    unit: str
    limit_value: int
    window: str


class PlanSubscriptionOut(BaseModel):
    id: uuid.UUID
    plan_code: str
    plan_name: str
    price_micros: int
    starts_at: datetime
    expires_at: datetime
    buckets: list[BucketOut]


class TokenLimitsIn(BaseModel):
    """令牌限额（微元）；null 表示不限。"""

    daily_micros: int | None = Field(default=None, gt=0)
    monthly_micros: int | None = Field(default=None, gt=0)
    total_micros: int | None = Field(default=None, gt=0)
    note: str = Field(min_length=1, max_length=2000)


class PaymentOrderIn(BaseModel):
    channel: Literal["alipay", "wechat", "sandbox"]
    amount_micros: int = Field(gt=0)


class VoucherIn(BaseModel):
    filename: str = Field(min_length=1, max_length=200)
    content_type: Literal["image/png", "image/jpeg", "application/pdf"]
    data_base64: str = Field(min_length=1)


class BankTransferIn(BaseModel):
    amount_micros: int = Field(gt=0)
    payer_note: str = Field(min_length=1, max_length=500)  # 付款户名、账号尾号、汇款附言等
    voucher: VoucherIn


class PaymentOrderOut(_Out):
    id: uuid.UUID
    out_trade_no: str
    customer_org_id: uuid.UUID
    channel: str
    amount_micros: int
    status: str
    provider_trade_no: str | None
    paid_amount_micros: int | None
    refunded_micros: int
    payer_note: str | None
    created_at: datetime
    paid_at: datetime | None
    credited_at: datetime | None


class CheckoutOut(BaseModel):
    order: PaymentOrderOut
    code_url: str | None
    pay_url: str | None


class SandboxPayIn(BaseModel):
    amount_micros: int | None = Field(default=None, gt=0)  # 演练金额不符时用；默认按下单金额


class PaymentCreditIn(BaseModel):
    received_micros: int = Field(gt=0)
    bank_reference: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=2000)


class RedeemIn(BaseModel):
    code: str = Field(min_length=10, max_length=64)


class RedemptionOut(BaseModel):
    fund_nature: str
    amount_micros: int


class RedeemBatchRequestIn(BaseModel):
    fund_nature: Literal["paid", "gifted"]
    face_value_micros: int = Field(gt=0)
    quantity: int = Field(ge=1, le=10_000)
    expires_at: datetime
    memo: str = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=1, max_length=2000)


class RedeemBatchOut(_Out):
    id: uuid.UUID
    fund_nature: str
    face_value_micros: int
    quantity: int
    expires_at: datetime
    memo: str
    exported_at: datetime | None
    exported_by: str | None
    created_at: datetime


class BankAccountIn(BaseModel):
    account_name: str = Field(min_length=1, max_length=200)
    account_no: str = Field(min_length=4, max_length=64)
    bank_name: str = Field(min_length=1, max_length=200)


class RefundBankAccountOut(BaseModel):
    """仅供有打款权限的财务逐单核对。"""

    account_name: str
    account_no: str
    bank_name: str


class RefundRequestIn(BaseModel):
    amount_micros: int = Field(gt=0)
    route: Literal["original", "bank_transfer"]
    payment_order_id: uuid.UUID | None = None
    bank_account: BankAccountIn | None = None
    reason: str = Field(min_length=1, max_length=2000)


class RefundOut(_Out):
    id: uuid.UUID
    customer_org_id: uuid.UUID
    amount_micros: int
    route: str
    payment_order_id: uuid.UUID | None
    status: str
    reason: str
    provider_refund_no: str | None
    note: str | None
    created_at: datetime
    decided_at: datetime | None
    completed_at: datetime | None


class ReasonIn(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)


class ReferenceIn(BaseModel):
    bank_reference: str = Field(min_length=1, max_length=128)


class CreditSetIn(ReasonIn):
    credit_limit_micros: int = Field(ge=0)
    payment_terms_days: int = Field(default=15, ge=0, le=180)


class StatementOut(_Out):
    revision: int = 1
    paid_adjustment: int = 0
    gift_adjustment: int = 0
    collection_stage: str = ""
    customer_org_name: str = ""
    overdue: bool = False
    id: uuid.UUID
    customer_org_id: uuid.UUID
    period: str
    period_start: datetime
    period_end: datetime
    charges_micros: int
    total_micros: int
    amount_due_micros: int
    paid_micros: int
    issue_date: date
    due_date: date
    status: str
    waived_until: date | None
    created_at: datetime
    settled_at: datetime | None


class StatementSettleIn(ReasonIn):
    received_micros: int = Field(gt=0)
    bank_reference: str = Field(min_length=1, max_length=128)


class WaiverIn(ReasonIn):
    waived_until: date


class GraceDaysIn(NoteIn):
    days: int = Field(ge=0, le=90)


class GraceDaysOut(BaseModel):
    days: int


class PaymentLimitsIn(NoteIn):
    """单日充值与退款上限（每个客户组织、北京时间自然日，微元）；0 表示不限。"""

    topup_daily_micros: int = Field(ge=0, le=10**17)
    refund_daily_micros: int = Field(ge=0, le=10**17)


class PaymentLimitsOut(BaseModel):
    topup_daily_micros: int
    refund_daily_micros: int


class OrgPaymentLimitsOut(PaymentLimitsOut):
    """客户组织视角：上限与今日已用（已关单、已驳回的不计）。"""

    topup_used_micros: int
    refund_used_micros: int


class ModerationTermIn(NoteIn):
    term: str = Field(min_length=1, max_length=200)
    label: str = Field(min_length=1, max_length=64)


class ModerationTermOut(_Out):
    id: uuid.UUID
    term: str
    label: str
    created_by: str
    created_at: datetime


class ModerationSettingsIn(NoteIn):
    freeze_threshold: int = Field(ge=1, le=1000)


class ModerationSettingsOut(BaseModel):
    freeze_threshold: int


class ModerationEventOut(_Out):
    appeal: ApprovalStatus | None = None
    event_id: str
    call_id: str
    customer_org_id: uuid.UUID
    token_id: str
    model: str
    stage: str
    labels: list[str]
    provider: str
    occurred_at: datetime


MeOut.model_rebuild()


class BalanceOut(BaseModel):
    """客户视角的余额（微元）。available = 实付 + 赠送 + 授信额度 − 已透支，可以为负。"""

    paid_micros: int
    gifted_micros: int
    receivable_micros: int
    refunding_micros: int = 0
    credit_limit_micros: int
    available_micros: int


class LedgerEntryOut(BaseModel):
    """客户组织科目上的一条分录。delta_micros 是客户视角的变动：余额增加、应收增加为正。"""

    entry_id: int
    txn_id: uuid.UUID
    kind: str
    account: Literal["paid", "gifted", "receivable", "refunding"]
    delta_micros: int
    memo: str
    created_at: datetime


class LedgerAdjustIn(BaseModel):
    statement_id: uuid.UUID | None = None
    statement_revision: int | None = Field(default=None, ge=1)
    account: Literal["paid", "gifted"]
    delta_micros: int = Field(description="客户视角，正数为增加余额")
    memo: str = Field(min_length=1, max_length=500, description="调账原因，记入分录")
    reason: str = Field(min_length=1, max_length=2000, description="审批说明")


# ---- 前端运行时配置与模型广场 ----


class WebConfigOut(BaseModel):
    """前端启动时读取的公开配置：OIDC 登录用的 issuer 与公开客户端 id（授权码＋PKCE）。"""

    client_id: str
    recovery_issuer: str | None = None
    staff_issuer: str
    customer_issuer: str | None
    payment_channels: list[str]  # 已启用的线上支付渠道（alipay / wechat / sandbox）
    report_timezone: str
    gateway_simulated: bool = False
    gateway_base_url: str | None  # 客户调用网关的公开地址（OpenAI 兼容 base URL）
    internal_control_enabled: bool  # 白牌实例为 false：前端不显示内控后台


Capability = Literal[
    "chat",
    "vision",
    "tools",
    "reasoning",
    "json",
    "embedding",
    "audio",
    "rerank",
    "image_generation",
    "audio_transcription",
]


class ModelListingIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=200)
    vendor: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    context_tokens: int | None = Field(default=None, gt=0)
    capabilities: list[Capability] = Field(default_factory=list, max_length=8)
    hidden: bool = False
    sort_order: int = 0


class ModelListingOut(_Out):
    model: str
    display_name: str
    vendor: str
    description: str
    context_tokens: int | None
    capabilities: list[str]
    hidden: bool
    sort_order: int
    updated_by: str
    updated_at: datetime


class PriceTierOut(BaseModel):
    when_input_tokens_gt: int
    input: int
    output: int
    cache_read: int | None
    cache_write: int | None
    reasoning: int | None


class SellPriceOut(BaseModel):
    """人民币售价。单价单位：微元 / 百万 token；cache_*、reasoning 为空表示与输入、输出同价。"""

    input: int
    output: int
    cache_read: int | None
    cache_write: int | None
    reasoning: int | None
    tiers: list[PriceTierOut]
    per_request: int


class MarketplaceModelOut(BaseModel):
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    product_kind: str | None = None
    release_version: str | None = None
    announcement: str | None = None
    max_output: int | None = None
    languages: list[str] = Field(default_factory=list)
    documentation: str | None = None
    members: list[str] = Field(default_factory=list)
    plan_code: str | None = None
    model_kind: ModelKind | None
    dimensions: int | None
    max_documents: int | None
    model: str
    display_name: str
    vendor: str | None
    description: str
    context_tokens: int | None
    capabilities: list[str]
    price: SellPriceOut
    exclusive: bool = False  # 专属价（只出现在客户组织自己的视图里）


class MarketplaceOut(BaseModel):
    price_version: int | None
    price_tier: str
    models: list[MarketplaceModelOut]


class UsageDebit(BaseModel):
    points: str
    requests: int
    tokens: int


class UsageRecordOut(_Out):
    wallet_debit: UsageDebit | None = None
    environment: str | None = None
    model_kind: ModelKind | None = None
    id: int
    call_id: str
    token_id: str
    model: str
    usage: dict[str, int]
    usage_source: str
    succeeded: bool
    bill_micros: int
    plan_units: int
    plan_field: str | None
    occurred_at: datetime


# ---- 合规确认单与实名（P2-10） ----


class ChecklistItemOut(BaseModel):
    expires_at: AwareDatetime | None = None
    key: str
    title: str
    reference_hint: str
    numeric: bool
    signed: bool
    reference: str | None = None
    value: int | None = None
    note: str | None = None
    signed_by: str | None = None
    signed_at: datetime | None = None


class ChecklistOut(BaseModel):
    items: list[ChecklistItemOut]
    ready: bool
    missing: list[str]
    retention_mismatch: bool
    # 部署实际执行的调用内容留存期限（月），留存期限一项须签这个值
    retention_months: int
    onboarding_enabled: bool


class SignoffIn(NoteIn):
    expires_at: AwareDatetime | None = None
    reference: str = Field(min_length=1, max_length=200)
    value: int | None = Field(default=None, ge=1, le=120)


class RevokeOut(BaseModel):
    onboarding_closed: bool


class KycSubmitIn(BaseModel):
    subject_type: SubjectType
    # 个人姓名或企业名称（与营业执照一致）
    name: str = Field(min_length=1, max_length=100)
    id_number: str = Field(min_length=1, max_length=40)
    legal_rep_name: str | None = Field(default=None, max_length=50)


class KycSubmissionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    customer_org_id: uuid.UUID
    subject_type: SubjectType
    subject_name: str
    legal_rep_name: str | None
    id_masked: str
    status: Literal["pending", "verified", "rejected"]
    provider: str
    reason: str
    created_at: datetime
    decided_at: datetime | None


class KycStatusOut(BaseModel):
    kyc_status: Literal["none", "pending", "verified", "rejected"]
    # 未配置主密钥时不接受提交
    accepting: bool
    latest: KycSubmissionOut | None


class KycDecisionIn(NoteIn):
    approve: bool
    reason: str = Field(default="", max_length=200)


class KycRevealOut(BaseModel):
    id: uuid.UUID
    id_number: str


# ---- 渠道（cleanroom/channels.md） ----


class ChannelLimits(BaseModel):
    rpm: int | None = Field(default=None, ge=1, le=10_000_000, strict=True)
    tpm: int | None = Field(default=None, ge=1, le=2_000_000_000, strict=True)
    timeout_seconds: int | None = Field(default=None, ge=1, le=600, strict=True)
    max_retries: int | None = Field(default=None, ge=0, le=5, strict=True)
    context_tokens: int | None = Field(default=None, ge=1, le=10_000_000, strict=True)
    dimensions: int | None = Field(default=None, ge=1, le=65536, strict=True)
    max_documents: int | None = Field(default=None, ge=1, le=10000, strict=True)


class ChannelIn(ChannelLimits):
    personal_connection_id: uuid.UUID | None = None
    model_config = ConfigDict(extra="forbid")
    model_kind: ModelKind = ModelKind.LARGE_CHAT
    name: str = Field(min_length=2, max_length=63)
    model: str = Field(min_length=1, max_length=128)
    compliance_level: ComplianceLevel
    provider: Provider
    upstream_model: str = Field(min_length=1, max_length=200)
    base_url: str | None = Field(default=None, max_length=500)
    # 只写：任何接口都不回显
    secret: str | None = Field(default=None, min_length=1, max_length=4096)
    weight: int = Field(default=1, ge=1, le=1000)
    priority: int = Field(default=0, ge=0, le=100)


class ChannelPatch(ChannelLimits):
    """名称、对外模型、模型类型、合规等级与供应商不可改。限制项传 null 清除。"""

    model_config = ConfigDict(extra="forbid")

    binding_revision: int | None = Field(default=None, ge=1)
    upstream_model: str | None = Field(default=None, min_length=1, max_length=200)
    base_url: str | None = Field(default=None, max_length=500)
    clear_base_url: bool = False
    weight: int | None = Field(default=None, ge=1, le=1000)
    priority: int | None = Field(default=None, ge=0, le=100)
    status: Literal["active", "disabled", "archived"] | None = None
    note: str | None = Field(default=None, max_length=500)


class ChannelSecretIn(BaseModel):
    expires_at: AwareDatetime | None = None
    secret: str = Field(min_length=1, max_length=4096)


class ChannelOut(_Out):
    personal_plan: bool
    secret_expires_at: datetime | None = None
    secret_version: int = 0
    model_kind: ModelKind
    rpm: int | None
    tpm: int | None
    timeout_seconds: int | None
    max_retries: int | None
    context_tokens: int | None
    dimensions: int | None
    max_documents: int | None
    id: uuid.UUID
    name: str
    model: str
    compliance_level: str
    provider: str
    upstream_model: str
    base_url: str | None
    has_secret: bool
    weight: int
    priority: int
    status: str
    projected_at: datetime | None
    projection_error: str | None
    created_by: str
    created_at: datetime
    updated_at: datetime


class ChannelHealthOut(BaseModel):
    name: str
    status: Literal["idle", "insufficient", "healthy", "degraded"]
    min_calls: int
    source: Literal["attempts", "metered"]
    calls: int
    failed: int
    window_minutes: int


class ExperimentAccessIn(BaseModel):
    enabled: bool
    note: str = Field(min_length=1, max_length=500)


# ---- 后台权限（ADR-0022）----


class Page[T](BaseModel):
    """分页结果（参考 foundation-platform 的 PageResult：list + total）。"""

    items: list[T]
    total: int


class MenuNodeOut(BaseModel):
    key: str
    label: str
    path: str | None
    children: list["MenuNodeOut"] = []


class PointOut(BaseModel):
    permission: str
    label: str
    domain: str
    grantable: bool


class CatalogMenuOut(BaseModel):
    key: str
    label: str
    path: str | None
    points: list[PointOut]
    children: list["CatalogMenuOut"] = []
    internal_control: bool


class RoleRef(BaseModel):
    id: uuid.UUID
    code: str
    name: str


class AccountEmployeeOut(BaseModel):
    id: uuid.UUID
    display_name: str
    department_id: uuid.UUID
    department_name: str
    status: str


class StaffAccountOut(BaseModel):
    id: uuid.UUID
    idp_subject: str
    username: str | None
    idp_roles: list[str]
    disabled: bool
    last_login_at: datetime | None
    created_at: datetime
    roles: list[RoleRef]
    employee: AccountEmployeeOut | None


class BuiltinRoleOut(BaseModel):
    code: str
    permissions: list[str]


class StaffRoleIn(BaseModel):
    code: str = Field(min_length=2, max_length=50)
    name: str = Field(min_length=1, max_length=100)
    remark: str | None = Field(default=None, max_length=500)
    data_scope: DataScope = DataScope.ALL
    permissions: list[str] = Field(default_factory=list, max_length=300)


class StaffRolePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    remark: str | None = Field(default=None, max_length=500)
    data_scope: DataScope | None = None
    permissions: list[str] | None = Field(default=None, max_length=300)


class StaffRoleOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    remark: str | None
    data_scope: DataScope
    permissions: list[str]
    scoped_permissions: list[str]  # 受数据范围约束的部门域功能点
    member_count: int
    updated_at: datetime


class AccountIdsIn(BaseModel):
    account_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)
