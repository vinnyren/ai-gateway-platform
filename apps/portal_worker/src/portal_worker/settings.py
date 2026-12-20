import socket

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WORKER_", env_file=".env", extra="ignore")

    # 与 LiteLLM 插件写入的是同一个实例（插件侧变量为 GATEWAY_VALKEY_URL）
    valkey_url: str = "redis://localhost:6379/0"
    consumer_group: str = "portal_worker"
    consumer_name: str = socket.gethostname()

    clickhouse_url: str = "http://localhost:8123"
    clickhouse_user: str = "default"
    clickhouse_password: SecretStr = SecretStr("")
    clickhouse_database: str = "usage"
    # 多副本部署的集群名（Altinity Operator 中 CHI 的 cluster 名）；空为单机。
    # 只影响迁移：非空时用量库建为 Replicated 库、表用 Replicated*MergeTree
    clickhouse_cluster: str = ""
    # 配置的副本数；迁移等全部副本进入集群后才建库（0 表示以 remote_servers 为准）
    clickhouse_replicas: int = 0

    batch_size: int = 500
    # Streams 积压指标的采样间隔（秒）
    metrics_interval_s: float = 15.0
    block_ms: int = 1000
    # 其他消费者崩溃后，其未确认消息闲置超过此时长即被接管
    claim_idle_ms: int = 300_000

    # ---- 用量日汇总（成本分摊报表，方案 5.15）----
    # 报表按此时区切日；更改后须用 rollup-usage --since 重算全部历史
    report_timezone: str = "Asia/Shanghai"
    rollup_days: int = 3
    # 用量明细在 ClickHouse 留的月数（方案 11.3），之后由 archive-usage 归档到对象存储的
    # usage_archive_bucket（与内容归档同一对象存储、不同的桶；桶的长期留存由运维配置）
    usage_detail_months: int = 13
    usage_archive_bucket: str = "usage-archive"
    # 审计日志从门户 PostgreSQL 复制到 ClickHouse 的间隔（秒）
    audit_mirror_interval_s: float = 60
    # 门户已发布价目表同步为 Valkey 售价快照的间隔（秒）
    price_sync_interval_s: float = 15

    # ---- 客户组织预扣兜底（方案 5.5）----
    # 用 PG 账本重建 Valkey 余额副本的间隔（秒）：开户、冻结、调账也靠它带到网关
    balance_sync_interval_s: float = 15
    # 处理到期预扣（回调丢失）的间隔（秒）
    hold_sweep_interval_s: float = 60
    # 回调丢失时按 SpendLogs 补结算；空表示不查（只释放到期预扣）
    litellm_base_url: str = ""
    litellm_master_key: SecretStr = SecretStr("")
    rollup_interval_s: float = 600.0

    # ---- 内容留存（方案 5.13）----
    # 关闭只用于没有对象存储的开发环境；生产必须开启（客户组织调用一律留存）
    content_archive: bool = True
    # 门户库：content_key 表（数据密钥）由 portal_api 的迁移创建
    database_url: str = "postgresql+asyncpg://postgres@localhost:5432/portal"
    s3_endpoint: str = "http://localhost:8333"
    s3_bucket: str = "content"
    s3_region: str = "us-east-1"
    s3_access_key: str = ""
    s3_secret_key: SecretStr = SecretStr("")
    # 主密钥：id:base64(32 字节)[,id:base64...]，第一把用于新密钥，其余只解旧密钥
    content_kek: SecretStr = SecretStr("")
    content_transit_url: str = ""
    content_transit_token_file: str = ""
    content_transit_ca: str = ""
    content_batch_size: int = 50
