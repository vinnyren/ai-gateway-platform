# Derived from sms4j (https://gitee.com/dromara/sms4j), Apache License 2.0.
# Ported from: sms4j-provider ctyun (CtyunSmsImpl, CtyunUtils, CtyunConfig).
# Modified: rewritten in Python.
"""天翼云短信（EOP 签名：按时间、AK、日期逐级派生 HMAC-SHA256 密钥）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from gw_sms.core import BaseConfig, SmsBlend, SmsResponse

CST = timezone(timedelta(hours=8))


@dataclass(kw_only=True)
class CtyunConfig(BaseConfig):
    url: str = "https://sms-global.ctapi.ctyun.cn/sms/api/v1"
    action: str = "SendSms"


def _hmac(key: bytes, msg: bytes) -> bytes:
    return hmac.new(key, msg, hashlib.sha256).digest()


def eop_headers(
    *, access_key: str, secret_key: str, body: bytes, request_id: str, now: datetime
) -> dict[str, str]:
    local = now.astimezone(CST)
    eop_date = local.strftime("%Y%m%dT%H%M%SZ")
    k_time = _hmac(secret_key.encode(), eop_date.encode())
    k_ak = _hmac(k_time, access_key.encode())
    k_date = _hmac(k_ak, local.strftime("%Y%m%d").encode())
    # 签名串：参与签名的头、空查询串、请求体摘要
    to_sign = (
        f"ctyun-eop-request-id:{request_id}\neop-date:{eop_date}\n\n\n"
        f"{hashlib.sha256(body).hexdigest()}"
    )
    signature = base64.b64encode(_hmac(k_date, to_sign.encode())).decode()
    return {
        "Content-Type": "application/json;charset=UTF-8",
        "ctyun-eop-request-id": request_id,
        "Eop-date": eop_date,
        "Eop-Authorization": (
            f"{access_key} Headers=ctyun-eop-request-id;eop-date Signature={signature}"
        ),
    }


class CtyunSms(SmsBlend):
    supplier = "ctyun"
    config_class = CtyunConfig
    config: CtyunConfig

    async def _send(
        self, phones: list[str], template_id: str, params: dict[str, str]
    ) -> SmsResponse:
        c = self.config
        self.require(
            access_key_id=c.access_key_id,
            access_key_secret=c.access_key_secret,
            signature=c.signature,
        )
        body = json.dumps(
            {
                "action": c.action,
                "phoneNumber": ",".join(p.removeprefix("+86") for p in phones),
                "signName": c.signature,
                "templateCode": template_id,
                "templateParam": json.dumps(params, ensure_ascii=False, separators=(",", ":")),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        headers = eop_headers(
            access_key=c.access_key_id,
            secret_key=c.access_key_secret,
            body=body,
            request_id=self.nonce(),
            now=self.now(),
        )
        resp = await self.http.post(c.url, content=body, headers=headers)
        data = resp.json()
        return self.ok(data, data.get("code") == "OK", data.get("code"))
