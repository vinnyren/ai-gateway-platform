"""RSA 密钥加载与 SHA256withRSA 签名验签（支付宝 RSA2、微信支付 v3 共用）。"""

import base64
import textwrap

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa


def _pem(raw: str, kind: str) -> bytes:
    raw = raw.strip()
    if raw.startswith("-----BEGIN"):
        return raw.encode()
    # 渠道控制台常给出不带头尾的 Base64：补上 PEM 头尾
    body = "\n".join(textwrap.wrap("".join(raw.split()), 64))
    return f"-----BEGIN {kind}-----\n{body}\n-----END {kind}-----\n".encode()


def load_private_key(raw: str) -> rsa.RSAPrivateKey:
    key = serialization.load_pem_private_key(_pem(raw, "PRIVATE KEY"), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("payment private key must be RSA")
    return key


def load_public_key(raw: str) -> rsa.RSAPublicKey:
    if "CERTIFICATE" in raw:
        from cryptography import x509

        cert_key = x509.load_pem_x509_certificate(raw.strip().encode()).public_key()
        if not isinstance(cert_key, rsa.RSAPublicKey):
            raise ValueError("payment public key must be RSA")
        return cert_key
    key = serialization.load_pem_public_key(_pem(raw, "PUBLIC KEY"))
    if not isinstance(key, rsa.RSAPublicKey):
        raise ValueError("payment public key must be RSA")
    return key


def sign(key: rsa.RSAPrivateKey, message: str) -> str:
    signature = key.sign(message.encode(), padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(signature).decode()


def verify(key: rsa.RSAPublicKey, message: str, signature_b64: str) -> bool:
    try:
        key.verify(
            base64.b64decode(signature_b64), message.encode(), padding.PKCS1v15(), hashes.SHA256()
        )
    except (InvalidSignature, ValueError):
        return False
    return True
