from typing import Literal

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class HostedArtifact(BaseModel, frozen=True):
    """部署层声明的本机权重。业务表单只能选择，不能自行提供校验结果。"""

    base_url: str
    model: str
    kind: Literal[
        "small_chat", "large_chat", "transcription", "rerank", "image_generation", "embedding"
    ] = "small_chat"
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


def match_hosted(
    registry: tuple[HostedArtifact, ...], address: str | None, model: str
) -> HostedArtifact | None:
    return next(
        (
            item
            for item in registry
            if item.base_url == (address or "").rstrip("/") and item.model == model
        ),
        None,
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PORTAL_", env_file=".env", extra="ignore")

    env: str = "dev"
    personal_opencode: str = ""
    personal_origin: str = ""
    local_artifact: HostedArtifact | None = None
    local_replicas: tuple[HostedArtifact, ...] = ()

    def hosted(self) -> tuple[HostedArtifact, ...]:
        if self.env != "e2e" or not self.local_artifact:
            return ()
        return (self.local_artifact, *self.local_replicas)

    @property
    def simulated_gateway(self) -> bool:
        return self.env == "e2e" and not self.litellm_master_key.get_secret_value()

    # 内控模块（部门、员工、项目、部门预算、内容留存与调阅、成本分摊）。白牌实例关闭（ADR-0003）：
    # 这些接口返回 404，前端不显示内控后台；staff realm 只留给品牌运营人员
    internal_control_enabled: bool = True
    database_url: str = "postgresql+asyncpg://postgres@localhost:5432/portal"
    # 定时任务运行结果（maintenance_run）读出为指标的间隔（秒）
    scaling_file: str = ""
    ledger_drill_file: str = ""
    job_metrics_interval_s: float = 30.0
    valkey_url: str = "redis://localhost:6379/1"

    gateway_valkey_url: str = ""
    # 管理面只接受部署者预置的 HTTPS 服务引用，禁止将任意地址交给代理。
    gateway_targets: dict[str, str] = {}
    probe_collectors: dict[str, str] = {}
    probe_receipts_file: str = ""
    supplier_sources: dict[str, str] = {}
    subscription_bases: list[str] = []

    litellm_base_url: str = "http://localhost:4000"
    litellm_master_key: SecretStr = SecretStr("")

    # Keycloak staff realm（ADR-0011）
    # 仅在主身份源故障演练或处置时显式配置。备用主体 ID → 主身份源员工主体 ID。
    recovery_issuer: str = ""
    recovery_jwks_url: str = ""
    recovery_accounts: dict[str, str] = {}
    oidc_require_staff_mfa: bool = False
    oidc_issuer: str = "http://localhost:8080/realms/staff"
    oidc_audience: str = "portal"
    oidc_jwks_url: str = "http://localhost:8080/realms/staff/protocol/openid-connect/certs"
    # 前端（SPA）在两个 realm 里共用的公开客户端，授权码＋PKCE
    web_client_id: str = "portal-web"
    # 客户调用网关的公开地址（控制台「接入」示例）；为空时前端不显示具体地址
    langfuse_health_url: str = ""
    public_gateway_url: str = ""
    # Keycloak customer realm（客户组织成员）；issuer 为空表示不接受客户登录
    oidc_customer_issuer: str = ""
    oidc_customer_jwks_url: str = ""
    # 客户组织令牌在 LiteLLM 上的日熔断上限（方案 5.4 第二道闸，微元）：预扣失效时的兜底
    customer_key_daily_fuse_micros: int = 5_000_000_000
    # 离职断权同步（sync-staff）：Keycloak 根地址与 staff realm 内的只读服务账号客户端
    idp_admin_url: str = "http://localhost:8080"
    idp_realm: str = "staff"
    scim_url: str = ""
    scim_ca_file: str = ""
    scim_token: SecretStr = SecretStr("")
    idp_sync_client_id: str = "portal-sync"
    idp_sync_client_secret: SecretStr = SecretStr("")

    # 调用内容留存（方案 5.13）：调阅解密与加密销毁用，与 portal_worker 指向同一对象存储
    s3_endpoint: str = "http://localhost:8333"
    s3_bucket: str = "content"
    s3_region: str = "us-east-1"
    s3_access_key: str = ""
    s3_secret_key: SecretStr = SecretStr("")
    # 主密钥：id:base64(32 字节)[,id:base64...]；为空时调阅不可用（加密销毁不需要主密钥）
    content_kek: SecretStr = SecretStr("")
    content_transit_url: str = ""
    content_transit_token_file: str = ""
    content_transit_ca: str = ""
    content_retention_months: int = 6
    usage_archive_bucket: str = "usage-archive"
    retention_evidence_hours: int = Field(default=24, ge=1, le=8760)
    # 留存清理（方案 11.3）：PG 结算明细天数（历史在 ClickHouse）、内容安全命中记录月数
    usage_record_retention_days: int = 90
    moderation_retention_months: int = 6

    # 审计链尾锚点（方案 5.11）：同一对象存储里单独一个开启对象锁定的桶；为空则不锚定
    audit_anchor_bucket: str = ""
    # 锚点的 COMPLIANCE 保留期（天），与审计日志留存 3 年一致；0 表示不加锁（仅限测试）
    audit_anchor_retention_days: int = 1095

    # 成本分摊报表（方案 5.15）：读 portal_worker 写入的 ClickHouse 日汇总
    clickhouse_url: str = "http://localhost:8123"
    clickhouse_user: str = "default"
    clickhouse_password: SecretStr = SecretStr("")
    clickhouse_database: str = "usage"
    # 仅用于在报表中标注；切日由 portal_worker 的 WORKER_REPORT_TIMEZONE 决定，两者须一致
    report_timezone: str = "Asia/Shanghai"

    # 实名核验（方案 5.10）：manual＝全部人工审核；sandbox＝模拟核验，仅非生产环境
    kyc_provider: str = "manual"
    # 证件号加密主密钥（格式同 content_kek）与去重摘要密钥（≥32 字节）；任一为空则不接受实名提交
    kyc_kek: SecretStr = SecretStr("")
    kyc_digest_key: SecretStr = SecretStr("")
    kyc_daily_attempts: int = 5
    kyc_timeout_s: float = 10.0

    # 渠道凭证加密主密钥（格式同 content_kek，ADR-0018 / cleanroom/channels.md）；
    # 为空时不能保存或投影带凭证的渠道
    channel_kek: SecretStr = SecretStr("")
    channel_transit_decrypt_url: str = ""
    channel_transit_token: SecretStr = SecretStr("")
    channel_transit_ca_file: str = ""
    adapter_ca_file: str = ""

    # 资金入口（方案 5.8、7.3）。回调地址 = payment_notify_base_url + /api/v1/payments/<渠道>/notify
    payment_notify_base_url: str = ""
    payment_query_after_s: int = 300  # 回调未到多久后主动查单
    payment_close_after_s: int = 86_400  # 未付款多久后本地关单
    # 支付宝（RSA2）：应用私钥、支付宝公钥；app_id 为空表示不启用
    alipay_app_id: str = ""
    alipay_private_key: SecretStr = SecretStr("")
    alipay_public_key: str = ""
    alipay_gateway_url: str = "https://openapi.alipay.com/gateway.do"
    # 微信支付 v3：商户私钥与证书序列号、微信支付公钥及其编号、APIv3 密钥；mchid 为空表示不启用
    wechat_mchid: str = ""
    wechat_appid: str = ""
    wechat_serial_no: str = ""
    wechat_private_key: SecretStr = SecretStr("")
    wechat_platform_public_key: str = ""
    wechat_platform_serial: str = ""
    wechat_apiv3_key: SecretStr = SecretStr("")
    wechat_base_url: str = "https://api.mch.weixin.qq.com"
    # 模拟渠道：仅 env 不是 prod 时可用，密钥为空表示不启用
    local_clearing_socket: str = ""
    local_lab_socket: str = ""
    payment_sandbox_secret: SecretStr = SecretStr("")
    # 对公转账凭证：同一对象存储里单独一个桶
    voucher_bucket: str = "payment-vouchers"
    voucher_max_bytes: int = 5 * 1024 * 1024

    # 短信（白牌交付，gw_sms＝sms4j 的 Python 移植）。厂商配置为 JSON 数组（含密钥，放在 Secret），
    # 每项 {"supplier": "alibaba|tencent|huawei|baidu|ctyun|yunpian", "config_id", "weight",
    #  "access_key_id", "access_key_secret", "signature", "templates": {业务模板名: 模板 ID}}。
    # 为空：非生产用不发送的 memory 厂商，生产视为未配置（验证码接口 503，通知记为 skipped）
    sms_suppliers: SecretStr = SecretStr("")
    # 单号码限额（gw_sms Restricted）；验证码有效期与错误次数
    sms_daily_limit: int = 10
    sms_minute_limit: int = 1
    sms_code_ttl_s: int = 300
    sms_code_max_attempts: int = 5
    # 通知投递失败的重试次数（send-sms 任务，间隔逐次加倍）
    sms_max_attempts: int = 5

    # 通知邮件（方案 5.9、5.14）：出账、逾期停用、违规冻结时发给组织管理员的已验证邮箱。
    # smtp_host 为空表示不发邮件（站内信照写，邮件记为 skipped）。
    # smtp_security：ssl（465 隐式 TLS）、starttls（587）或 none（仅限集群内中继）
    duty_mailboxes: dict[str, str] = {}  # 排班登记名 → SMTP 收件地址，地址不下发前端
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_security: str = "ssl"
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from: str = ""
    smtp_timeout_s: float = 15.0
    email_max_attempts: int = 5
    # 发件人显示名与邮件正文里的产品名（白牌：与 brand.name 一致）
    brand_name: str = "AI 网关"
    # 客户控制台地址，写在邮件末尾，为空则不写
    console_url: str = ""
    # 阈值提醒（notify-alerts 任务）：没有授信的组织可消费余额低于阈值（组织可自设，
    # 此为默认，0 关闭）；有授信的组织授信已用到额度的这个比例；套餐到期前这么多天
    low_balance_threshold_micros: int = Field(default=10_000_000, ge=0)
    credit_alert_ratio: float = Field(default=0.8, gt=0, le=1)
    plan_expiry_notice_days: int = Field(default=3, ge=1, le=30)
