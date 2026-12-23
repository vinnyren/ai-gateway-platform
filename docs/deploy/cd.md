# 主干 CD 配置

`.github/workflows/cd.yml` 实现方案 10.3 的主干发布列车：

```
push main → 构建、推送、签名三个镜像 → 预发部署＋helm test → 计费回归＋契约测试 → 审批 → 生产灰度 → 观察核对 → 全量
```

默认什么都不发布：没有设置仓库变量 `CD_REGISTRY` 时，工作流只在运行摘要里列出跳过的阶段。按下面三步逐级打开。所有品牌实例用同一组镜像（同一个 `sha-<提交>` 标签、同一摘要），差别只在各自的 values。

## 1. 镜像仓库：构建、推送、签名

| 位置 | 名称 | 值 |
| --- | --- | --- |
| 仓库变量 | `CD_REGISTRY` | 镜像前缀，例如 `ghcr.io/acme` 或 `registry.example.com/gateway` |
| 仓库密钥 | `CD_REGISTRY_USERNAME`、`CD_REGISTRY_PASSWORD` | 只在仓库不是 `ghcr.io` 时需要；ghcr.io 用工作流自带的 `GITHUB_TOKEN` |

三个镜像推送为 `<CD_REGISTRY>/gateway-litellm`、`gateway-portal`、`gateway-portal-web`，标签 `sha-<提交前 12 位>`。每个镜像按摘要用 cosign 无密钥签名（Sigstore，签名身份就是本仓库 main 分支上的 `cd.yml`）。部署前会校验签名，只接受这个身份签出的镜像；集群侧想再加一道准入校验（如 Kyverno、sigstore policy-controller），身份照此填写：

```
issuer:   https://token.actions.githubusercontent.com
identity: https://github.com/<owner>/<repo>/.github/workflows/cd.yml@refs/heads/main
```

部署按摘要锁定镜像（`sha-xxx@sha256:…`），标签被覆盖也不影响已部署的版本。

所有工作流引用的第三方 Action 都钉在完整提交 SHA 上（注释里写对应版本），CI 的许可门禁作业用 `tools/supply_chain/check_action_pins.py` 拒绝可变标签。`cd.yml` 的步骤跑在能推镜像、能拿 OIDC 令牌签名的作业里，上游标签被改写不能让它们换代码。Dependabot（`.github/dependabot.yml`）每周提 PR 一并更新 SHA 和版本注释；合并前审阅上游这一版的变更。

## 2. 预发

1. 在仓库 Settings → Environments 新建 `staging`。
2. Environment `staging` 的变量与密钥：

   | 类型 | 名称 | 值 |
   | --- | --- | --- |
   | 变量 | `CD_NAMESPACE` | 预发命名空间 |
   | 变量 | `CD_RELEASE` | helm 发布名，如 `gw` |
   | 变量 | `CD_VALUES` | 仓库内的 values 文件，空格分隔；首次安装必填，之后沿用线上 values 再叠加这些文件 |
   | 变量 | `CD_LITELLM_SECRET` | 可选，LiteLLM master key 所在 Secret，默认 `gateway-litellm`（键 `master-key`） |
   | 密钥 | `CD_KUBECONFIG` | 预发集群 kubeconfig 全文；账号只需该命名空间的部署权限与 port-forward |

3. 仓库变量 `CD_STAGING_ENABLED` 设为 `true`。

预发作业：校验签名 → `tools/cd/release.sh deploy`（chart 的迁移 Job 随之执行）→ `helm test`。随后的门禁作业在主干代码上重跑计费回归金标准（[`docs/drills/P2-billing-regression.md`](../drills/P2-billing-regression.md)），再经 port-forward 对预发上的 LiteLLM 跑 Admin API 契约测试（`packages/contracts/tests/test_litellm_admin_contract.py`）；契约用例被跳过也算失败。

## 3. 生产：审批与灰度

1. 新建 Environment `production`，在其 **Required reviewers** 里加上有权批准上线的人，这就是方案里的「审批」：作业停在这里，批准后才拿到生产集群凭据。可再勾选 *Prevent self-review*，并在 Deployment branches 里只允许 `main`。
2. Environment `production` 的变量与密钥同预发（`CD_NAMESPACE`、`CD_RELEASE`、`CD_VALUES`、`CD_KUBECONFIG`），另可设 `CD_PROMETHEUS_URL`（集群内 Prometheus 的地址，GitHub Runner 须能访问；用自托管 Runner 或经内网代理）。
3. 仓库变量 `CD_PRODUCTION_ENABLED` 设为 `true`。可选：`CD_CANARY_MINUTES`（观察分钟数，默认 15）、`CD_CANARY_REPLICAS`（灰度副本数，默认 1）。

生产作业（ADR-0024）：

1. `release.sh canary`：起 `litellm.canary.replicas` 个新镜像的 LiteLLM 副本，与稳定版同挂一个 Service，按副本数分得流量；稳定版与门户不动。首次安装没有稳定版，跳过灰度直接全量。
2. 等观察期，`release.sh check`：灰度副本就绪、无重启、已在 Service 后端；配了 `CD_PROMETHEUS_URL` 时，再查灰度副本「计费不可用」拒绝占全部预扣的比例（默认上限 2%，`CANARY_MAX_ERROR_RATIO`）。按 namespace 与灰度 Pod 过滤。窗口内总预扣增量不足 `CANARY_MIN_REQUESTS`（默认 1）、未采集或无效数据会终止发布。
3. 核对失败：`release.sh abort` 关闭灰度，作业失败，生产保持原版本。
4. 核对通过：`release.sh deploy` 全量换新镜像（含门户与迁移）并关闭灰度。

## 约束与手工操作

- **迁移只允许向后兼容**（expand/contract）：预发、灰度期间新旧版本同时连同一个库。删列、改名分两次发布：先发不再读写旧列的版本，下一次再删。
- 同一时间只跑一条发布列车（`concurrency: cd`），后来的提交排队，不取消在途发布。
- 手工回滚：在 Actions 里对旧提交「Re-run」生产作业，或直接
  `RELEASE=gw NAMESPACE=prod REGISTRY=… tools/cd/release.sh deploy sha-<旧提交>`；也可以 `helm rollback`。
- 手工关闭卡住的灰度：`RELEASE=gw NAMESPACE=prod tools/cd/release.sh abort`。
- `release.sh` 也在 kind 端到端（`deploy/k8s/e2e/run.sh`）里每次 CI 真跑一遍灰度起、核对、关闭。
