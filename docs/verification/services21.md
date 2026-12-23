# 内容审核、误判申诉和语义缓存联调

2026-12-20 在 macOS 的本机隔离环境中执行。测试只用合成文本和临时身份。PostgreSQL、Valkey、ClickHouse 和 Qdrant 使用单独容器，端口仅绑定 127.0.0.1。门户测试台使用测试身份提供方和内存版 LiteLLM 管理接口。外审探测单独转交网关的真实管理路由，向量实验单独运行 LiteLLM 1.113.3 原生 Qdrant 缓存。

## SEC-04 内容审核与申诉

1. 运营人员打开“内容安全 → 双向检测与版本管理”，选择客户、输入替换和输出拦截，再勾选送审。点击“试验规则并探测外审”。仅固定文本“今天是晴天。”会送到指定审核服务，表单试样仅用于本地预览。两个方向都通过才返回耗时。无服务、误拦或者故障时，新试验无法授权发布。试验仍与操作人、版本、策略和 30 分钟期限绑定。
2. 发布后核对“已送达共享配置”。本次浏览器测试使用真实 Valkey 中的版本，分别用两个组织调用网关审核钩子。范围内的合成自我介绍被整段替换，带“内部草案”的输出被拦截。范围外两项均放行。worker 落库后按组织筛选可见两项事件及调用 ID，最后按历史策略重新试验并发布回退。
3. 本机审核服务独立进程对工号、自我介绍、仅输出适用的内部标识执行规则。HTTP 直测 5 条正反样本和非法阶段校验通过。网关测试将输出风险词分到两个流块，未下发风险内容，返回 `content_filter`。结算回调保留预扣号，已释放输出量为 0。网关单独拒绝未授权探测。
4. 客户管理员打开“调用明细 → 查看违规记录 → 申诉”。合规或平台管理员在审批中心核对事件快照并复核。每个事件只提交一次，其他组织不能代提。批准仅从自动冻结计数排除该事件，保留原记录。已冻结组织仍走既有审批解冻，申诉不会自动冲账。浏览器验证提交、审批和状态回读，API 用例验证越权、重复及批准前后的计数。

## SEC-05 注入与敏感数据

- 本地支持姓名字段、手机、证件、邮箱和中英文提示注入。补测带分隔符手机、跨片段指令、工具返回值、流式分片及姓名替换。
- 已启用外审后，故障默认拒绝输入并截断输出，服务故障不记违规。显式选择“仅用本地规则并留痕”时，命中本地规则仍执行已选处置，并同时记录“外部服务降级”。未命中时记录降级并放行。网关指标 `gw_content_review_total` 按输入、输出及通过、命中、异常计数，管理探测不计入。
- 部署方需核准审核端点、送审范围和身份，严格启动要求 HTTPS。合成本机服务仅验证接口和规则，不能推断通用实体识别准确率、第三方审核覆盖率或外部服务等级。

## RT-09 语义缓存

在“网关配置中心 → 响应缓存”核对已登记主体，选择目标 Qdrant 语义缓存、相似度阈值和已预置后端，填写有效期，仿真并经另一人审批。只选目标仅保存计划。门户浏览器测试验证后端切换、审批、移动端和恢复，管理接口由测试台代替。以下数据来自独立的原生缓存实验，使用实际策略生成的配置、中文 640 维句向量和 Qdrant v1.14.1。

| 查询或操作 | 实测 |
| --- | --- |
| “如何重置密码”后问“请问如何重置密码” | 余弦相似度 0.97639596，95% 阈值命中，同一响应 ID 且上游总计仅 1 次 |
| “怎么开具发票” | 0.91964483，首次 75% 阈值发生误命中，调到 95% 后未命中 |
| 同题换组织、换令牌、换终端用户 | 各自无候选。未授权主体不调用句向量服务 |
| 相同范围 4 个冷启动并发同题 | 1 次 miss、3 次 hit、3 次等待、0 超时，实际仅 1 次上游调用 |
| 计价 | 本次输入本地分词估算为 14，缓存读取量 14，生成量和渠道成本均为 0。测试读取单价每个 token 1 微元，按次费 5 微元，结果 19 微元 |

原生语义命中复用了旧响应中的用量，现由网关把本次输入估算量写入预扣信息，成功命中才按缓存读取量计价。实验把真实命中标志和响应转换到标准日志结构，调用正式结算事件及计价函数。文本统计上游根据输入计算字数并生成唯一 ID，未连接商业模型或真实支付账本。测试阈值只对这组样本有效。

