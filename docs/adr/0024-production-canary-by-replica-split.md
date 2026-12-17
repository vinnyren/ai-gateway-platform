# 生产灰度按副本分流：同一 Service 下多挂一个灰度 Deployment

方案 10.3 的主干 CD 最后一步是「审批 → 生产灰度」。灰度对象是数据面 LiteLLM（客户请求、预扣与插件都在这里）；门户与 worker 只做向后兼容的迁移（expand/contract），随全量一起换。

chart 增加可选的 `litellm.canary`：打开后多渲染一个 `<release>-litellm-canary` Deployment，Pod 规格与稳定版共用同一个模板、只换镜像标签，Pod 带上与稳定版相同的组件标签，外加 `gateway-platform/track: canary`。Service 选择器不变，灰度副本因此按副本数分得流量（3 个稳定副本＋1 个灰度副本约 25%）。灰度 Deployment 的选择器多一个 track 标签；稳定版的选择器、Pod 模板与配置校验和都不受灰度开关影响，打开、关闭灰度不会重建稳定副本。

发布动作写在 `tools/cd/release.sh`（deploy / canary / check / abort），CD 工作流与 kind 端到端共用，后者每次 CI 真跑一遍「灰度起、进入 Service 后端、核对、关闭」。核对看灰度副本是否就绪、有无重启；配了 Prometheus 时再看灰度副本「计费不可用」拒绝占预扣的比例。

## Considered Options

- **服务网格或 Ingress 按权重分流**（Istio、Argo Rollouts、ingress-nginx canary 注解）：比例更精确，但要求集群装网格或特定 Ingress，Argo Rollouts 还要把 Deployment 换成它的 CRD。各品牌集群不统一，不能作为前提。
- **新建一个灰度 Release**：两个 Release 会各自跑迁移 Job、各有一套定时任务，容易重复执行。
- **改稳定版 Deployment 的选择器**加 track 标签：Deployment 选择器不可变，已有实例只能删了重建，造成中断。

## Consequences

- 灰度比例只能是副本数之比；开了 HPA 时稳定版副本随负载变化，比例随之浮动。
- 稳定版 Deployment 的选择器也能匹配灰度 Pod。Kubernetes 按 ownerReference 区分归属，不会互相接管，但 HPA 计算 CPU 利用率时会把灰度 Pod 算进去；灰度只持续观察期，影响有限。
- 首次安装没有稳定版，直接全量，不灰度。
