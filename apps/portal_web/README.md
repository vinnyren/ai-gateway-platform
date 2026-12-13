# portal_web

门户前端：Vue 3 ＋ TypeScript ＋ Vite ＋ VeanUI ＋ UnoCSS ＋ TanStack Query。按角色路由区分运营后台（`/ops`）、内控后台（`/control`）和客户控制台（`/console`），见 `src/consoles.ts`。选型见 [ADR-0014](../../docs/adr/0014-vue-and-veanui-for-frontend.md)。

## 常用命令

```bash
pnpm install
pnpm dev          # 本地开发
pnpm build        # 生产构建
pnpm typecheck    # 类型检查
pnpm test         # 单元测试
```

## 镜像与部署

生产镜像见 `deploy/portal-web/Dockerfile`（构建上下文为仓库根目录），由 Helm chart 的 `portal.web` 部署，
与 portal-api 同域、由 Ingress 按 `/api` 分流。nginx 配置（前端路由回退、缓存、CSP）在
`deploy/portal-web/nginx.conf`；接入 OIDC 后若 Keycloak 不同源，需把它加进 CSP 的 `connect-src`。

## 添加组件

VeanUI 组件以源码形式复制到 `src/ui/`，代码归本项目所有，可以直接修改：

```bash
npx @vean/cli@0.51.5 add <component>     # 如 table、dialog、form
npx @vean/cli@0.51.5 search <keyword>
```

在云端会话里，Node 的 fetch 默认不走代理，需在命令前加 `NODE_USE_ENV_PROXY=1`。

模板里的 `S*` 组件由 `src/ui/resolver` 自动按需引入。

## 给编码代理用的工具

- 技能：`.claude/skills/vean-ui`、`.claude/skills/vean-aria`
- MCP：仓库根目录的 `.mcp.json` 配置了 `vean` 服务，可查询组件目录、示例和安装命令

## 与 `vean init` 生成结果的差异

- `@vean/cli` 0.51.5 的 npm 包不含 UI 源码，`init` 会跳过生成 `src/ui/resolver`，导致构建失败。这里按 CLI 的本意从 v0.51.5 源码补齐了该文件，并让它指向本地的 `src/ui/components`。升级 VeanUI 时需要按同样方式重新生成。
- 构建工具从模板自带的 vite-plus 换成了普通的 Vite ＋ Vitest：vite-plus 会带进几个没有声明许可证的原生依赖，过不了许可门禁。
- 补了 `@unocss/reset` 作为样式重置（模板里没有），并开启了 `skipLibCheck`。
- `src/ui/components/button/button-loading.vue`：上游 0.51.5 的 `autoLoading` 不等待异步点击处理函数，加载态会立即清除，按钮可能被重复点击。这里已在本地修复，并补了测试（`button-loading.test.ts`）。重新执行 `vean add button` 会覆盖这处修改。

## 许可门禁例外

VeanUI 依赖的 `@soybeanjs/cva` 在 npm 包和源码仓库里都没有声明许可证。项目负责人决定例外放行，已写入 `tools/license_gate/allow.toml`；尚无法务审批记录。
