"""Optional loopback model processes. No database access or business data creation."""

import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path


def launch(
    root: Path,
    kind: str,
    model: str,
    port: int,
    artifact: Path,
    interpreter: Path,
    script: str,
    env: dict[str, str],
) -> dict[str, str | int]:
    with artifact.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    record: dict[str, str | int] = dict(
        model=model, port=port, kind=kind, file=str(artifact), digest=digest
    )
    pidfile = root / (kind + ".pid")
    digestfile = root / (kind + ".sha256")
    if digestfile.is_file() and digestfile.read_text() != digest:
        raise RuntimeError("已安装模型文件发生变化，请重新核验")
    if not digestfile.exists():
        digestfile.write_text(digest)
    address = ("127.0.0.1", port)
    with socket.socket() as sock:
        if sock.connect_ex(address) == 0:
            if not pidfile.is_file():
                raise RuntimeError("推理端口已被占用")
            pid = int(pidfile.read_text())
            if pid <= 1 or script not in subprocess.check_output(
                ["ps", "-p", str(pid), "-o", "args="], text=True
            ):
                raise RuntimeError("请核对原推理进程")
            return record
    keyfile = root / (kind + ".key")
    if not keyfile.exists():
        with keyfile.open("x") as f:
            f.write(secrets.token_hex(32))
    if (
        keyfile.is_symlink()
        or keyfile.stat().st_uid != os.getuid()
        or keyfile.stat().st_mode & 0o077
    ):
        raise RuntimeError("请保护本机服务凭据")
    if kind == "rerank":
        env.update(
            LOCAL_VECTOR_BINARY=str(artifact),
            LOCAL_VECTOR_KEY=keyfile.read_text().strip(),
            E2E_VECTOR_PORT=str(port),
        )
    else:
        env.update(
            LOCAL_SPEECH_KEY_FILE=str(keyfile),
            LOCAL_SPEECH_FILE=str(artifact),
            LOCAL_SPEECH_MODEL=model,
            LOCAL_SPEECH_SHA256=digest,
            LOCAL_SPEECH_PORT=str(port),
        )
    with (root / (kind + ".log")).open("ab") as log:
        process = subprocess.Popen(
            [str(interpreter), str(Path(__file__).with_name(script))],
            start_new_session=True,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    pidfile.write_text(str(process.pid))
    for _ in range(120):
        if process.poll() is not None:
            break
        with socket.socket() as sock:
            if sock.connect_ex(address) == 0:
                return record
        time.sleep(0.5)
    raise RuntimeError(f"{kind} 本机推理端口未就绪")


def start(state: Path) -> None:
    os.umask(0o077)
    root = state / "media"
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid():
        raise RuntimeError("需要私有模型目录")
    env = {k: os.environ[k] for k in ("HOME", "PATH", "TMPDIR", "LANG") if k in os.environ}
    models = [
        launch(
            root,
            "rerank",
            "zh-cosine",
            58808,
            state / "zh-embedding",
            Path(sys.executable),
            "local_vectors.py",
            env.copy(),
        )
    ]
    if (root / "tiny.pt").exists():
        models.append(
            launch(
                root,
                "transcription",
                "whisper-tiny",
                58807,
                root / "tiny.pt",
                root / "venv/bin/python",
                "local_speech.py",
                env.copy(),
            )
        )
    tmp = root / "manifest.pending"
    tmp.write_text(json.dumps(models))
    tmp.replace(root / "manifest.json")


if __name__ == "__main__":
    start(Path(sys.argv[1]).absolute())
