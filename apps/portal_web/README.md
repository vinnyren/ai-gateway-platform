# portal_web

门户前端：Vue 3 ＋ TypeScript ＋ Vite ＋ VeanUI ＋ UnoCSS ＋ TanStack Query。按角色路由区分运营后台（`/ops`）、内控后台（`/control`）和客户控制台（`/console`），见 `src/consoles.ts`。选型见 [ADR-0014](../../docs/adr/0014-vue-and-veanui-for-frontend.md)。

## 常用命令

```bash
pnpm install
pnpm dev          # 本地开发
pnpm build        # 生产构建
pnpm typecheck    # 类型检查
pnpm test         # 单元测试
pnpm gen:api      # 由 src/api/openapi.json 生成接口类型 src/api/schema.d.ts
pnpm gen:icons    # 重新抽取组件用到的图标 src/ui/icons.generated.json
```

## 接口类型

`src/api/openapi.json` 是门户 API 文档的副本，改了后端接口后在仓库根目录执行
`uv run python -m portal_api.openapi > apps/portal_web/src/api/openapi.json`，再执行 `pnpm gen:api`。
后端测试 `test_openapi_is_current` 会在副本过期时失败。

## 登录

授权码＋PKCE（oidc-client-ts），`/auth/callback` 为回调地址；客户控制台走 customer realm，
运营与内控后台走 staff realm。配置在启动时读 `GET /api/v1/web-config`。

## 运营与内控后台

两个后台共用 `src/staff/StaffLayout.vue`：员工登录（staff realm）后，侧边菜单取自 `GET /api/v1/console/menus`，
按钮显隐按 `/me` 的 `permissions`（`src/staff/perms.ts` 的 `can()`），接口照旧在服务端逐个校验（ADR-0022）。
页面路径与服务端菜单目录 `portal_api/console_menu.py` 一致，路由见 `src/router.ts`；页面在 `src/views/ops`、
`src/views/control`、`src/views/system`。写操作统一走 `src/staff/ActionDialog.vue`（填写原因后提交，进审计）。
VeanUI 的下拉选项值不能是空串，「全部」「无」一类选项用 `all`、`none` 等占位值。

## 图标

组件库默认在运行时向 api.iconify.design 取图标，生产 CSP 与内网部署都不允许。`scripts/icons.mjs`
扫描 `src/` 与 `@vean/aria` 用到的图标名，从本地图标集（`@iconify-json/lucide` ISC、
`@iconify-json/svg-spinners` MIT）抽成子集随包发布；`src/icons.test.ts` 在缺图标时失败，
新增组件后执行 `pnpm gen:icons`。

## 镜像与部署

生产镜像见 `deploy/portal-web/Dockerfile`（构建上下文为仓库根目录），由 Helm chart 的 `portal.web` 部署，
与 portal-api 同域、由 Ingress 按 `/api` 分流。nginx 配置（前端路由回退、缓存、CSP）在
`deploy/portal-web/nginx.conf`；CSP `connect-src` 里 IdP 的源由 chart 的 ConfigMap 写入 `/etc/nginx/portal/csp.conf`。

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
