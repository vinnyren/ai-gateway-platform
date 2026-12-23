# 枢衡 v1.9 · 36 项专项验收

2026-12-21 · [统一管理后台](http://localhost:8890/admin) · [按编号体验](http://localhost:8890/demo) · [上一轮 164 项](shuheng-empty-164.md)

按上轮分类选择 26 项受控回归及 10 项外验，顺序为 P0、P1、P2。**20 项已用本机实服务跑通表中业务，6 项只有部分实证，10 项仍须外部验收**。表中实测只覆盖列出的断言。没有据此推断其他 128 项已全部达到生产标准。

## 从零验收

- 隔离实例与演示库分开。[启动快照](shuheng-real-36/before.json)记录 127 张表，渠道、客户、令牌、账本和用量为空。已有迁移、系统任务和访问复核记录。使用本机演示身份登录，两名不同审批人不是独立外部机构。
- 从工作台创建渠道、选择已核验的本机推理节点、配置密钥、配额池和契约、维护采购与销售价格、试跑、复核、上架、配置优先级组和降级链、签发令牌、真实请求，再从消费、账务和观测核对。本机 Qwen2.5 0.5B 两个独立进程、相同权重。未用它们代替供应商真伪或跨模型质量验收。
- [期末汇总](shuheng-real-36/results.json)共 88 条去重用量，87 条匹配消费交易，另 1 条为零现金点数结算。有 95 笔各类测试账务交易、190 条分录，[逐笔借贷不平数为零](shuheng-real-36/more.json)。无未匹配消费或悬挂预扣。支付、退款、短信及外部结算仍为隔离验证，未产生真实交易。
- 个人套餐维持角色与使用范围双重限制。隔离实例中个人套餐调用数为 0。8890 只在既有配置上核对内部路由、历史 24 张回执、48 次链路查看、角色拒绝和未建索引恢复。未向火山、千帆提交付费请求。没有把历史回执计入本轮用量。
- 安装环境提供可信节点、对象存储、向量模型、网关和演练报告。业务员不需要维护 JSON 或运行初始化脚本。空库浏览器套件负责自动操作，基础设施和外部故障注入仍由运维实施。演示库保留既有数据，没有导入隔离库的测试交易。

## 测试范围

- [浏览器用例](shuheng-real-36/runs.json)共 154 条跟踪，含 110 条分片回归、3 条单独服务回归和 41 条持久环境跟踪，部分用例在不同阶段重复。另有创建渠道、模型、组合和权限的实机专项。[说明直达](shuheng-real-36/index.json)用隔离库逐项校验路径、正文、主标题与异常响应。
- [按钮证据](shuheng-real-36-buttons.md)覆盖 623 / 623 个业务模板位置。[接口证据](shuheng-real-36-api.md)覆盖 377 / 377 个操作，其中 376 个在浏览器轨迹出现成功响应，内部路由 PUT 由不消费的独立实机测试完成并回读。常规套件含夹具和拒绝测试，不能据此认定所有分支或外部供应商已验收。
- 最新完整后端与集成 19 + 1,052 条通过，23 个警告。前端 Vitest 45 条通过，Ruff、导入边界、mypy、Vue 类型检查和生产构建通过。构建存在大分包提醒。后端套件含单元、契约、数据库和高可用验证，不与浏览器数字合并计算。
- 操作入口沿用上轮地址。证据索引中的英文名对应浏览器用例分组，proxy 指 [真实网关操作](../../apps/portal_web/e2e/real-proxy.mjs)，deny 指 [个人套餐隔离](../../apps/portal_web/e2e/personal-lab.mjs)，pw 指常规回归，HA 指 [Kubernetes 采样](shuheng-real-36/scaling.json)。

## P0

| 编号 | 统一后台 | 结论 | 已验证范围和剩余条件 | 证据 |
|---|---|---|---|---|
| GW-05 | [模型别名服务](http://localhost:8890/admin/routing?topic=GW-05) | 实测 | 客户凭证发现自定义别名及获批组名。v1、v2 均按组名调用成功，记录保留实际模型。 | group3 |
| CH-02 | [渠道健康探测](http://localhost:8890/admin/channels?topic=CH-02) | 实测 | 停止第二个推理进程，巡检申请摘除。重启后进入观察期，实流量成功后解除。第二次服务重启未同步时首请求 404，重新巡检后返回 200。 | trip restore hit restoreAfter |
| RT-04 | [降级链](http://localhost:8890/admin/routing?topic=RT-04) | 实测 | 实际停机，四次尝试后降级到第一渠道，响应标出 fallback，按实际产出方结算。两个实例使用相同权重。 | two trip |
| BIL-04 | [账单与导出](http://localhost:8890/admin/my/billing?topic=BIL-04) | 部分 | 客户查看真实流水，未结月可下载工作簿。逐行复算三个模型的次数及金额。自然月关账和正式应收导出仍用历史回归。 | dept3 |
| WAL-04 | [预扣与硬拦截](http://localhost:8890/admin/customer-orgs?topic=WAL-04) | 实测 | 第二组织购买单次点数包，实调首次 200，再次 402 point_limit。核对预扣、结算与额度对账。 | hit |
| SEC-03 | [加密与脱敏](http://localhost:8890/admin/content-access?topic=SEC-03) | 部分 | 从私有 SeaweedFS 实际读取并解封 26 个加密对象，含 3 个错误捕获。另测脱敏。原始正文受网关日志策略限制，独立 KMS 和保留期届满销毁未验。 | ret review1 |
| OBS-08 | [日志采样与全量策略](http://localhost:8890/admin/customer-management?topic=OBS-08) | 实测 | 双人审批采样比例，25% 时 24 个合成问句中匹配到 7 条，切回全量后新调用可查。该样本只证实切换与归档。 | ret |
| OPS-04 | [多活部署](http://localhost:8890/admin/runtime?topic=OPS-04) | 外验 | 两个 K3s 节点部署同一版门户，经 Service 访问，移除一个 Pod 后验证存活副本与新副本。两个容器共享宿主机，跨机房网关和数据层切换仍需异地环境。 | HA |
| POR-01 | [Portal 首页](http://localhost:8890/admin/my/overview?topic=POR-01) | 实测 | 新客户从门户筛选模型、复制接入信息、计算参考价格。匿名目录隐藏内部资源。 | market2 |

## P1

| 编号 | 统一后台 | 结论 | 已验证范围和剩余条件 | 证据 |
|---|---|---|---|---|
| GW-06 | [接口版本管理](http://localhost:8890/admin/routing?topic=GW-06) | 实测 | 界面登记 v2 范围和 v1 停用预告，审批后验证模型发现与两版对话及 Sunset 响应头。未快进真实日期。 | group3 |
| GW-08 | [多模态接口族](http://localhost:8890/admin/channels?topic=GW-08) | 外验 | 重排、图像及音频已有渠道表单与受控计量用例。当前真实权重只支持文本，语义向量不计作重排。需三类可授权服务和计费回执。 | pw |
| GW-14 | [三路径接入](http://localhost:8890/admin/gateway?topic=GW-14) | 外验 | 真实网关已运行流式对话、Messages 兼容转换及 v2 调用。仍需直连、原生与透传在同一外部上游的对照和断流结算。 | proxy group3 |
| CH-10 | [上游余额/配额同步](http://localhost:8890/admin/channels?topic=CH-10) | 外验 | 从自托管实例 metrics 获取并发、排队，按真实消耗限流。外部余额接口、配额不足及恢复仍待供应商账户。 | cap |
| CH-11 | [上游价格同步](http://localhost:8890/admin/channels?topic=CH-11) | 外验 | 已回归报价采集、差异、提案与审批。真实采购价格由管理员录入，没有可核实的在线调价事件，不能证明变价自动同步。 | pw |
| CH-13 | [提供商日预算与动态限流](http://localhost:8890/admin/channels?topic=CH-13) | 实测 | 实际采购成本 283 微元，日预算设 311 微元触发 50% 权重，改为 1 微元摘除，取消限制恢复 100%。 | cap |
| RT-10 | [排队与削峰](http://localhost:8890/admin/routing?topic=RT-10) | 实测 | 同密钥五并发，排队上限 150 ms，两次成功，三次在约 200 ms 返回 429，之后可再调用。 | queue |
| RT-15 | [路由分组与虚拟模型](http://localhost:8890/admin/routing?topic=RT-15) | 实测 | 创建优先级组、降级边及虚拟对话名称，第二管理员仿真复核后发布。修复组名调用 403，禁止未绑定、越权和缺失降级链。 | two group3 |
| BIL-06 | [定价灰度与回滚](http://localhost:8890/admin/price-books?topic=BIL-06) | 实测 | 选择隔离组织、提审 173 点费率，真实调用核价后回滚。既有客户价格未改动。 | gray2 |
| BIL-08 | [缓存/峰谷/套餐计价](http://localhost:8890/admin/price-books?topic=BIL-08) | 部分 | 核实缓存命中仅计读取、余额订阅与点数包。跨峰谷边界叠加套餐的整段时间仍依赖受控时钟。 | vecreal ledger hit |
| BIL-14 | [组合模型计费](http://localhost:8890/admin/catalog?topic=BIL-14) | 实测 | 渠道纠正计价契约后再试跑、审批上架。组合模型依次执行三阶段，采购 55、119、109 微元，销售仅一次 10000 微元。 | contract bundle-call |
| BIL-16 | [tag 预算与程序化 spend 报告](http://localhost:8890/admin/customer-management?topic=BIL-16) | 实测 | 新建应用分组、预算标签与 5 元预算，一次实调后按标签过滤，鉴权查询消费报告和 CSV，版本及归属一致。 | tag2 |
| WAL-09 | [企业授信与后付费](http://localhost:8890/admin/statements?topic=WAL-09) | 部分 | 点数耗尽、余额为零的组织获批 35 元授信和 15 天账期后可请求。逾期、跨月挂账与实际回款未做真实交易。 | gray2 |
| SEC-05 | [注入与 DLP](http://localhost:8890/admin/moderation?topic=SEC-05) | 实测 | 用合成的注入、邮箱等内容验证界面预览、脱敏及实际拒绝，正常问题仍可调用。没有推断生产误报率。 | review1 |
| SEC-07 | [风控引擎](http://localhost:8890/admin/moderation?topic=SEC-07) | 部分 | 单密钥小时阈值设为一次，实调后检查站内风险提醒和摘要。外部短信、邮件和设备异常分支沿用受控回归。 | risk |
| SEC-09 | [安全策略版本化与仿真](http://localhost:8890/admin/moderation?topic=SEC-09) | 实测 | 审核版本发布前试样，发布后违规调用 400，回退后相同合成输入 200。 | review1 |
| SEC-10 | [护栏策略编排](http://localhost:8890/admin/moderation?topic=SEC-10) | 外验 | 独立 HTTP 规则服务在 LiteLLM 进程外真实执行，命中规则后拒绝。未验证指定厂商审核质量、超时及降级。 | review1 |
| OPS-03 | [自动诊断与预案](http://localhost:8890/admin/channels?topic=OPS-03) | 实测 | 自托管巡检实际失败，修复重试白名单与数据库约束。重启节点后从任务中心受控重试，原失败与成功两条记录都保留。 | retry2 |
| OPS-05 | [弹性伸缩](http://localhost:8890/admin/runtime?topic=OPS-05) | 外验 | 真实 Kubernetes HPA 按 CPU 调节门户副本，记录基线、负载与冷却期。不代表生产推理节点弹性和容量上限。 | HA |
| OPS-07 | [备份演练](http://localhost:8890/admin/runtime?topic=OPS-07) | 外验 | 独立 PostgreSQL 16 恢复逻辑备份，核对 63 笔交易、126 条分录、63 条用量和账户余额。未覆盖异地链路及恢复目标。 | review1 |
| POR-04 | [文档中心](http://localhost:8890/admin/my/overview?topic=POR-04) | 实测 | 核对文档中心示例，使用临时客户令牌实际执行 curl、Python、Node 客户端及流式结束断言。媒体示例受 GW-08 限制。 | sdk3 |
| FIN-02 | [归属治理](http://localhost:8890/admin/routing?topic=FIN-02) | 部分 | 从界面建部门、员工、项目、令牌，真实请求后撤销，核对七个成本维度及 CSV。跨期入账仍需月结。 | dept3 |
| FIN-06 | [优化建议引擎](http://localhost:8890/admin/cost-report?topic=FIN-06) | 实测 | 实际成本汇总后核对当前周报告、订阅与节省试算。未结束周期显示截至当前的估计值，未推断未来收益。 | dept3 |
| VER-02 | [准入测试流水线](http://localhost:8890/admin/runtime?topic=VER-02) | 外验 | 自托管权重指纹、真实试跑与复核通过。四个未核实的合成别名被阻断。仍需独立授权基准、合格判据与供应商交叉样本。 | proxy deny |

## P2

| 编号 | 统一后台 | 结论 | 已验证范围和剩余条件 | 证据 |
|---|---|---|---|---|
| RT-09 | [语义缓存](http://localhost:8890/admin/routing?topic=RT-09) | 实测 | 界面授权单个客户并双人发布。中文句向量与 Qdrant 实际读写，同义问题命中两次，各 14 个读取 Token。未选择缓存、未授权组织、换令牌、无关问题与撤回后均未命中。 | restoreAfter vecreal unopt revoke |
| FIN-05 | [共享成本分摊](http://localhost:8890/admin/governance?topic=FIN-05) | 实测 | 按真实部门用量试算均分、成本比例、固定基点，各计 10001 微元。试算前后均为 84 笔、168 条分录，净额为零。正式过账仍走审批。 | fee |
| OPE-04 | [开放平台管理](http://localhost:8890/admin/payments?topic=OPE-04) | 外验 | 合作应用获批 700 基点、额度 25 元。实调一次计费 130 微元、应分成 9 微元，停止后核对报告。未发生合作方实付或对公结算。 | partner |

## 演示环境与复验

[演示入口验收记录](shuheng-real-36/demo.json)覆盖 164 个编号。登录员工账号 admin 可进入渠道管理和路由策略，另用 admin2 复核。finance 在月度分摊查看当月有归属成本的部门，打开录入供应商账单并勾选另行分摊平台运营费即可试算。需要实际用量，空月不凭空生成部门或费用。内部套餐按已有授权主体访问，平台管理员不会自动获得个人套餐权限。

- 本机演示仍使用持久数据。部署只提供两个已校验本机节点、SeaweedFS、独立审核服务及 Qdrant，不自动创建业务渠道或授权。新增渠道可选已核验的推理节点，试跑前可修正计量契约，试跑通过后必须按发布流程处理。路由组按优先级选择首模型，降级仍按显式降级链执行。组名入口只开放给非内部的对话模型。
- 语义缓存需在路由界面先选目标后端，再选获授权的客户、演练、提交复核。调用端只对显式选择缓存的单轮非流式文本生效。撤销需重新发布，撤回策略授权不删除部署侧独立登记。语义相似度 95% 只用于此次样本。演示向量库使用内存卷，缓存失效和物理销毁是两个不同的检查项。
- 本地安装选项由 [启动程序](../../deploy/litellm/start_local.py) 管理。本次辅助推理、对象存储、中文向量监听端口分别为 58802、58803、58804。中文句向量需要 macOS 的 NaturalLanguage 和本机简体中文模型。每次部署需保留原有加密密钥。个人套餐凭证、原始浏览器跟踪、数据库备份均未提交。
- [运行中心](http://localhost:8890/admin/runtime)展示[恢复报告](shuheng-real-36/report.json)和[伸缩采样](shuheng-real-36/scaling.json)。恢复报告来自隔离实例中途快照，期末数字随后继续增长。K3s 用当前门户静态构建、无特权 Nginx、[工作负载](shuheng-real-36/workload.yaml)与[节点标识配置](shuheng-real-36/nginx.conf)，16 次切换前、4 次切换中、16 次恢复后的探测均取得工作台 HTML 和响应副本名。新副本就绪耗时 1612 ms，HPA 随负载从 2 扩到 4 再回到 2。临时集群已清理，历史数据不能当作当前生产健康度。
- 演练中遇到静态文件归属导致 403 和重建节点后的证书地址不匹配，重新构建并用干净的两节点集群重跑。首次并行入口检查有超时，重跑完整验收时保留页面、说明、接口错误断言和等待上限。不可据此承诺固定响应时间。压力演练期间日汇总出现过一次 ClickHouse 读取超时，自动重算后在本机查询最近三天同步标志均为真。运行 `python tools/e2e/check_real_36.py` 可离线核对本轮证据集合。

![本机工作台恢复与扩缩容](shuheng-real-36/scaling.png)

![隔离库账本恢复](shuheng-real-36/restore.png)
