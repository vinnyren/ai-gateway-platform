"""Single-user loopback lab only. Never connect to or provision a remote vault."""

import ipaddress
import json
import os
import ssl
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def save(path: Path, content: bytes) -> None:
    temp = path.with_suffix(".pending")
    with temp.open("xb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    temp.replace(path)


def identity(root: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "shuheng-loopback")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    save(
        root / "tls.key",
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    save(root / "tls.crt", cert.public_bytes(serialization.Encoding.PEM))


def start(root: Path, port: int) -> None:
    os.umask(0o077)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (
        root.stat().st_uid != os.getuid()
        or root.stat().st_mode & 0o077
        or root.is_symlink()
        or not 1024 <= port <= 65535
    ):
        raise RuntimeError("仅支持私有部署目录与非特权端口")
    backup = root / "recovery.json"
    initial = not (root / "storage").exists()
    if initial:
        if backup.exists():
            raise RuntimeError("已有恢复材料，禁止重建缺失的存储")
        identity(root)
    origin = f"https://127.0.0.1:{port}"
    config = {
        "disable_mlock": True,
        "api_addr": origin,
        "storage": {"file": {"path": str(root / "storage")}},
        "listener": {
            "tcp": {
                "address": f"127.0.0.1:{port}",
                "tls_cert_file": str(root / "tls.crt"),
                "tls_key_file": str(root / "tls.key"),
            }
        },
    }
    save(root / "config.json", json.dumps(config).encode())
    verification = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    verification.load_verify_locations(cafile=str(root / "tls.crt"))
    with httpx.Client(
        base_url=origin + "/v1/", trust_env=False, verify=verification, timeout=5
    ) as client:
        process = None
        for step in range(100):
            try:
                state = client.get("sys/seal-status").raise_for_status().json()
                break
            except httpx.ConnectError:
                if step == 0:
                    with (root / "vault.log").open("ab") as out:
                        process = subprocess.Popen(
                            [str(root / "vault"), "server", "-config=" + str(root / "config.json")],
                            stdin=subprocess.DEVNULL,
                            start_new_session=True,
                            stdout=out,
                            stderr=subprocess.STDOUT,
                            env={"HOME": str(root), "PATH": "/usr/bin:/bin"},
                        )
                        save(root / "pid", str(process.pid).encode())
                if process and process.poll() is not None:
                    raise RuntimeError("托管服务启动失败") from None
                time.sleep(0.15)
        else:
            raise RuntimeError("等待本地托管服务超时")
        if not state["initialized"]:
            if not initial or backup.exists():
                raise RuntimeError("存储异常，拒绝重新初始化")
            response = client.put("sys/init", json={"secret_shares": 1, "secret_threshold": 1})
            save(backup, response.raise_for_status().content)
        auth = json.loads(backup.read_bytes())
        if state["sealed"]:
            client.put("sys/unseal", json={"key": auth["keys"][0]}).raise_for_status()
        client.headers["X-Vault-Token"] = auth["root_token"]
        mounts = client.get("sys/mounts").raise_for_status().json()["data"]
        if "transit/" not in mounts:
            if not initial:
                raise RuntimeError("缺失原 Transit 挂载点")
            client.post("sys/mounts/transit", json={"type": "transit"}).raise_for_status()
        if initial:
            client.post("transit/keys/archive", json={"derived": True}).raise_for_status()
        meta = client.get("transit/keys/archive").raise_for_status().json()["data"]
        if not meta["derived"] or meta["exportable"]:
            raise RuntimeError("归档托管配置不符")
        policy = "\n".join(
            'path "transit/' + op + '/archive" { capabilities = ["update"] }'
            for op in ("encrypt", "decrypt")
        )
        client.put("sys/policies/acl/content-only", json={"policy": policy}).raise_for_status()
        issued = (
            client.post(
                "auth/token/create",
                json={"policies": ["content-only"], "no_default_policy": True, "ttl": "720h"},
            )
            .raise_for_status()
            .json()
        )
        save(root / "access", issued["auth"]["client_token"].encode())


if __name__ == "__main__":
    start(Path(sys.argv[1]).absolute(), int(sys.argv[2]))
