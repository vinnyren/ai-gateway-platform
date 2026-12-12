# Langfuse 经自有的「剥离内容」回调接入，不用 LiteLLM 内置开关

方案要求 Langfuse 只收元数据与内容引用 ID，不收调用正文；调用正文只存一份于对象存储（ADR-0004）。P1 对 LiteLLM 1.113.3 实测（真实 LiteLLM ＋ 假 OTLP 收集器，比对导出数据里是否出现提示词标记）发现，LiteLLM 自带的开关都达不到这个要求：

| 方式 | Langfuse 是否收到正文 | 本平台自己的回调能否拿到正文 |
|------|----------------------|------------------------------|
| `langfuse_otel` ＋ `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false` | 是（`langfuse.observation.input`、`langfuse.trace.input` 不受该开关控制） | 能 |
| 请求 metadata `mask_input` / `mask_output` | 是（只作用于 trace 字段） | 能 |
| 全局 `turn_off_message_logging` | 否 | **不能**：内容留存失效 |
| 给 Langfuse 回调单独设 `message_logging=False` | 否 | **不能**：LiteLLM 就地改写共享的 `model_call_details`，排在后面的回调只拿到脱敏内容，结果取决于回调顺序 |

因此由 `gateway_ext.observability.ContentFreeLangfuseLogger`（继承 MIT 核心的 `LangfuseOtelLogger`）接入：它把 LiteLLM 自己的「按副本脱敏」函数生成的副本交给父类，共享数据不动；同时关闭 OTel 内容捕获，去掉父类直接读取原始请求的 `raw_gen_ai_request` 子 span。两者缺一都会泄露正文。实测两种回调顺序下 Langfuse 都收不到正文，本平台回调都能拿到正文；token 用量、成本、令牌 metadata 照常上报。

未配置自托管地址时父类会默认发往 Langfuse Cloud，所以该模块在缺少 `LANGFUSE_OTEL_HOST`／`LANGFUSE_HOST` 时拒绝加载。

## Considered Options

- 只用 OTel Collector 在网关外过滤属性：要维护一份「哪些属性含正文」的清单，LiteLLM 升级新增属性时会悄悄泄露。
- 不接 Langfuse，只用 ClickHouse：失去链路追踪与评估能力，方案已选定 Langfuse。

## Consequences

- 本平台继承了 LiteLLM 的内部类 `LangfuseOtelLogger` 与脱敏辅助函数，升级 LiteLLM 时必须重跑派生镜像冒烟测试第 4 步（真实镜像 ＋ 假收集器检查导出数据不含提示词标记），它是这条约束的守卫。
- LiteLLM 的「单回调关闭消息记录会改写共享数据」是上游缺陷，修复后可以简化本实现，但守卫测试保留。
