# 事件总线首期用 Valkey Streams，不引入 Kafka 或 Celery

结算事件、审计 outbox、内容归档等异步工作用 Valkey Streams 消费组承载，定时任务用 APScheduler 加分布式锁。设计规模为峰值 200–2000 QPS，Valkey Streams 足够，且平台本已依赖 Valkey，少运维一种中间件；Celery 不是 asyncio 原生，与 FastAPI/LiteLLM 的异步模型割裂。事件发布与消费抽象为接口，量级超出时可替换为 Kafka 而不改业务代码。

## Consequences

Valkey 同时承担热路径计数与事件流，须用独立实例或至少独立 key 前缀并分别监控积压与内存。