同进程合并限同一隔离范围、同一完整问题，最多等待 2 秒，最多登记 2048 组。每个请求仍独立核验缓存、审核与计量。时限到达后各自继续，配置或时间桶变更时禁用此次缓存。合并使用固定版本 LiteLLM 后台写任务集合，升级需重新验证。路由页显示当前进程的请求、命中、等待和超时累计数。不存在跨副本合并保证。存储方还需设置集合清理周期，部署前需核准嵌入模型、主体授权及数据留存。未实连 Redis 或 Valkey 向量模块。

## 验证记录

- 85 项定向 Python 检查通过，包含申诉、冻结、预览发布、实际外审、流式截断、并发等待、计价、路由投影与 OpenAPI 校验。出现 8 条 Pydantic 和 OpenTelemetry 依赖警告。21 个变更 Python 文件通过 Ruff 和 mypy。
- 前端类型检查与 Vite 构建通过，保留既有大分包提示。修正了估算截断记录含部分缓存读取量时误显示为语义命中的问题，调用列表复验通过。
- Playwright 的客户调用明细、外审联动、客户申诉、阈值筛选、版本回退通过。路由场景曾在并行跑数据库测试时等待仿真报告超时，随后在独立测试台单独复验通过（用例耗时 27 秒）。共 6 条浏览器场景分次通过。
- 早期并行启动两份测试台时出现端口冲突，复验已改由 Playwright 启动单一测试台，按端口分配独立 Valkey 库。原生向量实验改用空白临时内存卷，避免磁盘写入延迟影响检索验证。

## 复现

在项目根目录使用已安装锁定依赖的 Python 3.12 环境和前端依赖。使用独立的空闲测试端口。测试台会清空指定的 Valkey 测试库，不得使用共享实例。以下命令适用于 Bash 或 zsh，向量实验还需要本机 Swift 和 NaturalLanguage 中文句向量资源。

```bash
export PATH="$PWD/.venv/bin:$PATH" LITELLM_LOCAL_MODEL_COST_MAP=True
export PYTHONPATH="$PWD/packages/gateway_ext/src:$PWD/packages/contracts/src:$PWD/packages/domain/src:$PWD/packages/sms/src:$PWD/apps/portal_api/src:$PWD/apps/portal_worker/src"
export E2E_REVIEW_PORT=38306 E2E_VECTOR_PORT=38307 E2E_QDRANT_PORT=38308
export E2E_PORT=38309 PW_SYSTEM_CHROME=1
export E2E_ADMIN_URL=postgresql://postgres:sh21demo@127.0.0.1:38301/postgres
export E2E_VALKEY_URL=redis://127.0.0.1:38302/9 E2E_CLICKHOUSE_URL=http://127.0.0.1:38303
export PORTAL_TEST_ADMIN_URL="$E2E_ADMIN_URL" PORTAL_REQUIRE_DB=1
export PORTAL_VALKEY_URL=redis://127.0.0.1:38302/14 WORKER_TEST_VALKEY_URL=redis://127.0.0.1:38302/15
export WORKER_TEST_CLICKHOUSE_URL="$E2E_CLICKHOUSE_URL"
docker run --rm -d --name sh21service-pg -p 127.0.0.1:38301:5432 -e POSTGRES_PASSWORD=sh21demo postgres:17-alpine
docker run --rm -d --name sh21service-vk -p 127.0.0.1:38302:6379 valkey/valkey:8
docker run --rm -d --name sh21service-ch -p 127.0.0.1:38303:8123 -e CLICKHOUSE_SKIP_USER_SETUP=1 clickhouse/clickhouse-server:25.8
docker run --rm -d --name sh21service-ram --tmpfs /qdrant/storage:rw,size=256m -p 127.0.0.1:38308:6333 -e QDRANT__TELEMETRY_DISABLED=true qdrant/qdrant:v1.14.1
export E2E_VECTOR_BINARY="$(mktemp -d)/sentence-embedding"
swiftc tools/e2e/sentence_embedding.swift -o "$E2E_VECTOR_BINARY"
python tools/e2e/review_service.py &
review_pid=$!
python tools/e2e/semantic_service.py &
vector_pid=$!
python tools/e2e/semantic_lab.py
python -m pytest -q packages/gateway_ext/tests/{test_moderation_gate,test_usage,test_routing_runtime,test_hooks,test_inference_contract}.py apps/portal_api/tests/{test_moderation_api,test_routing_policy,test_openapi}.py
(cd apps/portal_web && pnpm build && pnpm e2e services.e2e.ts staff-organizations.e2e.ts customer-console.e2e.ts routing.e2e.ts --grep '申诉|独立审核|增强审核|调用列表空态|内容安全阈值|网关配置仿真')
kill -TERM "$review_pid" "$vector_pid"
docker stop sh21service-pg sh21service-vk sh21service-ch sh21service-ram
rm -f "$E2E_VECTOR_BINARY"
```
