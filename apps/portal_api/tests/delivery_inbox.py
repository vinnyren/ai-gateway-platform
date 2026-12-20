"""仅监听环回的 SMTP 邮箱、HTTPS 回调与短信协议接收端，无外部依赖。"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import secrets
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HOST = "127.0.0.1"


def tls_pair(directory: Path, ca: Path | None = None) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(HOST))]), False
        )
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    if ca is not None:
        ca.write_bytes(cert.public_bytes(pem))
    chain = directory / "inbox.pem"
    chain.write_bytes(
        cert.public_bytes(pem)
        + key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(chain)
    chain.unlink()
    client = ssl.create_default_context(cadata=cert.public_bytes(pem).decode())
    return server, client


@dataclass
class Inbox:
    mail: list[EmailMessage] = field(default_factory=list)
    refusals: dict[str, int] = field(default_factory=dict)
    callbacks: list[tuple[str, bytes]] = field(default_factory=list)
    texts: list[dict[str, list[str]]] = field(default_factory=list)
    secret: str = field(default_factory=lambda: secrets.token_hex(32))
    smtp_port: int = 0
    url: str = ""

    async def smtp(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"220 inbox.invalid ready\r\n")
        try:
            while line := await reader.readline():
                command = line.split()[0].upper()
                code = 250
                if command == b"RCPT":
                    email = line.decode().partition("<")[2].partition(">")[0]
                    code = self.refusals.pop(email, 250)
                elif command == b"DATA":
                    writer.write(b"354 send message\r\n")
                    raw = await reader.readuntil(b"\r\n.\r\n")
                    self.mail.append(BytesParser(policy=policy.default).parsebytes(raw[:-3]))
                elif command == b"QUIT":
                    writer.write(b"221 bye\r\n")
                    break
                writer.write(f"{code} inbox.invalid\r\n".encode())
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    def receive(self, path: str, headers: dict[str, str], data: bytes) -> tuple[int, bytes]:
        if path == "/events":
            signature = "sha256=" + hmac.digest(self.secret.encode(), data, "sha256").hex()
            if not hmac.compare_digest(signature, headers.get("x-gateway-signature", "")):
                return 401, b""
            key = headers.get("idempotency-key", "")
            if key != hashlib.sha256(data).hexdigest():
                return 400, b""
            self.callbacks.append((key, data))
            return (503 if self.callbacks.count((key, data)) == 1 else 204), b""
        if path == "/v2/sms/tpl_single_send.json":
            form = parse_qs(data.decode())
            if form.get("apikey") != ["local-only"]:
                return 403, b""
            self.texts.append(form)
            return 200, json.dumps({"code": 22 if len(self.texts) == 1 else 0}).encode()
        return 404, b""

    async def http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = (await reader.readuntil(b"\r\n\r\n")).decode().splitlines()
            headers = {
                name.lower(): value.strip()
                for line in request[1:]
                if line
                for name, value in [line.split(":", 1)]
            }
            data = await reader.readexactly(int(headers["content-length"]))
            code, body = self.receive(request[0].split()[1], headers, data)
            writer.write(
                f"HTTP/1.1 {code} Test\r\nContent-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n".encode()
                + body
            )
            await writer.drain()
        finally:
            writer.close()
            # 签名客户端只读状态码，已发送应答后对端可能立即关闭 TLS 连接。
            with suppress(ConnectionResetError):
                await writer.wait_closed()


@asynccontextmanager
async def inbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Inbox]:
    receiver = Inbox()
    server, trusted = tls_pair(tmp_path)
    async with (
        await asyncio.start_server(receiver.smtp, HOST, 0) as smtp,
        await asyncio.start_server(receiver.http, HOST, 0, ssl=server) as http,
    ):
        receiver.smtp_port = smtp.sockets[0].getsockname()[1]
        receiver.url = f"https://{HOST}:{http.sockets[0].getsockname()[1]}"
        original = httpx.AsyncClient

        async def loopback_only(request: httpx.Request) -> None:
            assert str(request.url).startswith(receiver.url + "/")

        def local_client(**kwargs: Any) -> httpx.AsyncClient:
            kwargs.update(verify=trusted, trust_env=False, event_hooks={"request": [loopback_only]})
            return original(**kwargs)

        monkeypatch.setattr(httpx, "AsyncClient", local_client)
        monkeypatch.setenv("GATEWAY_CUSTOMER_WEBHOOK_URL", receiver.url + "/events")
        monkeypatch.setenv("GATEWAY_CUSTOMER_WEBHOOK_SECRET", receiver.secret)
        yield receiver
