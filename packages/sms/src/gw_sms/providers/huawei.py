# Derived from sms4j (https://gitee.com/dromara/sms4j), Apache License 2.0.
# Ported from: sms4j-provider huawei (HuaweiSmsImpl, HuaweiBuilder, HuaweiConfig).
# Modified: rewritten in Python; templateParas is a JSON array; certificates are verified
# (sms4j ships a trust-all helper, which is not ported).
"""华为云消息&短信（batchSendSms/v1，WSSE UsernameToken 认证）。"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime

from gw_sms.core import BaseConfig, SmsBlend, SmsResponse, add_cn_prefix

AUTH_HEADER = 'WSSE realm="SDP",profile="UsernameToken",type="Appkey"'


@dataclass(kw_only=True)
class HuaweiConfig(BaseConfig):
    # 应用接入地址，如 https://smsapi.cn-north-4.myhuaweicloud.com:443
    url: str = ""
    # 签名通道号
    sender: str = ""
    status_callback: str = ""


def wsse_header(app_key: str, app_secret: str, nonce: str, now: datetime) -> str:
    created = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = base64.b64encode(hashlib.sha256(f"{nonce}{created}{app_secret}".encode()).digest())
    return (
        f'UsernameToken Username="{app_key}",PasswordDigest="{digest.decode()}",'
        f'Nonce="{nonce}",Created="{created}"'
    )


class HuaweiSms(SmsBlend):
    supplier = "huawei"
    config_class = HuaweiConfig
    config: HuaweiConfig

    def _text_params(self, message: str) -> dict[str, str]:
        # 华为云模板变量按位置取值，变量名无所谓
        return {"0": message}

    async def _send(
        self, phones: list[str], template_id: str, params: dict[str, str]
    ) -> SmsResponse:
        c = self.config
        self.require(
            access_key_id=c.access_key_id,
            access_key_secret=c.access_key_secret,
            url=c.url,
            sender=c.sender,
        )
        form = {
            "from": c.sender,
            "to": ",".join(add_cn_prefix(p) for p in phones),
            "templateId": template_id,
        }
        if params:
            form["templateParas"] = json.dumps(list(params.values()), ensure_ascii=False)
        if c.status_callback:
            form["statusCallback"] = c.status_callback
        if c.signature:
            # 只有通用模板需要签名名称
            form["signature"] = c.signature
        headers = {
            "Authorization": AUTH_HEADER,
            "X-WSSE": wsse_header(
                c.access_key_id, c.access_key_secret, self.nonce().replace("-", ""), self.now()
            ),
        }
        resp = await self.http.post(
            f"{c.url.rstrip('/')}/sms/batchSendSms/v1", data=form, headers=headers
        )
        data = resp.json()
        return self.ok(data, data.get("code") == "000000", data.get("code"))
