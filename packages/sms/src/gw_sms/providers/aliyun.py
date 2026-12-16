# Derived from sms4j (https://gitee.com/dromara/sms4j), Apache License 2.0.
# Ported from: sms4j-provider aliyun (AlibabaSmsImpl, AliyunUtils, AlibabaConfig).
# Modified: rewritten in Python; the signed query carries all parameters (no separate body).
"""阿里云短信（dysmsapi，RPC 风格，签名 HMAC-SHA1 v1.0）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote

from gw_sms.core import BaseConfig, SmsBlend, SmsResponse


@dataclass(kw_only=True)
class AliyunConfig(BaseConfig):
    endpoint: str = "dysmsapi.aliyuncs.com"
    action: str = "SendSms"
    version: str = "2017-05-25"
    region_id: str = "cn-hangzhou"


def percent_encode(value: str) -> str:
    """阿里云 RPC 签名的编码：RFC 3986，空格为 %20，保留 ``-_.~``。"""
    return quote(value, safe="-_.~")


def rpc_signature(method: str, params: Mapping[str, str], secret: str) -> str:
    canonical = "&".join(
        f"{percent_encode(k)}={percent_encode(v)}" for k, v in sorted(params.items())
    )
    string_to_sign = f"{method}&{percent_encode('/')}&{percent_encode(canonical)}"
    digest = hmac.new(f"{secret}&".encode(), string_to_sign.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def iso8601(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


class AliyunSms(SmsBlend):
    supplier = "alibaba"
    config_class = AliyunConfig
    config: AliyunConfig

    async def _send(
        self, phones: list[str], template_id: str, params: dict[str, str]
    ) -> SmsResponse:
        c = self.config
        self.require(
            access_key_id=c.access_key_id,
            access_key_secret=c.access_key_secret,
            signature=c.signature,
        )
        query = {
            "AccessKeyId": c.access_key_id,
            "Action": c.action,
            "Format": "JSON",
            "RegionId": c.region_id,
            "SignatureMethod": "HMAC-SHA1",
            "SignatureNonce": self.nonce(),
            "SignatureVersion": "1.0",
            "Timestamp": iso8601(self.now()),
            "Version": c.version,
            # 阿里云国内号码不带 +86；多个号码逗号分隔
            "PhoneNumbers": ",".join(p.removeprefix("+86") for p in phones),
            "SignName": c.signature,
            "TemplateCode": template_id,
            "TemplateParam": json.dumps(params, ensure_ascii=False, separators=(",", ":")),
        }
        query["Signature"] = rpc_signature("POST", query, c.access_key_secret)
        body = "&".join(f"{percent_encode(k)}={percent_encode(v)}" for k, v in query.items())
        resp = await self.http.post(
            f"https://{c.endpoint}/",
            content=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        data = resp.json()
        return self.ok(data, data.get("Code") == "OK", data.get("Code"))
