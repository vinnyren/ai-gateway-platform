# 门户客户管理

在管理工作台进入「客户管理」(`/admin/customer-management`)。门户的客户组织、成员和令牌是归属依据。已有客户可直接编辑组织别名，成员标识默认采用成员 UUID。可选团队只在本组织内分组。旧版[下游客户](downstream-customers.md)继续作为独立实验入口，绑定给该入口的应用令牌应专用。

## 角色和生命周期

| 操作 | 全局权限 |
| --- | --- |
| 查看目录、隔离记录和回执 | `customer_org:read` |
| 建立待开户组织及首位管理员、修改归因、管理团队、开户 | 另需 `customer_org:open` |
| 变更成员、停用成员、关闭组织 | 另需 `customer_org:open` 和 `member:manage` |
| 分配预算、期中重置 | 另需 `credit:approve` |
| 用量、成本、账单导出 | 另需 `ledger:read` |

开户仍需合规开关和既有实名流程。开户投影为 `org-<组织 UUID>` Team，签发的 Key 携带组织、成员和令牌 ID。成员停用会吊销该成员的令牌。关闭组织需先处理余额、授信、有效订阅和非正常状态，关闭会吊销所有令牌，保留财务与审计记录。

## 归因和预算

携带客户成员的 Bearer 令牌，同时传入以下头。团队编号可省略。同一请求内可将三个头的前缀统一换成 `x-litellm-`。

```http
x-shuheng-customer-org-alias: acme
x-shuheng-customer-member-id: alice
x-shuheng-customer-team-id: service
```

网关先按密钥摘要查询门户映射，再核对引擎鉴权得到的实际 Team 和 Key 元数据。门户归因头在进入 LiteLLM 客户层前移除。默认可按令牌持有人归因，开启强制校验后缺少归因头会返回 403 `customer_unattributed`。隔离队列只展示已核实的主体、时间和原因，最多保留最近 1,000 条。拒绝发生在推理前，没有待补记的消费。

组织和成员限额在[原子预扣](adr/0009-reserve-for-customers-native-budget-for-departments.md)中一同执行。成员名下多把 Key 共用额度。金额按微元记录，套餐覆盖的调用不占余额预算。超出预扣预算返回 402 `customer_budget_exceeded`，超过固定分钟内的请求数或预估 Token 总量返回 429 `customer_rate_exceeded`。自然日和自然月使用北京时间。仅改金额沿用本期累计，期中重置创建新版本，重试复用操作号。报表使用原预扣时刻关联组织预算、成员预算和价目版本，数据来自门户保留的结算明细。旧数据或已失去预扣的回调使用事件时间。

## 生效与通知

先升级门户数据库至 `0035`，部署匹配的 worker、网关和门户。worker 在余额同步时发布预算规则、已结算金额和身份映射，默认间隔 15 秒。新配置和新 Key 要等下一次同步。身份映射有效期 120 秒，过期后带归因头的请求会被拒绝。预算运行状态和队列使用与预扣相同的 Valkey。

在网关配置 HTTPS 的 `GATEWAY_CUSTOMER_WEBHOOK_URL` 和至少 32 字节的 `GATEWAY_CUSTOMER_WEBHOOK_SECRET`。门户只管理组织和成员对应的通知开关。预算耗尽或无法覆盖预扣时，每个主体、版本、自然周期至多入队一次。事件含 `scope`、`entity_id`、`org`、`version`、`window`、`spend_micros`、`budget_micros` 和 `timestamp`。接收端按原始请求体校验 `x-gateway-signature` 的 HMAC-SHA256 签名，按 `idempotency-key` 去重。网关对超时、限流和服务端错误最多尝试三次，最近 100 条回执可在「隔离与通知」中检查。签名网关未就绪时事件保留在待发送队列。
