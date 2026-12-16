# Derived from sms4j (https://gitee.com/dromara/sms4j), Apache License 2.0.
# Ported from: sms4j-provider tencent (TencentSmsImpl, TencentUtils, TencentConfig).
# Modified: rewritten in Python; the TC3 signature hashes the exact body bytes sent.
"""腾讯云短信（API 3.0，签名 TC3-HMAC-SHA256）。"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from gw_sms.core import BaseConfig, SmsBlend, SmsResponse, add_cn_prefix

ALGORITHM = "TC3-HMAC-SHA256"


@dataclass(kw_only=True)
class TencentConfig(BaseConfig):
    endpoint: str = "sms.tencentcloudapi.com"
    region: str = "ap-guangzhou"
    action: str = "SendSms"
    version: str = "2021-01-11"
    service: str = "sms"


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def tc3_authorization(
    *, secret_id: str, secret_key: str, host: str, service: str, timestamp: int, payload: bytes
) -> str:
    """POST、application/json 的 TC3 Authorization 头。"""
    date = datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d")
    canonical_headers = f"content-type:application/json; charset=utf-8\nhost:{host}\n"
    signed_headers = "content-type;host"
    canonical_request = "\n".join(
        [
            "POST",
            "/",
            "",
            canonical_headers,
            signed_headers,
            hashlib.sha256(payload).hexdigest(),
        ]
    )
    scope = f"{date}/{service}/tc3_request"
    string_to_sign = "\n".join(
        [
            ALGORITHM,
            str(timestamp),
            scope,
            hashlib.sha256(canonical_request.encode()).hexdigest(),
        ]
    )
    key = _hmac(_hmac(_hmac(f"TC3{secret_key}".encode(), date), service), "tc3_request")
    signature = hmac.new(key, string_to_sign.encode(), hashlib.sha256).hexdigest()
    return (
        f"{ALGORITHM} Credential={secret_id}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )


class TencentSms(SmsBlend):
    supplier = "tencent"
    config_class = TencentConfig
    config: TencentConfig

    def _text_params(self, message: str) -> dict[str, str]:
        # sms4j：腾讯云正文里多个变量用 & 分隔，按位置填入模板
        return {str(i): part for i, part in enumerate(message.split("&"))}

    async def _send(
        self, phones: list[str], template_id: str, params: dict[str, str]
    ) -> SmsResponse:
        c = self.config
        self.require(
            access_key_id=c.access_key_id,
            access_key_secret=c.access_key_secret,
            sdk_app_id=c.sdk_app_id,
            signature=c.signature,
        )
        payload = json.dumps(
            {
                "PhoneNumberSet": [add_cn_prefix(p) for p in phones],
                "SmsSdkAppId": c.sdk_app_id,
                "SignName": c.signature,
                "TemplateId": template_id,
                # 腾讯云模板变量按位置取值
                "TemplateParamSet": list(params.values()),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        timestamp = int(self.now().timestamp())
        headers = {
            "Authorization": tc3_authorization(
                secret_id=c.access_key_id,
                secret_key=c.access_key_secret,
                host=c.endpoint,
                service=c.service,
                timestamp=timestamp,
                payload=payload,
            ),
            "Content-Type": "application/json; charset=utf-8",
            "Host": c.endpoint,
            "X-TC-Action": c.action,
            "X-TC-Timestamp": str(timestamp),
            "X-TC-Version": c.version,
            "X-TC-Region": c.region,
        }
        resp = await self.http.post(f"https://{c.endpoint}", content=payload, headers=headers)
        data = resp.json()
        response = data.get("Response") or {}
        error = response.get("Error")
        statuses = response.get("SendStatusSet") or []
        success = not error and bool(statuses) and all(s.get("Code") == "Ok" for s in statuses)
        code = (error or {}).get("Code") or next(
            (s.get("Code") for s in statuses if s.get("Code") != "Ok"), "Ok" if success else None
        )
        return self.ok(data, success, code)
