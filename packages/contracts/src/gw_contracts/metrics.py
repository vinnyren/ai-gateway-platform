"""Prometheus 指标端口（方案 11.1 可观测）。

网关、portal_api、portal_worker 每个 Pod 只有一个进程（LiteLLM 不开多 worker，uvicorn 单进程，
横向靠副本数），所以直接用 prometheus_client 的默认注册表，不需要多进程模式。

指标走独立端口（chart 统一设 GW_METRICS_PORT=9100），不和业务端口共用：Ingress 只转发
业务端口，指标不会对外暴露。未设置或为 0 表示不开启（单元测试、本地开发）。
"""

import logging
import os
import threading

from prometheus_client import start_http_server

logger = logging.getLogger("gw_contracts.metrics")

_lock = threading.Lock()
_started: set[int] = set()


def metrics_port(env: str = "GW_METRICS_PORT") -> int:
    return int(os.environ.get(env) or "0")


def serve(port: int | None = None) -> bool:
    """在后台线程开启 /metrics。同一进程重复调用只开一次；端口被占用时只记日志，不影响业务。"""
    port = metrics_port() if port is None else port
    if port <= 0:
        return False
    with _lock:
        if port in _started:
            return True
        try:
            start_http_server(port)
        except OSError:
            logger.exception("cannot serve metrics on port %d", port)
            return False
        _started.add(port)
    logger.info("serving Prometheus metrics on :%d/metrics", port)
    return True
