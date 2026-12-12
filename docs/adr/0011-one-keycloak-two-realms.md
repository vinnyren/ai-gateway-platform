# 一个 Keycloak、两个 Realm；员工也不登录 LiteLLM UI

身份统一由 Keycloak 承担：`staff` realm 联邦企业 IdP 并强制 2FA，`customer` realm 开放注册。门户只校验 OIDC JWT，按 realm 区分员工与成员，两类主体共用同一套令牌校验代码。员工不直接使用 LiteLLM UI：LiteLLM 免费 SSO 仅限 5 人，超出需 Enterprise 许可，且绕开门户会让管理操作逃过审计。LiteLLM UI 只留运维破窗账号，仅内网可达。

## Consequences

员工自助建令牌、看消费等能力须在门户中实现。白牌实例关闭 `staff` realm。
