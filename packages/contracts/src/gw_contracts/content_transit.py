"""Independent envelope key custody for the content archive only."""

import base64
import os
import re
import ssl
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx


@dataclass(frozen=True)
class Transit:
    endpoint: str
    token_file: str
    ca_file: str = ""

    def __post_init__(self) -> None:
        url = urlsplit(self.endpoint)
        if (
            not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
            or not re.fullmatch(r"/v1/transit/[\w-]{1,22}", url.path, re.ASCII)
            or not (url.scheme == "https" or (url.scheme == "http" and url.hostname == "127.0.0.1"))
        ):
            raise ValueError("归档 Transit 地址须使用 HTTPS 或 IPv4 回环并指定密钥")
        self.token()

    def token(self) -> str:
        f = Path(self.token_file)
        if (
            not f.is_file()
            or f.is_symlink()
            or f.stat().st_mode & 0o077
            or f.stat().st_uid != os.getuid()
        ):
            raise ValueError("归档 Transit 凭据须为当前用户的私有文件")
        token = f.read_text().strip()
        if not token or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("无效的归档 Transit 凭据")
        return token

    @property
    def key_id(self) -> str:
        return "transit/" + self.endpoint.rsplit("/", 1)[1]

    async def apply(
        self, context: str, *, dek: bytes | None = None, ciphertext: bytes | None = None
    ) -> bytes:
        from gw_contracts.content_archive import KEY_BYTES, ContentArchiveError

        if (dek is None) == (ciphertext is None):
            raise ValueError("需要且仅需要一个输入")
        path, key = self.endpoint.rsplit("/", 1)
        operation = "encrypt" if dek is not None else "decrypt"
        try:
            body = {"context": base64.b64encode(context.encode()).decode()}
            if dek is not None:
                body["plaintext"] = base64.b64encode(dek).decode()
            elif ciphertext is not None:
                body["ciphertext"] = ciphertext.decode("ascii")
            async with httpx.AsyncClient(
                verify=ssl.create_default_context(cafile=self.ca_file or None),
                trust_env=False,
                follow_redirects=False,
                timeout=4,
            ) as client:
                response = await client.post(
                    f"{path}/{operation}/{key}", json=body, headers={"X-Vault-Token": self.token()}
                )
                response.raise_for_status()
                result = response.json()["data"]
            if dek is not None:
                blob: bytes = result["ciphertext"].encode("ascii")
                if not blob.startswith(b"vault:v"):
                    raise ValueError
                return blob
            plain = base64.b64decode(result["plaintext"], validate=True)
            if len(plain) != KEY_BYTES:
                raise ValueError
            return plain
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError):
            raise ContentArchiveError("归档 Transit 操作失败，未回退到本地密钥") from None
