# 内部实验渠道靠三道硬规则与客户隔离：`exp/` 模型名、专用 access group、网络隔离

内部实验渠道（P3 起是 CLIProxyAPI 包装的订阅号池）一旦被客户组织调用到，就是法律风险和封号风险（方案 13 风险表「订阅号池误挂外部」，等级高）。LiteLLM 对同名模型的多个部署做负载均衡，`models` 为空的 key 或 team 能调用**全部**模型，包括挂了 access group 的模型（1.113 `check_model_access_helper`：空列表即全部放行）。所以只在 LiteLLM 上「把实验模型放进一个 access group」不够：客户令牌默认就是空列表。

P3 的取舍是三道互相独立、都写死在代码里的规则，任何一道单独生效都能挡住客户流量：

1. **名字**：内部实验渠道所服务的模型名必须以 `exp/` 开头，其他合规等级的渠道必须不以它开头（`gw_domain.catalog`，门户建渠道时校验）。于是实验渠道永远不会和对外模型同名，LiteLLM 的同名负载均衡不可能把客户请求分到实验渠道。价目表的售价模型（`models`）不得以 `exp/` 开头，客户组织的令牌白名单不得含 `exp/` 模型。
2. **授权**：投影器按合规等级写死部署的 access group：实验渠道只进 `internal-experiment`，其余只进 `gw-public`。客户组织的 team 投影为 `models=["gw-public"]`，部门的 team 为 `["gw-public"]`，开通实验权限的部门再加 `internal-experiment`。LiteLLM 的 team 模型检查在 key 之外独立生效，令牌白名单留空也只能拿到 `gw-public`。不在任何组里的部署（例如手工加的）对所有门户 team 都不可见。
3. **运行时与网络**：`gateway_ext` 的 pre-call 钩子对客户组织令牌请求 `exp/` 模型直接拒绝（不依赖 LiteLLM 授权的配置是否正确）。CLIProxyAPI 部署在独立命名空间，NetworkPolicy 只放行 LiteLLM 入站、只放行 DNS 与公网出站，可选专用节点（污点＋节点选择器）。

在此之外，`experiment-guard` 巡检任务定时核对三道规则在 LiteLLM 与 ClickHouse 里的实际状态（部署的组与名字、客户 team 的模型、客户组织的实验模型调用），发现违规即写审计并以非零退出触发告警；客户 team 被改坏时顺手按门户状态重投影。

## Considered Options

- **只用 access group**：LiteLLM 原生、改动最小，但客户令牌默认空白名单会穿透；必须同时给所有客户 team 设模型白名单，等于第 2 条。
- **只用名字前缀**：插件能挡住，但 LiteLLM 授权层不知道前缀，插件被绕过（例如配置漏挂回调）时无兜底。
- **实验渠道单独起一套 LiteLLM**：隔离最彻底，但要再维护一套部署、结算与留存链路，P3 PoC 阶段成本不成比例；路线复评后若转正可再拆。
- **合规等级允许事后修改**：运营方便，但「国内订阅→内部实验」或反向修改会让同一模型名在两种隔离规则间切换，历史用量也难解释。定为不可改，要换就新建渠道。

## Consequences

- 部门 team 从「不限模型」变为 `["gw-public"]`。升级时须先执行 `project-channels`（把门户渠道投影进 `gw-public`），再执行 `project-teams`；此前手工加在 LiteLLM 里、没有 access group 的部署会对门户令牌不可见，须改由门户渠道管理。
- 内部用户调用实验模型要写 `exp/` 前缀的模型名，与对外模型名区分；这正是想要的可见性。
- 新增合规等级或 access group 都要改代码并过评审，不能在界面上配置。
