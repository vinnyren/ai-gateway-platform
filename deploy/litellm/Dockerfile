# LiteLLM 派生镜像：官方镜像按 digest 锁定（ADR-0007），叠加 gateway_ext 插件。
# 升级流程：同时修改此处 digest 与 packages/gateway_ext/pyproject.toml 中的 litellm 版本，
# 契约测试通过后方可合入。
#
# 构建上下文为仓库根目录，需先执行：uv build --all-packages -o dist/
#
# 官方镜像 ghcr.io/berriai/litellm:v1.113.3 的多架构索引 digest
FROM ghcr.io/berriai/litellm@sha256:64fa7b0363586fbf7bb4498d602cc41fe1b9419d2dda0851a3ff269ff11a3dbb

COPY dist/gw_domain-*.whl dist/gw_contracts-*.whl dist/gateway_ext-*.whl /tmp/wheels/
# --no-deps：litellm 与 pydantic 由官方镜像提供，不得被覆盖
RUN python -m pip install --no-cache-dir --no-deps /tmp/wheels/*.whl && rm -rf /tmp/wheels

COPY deploy/litellm/config.yaml /app/gateway/config.yaml

# 自带入口：先做零商业许可守卫，再 exec litellm CLI
ENTRYPOINT ["python", "-m", "gateway_ext.launch"]
CMD ["--config", "/app/gateway/config.yaml", "--port", "4000"]
