"""Start loopback infrastructure only. All business configuration stays in the portal."""

import hashlib
import json
import os
import secrets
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


def vector_binary(state: Path, source: Path) -> Path:
    """句向量与重排共用同一文件。已登记的版本在重启时只做校验。"""
    binary = state / "zh-embedding"
    pin = state / "media" / "rerank.sha256"
    if binary.is_symlink() or pin.is_symlink():
        raise RuntimeError("向量程序及其核验记录不能使用符号链接")
    if pin.exists():
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise RuntimeError("已登记的向量程序缺失或不可执行，请重新核验")
        with binary.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != pin.read_text().strip():
                raise RuntimeError("向量程序与重排核验记录不符，请重新核验")
    else:
        subprocess.run(["swiftc", str(source), "-o", str(binary)], check=True)
    return binary


def vectors(state: Path, port: int) -> None:
    if not 1024 <= port <= 65535:
        raise ValueError("句向量服务端口无效")
    service = Path(__file__).with_name("local_vectors.py").resolve()
    source = service.with_name("sentence_embedding.swift")
    binary = vector_binary(state, source)
    keyfile = state / "vector.key"
    if not keyfile.exists():
        with keyfile.open("x") as stream:
            stream.write(secrets.token_hex(32))
    if (
        keyfile.is_symlink()
        or keyfile.stat().st_mode & 0o077
        or keyfile.stat().st_uid != os.getuid()
    ):
        raise PermissionError("本机向量凭据文件不符合要求")
    key = keyfile.read_text().strip()
    if len(key) != 64:
        raise ValueError("句向量服务凭据长度无效")
    url = f"http://127.0.0.1:{port}"
    pidfile = state / "vector.pid"
    try:
        httpx.get(url + "/health", timeout=5, trust_env=False).raise_for_status()
    except httpx.ConnectError:
        with (state / "vector.log").open("ab") as log:
            child = subprocess.Popen(
                [sys.executable, str(service)],
                env={
                    "PATH": os.environ["PATH"],
                    "HOME": str(Path.home()),
                    "E2E_VECTOR_PORT": str(port),
                    "LOCAL_VECTOR_BINARY": str(binary),
                    "LOCAL_VECTOR_KEY": key,
                },
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        pidfile.write_text(str(child.pid))
        wait_ready(url + "/health", 30)
    command = subprocess.check_output(
        ["ps", "-p", str(int(pidfile.read_text())), "-o", "command="], text=True
    )
    if str(service) not in command:
        raise RuntimeError("未能确认本机句向量服务身份")
    result = httpx.post(
        url + "/v1/embeddings",
        headers={"Authorization": "Bearer " + key},
        json={"model": "zh-hans", "input": "中文服务检查"},
        timeout=5,
        trust_env=False,
    )
    if len(result.raise_for_status().json()["data"][0]["embedding"]) != 640:
        raise RuntimeError("向量维度不匹配")
    os.environ.update(
        LOCAL_VECTOR_URL=f"http://host.docker.internal:{port}/v1",
        LOCAL_VECTOR_KEY=key,
        LOCAL_QDRANT_URL="http://vectors:6333",
        LOCAL_CACHE_PROFILES=json.dumps(
            {
                "qdrant-semantic": {
                    "store": "demo-zh",
                    "model": "hosted_vllm/zh-hans",
                    "dimensions": 640,
                }
            }
        ),
    )


def start(state: Path) -> None:
    os.umask(0o077)
    if state.is_symlink() or state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
        raise PermissionError("部署凭据目录必须为当前用户私有")
    vector = os.getenv("E2E_VECTOR_PORT")
    if vector:
        vectors(state, int(vector))
    archive = os.getenv("E2E_ARCHIVE_PORT")
    if archive:
        if not archive.isdigit() or not 1024 <= int(archive) <= 65535:
            raise ValueError("请为本机归档配置非特权端口")
        config = state / "archive-s3.json"
        if not config.exists():
            with config.open("x") as output:
                json.dump(
                    {
                        "identities": [
                            {
                                "name": "workbench",
                                "actions": ["Admin", "Read", "Write", "List", "Tagging"],
                                "credentials": [
                                    {
                                        "accessKey": secrets.token_hex(12),
                                        "secretKey": secrets.token_hex(32),
                                    }
                                ],
                            }
                        ]
                    },
                    output,
                )
        if (
            config.is_symlink()
            or config.stat().st_mode & 0o077
            or config.stat().st_uid != os.getuid()
        ):
            raise PermissionError("本机归档凭据文件不符合要求")
        os.environ["E2E_ARCHIVE_CONFIG"] = str(config.resolve())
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
            *(["--profile", "archive"] if archive else []),
            *(["--profile", "semantic"] if vector else []),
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
        extras = os.environ.get("E2E_WEIGHT_REPLICA_PORTS", "").strip()
        ports = [port] + ([str(int(p)) for p in extras.split(",")] if extras else [])
        if (
            len(set(ports)) != len(ports)
            or len(ports) > 8
            or any(not 1024 <= int(p) <= 65535 for p in ports)
        ):
            raise ValueError("请为每个推理进程指定不同的非特权端口，最多 8 个")
        for index, port in enumerate(ports):
            stem = "model" if not index else f"model-{port}"
            url = f"http://127.0.0.1:{port}"
            keyfile = state / "server.key"
            pidfile = state / f"{stem}.pid"
            try:
                httpx.get(url + "/health", timeout=2, trust_env=False).raise_for_status()
            except httpx.ConnectError:
                with (state / f"{stem}.log").open("ab") as log:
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
                or f"--port {port} " not in command + " "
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
