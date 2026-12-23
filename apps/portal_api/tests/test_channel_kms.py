"""生产配置读取只允许 Transit 解封。联机部分使用独立短期 OpenBao 实例。"""

import base64
import os
import secrets
import uuid
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from portal_api.channels import ChannelError, SecretBox
from portal_api.models import Channel
from portal_api.settings import Settings


def test_fail_closed_on_invalid_decrypt_configuration() -> None:
    for endpoint, wrapped in [
        ("http://example.invalid/v1/transit/decrypt/channel", "vault:v1:YmFk"),
        ("https://example.invalid/v1/transit/decrypt/channel", "unencrypted"),
        ("", "vault:v1:YmFk"),
    ]:
        with pytest.raises(RuntimeError, match="解封") as err:
            SecretBox.from_settings(
                Settings(
                    channel_kek=SecretStr(wrapped),
                    channel_transit_decrypt_url=endpoint,
                    channel_transit_token=SecretStr("private"),
                )
            )
        assert wrapped not in str(err.value) and "private" not in str(err.value)


def test_transit_keeps_channel_context_and_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    active = "next:" + base64.b64encode(os.urandom(32)).decode()
    original = "prev:" + base64.b64encode(os.urandom(32)).decode()

    def post(self: httpx.Client, url: str, **kwargs: Any) -> Any:
        assert kwargs["json"] == {"ciphertext": "vault:v1:YmFk"}
        assert kwargs["headers"]["X-Vault-Token"] == "ephemeral"
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "data": {"plaintext": base64.b64encode((active + "," + original).encode()).decode()}
            },
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    old = SecretBox.from_settings(Settings(channel_kek=SecretStr(original)))
    current = SecretBox.from_settings(
        Settings(
            channel_kek=SecretStr("vault:v1:YmFk"),
            channel_transit_decrypt_url="https://example.invalid/v1/transit/decrypt/channel",
            channel_transit_token=SecretStr("ephemeral"),
        )
    )
    c = Channel(id=uuid.uuid4())
    assert old and current
    sample = secrets.token_hex(12)
    c.secret_kek, c.secret_sealed = old.seal(c.id, sample)
    assert current.open(c) == sample
    c.secret_kek, c.secret_sealed = current.seal(c.id, sample)
    assert c.secret_kek == "next"
    c.id = uuid.uuid4()
    with pytest.raises(ChannelError):
        current.open(c)
