"""只向本机 TLS 监听器发送本次测试产生的预算事件，校验重投时的请求标识。"""

import hashlib
import hmac
import secrets
import ssl
from datetime import UTC, datetime, timedelta
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import ip_address
from pathlib import Path
from threading import Thread
from uuid import uuid4

import httpx
import pytest
import redis.asyncio as redis
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from gw_contracts.customer_management import PortalBudgetEvent
from gw_contracts.downstream import CustomerDelivery


def _contexts(tmp: Path) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    now = datetime.now(UTC)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "localhost")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(minutes=5))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM)
    bundle = tmp / "budget-receiver.pem"
    bundle.write_bytes(
        pem
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    try:
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(str(bundle))
        return server, ssl.create_default_context(cadata=pem.decode())
    finally:
        bundle.unlink()


async def receive_budget(cache: "redis.Redis", raw: bytes, folder: Path) -> None:
    from gateway_ext import downstream

    secret = secrets.token_hex(32)
    receipts: list[tuple[str | None, str | None, bytes]] = []

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            receipts.append(
                (
                    self.headers.get("idempotency-key"),
                    self.headers.get("x-gateway-signature"),
                    self.rfile.read(int(self.headers["content-length"])),
                )
            )
            self.send_response(503 if len(receipts) == 1 else 204)
            self.end_headers()

    server, trust = _contexts(folder)
    queue = "local-budget:" + uuid4().hex
    key = queue + ":receipts"
    with HTTPServer(("127.0.0.1", 0), Endpoint) as receiver, pytest.MonkeyPatch.context() as patch:
        receiver.socket = server.wrap_socket(receiver.socket, server_side=True)
        t = Thread(target=receiver.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        try:
            # 复用业务脚本生成的原始事件，隔离队列，避免领走别的测试的事件。
            await cache.zadd(queue, {raw: 0})
            patch.setattr(downstream, "PENDING", queue)
            patch.setattr(downstream, "RECEIPTS", key)
            patch.setattr(downstream, "_shared_client", lambda: cache)
            patch.setenv("GATEWAY_CUSTOMER_WEBHOOK_SECRET", secret)
            url = f"https://127.0.0.1:{receiver.server_port}/budget"
            patch.setenv("GATEWAY_CUSTOMER_WEBHOOK_URL", url)
            patch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, verify=trust))
            assert await downstream.dispatch_portal_event()
            assert not await downstream.dispatch_portal_event()
            assert len(receipts) == 2 and receipts[0] == receipts[1]
            event, signature, body = receipts[0]
            assert event == hashlib.sha256(body).hexdigest()
            assert signature == "sha256=" + hmac.digest(secret.encode(), body, "sha256").hex()
            assert PortalBudgetEvent.model_validate_json(
                body
            ) == PortalBudgetEvent.model_validate_json(raw)
            assert await cache.llen(key) == 1
            delivered = CustomerDelivery.model_validate_json(await cache.lindex(key, 0) or b"")
            assert delivered.status == "delivered" and delivered.attempts == 2
            assert secret not in delivered.model_dump_json()
        finally:
            receiver.shutdown()
            t.join(timeout=2)
            await cache.delete(queue, key)
