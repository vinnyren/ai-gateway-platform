"""Personal OpenCode sessions. One loopback listener and one exact request per run."""

import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from time import time_ns
from typing import Any

import httpx

from gw_contracts.events import normalize_usage
from portal_api.probes.receipts import PLANS
from tools.model_probe.bridge import ENDPOINTS

from .ledger import span

Record = dict[str, Any]


def observe(row: Record, data: Record) -> str:
    """Only retain typed metering fields, never the upstream body."""
    if "error" in data:
        raise ValueError
    if model := data.get("model"):
        if model != row["model"]:
            row["error"] = "version"
            raise ValueError
        row["verified"] = True
    ref = data.get("id")
    if isinstance(ref, str) and re.fullmatch(r"[\w.:-]{1,100}", ref, re.ASCII):
        row["reference"] = ref
    if usage := data.get("usage"):
        p, c, t = (usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens"))
        tokens = normalize_usage(usage).model_dump()
        if (
            any(type(n) is not int or not 0 <= n <= 10**7 for n in (p, c, t))
            or p + c != t
            or p
            != sum(tokens[k] for k in ("input_tokens", "cache_read_tokens", "cache_write_tokens"))
            or c != tokens["output_tokens"] + tokens["reasoning_tokens"]
        ):
            raise ValueError
        if p:
            row.update(tokens=tokens, prompt=p, completion=c)
    text = ""
    for choice in data.get("choices") or []:
        if reason := choice.get("finish_reason"):
            row["finish"] = reason if reason in ("stop", "length") else "other"
        text += (choice.get("delta") or {}).get("content") or ""
    if text and row["first"] is None:
        row["first"] = round((time_ns() - row["start"]) / 1e6)
    return text


def forward(row: Record, key: str, body: Record, handler: BaseHTTPRequestHandler) -> str:
    # Only allow the OpenCode system message and the submitted programming prompt.
    provider, model = PLANS[row["alias"]]
    endpoint = row["endpoint"] + "/chat/completions"
    if endpoint != ENDPOINTS[provider] or model != row["model"] or provider != row["provider"]:
        raise ValueError("unregistered transport")

    payload = dict(
        model=row["model"],
        messages=body["messages"],
        stream=True,
        stream_options={"include_usage": True},
        max_tokens=row["limit"],
    )
    answer = ""
    done = False
    size = 0
    with (
        httpx.Client(timeout=row["timeout"], trust_env=False) as client,
        client.stream(
            "POST",
            endpoint,
            headers={"Authorization": "Bearer " + key},
            json=payload,
            follow_redirects=False,
        ) as res,
    ):
        row["http"] = res.status_code
        if res.status_code != 200:
            row["error"] = "http"
            raise ValueError
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        for line in res.iter_lines():
            size += len(line)
            if key in line or size > 4_000_000:
                raise ValueError
            if not line.startswith("data:"):
                continue
            part = line[5:].strip()
            if not part:
                continue
            if part == "[DONE]":
                done = True
            else:
                answer += observe(row, json.loads(part))
            handler.wfile.write((line + "\n\n").encode())
            handler.wfile.flush()
            if done:
                break
    if not done or not row["verified"] or row["finish"] not in ("stop", "length") or key in answer:
        raise ValueError
    if not row["tokens"]:
        row["error"] = "usage"
        raise ValueError
    return answer


def matches(body: Record, route: str, prompt: str) -> bool:
    if body.get("model") != route or body.get("stream") is not True:
        return False
    users = []
    for m in body["messages"]:
        if m["role"] == "system":
            continue
        if m["role"] != "user":
            return False
        content = m["content"]
        if isinstance(content, list):
            if any(p.get("type") != "text" for p in content):
                return False
            content = "".join(p["text"] for p in content)
        users.append(content)
    return len(users) == 1 and users[0] in (prompt, json.dumps(prompt, ensure_ascii=False))


def execute(binary: Path, key: str, prompt: str, row: Record) -> str:
    bearer = secrets.token_urlsafe(32)
    claimed = False
    answer = ""

    class Handler(BaseHTTPRequestHandler):
        timeout = 6

        def log_message(self, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            nonlocal claimed, answer
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if (
                    claimed
                    or self.path != "/v1/chat/completions"
                    or not 0 < size <= 512 * 1024
                    or not secrets.compare_digest(
                        self.headers.get("Authorization", ""), "Bearer " + bearer
                    )
                ):
                    self.send_error(403)
                    return
                body = json.loads(self.rfile.read(size))
                if not matches(body, row["route"], prompt):
                    self.send_error(400)
                    return
                claimed = True
                with span(row, "supplier", "client"):
                    answer = forward(row, key, body, self)
            except (
                httpx.HTTPError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                OSError,
            ) as exc:
                if claimed:
                    row["error"] = row["error"] or (
                        "timeout" if isinstance(exc, httpx.TimeoutException) else "stream"
                    )
                if row["http"] != 200:
                    self.send_error(400)
                self.close_connection = True

    with tempfile.TemporaryDirectory() as home, HTTPServer(("127.0.0.1", 0), Handler) as local:
        cfg = {
            "provider": {
                "localtest": {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "Shuheng",
                    "options": {
                        "baseURL": f"http://127.0.0.1:{local.server_port}/v1",
                        "apiKey": bearer,
                    },
                    "models": {row["route"]: {"name": row["model"]}},
                }
            },
            "agent": {
                "internal": {
                    "mode": "primary",
                    "prompt": "Answer coding questions directly. No tools.",
                }
            },
            "enabled_providers": ["localtest"],
            "permission": "deny",
            "tools": {"*": False},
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
        worker = threading.Thread(target=local.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            proc = subprocess.run(
                [
                    str(binary.resolve()),
                    "run",
                    "--agent",
                    "internal",
                    "--format",
                    "json",
                    "--model",
                    "localtest/" + row["route"],
                    "--title",
                    "Internal coding session",
                ],
                cwd=home,
                env=env,
                timeout=row["timeout"] + 16,
                input=prompt.encode(),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        finally:
            local.shutdown()
            worker.join()
        if row["error"]:
            return ""
        received = "".join(
            json.loads(line).get("part", {}).get("text", "")
            for line in proc.stdout.splitlines()
            if line.startswith(b"{") and json.loads(line).get("type") == "text"
        )
        if (
            not claimed
            or proc.returncode
            or not answer.strip()
            or received.strip() != answer.strip()
        ):
            row["error"] = "client" if not claimed else "output"
            return ""
        return received.strip()
