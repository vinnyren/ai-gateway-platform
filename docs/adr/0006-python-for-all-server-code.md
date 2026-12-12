# 服务端统一使用 Python，前端使用 TypeScript

LiteLLM 是 Python 实现，客户组织的预扣必须在请求转发上游之前完成，只有同语言才能以插件形式在 LiteLLM 进程内执行，省掉一跳网络与一套跨语言契约。因此门户、worker、插件与领域逻辑全部用 Python，前端用 TypeScript，语言数封顶为 2；Keycloak（Java）、CLIProxyAPI（Go）等只部署不开发。同一份领域代码同时用于插件中的预扣估算和 worker 中的最终结算，两边算法不会分叉。

## Considered Options

- Go 写门户：吞吐更好、二进制交付方便，但预扣只能改为事后异步扣费，并发流式请求会打穿预付余额。

## Consequences

数据面吞吐受 Python 限制。若 P1 压测证明扩容成本不可接受，退路是换数据面（Bifrost/Higress）并把插件改写为外置鉴权服务，领域逻辑不变。
