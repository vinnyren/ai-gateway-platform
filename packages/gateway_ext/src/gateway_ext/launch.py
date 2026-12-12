"""派生镜像的入口：先做许可守卫，再把控制权交给 litellm CLI。

不依赖官方镜像自带的入口脚本，避免其路径随版本变化。
"""

import os
import sys

from gateway_ext.license_guard import (
    EXIT_CODE,
    EnterpriseLicenseDetectedError,
    assert_no_enterprise_license,
)


def main() -> None:
    try:
        assert_no_enterprise_license()
    except EnterpriseLicenseDetectedError as exc:
        print(f"[gateway_ext] {exc}", file=sys.stderr)
        sys.exit(EXIT_CODE)
    os.execvp("litellm", ["litellm", *sys.argv[1:]])


if __name__ == "__main__":
    main()
