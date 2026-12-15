# P3 订阅实验 PoC 报告：CLIProxyAPI 内部号池与路线复评

| 项 | 内容 |
|----|------|
| 日期 | 2026-12-15 |
| 对应 | 开发技术方案 12.2 节 P3「CLIProxyAPI 内部号池 PoC；路线复评」，出口标准「物理隔离验证；串联实测」 |
| 决策 | [ADR-0018](../adr/0018-internal-experiment-isolation-by-name-group-and-network.md)：内部实验渠道靠 `exp/` 模型名、专用 access group、网络隔离三道硬规则与客户隔离 |
| 规格 | 净室规格 [`docs/cleanroom/channels.md`](../cleanroom/channels.md)（渠道主数据、投影、凭证、健康、令牌白名单） |
| 组件 | CLIProxyAPI（MIT），镜像 `eceasy/cli-proxy-api@sha256:e3f99bc0…9663`（2026-12-14 构建），只部署、不改源码；LiteLLM 1.113.3＋`gateway_ext` |
| 上游 | 假上游 `deploy/k8s/e2e/fake_openai.py`（OpenAI 兼容，回复 `E2E-CHAIN-OK`，带 usage，支持 SSE）。**真实订阅账号未测**，见「未完成项」 |

## 结论一览

| # | 验证项 | 结论 | 在哪验证 |
|---|--------|------|----------|
| 1 | 串联：门户渠道 → LiteLLM → CLIProxyAPI → 上游 | ✅ 非流式与流式都通；usage 原样回传，插件产出的用量事件带渠道 id 与 `exp/` 模型名 | 本地真实 LiteLLM＋CLIProxyAPI 容器；kind e2e（`experiment_probe.py`，每次 CI） |
| 2 | 授权隔离（第 2 道）：客户组织 team 只有 `gw-public` | ✅ 客户令牌调用 `exp/` 模型被 LiteLLM 拒绝（403） | 本地；kind e2e；`smoke_test.sh` 第 8 步 |
| 3 | 运行时隔离（第 3 道）：客户 team 被误配进实验组 | ✅ 插件 pre-call 拒绝，`403 model_not_allowed` | 本地；`experiment_isolation_check.sh`（helm test 内） |
| 4 | 名字隔离（第 1 道） | ✅ 门户拒建违规渠道（实验等级不带 `exp/`、或非实验带 `exp/`，库里还有 CHECK 约束兜底）；价目表售价模型、客户令牌白名单不得含 `exp/` | 单元测试 `test_catalog.py`、`test_channels.py` |
| 5 | 开通实验权限的部门 | ✅ team 为 `["gw-public","internal-experiment"]`，员工令牌可调用实验模型 | 本地；kind e2e |
| 6 | 网络入站：只有 LiteLLM 连得上 CLIProxyAPI | ✅（CI 验证）门户 API 的 Pod 连不上 8317，LiteLLM 的 Pod 连得上 | kind e2e |
| 7 | 网络出站：CLIProxyAPI 只连得上放行的上游 | ✅（CI 验证）连不上门户 API、PostgreSQL、Valkey、对象存储与 API Server；连得上放行的上游 | kind e2e |
| 8 | 专用节点（物理隔离） | ✅（CI 验证）CLIProxyAPI 只落在带污点的实验节点；该节点上没有平台的其他 Pod | kind e2e（双节点集群，`kind.yaml`） |
| 9 | 巡检 `experiment-guard` | ✅ 在干净环境 0 违规；单测覆盖三类违规（部署组错配、客户 team 越权、客户令牌白名单含实验模型）并写审计、自动纠正 team | 单测；本地；kind e2e |
| 10 | CLIProxyAPI 自身的加固 | ✅ 非 root（65532）、只读根文件系统、去掉全部能力、管理接口关闭（404）、无客户端 key 时 401、请求日志与用量统计关闭 | 本地容器 |
| 11 | 真实订阅账号（OAuth 登录、限额、封号风险） | ⏸ 未测 | 需持有账号的同事线下做，见下 |

