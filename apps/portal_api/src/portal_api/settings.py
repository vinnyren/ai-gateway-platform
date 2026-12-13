from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PORTAL_", env_file=".env", extra="ignore")

    env: str = "dev"
    database_url: str = "postgresql+asyncpg://postgres@localhost:5432/portal"
    valkey_url: str = "redis://localhost:6379/1"

    litellm_base_url: str = "http://localhost:4000"
    litellm_master_key: SecretStr = SecretStr("")

    # Keycloak staff realm（ADR-0011）
    oidc_issuer: str = "http://localhost:8080/realms/staff"
    oidc_audience: str = "portal"
    oidc_jwks_url: str = "http://localhost:8080/realms/staff/protocol/openid-connect/certs"
    # Keycloak customer realm（客户组织成员）；issuer 为空表示不接受客户登录
    oidc_customer_issuer: str = ""
    oidc_customer_jwks_url: str = ""
    # 客户组织令牌在 LiteLLM 上的日熔断上限（方案 5.4 第二道闸，微元）：预扣失效时的兜底
    customer_key_daily_fuse_micros: int = 5_000_000_000
    # 离职断权同步（sync-staff）：Keycloak 根地址与 staff realm 内的只读服务账号客户端
    idp_admin_url: str = "http://localhost:8080"
    idp_realm: str = "staff"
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
    content_retention_months: int = 6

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
