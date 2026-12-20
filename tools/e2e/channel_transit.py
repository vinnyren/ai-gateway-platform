"""单机 OpenBao 开发实例验证。只接受回环地址和一次性测试环境，绝不打印密钥材料。"""

import base64
import os
import secrets
import ssl
import uuid

import httpx
from pydantic import SecretStr

from portal_api.channels import SecretBox
from portal_api.models import Channel
from portal_api.settings import Settings


def check() -> None:
    addr = "https://127.0.0.1:38409/v1/transit"
    ca = os.environ["LAB_CA"]
    auth = os.environ["LAB_TOKEN"]
    identifier = uuid.uuid4().hex

    def reader(blob: str) -> SecretBox:
        box = SecretBox.from_settings(
            Settings(
                channel_kek=SecretStr(blob),
                channel_transit_decrypt_url=f"{addr}/decrypt/{identifier}",
                channel_transit_ca_file=ca,
                channel_transit_token=SecretStr(auth),
            )
        )
        assert box
        return box

    with httpx.Client(
        verify=ssl.create_default_context(cafile=ca),
        trust_env=False,
        headers={"X-Vault-Token": auth},
        timeout=8,
    ) as client:

        def wrap(raw: str) -> str:
            data = client.post(
                f"{addr}/encrypt/{identifier}",
                json={"plaintext": base64.b64encode(raw.encode()).decode()},
            )
            data.raise_for_status()
            return str(data.json()["data"]["ciphertext"])

        original = "one:" + base64.b64encode(os.urandom(32)).decode()
        initial = wrap(original)
        row = Channel(id=uuid.uuid4())
        canary = secrets.token_hex(24)
        row.secret_kek, row.secret_sealed = reader(initial).seal(row.id, canary)
        client.post(f"{addr}/keys/{identifier}/rotate", json={}).raise_for_status()
        updated = wrap("two:" + base64.b64encode(os.urandom(32)).decode() + "," + original)
        assert updated.startswith("vault:v2:") and initial.startswith("vault:v1:")
        box = reader(updated)
        assert box.open(row) == canary and reader(initial).open(row) == canary
        row.secret_kek, row.secret_sealed = box.seal(row.id, canary)
        assert row.secret_kek == "two" and box.open(row) == canary
        print("OpenBao TLS / Transit v1 → v2 · 旧凭证回读、新凭证写入及回读通过")


if __name__ == "__main__":
    check()
