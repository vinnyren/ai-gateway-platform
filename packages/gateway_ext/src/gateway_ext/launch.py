"""派生镜像入口。执行许可守卫，在官方 CLI 启动 ASGI 服务前装配客户身份校验。"""

import os
import sys

from gateway_ext.license_guard import enforce


def main() -> None:
    enforce()
    # 此镜像按副本扩容。多进程/reload 会在子进程重新导入裸 ASGI 应用，绕过入口。
    args = sys.argv[1:]
    workers = os.getenv("NUM_WORKERS", os.getenv("DEFAULT_NUM_WORKERS_LITELLM_PROXY", "1"))
    for index, arg in enumerate(args):
        if arg == "--num_workers":
            workers = args[index + 1] if index + 1 < len(args) else ""
        if arg.startswith("--num_workers="):
            workers = arg.partition("=")[2]
    if workers != "1" or any(a in args for a in ("--reload", "--run_granian")):
        raise SystemExit("客户身份校验要求每个容器运行一个工作进程，请按副本扩容")
    from litellm.proxy.proxy_cli import run_server
    from litellm.proxy.proxy_server import app

    from gateway_ext.downstream import CustomerGate
    from gateway_ext.http_contract import InferenceContract

    app.add_middleware(CustomerGate)
    app.add_middleware(InferenceContract)
    run_server()


if __name__ == "__main__":
    main()
