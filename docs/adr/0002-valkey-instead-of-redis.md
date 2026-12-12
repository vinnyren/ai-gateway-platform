# 用 Valkey 替代 Redis

Redis 自 7.4 起改为 RSALv2/SSPL，Redis 8 增加 AGPLv3 选项，与「零商业许可、不引入 AGPL」约束及白牌/私有化交付冲突。我们选用 Valkey（BSD-3，协议兼容 Redis 7.2）承载 LiteLLM 路由与限流状态、预扣脚本和事件流。文档与代码中「Redis」一词指协议，部署产物一律是 Valkey。

## Considered Options

- 锁定 Redis 7.2.x（最后的 BSD 版本）：已停止特性演进，安全补丁周期有限。
- 接受新版 Redis 许可：与约束冲突。

## Consequences

PoC 需验证 LiteLLM 与预扣 Lua 脚本在 Valkey 上行为一致。
