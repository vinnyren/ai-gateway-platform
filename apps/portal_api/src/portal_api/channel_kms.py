"""由 OpenBao/Vault Transit 在进程初始化时解封渠道密钥环。"""

import base64
import re
import ssl
from urllib.parse import urlsplit

import httpx

from gw_contracts.content_archive import KeyRing
from portal_api.settings import Settings


def load_ring(settings: Settings) -> KeyRing | None:
    wrapped = settings.channel_kek.get_secret_value()
    url = settings.channel_transit_decrypt_url
    credential = settings.channel_transit_token.get_secret_value()
    if not url and not credential and not wrapped.startswith("vault:"):
        return KeyRing.parse(wrapped) if wrapped else None
    try:
        target = urlsplit(url)
        if (
            target.scheme != "https"
            or not target.hostname
            or target.username is not None
            or target.query
            or target.fragment
            or not re.fullmatch(r"/v1/[a-zA-Z0-9_/-]+/decrypt/[a-zA-Z0-9_-]+", target.path)
            or not credential
            or not re.fullmatch(r"vault:v[0-9]+:[A-Za-z0-9+/=]+", wrapped)
        ):
            raise ValueError
        context = ssl.create_default_context(cafile=settings.channel_transit_ca_file or None)
        with httpx.Client(
            verify=context, timeout=5, trust_env=False, follow_redirects=False
        ) as client:
            response = client.post(
                url, json={"ciphertext": wrapped}, headers={"X-Vault-Token": credential}
            )
            response.raise_for_status()
            raw = base64.b64decode(response.json()["data"]["plaintext"], validate=True)
            return KeyRing.parse(raw.decode("ascii"))
    except Exception:
        raise RuntimeError(
            "渠道托管密钥无法解封，请核对 Transit 地址、证书、授权与密文版本"
        ) from None
