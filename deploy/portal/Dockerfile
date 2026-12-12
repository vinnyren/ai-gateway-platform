# syntax=docker/dockerfile:1
# 门户镜像：portal_api（uvicorn、alembic、维护任务）与 portal_worker 共用一个镜像，
# 由 K8s 的 command 区分角色。构建上下文为仓库根目录：
#   docker build -f deploy/portal/Dockerfile -t gateway-portal .
# 只安装两个应用及其依赖；gateway_ext（及 litellm）不进入此镜像。

FROM python:3.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# 工作区成员的 pyproject 都要在场，uv 才能按锁文件解析；源码只需要两个应用和共享包
COPY pyproject.toml uv.lock ./
COPY packages packages
COPY apps/portal_api apps/portal_api
COPY apps/portal_worker apps/portal_worker
RUN uv sync --frozen --no-dev --no-editable --package portal-api \
 && uv sync --frozen --no-dev --no-editable --inexact --package portal-worker

FROM python:3.12-slim-bookworm
RUN useradd --system --uid 10001 --no-create-home app
COPY --from=build /app/.venv /app/.venv
# alembic 按 script_location=%(here)s/migrations 找迁移脚本
COPY apps/portal_api/alembic.ini /app/alembic/alembic.ini
COPY apps/portal_api/migrations /app/alembic/migrations
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
USER 10001
EXPOSE 8000
CMD ["uvicorn", "portal_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
