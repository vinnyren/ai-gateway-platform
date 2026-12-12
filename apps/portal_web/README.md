# portal_web

门户前端：Vue 3 ＋ TypeScript ＋ Vite（vite-plus）＋ VeanUI ＋ UnoCSS。选型见 [ADR-0014](../../docs/adr/0014-vue-and-veanui-for-frontend.md)。

## 常用命令

```bash
pnpm install
pnpm dev          # 本地开发
pnpm build        # 生产构建
pnpm exec vue-tsc --noEmit   # 类型检查
```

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

`@vean/cli` 0.51.5 的 npm 包不含 UI 源码，`init` 会跳过生成 `src/ui/resolver`，构建因此失败。这里按 CLI 的本意从 v0.51.5 源码补齐了该文件，并让它指向本地的 `src/ui/components`。另外补装了 `vite`（指向 vite-plus-core）和 `@types/node`，并开启了 `skipLibCheck`。