本地沙箱跑不了 kind（嵌套容器创建失败），第 6–8 项只在 CI 的 kind e2e 里验证；e2e 失败即 CI 失败。

## 隔离设计回顾

三道规则互相独立，任何一道单独生效都能挡住客户流量（理由见 ADR-0018）：

```
客户组织令牌 ──► LiteLLM 授权：team.models = ["gw-public"]           ← 第 2 道
                   │ （即使被误配）
                   ▼
                 gateway_ext pre-call：客户 + exp/ 模型 → 403      ← 第 3 道（运行时）
                   │ （名字上永不同名，负载均衡分不过去）               ← 第 1 道
                   ▼
                 internal-experiment 部署 ──► CLIProxyAPI（独立命名空间、专用节点）
                                               入站只放行 LiteLLM；出站只放行 DNS 与公网 443
```

之外有 `experiment-guard`（每 5 分钟）核对 LiteLLM 与 ClickHouse 里的实际状态，违规写审计并以非零退出触发告警；`project-channels`（每 10 分钟）把渠道与成本价重放进 LiteLLM。

## 串联实测记录

本地（2026-12-15）：LiteLLM 1.113.3（`litellm[proxy]` 同版本＋本仓库 `gateway_ext` wheel）、PostgreSQL 17、Valkey、CLIProxyAPI 容器（与 chart 相同的 digest）、假上游。

- 门户以 `openai_compatible` 建渠道 `exp/e2e-claude-*`，`base_url` 指向 CLIProxyAPI 的 `/v1`，凭证为 CLIProxyAPI 的客户端 key（KEK 加密入库，API 不回显）。投影后 LiteLLM 部署的 `model_info.access_groups` 为 `["internal-experiment"]`。
- 部门令牌：非流式 200，内容为上游回复；流式 200，SSE 6 个分块；usage 回传。
- 插件写入 Valkey 的用量事件：`channel_id` 为渠道名、`model` 为 `exp/…`，与对外模型一样进入 ClickHouse，供成本分摊与巡检。
- 客户组织令牌（team `["gw-public"]`）：403。
- `project-channels`：0 失败；`experiment-guard`：0 违规。

kind e2e（`deploy/k8s/e2e/run.sh` 的「内部实验渠道」一步）在 CI 里每次复演以上全部内容，外加第 6–8 项网络与节点检查。

## CLIProxyAPI 观察

- v8 配置：`api-keys.openai-compatibility[]` 接 OpenAI 兼容上游；订阅账号走 OAuth，凭证文件放在 `oauth.auth-dir`（chart 里是 `/data/auths`，可选 PVC）。
- `management.secret-key` 留空时管理接口整体 404；`server.discovery.enabled: false`。
- 进程会定期主动外连（模型目录、版本检查）；网络策略挡掉后只打警告，不影响转发。生产出站只放行公网 443，若企业要求走出口代理，用 `extraEgress` 放行代理而不是放开网段。
- 凭证目录是单写者，chart 固定 1 副本、`Recreate` 发布；可用性靠 LiteLLM 侧把实验渠道与其他渠道并列（同一 `exp/` 模型可以挂多条渠道，按优先级与权重路由）。

## 部署手册

1. **实验命名空间**（运维预建，建议带 Pod 安全基线）：

   ```bash
   kubectl create namespace gateway-experiment
   ```

   ```bash
   kubectl label namespace gateway-experiment pod-security.kubernetes.io/enforce=restricted
   ```

2. **专用节点**（可选，推荐）：给节点打标签与同名污点，并在 values 里写对应的 `nodeSelector` 与 `tolerations`。

   ```bash
   kubectl label node <节点> gateway.platform/pool=experiment
   ```

   ```bash
   kubectl taint node <节点> gateway.platform/pool=experiment:NoSchedule
   ```

