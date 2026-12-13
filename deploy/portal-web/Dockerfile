# syntax=docker/dockerfile:1
# 门户前端镜像：构建 portal_web 静态资源，由非 root 的 nginx 提供（SPA 路由回退到 index.html）。
# /api 由 Ingress 直接转给 portal-api，本镜像不做反向代理。构建上下文为仓库根目录：
#   docker build -f deploy/portal-web/Dockerfile -t gateway-portal-web .

FROM node:22-bookworm-slim AS build
WORKDIR /src
# pnpm 版本与 package.json 的 packageManager 一致（不用 corepack：免去它的下载确认与签名密钥问题）
RUN npm install -g pnpm@10.20.0 --no-fund --no-audit
COPY apps/portal_web/package.json apps/portal_web/pnpm-lock.yaml apps/portal_web/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY apps/portal_web ./
RUN pnpm build

# nginx 官方的非 root 变体：uid 101，监听 8080，临时文件与 pid 都在 /tmp
FROM nginxinc/nginx-unprivileged:1.28-alpine
COPY deploy/portal-web/nginx.conf /etc/nginx/conf.d/default.conf
COPY deploy/portal-web/csp.conf /etc/nginx/portal/csp.conf
COPY --from=build /src/dist /usr/share/nginx/html
EXPOSE 8080
