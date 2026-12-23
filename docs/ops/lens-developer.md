# Lens 开发者工作台

在管理后台打开「Lens 开发者」或 `/admin/lens`。这里按 [LiteLLM Lens 开发者视图](https://docs.litellm.ai/docs/proxy/lens)和[失败模式调查](https://docs.litellm.ai/blog/lens-failure-patterns)实现门户自己的追踪、评测和调查流程。网关沿用仓库锁定的 LiteLLM 1.113.3。门户不要求单独安装上游 Lens 服务，也不执行用户提交的脚本。

## 部署和权限

1. 使用当前版本升级 PostgreSQL 至 Alembic head，包含 `0033_lens`。在 worker 镜像执行 `python -m portal_worker migrate-clickhouse`，逐副本确认有 `0016_request_trace` 和 `0017_lens_span`。门户所用 ClickHouse 账号需要读取追踪和用量、写入 `lens_span`。应用代码不为该账号授予建表或修改 TTL 权限。
2. 使用更新后的 API 和前端。员工需持有全局 `observability:read`。导入、标记、写入版本与数据集、发布、调查、调度和评测还需 `integration:manage`。接口按员工身份域拦截客户，读写及已认证请求的权限拒绝均有 `lens.*` 审计。未登录、无效令牌由现有身份校验拒绝。
3. 在使用同一门户配置的 API 镜像中运行 `python -m portal_api.lens_worker`。也可每分钟调度 `python -m portal_api.lens_worker --once` 处理所有到期任务。常驻进程空闲时每 30 秒检查。多副本通过 PostgreSQL 行锁和 SKIP LOCKED 领取任务。未启动进程时仍可手动调查。
4. 写入追踪和线上调用前先在测试环境验证身份、费用币种、保留边界和网关额度。生产环境使用 HTTPS，限制发往门户的请求体大小，关闭代理请求体与认证头日志。回退应用时先停止调查进程，保留追踪、样例和审计表。Alembic 降级会删除本模块数据。

## 接入追踪

网关已有请求和上游尝试直接来自 `request_trace`。网关追踪编号与「模型用量观测」的请求摘要相同。入口成本复用请求链的唯一性校验，重复或未匹配的调用不补零。页面接受深链接 `/admin/lens?trace=<32位小写十六进制编号>&span=<16位步骤编号>`，后一个参数可省略。网关请求与外部 OTel 记录分别标识来源，重号时拒绝拼接。

外部应用通过可信采集器向 `POST /api/v1/lens/v1/traces` 发送 [OTLP/HTTP](https://opentelemetry.io/docs/specs/otlp/) 的 ExportTraceServiceRequest。使用员工 Bearer 令牌，由可信环境管理和轮换，不要下发给终端用户。请求可用 `application/json` 或 `application/x-protobuf`，支持 gzip。每批最多 1,000 步，压缩前后均不超过 2 MiB。时间戳使用 Unix 纳秒，追踪编号和步骤编号不能为全零。导入文件时可使用页面「接入智能体追踪」。以下命令只在本机生成合成文件。

```sh
python - <<'PY' > demo-traces.json
import json, secrets, time
end = time.time_ns()
span = {
    "traceId": secrets.token_hex(16),
    "spanId": secrets.token_hex(8),
    "name": "chat",
    "startTimeUnixNano": str(end - 6000000000),
    "endTimeUnixNano": str(end),
    "status": {"code": 2},
    "attributes": [
        {"key":"gen_ai.request.model","value":{"stringValue":"demo-model"}},
        {"key":"gen_ai.usage.input_tokens","value":{"intValue":"120"}},
        {"key":"gateway.cost_micros","value":{"intValue":"360"}}
    ]
}
print(json.dumps({"resourceSpans":[{"scopeSpans":[{"spans":[span]}]}]}))
PY
```

只保存标识、会话摘要、操作类型、允许格式的模型与工具名、时间、错误标记、消息角色序列、用量和微元成本。会话摘要取 `gen_ai.conversation.id` 或 `session.id` 哈希前 16 位，缺失时取追踪编号前 16 位。模型和工具分别读取 `gen_ai.request.model` 或 `gen_ai.response.model`、`gen_ai.tool.name`。用量读取 `gen_ai.usage.input_tokens` 和 `gen_ai.usage.output_tokens`。导出前请清理标识字段中的敏感数据。消息正文、工具参数、状态文本、自由属性和身份不入库。需要调阅原文时走既有内容调阅审批。

OTel 表按步骤开始时间设置 14 天 TTL，物理删除由 ClickHouse 后台合并完成。查询实时排除超过 14 天的记录。原有网关记录仍使用自身生命周期。PostgreSQL 的信号、调查索引、版本与合成样例、汇总评测和审计不会随追踪 TTL 消失，证据链接在步骤过期后提示不可用。

## 调查与处置

1. 选择时间、模型、追踪前缀或会话摘要。打开时间线查看父子关系、相对起点、调用耗时和缺失指标。可标记质量、安全、错误、慢调用或重复工具信号。
2. 在「信号与调查」设置回看小时数及慢调用阈值。规则按失败步骤、达到阈值的步骤、同一工具第三次出现检出候选。可选模型评审并行度为 4，每条追踪传入前 32 个候选的编号、异常类型、步骤类型、耗时和失败标记。模型只能返回候选编号。非法引用拒绝整次调查。调查再次读取原步骤验证规则，将结果按异常、模型和步骤归并，每组保存最多 5 条证据。点击证据定位步骤，点击「转为护栏」进入用量洞察处置。
3. 手动规则调查最多 1,000 条追踪，模型评审最多 20 条，记录前 30 组发现，截断时页面提示。创建定时调查后立即到期，按回看时长循环。定时任务固定采用本地规则，不产生自动模型费用。追踪存储故障时记录失败并在 5 分钟后重试。可在页面暂停和恢复。

## 版本与评测

模板至少包含一个 `{{input}}`。保存同名模板生成新版本，模型和温度一并固定。预览只替换文本。发布与回滚均为追加的发布记录，服务端校验上次生效的版本，冲突返回 409。应用使用员工只读身份调用 `GET /api/v1/lens/prompts/{name}/live` 按名称读取模板、模型及温度，下一次读取生效。已有应用需接入此读取接口才会使用这些版本。

从追踪存入数据集时只关联编号，另填合成输入和预期答案。模板与样例面向所有具备全局观测权限的员工，禁止录入客户正文或凭证。每组最多 100 个样例。离线模式按编号升序提交全组配对答案、耗时和成本。在线模式最多 20 个样例，同一组分别执行基线和候选版本。答案去除首尾空白后精确匹配，P95 采用最近秩，成本以整数微元求和，缺少任一成本时为未知。低于最低正确率或基线、超过延迟或成本上限、设有成本上限但成本未知，都会阻止通过。只保存版本引用、样例编号、错例编号、阈值和汇总指标，模型回答不入库。

### 启用预算网关

缺少以下配置时仅使用离线评测和本地规则。通过部署环境分别注入 API 进程，禁止在前端、模板和仓库中保存密钥。

| 变量 | 用途 |
| --- | --- |
| `PORTAL_LENS_GATEWAY_URL` | 可信网关 HTTPS 根地址，不带查询参数和末尾的 /v1。只访问该地址的 /v1/chat/completions，不跟随重定向。 |
| `PORTAL_LENS_GATEWAY_KEY` | 限定模型、设置硬预算与速率上限的专用虚拟 Key。不得使用管理主密钥。 |
| `PORTAL_LENS_MODELS` | 允许的评测与评审模型别名，逗号分隔，需与专用 Key 一致。 |
| `PORTAL_LENS_DAILY_CALLS` | 全站 UTC 自然日评测与评审合计次数，默认 100，0 禁止。 |

API 在发送前以 PostgreSQL 原子预占调用次数，失败不自动退还。每次最多生成 256 Token，单次超时 20 秒，不自动重发。线上评测按样例和版本依次调用，应给反向代理足够的读取时间。网关按虚拟 Key 管控实际金额。确认网关的 `x-litellm-response-cost` 使用本平台的人民币元口径后启用。页面将该值乘以一百万换算为微元，不执行外汇换算。该头缺失时不推测金额。评测门禁的成本阈值在执行完毕后判定，不替代 Key 的消费上限。

### PR 门禁

[工作流](../../.github/workflows/lens-gate.yml)默认关闭。发布前将候选模板命名为 `pr-<40位小写PR头提交哈希>`，选择基线和数据集运行在线评测。页面可用相同基线、数据集和阈值检查。每次变更提交、更新候选或新增样例后需重新评测。工作流仅检查真实在线结果，不执行提交中的代码，不调用计费模型。提交与模板的关联由发布人按命名约定建立，工作流不会自动从补丁构造模板。

在受保护的 `lens-gate` 环境配置只读员工令牌 `LENS_STAFF_READ_TOKEN` 并按有效期轮换。设置 `LENS_PORTAL_URL`、`LENS_DATASET`、`LENS_BASELINE_ID`、`LENS_MIN_QUALITY`、`LENS_MAX_P95_MS`、`LENS_MAX_COST_MICROS`。确认保护规则和审批人后，将仓库变量 `LENS_GATE_ENABLED` 设为 `true`，把该检查设为目标分支的必需检查。若首次 PR 事件早于评测完成，完成后重新运行检查。

`GET /api/v1/lens/gates/{sha}` 按提交最新候选版本、指定基线和数据集读取最新在线评测。接口返回的 `passed` 必须严格为 true。无匹配记录、样例变化、评测本身未通过、成本未知或任一 CI 指标不合格均返回 false。

## 本地验证

- 执行 `pytest -q apps/portal_api/tests/test_lens.py`，使用隔离 PostgreSQL、ClickHouse。网关使用 HTTP 替身，覆盖配对生成、每日额度、评审引用与门禁逻辑。
- 在前端目录执行 `pnpm build` 和 `pnpm e2e lens.e2e.ts`，测试基础设施同[现有验收说明](../verification/delivery.md)。使用独立的 Valkey 测试库。真实 Chrome 验证导入、筛选、分页、时间线、标记、调查、调度、证据、样例、发布回滚、离线评测及门禁。付费动作只测试确认弹窗和取消，临时注入模型白名单。
- 真实模型费用、生产部署和远端 GitHub Actions 需要单独验收。
