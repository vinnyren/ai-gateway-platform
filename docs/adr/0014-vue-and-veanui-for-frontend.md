# 前端采用 Vue 3 ＋ VeanUI，取代 React ＋ Ant Design

前端开发将大量交给命令行编码代理（Claude Code 等），组件库对代理是否友好因此成为首要标准。VeanUI（`@vean/*`，MIT）在这一点上明显更好：

- `vean` CLI 按 shadcn 方式把组件源码复制进仓库，代码归项目所有，代理能直接阅读和修改，不必猜黑盒组件的内部行为；
- CLI 自带 MCP 服务（`vean mcp`），代理可以查询组件目录和已安装的组件；
- 官方提供代理技能（`vean-ui`、`vean-aria`），附逐组件的 props/emits/slots 摘要，另有 `llms.txt`；
- 逻辑层 `@vean/aria` 与样式层 `@vean/ui` 分离，无障碍行为由 aria 层统一负责。

技术栈改为 Vue 3.5 ＋ TypeScript ＋ Vite ＋ VeanUI（`@vean/ui`、UnoCSS 预设 `@vean/unocss`）＋ TanStack Query（`@tanstack/vue-query`）。前端语言仍是 TypeScript，ADR-0006「语言数封顶为 2」不受影响。

## Considered Options

- React 18 ＋ Ant Design（原方案）：生态最大、后台组件最全，但组件以 npm 黑盒形式交付，代理只能依据文档和类型推断其行为，定制主题要绕道 token 与样式覆盖。

## Consequences

- 前端招聘与评审要求从 React 改为 Vue 3（组合式 API）。
- VeanUI 仍是 0.x 版本，由单一社区（SoybeanJS）维护：锁定小版本，升级前先读 changelog。组件源码已复制进仓库，上游停更时可以自行维护。
- `vean add` 从 `veanui.com/r` 拉取组件，文档也在 `veanui.com`。云端开发环境的网络白名单需要放行该域名。
- VeanUI 依赖的 `@soybeanjs/cva`（同一维护者）没有声明许可证，npm 包和源码仓库里都没有。项目负责人决定在许可门禁中例外放行（`tools/license_gate/allow.toml`），尚无法务审批记录。
- 复杂数据表格等重型后台组件，VeanUI 不一定能覆盖到 Ant Design 的程度。缺口按需补齐，不为此再引入第二套组件库。
