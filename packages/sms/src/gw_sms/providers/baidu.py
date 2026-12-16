# Derived from sms4j (https://gitee.com/dromara/sms4j), Apache License 2.0.
# Ported from: sms4j-provider baidu (BaiduSmsImpl, BaiduUtils, BaiduConfig).
# Modified: rewritten in Python; host is the bare host name and the signed header list is
# explicit ("host"), so the canonical request matches what the server recomputes.
"""百度智能云短信（v3 sendSms，签名 bce-auth-v1）。"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote

from gw_sms.core import BaseConfig, SmsBlend, SmsResponse

EXPIRES = 1800


@dataclass(kw_only=True)
class BaiduConfig(BaseConfig):
    endpoint: str = "smsv3.bj.baidubce.com"
    path: str = "/api/v3/sendSms"
    custom: str = ""
    user_ext_id: str = ""


def _hex_hmac(key: str, msg: str) -> str:
    return hmac.new(key.encode(), msg.encode(), hashlib.sha256).hexdigest()


def bce_authorization(
    *,
    access_key: str,
    secret_key: str,
    host: str,
    path: str,
    query: dict[str, str],
    now: datetime,
) -> tuple[str, str]:
    """返回 (Authorization, x-bce-date)。只签 host 一个头。"""
    timestamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    prefix = f"bce-auth-v1/{access_key}/{timestamp}/{EXPIRES}"
    signing_key = _hex_hmac(secret_key, prefix)
    canonical_query = "&".join(
        f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(query.items())
    )
    canonical_request = "\n".join(
        [
            "POST",
            quote(path, safe="/-_.~"),
            canonical_query,
            f"host:{quote(host, safe='-_.~')}",
        ]
    )
    signature = _hex_hmac(signing_key, canonical_request)
    return f"{prefix}/host/{signature}", timestamp


class BaiduSms(SmsBlend):
    supplier = "baidu"
    config_class = BaiduConfig
    config: BaiduConfig

    async def _send(
        self, phones: list[str], template_id: str, params: dict[str, str]
    ) -> SmsResponse:
        c = self.config
        self.require(
            access_key_id=c.access_key_id,
            access_key_secret=c.access_key_secret,
            signature=c.signature,
        )
        body: dict[str, object] = {
            "mobile": ",".join(p.removeprefix("+86") for p in phones),
            "template": template_id,
            "signatureId": c.signature,
            "contentVar": params,
        }
        if c.custom:
            body["custom"] = c.custom
        if c.user_ext_id:
            body["userExtId"] = c.user_ext_id
        authorization, date = bce_authorization(
            access_key=c.access_key_id,
            secret_key=c.access_key_secret,
            host=c.endpoint,
            path=c.path,
            query={},
            now=self.now(),
        )
        resp = await self.http.post(
            f"https://{c.endpoint}{c.path}",
            json=body,
            headers={"Authorization": authorization, "Host": c.endpoint, "x-bce-date": date},
        )
        data = resp.json()
        return self.ok(data, str(data.get("code")) == "1000", data.get("code"))
