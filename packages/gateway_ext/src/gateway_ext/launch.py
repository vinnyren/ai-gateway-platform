"""派生镜像的入口：先做许可守卫，再把控制权交给 litellm CLI。

不依赖官方镜像自带的入口脚本，避免其路径随版本变化。
许可守卫在包导入时（gateway_ext/__init__.py）已执行，这里再显式调用一次，
使入口的意图在本文件内可见。
"""

import os
import sys

from gateway_ext.license_guard import enforce


def main() -> None:
    enforce()
    os.execvp("litellm", ["litellm", *sys.argv[1:]])


if __name__ == "__main__":
    main()
