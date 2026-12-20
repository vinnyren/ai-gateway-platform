"""Start loopback infrastructure only. All business configuration stays in the portal."""

import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx


def wait_ready(url: str, seconds: int) -> None:
    with httpx.Client(trust_env=False, timeout=2) as client:
        for _ in range(seconds):
            try:
                if client.get(url).status_code == 200:
                    return
            except httpx.TransportError:
                pass
            time.sleep(1)
    raise RuntimeError(f"本机服务未就绪 {url}")


def start(state: Path) -> None:
    os.umask(0o077)
    if state.is_symlink() or state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
        raise PermissionError("部署凭据目录必须为当前用户私有")
    compose = Path(__file__).with_name("compose.local.yaml")
    subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            "aigw-real",
            "--env-file",
            str(state / "deployment.env"),
            "-f",
            str(compose),
            "up",
            "-d",
            "--pull",
            "never",
        ],
        check=True,
    )
    if os.getenv("E2E_WEIGHT_FILE"):
        weights = Path(os.environ["E2E_WEIGHT_FILE"])
        alias = os.environ["E2E_WEIGHT_ALIAS"]
        with weights.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != os.environ["E2E_WEIGHT_SHA256"]:
                raise ValueError("部署文件指纹校验失败")
        port = str(int(os.environ["E2E_WEIGHT_PORT"]))
        url = f"http://127.0.0.1:{port}"
        keyfile = state / "server.key"
        pidfile = state / "model.pid"
        try:
            httpx.get(url + "/health", timeout=2, trust_env=False).raise_for_status()
        except httpx.ConnectError:
            with (state / "model.log").open("ab") as log:
                child = subprocess.Popen(
                    [
                        "llama-server",
                        "-m",
                        str(weights),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        port,
                        "--api-key-file",
                        str(keyfile),
                        "--metrics",
                        "--no-webui",
                        "--alias",
                        alias,
                        "--jinja",
                        "-c",
                        "4096",
                        "-np",
                        "1",
                        "-t",
                        "4",
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            pidfile.write_text(str(child.pid))
        wait_ready(url + "/health", 60)
        command = subprocess.check_output(
            ["ps", "-p", str(int(pidfile.read_text())), "-o", "command="], text=True
        )
        if (
            "llama-server" not in command
            or str(weights) not in command
            or "--port " + port not in command
        ):
            raise RuntimeError("本地推理进程与已核验权重不符")
        result = httpx.get(
            url + "/v1/models",
            trust_env=False,
            headers={"Authorization": "Bearer " + keyfile.read_text().strip()},
        )
        if alias not in {row["id"] for row in result.raise_for_status().json()["data"]}:
            raise RuntimeError("实际模型与部署文件不符")
    wait_ready(os.environ["E2E_LITELLM_URL"] + "/health/liveliness", 120)


if __name__ == "__main__":
    start(Path(sys.argv[1]))