3. **CLIProxyAPI 配置 Secret**（`gateway-cliproxyapi`，键 `config.yaml`）。模板：

   ```yaml
   config-version: 8
   server: { host: "", port: 8317, discovery: { enabled: false } }
   management: { allow-remote: false, secret-key: "", disable-control-panel: true }
   access:
     api-keys: ["<给 LiteLLM 用的客户端 key，随机生成>"]
   oauth:
     auth-dir: /data/auths
   observability: { logs: { request-log: false } }
   usage: { usage-statistics-enabled: false }
   ```

   ```bash
   kubectl -n gateway-experiment create secret generic gateway-cliproxyapi --from-file=config.yaml
   ```

4. **chart**：`experiment.cliproxyapi.enabled=true`，按需设 `nodeSelector`、`tolerations`、`authStorage`、`extraEgress`。chart 生成默认拒绝与 CLIProxyAPI 两条 NetworkPolicy（集群 CNI 必须执行 NetworkPolicy）。门户要有渠道 KEK（加密渠道凭证）：Secret `gateway-channel-kek`（键 `kek`，格式同内容 KEK）。
5. **建渠道**（平台管理员，内部实验渠道需 `channel:manage_experiment`）：

   ```bash
   curl -X POST "$PORTAL/api/v1/channels" -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
     -d '{"name":"cpa-claude","model":"exp/claude-sonnet","compliance_level":"internal_experiment","provider":"openai_compatible","upstream_model":"<CLIProxyAPI 里的模型名>","base_url":"http://gw-gateway-platform-cliproxyapi.gateway-experiment.svc:8317/v1","secret":"<客户端 key>"}'
   ```

6. **开通部门实验权限**：`PUT /api/v1/departments/{id}/experiment-access`，`{"enabled": true, "note": "<事由>"}`（仅平台管理员，入审计）。
7. **上线自检**：手动触发一次 `project-channels` 与 `experiment-guard` CronJob，均应 0 失败、0 违规。

**升级顺序**（已有部署升级到 P3）：部门 team 从「不限模型」改为 `["gw-public"]`。先建好门户渠道并执行 `project-channels`，再执行 `project-teams`；此前手工加在 LiteLLM 里、没有 access group 的部署会对门户令牌不可见。

## 未完成项（线下）

1. **真实订阅账号实测**：由持有账号的同事在隔离环境用 CLIProxyAPI 自带的登录流程取得凭证文件，放进 `/data/auths`（步骤以 CLIProxyAPI 文档为准），然后复跑串联实测，记录：
   - usage 是否完整（含缓存 token），与订阅后台计量是否一致；
   - 并发与限额：多少并发开始限流、额度耗尽时的错误形状（LiteLLM 是否能据此切到下一优先级渠道）；
   - 凭证刷新：长时间运行后是否自动续期；
   - 账号安全：调用量与封号迹象。
2. 实测之前，实验渠道只开给少数部门做内部评估，不承担任何业务流量。

## 路线复评

| 选项 | 说明 | 评价 |
|------|------|------|
| A. 维持「仅内部实验」 | CLIProxyAPI 只服务开通实验权限的部门，三道隔离＋巡检 | **推荐**。风险可控，已有完整隔离与审计；成本收益待真实账号数据 |
| B. 订阅额度对外售卖 | 把订阅号池接到客户组织 | **否决**。违反订阅条款，法律与封号风险高（方案 13.2），也与 ADR-0018 冲突 |
| C. 放弃订阅路线 | 只用官方 API 与国内订阅渠道 | 保留为退路：若真实实测发现限额过低、封号或计量不可信，关闭 `experiment.cliproxyapi.enabled`、把渠道置为 archived 即可，不留残余 |
| D. 实验渠道单独一套 LiteLLM | 隔离最彻底 | 暂不做（ADR-0018 已列）；若 A 转为长期、规模变大再拆 |

**决定**：维持 A。待真实账号实测完成后由架构评审按以下门槛复评：

- 计量：usage 与订阅后台误差 ≤ 1%；
- 稳定性：一周内可用率 ≥ 99%，无封号或风控警告；
- 收益：同等调用量下成本低于官方 API 至少 30%，否则不值得承担运维与合规成本，转 C。
