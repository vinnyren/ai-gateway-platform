# 品牌素材在运行时从 ConfigMap 读取，不进镜像、不在构建时注入

方案 5.14 要求品牌差异全部收敛到 Helm values、所有品牌共用同一镜像。前端是 Vite 构建的静态站点，品牌名、Logo、主色、页脚如果在构建时注入（`import.meta.env` 或替换 `index.html`），每个品牌就得构建一份镜像，发布列车随品牌数翻倍，也就违背了「同一镜像」。

我们让前端在启动时读取 `/brand/brand.json`：

- 镜像里自带一份中性的默认 `brand.json` 与默认 Logo。
- chart 把 `values.brand` 渲染成 ConfigMap（`brand.json`、文本素材放 `data`、PNG/ICO 等放 `binaryData`），**逐个文件** subPath 挂到 nginx 的 `/brand/` 下，镜像里的默认文件不会被整个目录遮住。subPath 挂载不随 ConfigMap 热更新，所以 Deployment 带 `checksum/brand` 注解，改品牌即滚动重启。
- 前端对 `brand.json` 做白名单校验：Logo 与图标只接受同源路径（CSP `img-src 'self'` 不放宽），链接只接受 http(s)，主色只接受十六进制色值；不合法的字段回落到默认值，一份写错的 ConfigMap 不会弄坏页面。
- Keycloak 两个 realm 的 `displayName`、客户 realm 的邮件发件人名称用 `brand.name` 渲染。

## Considered Options

- **构建参数注入**：最简单，但一个品牌一份镜像；镜像签名、许可门禁、漏洞扫描都要按品牌重复。不取。
- **后端接口返回品牌**（如 `/api/v1/brand`）：Logo 等二进制还得另找地方放，而且 `index.html` 的标题、图标在后端可用前就要显示。静态文件由同一个 nginx 提供更直接。
- **Keycloak 自定义登录主题**：要把主题打进 Keycloak 镜像或挂卷，且主题模板随 Keycloak 版本变化。先只做 realm 显示名，自定义主题留给有需要的品牌按 Keycloak 文档自行挂载。

## Consequences

- `KeycloakRealmImport` 只在 realm 首次创建时生效，实例运行后改品牌名要在 Keycloak 控制台同步改 realm 显示名（部署手册写明）。
- 品牌 ConfigMap 受 1 MiB 上限约束，大图应压缩或改用 SVG。
