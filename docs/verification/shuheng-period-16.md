# 枢衡 v1.9 剩余 16 项验收

2026-12-21 · 业务版本 `195f0fe` · [统一管理后台](http://localhost:8890/admin) · [功能索引](http://localhost:8890/demo)

[上轮 36 项报告](shuheng-real-36.md)中剩余 6 项部分验证和 10 项外部验收，按原优先级逐项复测。6 项已取得对应场景的本地证据，其中 2 项使用本机服务、4 项在隔离账期或受控清算环境完成。**10 项已验证本地可运行的环节，仍须外部验收。** 不能据此判断整个平台已通过生产验收。

- 本机使用真实进程、网关、存储和账本。隔离测试允许调整业务日期、使用测试身份和回单。没有真实支付、外发通知、采购、供应商充值或个人套餐新请求。
- 业务操作通过后台完成，测试用浏览器操作表单。运维层仍须安装模型、托管密钥、配置连接和报告来源。故障注入、日历推进和独立的数据核对不开放给业务角色。
- 用例代号对应[通过的浏览器跟踪](shuheng-period-16/runs.json)及[独立浏览器专项](shuheng-period-16/browser-checks.json)。HPA 和 restore 分别见[伸缩事件](shuheng-period-16/scaling-gateway.json)与[恢复记录](shuheng-period-16/ledger-restore.json)。链接默认指向持久演示环境，隔离账单不会出现在该环境。

## P0

| 编号 | 后台入口 | 结论 | 验证结果及余项 | 用例或证据 |
| --- | --- | --- | --- | --- |
| BIL-04 | [账单与导出](http://localhost:8890/admin/my/billing?topic=BIL-04) | 隔离 | 财务端和客户各自导出正式账单，用工作簿解析比对表头和八笔调用。应付与本期合计分列，重跑关账没有重复应收。 | realdebts closed2 |
| SEC-03 | [加密与脱敏](http://localhost:8890/admin/content-access?topic=SEC-03) | 本机 | Vault Transit 包裹新日密钥，策略不允许导出。17 个对象可解密，冻结保留 1 个，解除后清理完毕并验证幂等。演示库保留历史密钥与对象。 | ret16 closed2 purged |
| OPS-04 | [多活部署](http://localhost:8890/admin/runtime?topic=OPS-04) | 外验 | 同一凭据经负载均衡访问两套 LiteLLM，停主后备用连续两次返回 200。另做数据库晋升。仍缺跨站网络隔离、写入仲裁及整站恢复。 | switch |

## P1

| 编号 | 后台入口 | 结论 | 验证结果及余项 | 用例或证据 |
| --- | --- | --- | --- | --- |
| GW-08 | [多模态接口族](http://localhost:8890/admin/channels?topic=GW-08) | 外验 | 重排双路径、超限拒绝、按张生图和语音转写都经过真实本机模型与门户结算。需对照授权厂商的模型规格、计量和真实供应商账单。 | rankreal asrreal zart |
| GW-14 | [三路径接入](http://localhost:8890/admin/gateway?topic=GW-14) | 外验 | 同一自托管模型对照直连、v1、v2 和 Messages 兼容入口，检查回复与用量。未登录为 401，带令牌为 200。断流见下。仍缺外部原生协议和透传对照。 | enableapi direct2 |
| CH-10 | [上游余额/配额同步](http://localhost:8890/admin/channels?topic=CH-10) | 外验 | 从自托管实例读取指标，以真实结算成本验证日预算、预警、权重 100 → 50 → 0 → 100。尚无获授权的厂商余额接口和实际回补事件。 | cap16 |
| CH-11 | [上游价格同步](http://localhost:8890/admin/channels?topic=CH-11) | 外验 | 渠道页增加报价有效分钟数和采集时间，提案和复核均拒绝过期或未来报价。受控报价验证差异和审批，不代表真实采购价格发生变化。需厂商调价源。 | supply-control.e2e.ts |
| BIL-08 | [缓存/峰谷/套餐计价](http://localhost:8890/admin/price-books?topic=BIL-08) | 隔离 | 从价目表提交 22 时至次日 7 时的 1.5 倍及套餐 0.8 倍，财务复核。按实测用量回放 24 小时，峰值 1.2、谷值 0.8。未对生产账户跨整天扣款。 | rates2 point16 |
| WAL-09 | [企业授信与后付费](http://localhost:8890/admin/statements?topic=WAL-09) | 隔离 | 授信客户零余额可用，账期届满、宽限到期、停用、双人审核测试回单、恢复及再调用均验证。未动用银行资金。 | boundary late collect settled reopened |
| SEC-07 | [风控引擎](http://localhost:8890/admin/moderation?topic=SEC-07) | 本机 | 真实超限事件入队，回环 SMTP 接收风险通知。充值风控中验证人机核验取消及通过分支。外发短信和设备异常仅作受控回归，未验真实运营商投递。 | dept0 smtp2 |
| SEC-10 | [护栏策略编排](http://localhost:8890/admin/moderation?topic=SEC-10) | 外验 | 真实 HTTP 审核服务拒绝注入和工号样本。仅暂停审核进程后返回 503，恢复和回退后均返回 200。需厂商分类器、误判率、时延和故障切换验收。 | guard |
| OPS-05 | [弹性伸缩](http://localhost:8890/admin/runtime?topic=OPS-05) | 外验 | 两个 K3s 节点上的入口副本按 CPU 从 2 扩至 4，再回到 2。移除一个副本后仍可用。需要独立主机或 GPU 池上的推理扩缩与容量测试。 | confirmed HPA |
| OPS-07 | [备份演练](http://localhost:8890/admin/runtime?topic=OPS-07) | 外验 | 完成逻辑恢复、物理备份校验、WAL 重放和只读副本晋升，核对逐行摘要和账本。待验异地恢复目标及队列、对象、价目一致性。 | cap16 restore |
| FIN-02 | [归属治理](http://localhost:8890/admin/routing?topic=FIN-02) | 隔离 | 后台建部门、员工、项目并授权，核对七个维度和 CSV。跨月成本 62 微元，双人审批后过账与冲正净额为零。三种平台费试算通过，外部总账未连接。 | dept0 finance firstdept seconddept |
| VER-02 | [准入测试流水线](http://localhost:8890/admin/runtime?topic=VER-02) | 外验 | 部署文件校验、真实试跑、双人上架和发现列表均已核对。四个未通过验真的候选被拒。还需授权的独立基准、合格阈值和跨供应商样本。 | ac zart |

## P2

| 编号 | 后台入口 | 结论 | 验证结果及余项 | 用例或证据 |
| --- | --- | --- | --- | --- |
| OPE-04 | [开放平台管理](http://localhost:8890/admin/payments?topic=OPE-04) | 外验 | 合作应用经复核后以 700 基点、月限 25 元运行。一次实调计费 130 微元、应分成 9 微元，终止后核验报表。合作方账单、付款及对公清算未验。 | cap16 |


## 复验路径

在[功能索引](http://localhost:8890/demo)按编号检索，登录相应角色。员工侧用 `admin` 管理渠道与路由、`finance` 复核价格与应收、`compliance` 查看内容保全，客户侧用 `demo`。本机身份服务使用用户名登录。

1. 在[渠道管理](http://localhost:8890/admin/channels)新建渠道，选已核验推理节点，设置对外名称、上限与凭据。密钥由有权限的运维人员提供，页面不回显。通过[价目表](http://localhost:8890/admin/price-books)录入售价和采购价，由另一账号复核。关联渠道池后试跑，按返回的模型类型和权重核对计量。
2. 进入上架配置，填写展示名、用途、可用范围，检查后提交复核。批准后设置路由优先级与权重，回读下发结果。仅有推理进程不会自动产生业务渠道或发布模型。隔离库真实例子见 [Playwright 操作](../../apps/portal_web/e2e/real-proxy.mjs)。
3. 客户签发自己的临时令牌，在 [Playground](http://localhost:8890/admin/my/overview#playground)选择“检索、图片与语音”。演示环境提供 `local-ranker` 和 `local-asr`。重排填写问题和每行一篇的候选文档，转写选择 16 位 PCM WAV。确认请求后可点“查看调用明细”，按调用编号自动查账。没有可见结果时会短时重查。成员只能查本人有权查看的令牌。测试结束后吊销令牌。
4. 运营在 [Lens](http://localhost:8890/admin/lens)按请求编号复核路由尝试和结束状态。按调用编号比对[演示库两笔用量](shuheng-period-16/demo/usage.json)和[两条完整链路](shuheng-period-16/demo/traces.jsonl)。转写 6 秒记 12 微元，重排 1 次记 10,000 微元，均使用本地试验价。每笔各有 2 条账务分录。测试令牌均已吊销。
5. [内控治理](http://localhost:8890/admin/governance)按账期查看供应商发票、容差、复核与分摊导出。[运行中心](http://localhost:8890/admin/runtime)提供故障切换、备份与自动伸缩证据，已结束的演练只读并显示时间。[内容调阅](http://localhost:8890/admin/content-access)显示密钥托管状态及合规工作流。

[演示重排](shuheng-period-16/demo/local-ranker.png) · [窄屏转写](shuheng-period-16/demo/local-asr-mobile.png) · [隔离图像生成](shuheng-period-16/local-diffusion.png) · [网关伸缩](shuheng-period-16/demo/ingress.png) · [托管状态](shuheng-period-16/demo/keys-live.png)

## 跨期、账本与恢复

- 独立回环站点使用 PostgreSQL 16、ClickHouse、Valkey、SeaweedFS、Vault、两个 LiteLLM 实例及本机模型。隔离库启动后由浏览器注册、实名沙箱、开户、定价、签发和调用。未更改宿主机时间，未向演示库写入测试账期。测试时钟仅绑定临时目录、指定库标识和回环服务，拒绝演示端口，不控制凭证和保留期。
- 隔离时钟在 2027 年 1 月 3 日复跑 2026 年 12 月关账。账单日期为 1 月 1 日，15,086 微元中本次应付 10,000，余 5,086 结转，付款截止日 1 月 16 日。两天宽限期内 18 日仍待付，19 日逾期停用。测试核销后恢复调用。复验同时比对未结月导出。见[账单状态](shuheng-period-16/receivable.png)、[小时回放](shuheng-period-16/hour.png)和[实际汇总](shuheng-period-16/settlement.json)。
- 闭环验收后又补做一次重排。最终 58 条入账用量中 57 条关联独立交易，1 条仅扣点数。包含测试充值、核销等共 60 笔交易、120 条分录，每笔差额均为零。归属治理另在隔离清算端过账 62 微元、冲正 −62 微元。零容差复核、分摊 CSV 与 FOCUS 映射都已下载检查。
- 归档清理仅针对隔离对象。比较[清理前](shuheng-period-16/shred-before.json)、[保全中](shuheng-period-16/shred-keep.json)、[双人解除后](shuheng-period-16/shred-after.json)，合计销毁 3 个日密钥，重复执行无副作用。8890 使用本机回环 TLS Vault，属于单机演示，解封材料由本机用户保管，历史本地密钥仍用于旧数据。独立生产密钥托管、管理员分权、证书及令牌续期须按部署环境落实。
- 数据库演练在较早快照进行。逻辑导入耗时 3 秒，物理备份通过校验，WAL 追平后停主，备用晋升并可写耗时 2,940 毫秒。37 笔交易、74 条分录与 37 条用量核对一致。这些时间仅反映本次分步操作。第一次混合恢复时队列仍引用新价目，旧库缺版本 5，分摊被拒绝。另起隔离恢复副本并经界面重建两笔部门消费后，均分、按成本及固定比例试算一致。**整站恢复仍须以同一恢复点对齐数据库、事件队列、价目和对象存储**，不能用单库晋升时间推断可用性。
- [入口负载](shuheng-period-16/load.json)在两个容器节点上压测回环健康路由 70 秒，16,066 次访问未报错。故障前、切换中、恢复后分别额外请求 22、2、22 次，替换副本就绪 2,456 毫秒。[部署规格](shuheng-period-16/inference.yaml)与[脱敏转发配置](shuheng-period-16/serving.conf)供复核。压测没有生成 16,066 笔模型调用。

## 漏记排查与测试边界

- 图像响应在 LiteLLM 日志中已脱敏，旧计量逻辑找不到图片。两次修复前的请求有追踪、无用量，未补造交易。新逻辑按审核通过的有效图片发布计量，无法确认入队时拒绝成功响应。白盒覆盖回调先后、重复回调、部分结果和入队失败。修复后三次图像调用各有一条用量及两条账务分录。
- 重排服务先前只有部署尝试，缺少请求终态。修复后在 HTTP 结束时补齐并释放并发租约，已有终态不重复发布。保留修复前一条仅有尝试的样本。见[隔离库最后一段追踪](shuheng-period-16/request-trace.json)，只覆盖重启分析服务后的 8 个请求。中途断开文本流另核对了一笔结算，服务端记录 14 个输出 Token、140 微元。上游生成完成不等同于客户端全部收到。
- 中文重排使用 macOS 中文句向量余弦相似度，语音用 Whisper tiny，文本用本机 Qwen。SD-Turbo 仅在断开远端回退的隔离进程中做图像接口验收，使用[核验清单](shuheng-period-16/sd-turbo-files.json)，没有在 8890 开放生成服务，未验厂商质量或商用授权。运行时只从本机加载审核过的权重。隔离图像模型未附带内容安全分类器。
- 本轮复核个人套餐的权限拒绝、范围及原设置回读，查阅 24 个历史回执和 48 个追踪视图。没有新增火山、千帆请求，没有将历史记录计入新用量，客户入口不展示内部套餐。沙箱、回环邮件与外部服务不能互相替代。
- [最终站点](shuheng-period-16/demo/index.json)核对 164 个入口、页面说明及模块加载。[按钮](shuheng-period-16-buttons.md)按 624 个模板位置核算，603 个由常规跟踪覆盖，专项新增 21 个。[API](shuheng-period-16-api.md)有 377 项取得浏览器 2xx，内部路由写入由实机专项写回原设置并核读，合计 378 项。147 条 Playwright 跟踪含 2,980 次完成点击，分片 110、独立套件 3、持续环境 34。计数包含不同时间点的重跑，未将每个角色或数据组合视为独立按钮。
- [测试日志摘要](shuheng-period-16/test-summary.json)中，后端全量在最后的媒体和追踪修复前完成，19 + 1,065 项通过。之后针对网关、目录权限和跨期重跑 236 项，另验 OpenAPI 同步。存在 23 个 Python 警告及前端构建分包提醒。Vitest 45 项、Vue 类型检查、构建、Ruff、mypy 和导入边界均通过。复核证据可运行 `python tools/e2e/check_period_16.py`。此命令仅读取报告，业务运行不依赖它。
