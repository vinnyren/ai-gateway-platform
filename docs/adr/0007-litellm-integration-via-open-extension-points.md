# LiteLLM 只经三个开源扩展点集成，不 fork、不用 enterprise

LiteLLM 只承担流量、硬预算与计量。集成面限定为 Admin API、CustomLogger 钩子与 `config.yaml`：门户是主体、令牌、渠道的唯一来源，LiteLLM 中的 team/key/deployment 只是投影。不 fork、不改源码、不 import `litellm_enterprise` 或 `enterprise` 目录、不配置 `LITELLM_LICENSE`；门户不直接读写 LiteLLM 的数据库表。这样既守住零商业许可约束，又让每周发版的 LiteLLM 升级只需过契约测试。

## Consequences

LiteLLM Enterprise 提供的 SSO、审计、SCIM、IP 白名单等全部由门户自建。镜像按 digest 锁定，每月最多升级一次；对 LiteLLM 内部对象的读取集中在一个适配器模块。
