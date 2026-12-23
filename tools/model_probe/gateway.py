"""为选定模型创建短期本机 LiteLLM 实验网关。该模块不使用上游密钥。"""

import json
import os
import secrets
import shutil
import subprocess
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from gw_domain.catalog import ComplianceLevel, ModelKind, Provider, check_channel
from portal_api.channels import desired_deployment
from portal_api.models import Channel

from .cases import Model

ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP = """
import json, os, sys
settings = json.loads(sys.stdin.readline())
os.environ.update(settings["vars"])
path = "/dev/shm/models.yaml"
with open(path, "x") as config:
    json.dump(settings["config"], config)
os.execvp("python", ["python", "-m", "gateway_ext.launch", "--config", path, "--port", "4000"])
"""


def configuration(models: Sequence[Model], port: int) -> dict[str, Any]:
    routes = []
    for spec in models:
        channel = Channel(
            name=spec.alias,
            model=spec.route,
            model_kind=ModelKind.EMBEDDING
            if spec.embedding
            else ModelKind.SMALL_CHAT
            if spec.alias == "ernie-light"
            else ModelKind.LARGE_CHAT,
            upstream_model=spec.requested,
            provider=Provider.OPENAI_COMPATIBLE,
            compliance_level=ComplianceLevel.INTERNAL_EXPERIMENT,
            base_url=f"http://host.docker.internal:{port}/{spec.provider}",
            weight=1,
            priority=0,
        )
        check_channel(channel.name, channel.model, channel.compliance_level)
        deployment = desired_deployment(channel, f"os.environ/{spec.provider}_RELAY", None)
        routes.append(deployment.payload())
    return {
        "model_list": routes,
        "litellm_settings": {
            "use_chat_completions_url_for_anthropic_messages": True,
            "callbacks": ["gateway_ext.hooks.proxy_handler_instance"],
            "num_retries": 0,
            "turn_off_message_logging": True,
        },
        "router_settings": {"num_retries": 0},
        "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY"},
    }


def _command(name: str, image: str) -> list[str]:
    mounts = []
    modules = ("gateway_ext", "contracts", "domain")
    for module in modules:
        src = ROOT / "packages" / module / "src"
        mounts.extend(["-v", f"{src}:/platform/{module}:ro"])
    pythonpath = ":".join(f"/platform/{module}" for module in modules)
    return [
        "run",
        "--rm",
        "--pull=never",
        "--name",
        name,
        "--network",
        "gw-delivery-local",
        "--log-driver=none",
        "--ulimit",
        "core=0",
        "--entrypoint",
        "python",
        "-p",
        "127.0.0.1:57613:4000",
        "-i",
        *mounts,
        "-e",
        f"PYTHONPATH={pythonpath}",
        "-e",
        "GATEWAY_VALKEY_URL=redis://gw-delivery-vk:6379/2",
        "-e",
        "LITELLM_LOCAL_MODEL_COST_MAP=True",
        "-e",
        "LITELLM_TELEMETRY=False",
        image,
        "-c",
        BOOTSTRAP,
    ]


@contextmanager
def gateway(
    models: Sequence[Model], port: int, tokens: Mapping[str, str], image: str
) -> Iterator[httpx.Client]:
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("docker unavailable")
    # 强制本地 Unix socket，不继承远程 Docker 上下文或其他环境变量。
    socket = Path("/var/run/docker.sock")
    if not socket.is_socket():
        socket = Path.home() / ".docker/run/docker.sock"
    if not socket.is_socket():
        raise RuntimeError("no local Docker socket")
    cli = [docker, "--host", f"unix://{socket}"]
    env = {"PATH": os.defpath}
    name = "gw-model-probe-" + secrets.token_hex(6)
    master = "sk-" + secrets.token_hex(24)
    bootstrap = {
        "vars": {"LITELLM_MASTER_KEY": master, **{f"{k}_RELAY": v for k, v in tokens.items()}},
        "config": configuration(models, port),
    }
    process = subprocess.Popen(
        [*cli, *_command(name, image)],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert process.stdin is not None
        with process.stdin:
            process.stdin.write((json.dumps(bootstrap) + "\n").encode())
        with httpx.Client(
            base_url="http://127.0.0.1:57613",
            timeout=80,
            trust_env=False,
            headers={"Authorization": "Bearer " + master},
        ) as client:
            for _ in range(120):
                if process.poll() is not None:
                    raise RuntimeError("container stopped")
                try:
                    if client.get("/health/liveliness", timeout=2).is_success:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("startup timeout")
            yield client
    finally:
        if process.poll() is None:
            subprocess.run(
                [*cli, "stop", "--timeout", "3", name],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=55,
                check=True,
            )
        process.wait(timeout=10)
