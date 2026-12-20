"""仅在本机监听的实验中继。每次只允许当前固定题目的一次上游请求。"""

import json
import secrets
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import httpx

from .cases import Observation

ENDPOINTS = {
    "ARK": "https://ark.cn-beijing.volces.com/api/coding/v3/chat/completions",
    "QF": "https://qianfan.baidubce.com/v2/tokenplan/personal/chat/completions",
}


class Relay:
    def __init__(self, credentials: Mapping[str, str], upstream: httpx.Client) -> None:
        self._keys = credentials
        self._upstream = upstream
        self.tokens = {name: secrets.token_urlsafe(32) for name in ENDPOINTS}
        self.current: Observation | None = None

    def claim(self, path: str, auth: str, payload: dict[str, Any]) -> Observation | None:
        obs = self.current
        if obs is None or obs.claimed:
            return None
        provider = obs.model.provider
        if (
            path != f"/{provider}/chat/completions"
            or not secrets.compare_digest(auth, "Bearer " + self.tokens[provider])
            or payload.get("model") != obs.model.requested
            or payload.get("messages") != obs.case.request(obs.model.requested)["messages"]
            or payload.get("stream", False) is not (obs.case.name == "stream")
        ):
            return None
        obs.claimed = True
        return obs

    def forward(self, obs: Observation, handler: BaseHTTPRequestHandler) -> None:
        provider = obs.model.provider
        # 重建请求，禁止额外透传客户端消息、路由、工具或鉴权头。
        with self._upstream.stream(
            "POST",
            ENDPOINTS[provider],
            headers={"Authorization": "Bearer " + self._keys[provider]},
            json=obs.case.request(obs.model.requested),
            follow_redirects=False,
        ) as response:
            obs.status = response.status_code
            if response.status_code != 200:
                handler.send_error(response.status_code)
                return
            stream = obs.case.name == "stream"
            handler.send_response(response.status_code)
            handler.send_header(
                "Content-Type", "text/event-stream" if stream else "application/json"
            )
            handler.end_headers()
            private = tuple(self._keys.values())
            for line in response.iter_lines() if stream else [response.read().decode()]:
                # 防止将上游意外回显的凭证继续交给网关进程。
                if any(key in line for key in private):
                    obs.inconsistent = True
                    return
                if not stream or line.startswith("data:"):
                    data = line.removeprefix("data:").strip()
                    if data == "[DONE]":
                        obs.done = True
                        # 客户端一读到结束帧便可关闭连接，不能等到 socket 释放才记录上游终态。
                        obs.ended_ns = time.time_ns()
                    elif data:
                        obs.observe(json.loads(data), private)
                handler.wfile.write((line + "\n").encode())
                handler.wfile.flush()


@contextmanager
def serve(relay: Relay) -> Iterator[int]:
    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    self.send_error(413)
                    return
                obs = relay.claim(
                    self.path,
                    self.headers.get("Authorization", ""),
                    json.loads(self.rfile.read(size)),
                )
                if obs is None:
                    self.send_error(403)
                    return
                obs.started_ns = time.time_ns()
                try:
                    relay.forward(obs, self)
                finally:
                    obs.ended_ns = obs.ended_ns or time.time_ns()
            except (httpx.HTTPError, OSError, ValueError, AttributeError, TypeError):
                self.close_connection = True

    class QuietServer(HTTPServer):
        def handle_error(self, *args: Any) -> None:
            # 默认处理器将 traceback 输出到 stderr，可能包含报文片段。
            pass

    with QuietServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()
