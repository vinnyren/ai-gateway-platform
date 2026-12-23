"""OpenCode 本机实验入口。只允许当前合成用例，客户端不接触供应商密钥。"""

import json
import os
import secrets
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx

from .cases import Observation, measure


def selected(body: dict[str, Any], obs: Observation) -> bool:
    users = [m["content"] for m in body["messages"] if m["role"] == "user"]
    if len(users) != 1 or body.get("model") != obs.model.route:
        return False
    content = users[0]
    if isinstance(content, list):
        content = "".join(p["text"] for p in content if p.get("type") == "text")
    return content in (obs.case.prompt, json.dumps(obs.case.prompt, ensure_ascii=False))


def run(binary: Path, client: httpx.Client, obs: Observation) -> dict[str, Any]:
    token = secrets.token_urlsafe()
    result: dict[str, Any] = {}

    class OneCase(BaseHTTPRequestHandler):
        timeout = 8

        def log_message(self, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if (
                    not 0 < size <= 512 * 1024
                    or self.path != "/v1/chat/completions"
                    or not secrets.compare_digest(
                        self.headers.get("Authorization", ""), "Bearer " + token
                    )
                    or result
                    or not selected(json.loads(self.rfile.read(size)), obs)
                ):
                    self.send_error(400)
                    return
                result.update(measure(client, obs))
                if not result["pass"]:
                    self.send_error(400)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                data = {
                    "id": "chatcmpl-local",
                    "object": "chat.completion.chunk",
                    "model": obs.model.route,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": obs.reply},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": result["usage"],
                }
                self.wfile.write(("data: " + json.dumps(data) + "\n\ndata: [DONE]\n\n").encode())
            except (KeyError, AttributeError, ValueError, TypeError, OSError):
                self.close_connection = True

    with tempfile.TemporaryDirectory() as home, HTTPServer(("127.0.0.1", 0), OneCase) as local:
        cfg = {
            "provider": {
                "localtest": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Gateway",
                    "options": {
                        "baseURL": f"http://127.0.0.1:{local.server_port}/v1",
                        "apiKey": token,
                    },
                    "models": {obs.model.route: {"name": obs.model.requested}},
                }
            },
            "enabled_providers": ["localtest"],
            "permission": "deny",
            "autoupdate": False,
            "share": "disabled",
        }
        env = {
            "PATH": os.defpath,
            "HOME": home,
            "XDG_DATA_HOME": home + "/data",
            "XDG_CONFIG_HOME": home + "/config",
            "XDG_CACHE_HOME": home + "/cache",
            "OPENCODE_CONFIG_CONTENT": json.dumps(cfg),
            "OPENCODE_DISABLE_MODELS_FETCH": "true",
            "OPENCODE_DISABLE_AUTOUPDATE": "true",
            "OPENCODE_DISABLE_DEFAULT_PLUGINS": "true",
            "OPENCODE_DISABLE_PROJECT_CONFIG": "true",
        }
        worker = threading.Thread(target=local.serve_forever, daemon=True)
        worker.start()
        try:
            response = subprocess.run(
                [
                    str(binary.resolve()),
                    "run",
                    "--format",
                    "json",
                    "--model",
                    "localtest/" + obs.model.route,
                    "--title",
                    "Gateway unit test",
                    obs.case.prompt,
                ],
                env=env,
                cwd=home,
                timeout=100,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
        finally:
            local.shutdown()
            worker.join()
        if not result:
            raise RuntimeError("OpenCode 未发起指定用例")
        result["client"] = "opencode"
        if result["pass"] and (
            response.returncode
            or not any(
                json.loads(line).get("part", {}).get("text", "").strip() == obs.reply
                for line in response.stdout.splitlines()
                if line.startswith(b"{")
            )
        ):
            result.update({"pass": False, "reason": "client_error"})
        return result
