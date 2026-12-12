# syntax=docker/dockerfile:1
# LiteLLM 派生镜像：官方镜像按 digest 锁定（ADR-0007），叠加 gateway_ext 插件。
# 升级流程：同时修改此处 digest 与 packages/gateway_ext/pyproject.toml 中的 litellm 版本，
# 契约测试通过后方可合入。
#
# 构建上下文为仓库根目录，需先执行：uv build --all-packages -o dist/
#
# 官方镜像 ghcr.io/berriai/litellm:v1.113.3 的多架构索引 digest
FROM ghcr.io/berriai/litellm@sha256:64fa7b0363586fbf7bb4498d602cc41fe1b9419d2dda0851a3ff269ff11a3dbb

# 官方镜像的 Python 环境是 uv 创建的 /app/.venv，不含 pip，且镜像以非 root 用户运行。
# 构建时以 bind mount 挂载 uv 与 wheel，最终镜像既不留 uv 也不留 wheel 文件。
# --no-deps：litellm 与 pydantic 由官方镜像提供，不得被覆盖
RUN --mount=from=ghcr.io/astral-sh/uv:0.11.32,source=/uv,target=/bin/uv \
    --mount=type=bind,source=dist,target=/tmp/wheels \
    uv pip install --python "$(command -v python)" --no-cache --no-deps \
      /tmp/wheels/gw_domain-*.whl /tmp/wheels/gw_contracts-*.whl /tmp/wheels/gateway_ext-*.whl

COPY deploy/litellm/config.yaml /app/gateway/config.yaml

# 自带入口：先做零商业许可守卫，再 exec litellm CLI
ENTRYPOINT ["python", "-m", "gateway_ext.launch"]
CMD ["--config", "/app/gateway/config.yaml", "--port", "4000"]
