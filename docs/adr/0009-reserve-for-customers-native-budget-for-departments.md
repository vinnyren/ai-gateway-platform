# 客户组织用预扣—结算—退差，部门用 LiteLLM 原生预算

客户组织是预付余额加授信额度，若事后扣费，并发流式请求会把余额打穿，因此在 LiteLLM 预调用钩子内用 Valkey 原子脚本预扣，结束后按实际用量结算并退差，PG 账本为权威。部门按成本价分摊，超支可事后处理，直接用 LiteLLM team 的 `max_budget` 与 `budget_duration` 即可，不走预扣。Valkey 不可用时客户组织请求拒绝（防资损），部门请求放行（LiteLLM 预算兜底）。

## Considered Options

- 把余额折算成 LiteLLM key 的 `max_budget`：`max_budget` 是累计花费上限，与可变余额语义不符，每次充值和扣费都要回写，有竞态。现只给 key 设宽松的日熔断上限作兜底。

## Consequences

对外 SLA 须写明「计费系统故障时暂停服务」。
