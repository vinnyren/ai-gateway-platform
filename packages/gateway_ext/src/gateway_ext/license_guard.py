"""零商业许可守卫（ADR-0007）：发现 LiteLLM Enterprise 许可证即拒绝运行。"""

import os
import sys
from collections.abc import Mapping

FORBIDDEN_ENV_VARS = ("LITELLM_LICENSE",)
EXIT_CODE = 78  # EX_CONFIG


class EnterpriseLicenseDetectedError(RuntimeError):
    pass


def assert_no_enterprise_license(env: Mapping[str, str] | None = None) -> None:
    environ = os.environ if env is None else env
    found = [name for name in FORBIDDEN_ENV_VARS if environ.get(name)]
    if found:
        raise EnterpriseLicenseDetectedError(
            f"检测到 {', '.join(found)}：本平台只使用 LiteLLM MIT 核心，禁止启用 Enterprise 许可"
        )


def enforce(env: Mapping[str, str] | None = None) -> None:
    """检查失败时打印原因并以 EXIT_CODE 退出进程。

    包导入（LiteLLM 加载回调时）与镜像入口都走这里，保证退出码一致。
    """
    try:
        assert_no_enterprise_license(env)
    except EnterpriseLicenseDetectedError as exc:
        print(f"[gateway_ext] {exc}", file=sys.stderr)
        raise SystemExit(EXIT_CODE) from exc
