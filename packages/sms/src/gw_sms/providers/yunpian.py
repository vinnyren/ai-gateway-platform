# Derived from sms4j (https://gitee.com/dromara/sms4j), Apache License 2.0.
# Ported from: sms4j-provider yunpian (YunPianSmsImpl, YunpianConfig).
# Modified: rewritten in Python; template variables are URL-encoded pair by pair as the
# Yunpian API requires, and more than one number uses the batch endpoint.
"""云片短信（v2 模板发送，apikey 认证）。"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from gw_sms.core import BaseConfig, SmsBlend, SmsResponse


@dataclass(kw_only=True)
class YunpianConfig(BaseConfig):
    base_url: str = "https://sms.yunpian.com/v2"
    callback_url: str = ""


def tpl_value(params: dict[str, str]) -> str:
    """``#key#=value`` 对，键和值分别 URL 编码后用 & 连接（整体在表单里再编码一次）。"""
    return "&".join(f"{quote(f'#{k}#', safe='')}={quote(v, safe='')}" for k, v in params.items())


class YunpianSms(SmsBlend):
    supplier = "yunpian"
    config_class = YunpianConfig
    config: YunpianConfig

    async def _send(
        self, phones: list[str], template_id: str, params: dict[str, str]
    ) -> SmsResponse:
        c = self.config
        # 云片的 apikey 即 access_key_id
        self.require(access_key_id=c.access_key_id)
        form = {
            "apikey": c.access_key_id,
            "mobile": ",".join(p.removeprefix("+86") for p in phones),
            "tpl_id": template_id,
            "tpl_value": tpl_value(params),
        }
        if c.callback_url:
            form["callback_url"] = c.callback_url
        batch = len(phones) > 1
        path = "/sms/tpl_batch_send.json" if batch else "/sms/tpl_single_send.json"
        resp = await self.http.post(
            f"{c.base_url.rstrip('/')}{path}",
            data=form,
            headers={"Accept": "application/json;charset=utf-8"},
        )
        data = resp.json()
        if batch:
            # 批量接口：每个号码一条结果，全部 code=0 才算成功
            items = data.get("data") or []
            failed = next((i.get("code") for i in items if i.get("code") != 0), None)
            success = bool(items) and failed is None
            return self.ok(data, success, data.get("code", failed if failed is not None else 0))
        return self.ok(data, data.get("code") == 0, data.get("code"))
