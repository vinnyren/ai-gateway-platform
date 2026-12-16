"""各厂商发出的请求形状与应答解析（httpx.MockTransport，不连外网）。"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from gw_sms import SmsError, build_blend
from gw_sms.core import SmsBlend

NOW = datetime(2026, 12, 16, 8, 0, 0, tzinfo=UTC)


def make(
    spec: dict[str, Any], reply: Callable[[httpx.Request], httpx.Response]
) -> tuple[SmsBlend, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return reply(request)

    blend = build_blend(spec)
    blend._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    blend.now = lambda: NOW  # type: ignore[method-assign]
    blend.nonce = lambda: "nonce-1"  # type: ignore[method-assign]
    return blend, seen


def form(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


async def test_aliyun_request_and_success() -> None:
    blend, seen = make(
        {
            "supplier": "alibaba",
            "access_key_id": "ak",
            "access_key_secret": "sk",
            "signature": "品牌",
            "templates": {"verify_code": "SMS_1"},
        },
        lambda r: httpx.Response(200, json={"Code": "OK", "BizId": "b"}),
    )
    resp = await blend.send("+8613800000000", "verify_code", {"code": "123456"})
    assert resp.success and resp.code == "OK" and resp.config_id == "alibaba"
    req = seen[0]
    assert str(req.url) == "https://dysmsapi.aliyuncs.com/"
    body = form(req)
    assert body["PhoneNumbers"] == "13800000000"
    assert body["TemplateCode"] == "SMS_1"
    assert json.loads(body["TemplateParam"]) == {"code": "123456"}
    assert body["Timestamp"] == "2026-12-16T08:00:00Z"
    assert body["Signature"]


async def test_aliyun_failure_code() -> None:
    blend, _ = make(
        {
            "supplier": "alibaba",
            "access_key_id": "ak",
            "access_key_secret": "sk",
            "signature": "s",
            "template_id": "SMS_1",
        },
        lambda r: httpx.Response(200, json={"Code": "isv.BUSINESS_LIMIT_CONTROL"}),
    )
    resp = await blend.send("13800000000")
    assert not resp.success and resp.code == "isv.BUSINESS_LIMIT_CONTROL"


async def test_tencent_request_and_partial_failure() -> None:
    def reply(r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "Response": {
                    "SendStatusSet": [
                        {"Code": "Ok"},
                        {"Code": "LimitExceeded.PhoneNumberDailyLimit"},
                    ]
                }
            },
        )

    blend, seen = make(
        {
            "supplier": "tencent",
            "access_key_id": "id",
            "access_key_secret": "key",
            "sdk_app_id": "1400",
            "signature": "品牌",
            "template_id": "T1",
        },
        reply,
    )
    resp = await blend.mass_send(["13800000000", "13900000000"], None, {"a": "1", "b": "2"})
    assert not resp.success and resp.code == "LimitExceeded.PhoneNumberDailyLimit"
    req = seen[0]
    payload = json.loads(req.content)
    assert payload["PhoneNumberSet"] == ["+8613800000000", "+8613900000000"]
    assert payload["TemplateParamSet"] == ["1", "2"]
    assert req.headers["X-TC-Action"] == "SendSms"
    assert req.headers["Authorization"].startswith("TC3-HMAC-SHA256 Credential=id/2026-12-16/sms/")


async def test_tencent_send_text_splits_on_ampersand() -> None:
    blend, seen = make(
        {
            "supplier": "tencent",
            "access_key_id": "id",
            "access_key_secret": "key",
            "sdk_app_id": "1400",
            "signature": "s",
            "template_id": "T1",
        },
        lambda r: httpx.Response(200, json={"Response": {"SendStatusSet": [{"Code": "Ok"}]}}),
    )
    assert (await blend.send_text("13800000000", "张三&9")).success
    assert json.loads(seen[0].content)["TemplateParamSet"] == ["张三", "9"]


async def test_huawei_request() -> None:
    blend, seen = make(
        {
            "supplier": "huawei",
            "access_key_id": "app",
            "access_key_secret": "sec",
            "url": "https://smsapi.cn-north-4.myhuaweicloud.com:443",
            "sender": "csms1",
            "template_id": "tpl",
        },
        lambda r: httpx.Response(200, json={"code": "000000", "result": []}),
    )
    resp = await blend.mass_send(["13800000000", "+8613900000000"], None, {"x": "1", "y": "2"})
    assert resp.success
    req = seen[0]
    assert req.url.path == "/sms/batchSendSms/v1"
    body = form(req)
    assert body["to"] == "+8613800000000,+8613900000000"
    assert json.loads(body["templateParas"]) == ["1", "2"]
    assert req.headers["Authorization"].startswith("WSSE realm=")
    assert 'Created="2026-12-16T08:00:00Z"' in req.headers["X-WSSE"]


async def test_baidu_request() -> None:
    blend, seen = make(
        {
            "supplier": "baidu",
            "access_key_id": "ak",
            "access_key_secret": "sk",
            "signature": "sms-sign-1",
            "template_id": "sms-tmpl-1",
        },
        lambda r: httpx.Response(200, json={"code": "1000", "data": []}),
    )
    assert (await blend.send("13800000000", None, {"code": "1"})).success
    req = seen[0]
    assert str(req.url) == "https://smsv3.bj.baidubce.com/api/v3/sendSms"
    assert json.loads(req.content) == {
        "mobile": "13800000000",
        "template": "sms-tmpl-1",
        "signatureId": "sms-sign-1",
        "contentVar": {"code": "1"},
    }
    assert req.headers["Host"] == "smsv3.bj.baidubce.com"
    assert req.headers["Authorization"].startswith("bce-auth-v1/ak/2026-12-16T08:00:00Z/1800/host/")


async def test_ctyun_request() -> None:
    blend, seen = make(
        {
            "supplier": "ctyun",
            "access_key_id": "ak",
            "access_key_secret": "sk",
            "signature": "品牌",
            "template_id": "SMS_C",
        },
        lambda r: httpx.Response(200, json={"code": "OK"}),
    )
    assert (await blend.send("13800000000", None, {"code": "1"})).success
    req = seen[0]
    body = json.loads(req.content)
    assert body["phoneNumber"] == "13800000000"
    assert json.loads(body["templateParam"]) == {"code": "1"}
    assert req.headers["Eop-date"] == "20261216T160000Z"
    assert req.headers["ctyun-eop-request-id"] == "nonce-1"


async def test_yunpian_single_and_batch() -> None:
    def reply(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("tpl_batch_send.json"):
            return httpx.Response(200, json={"total_count": 2, "data": [{"code": 0}, {"code": 22}]})
        return httpx.Response(200, json={"code": 0, "msg": "发送成功"})

    blend, seen = make(
        {"supplier": "yunpian", "access_key_id": "apikey", "template_id": "100"},
        reply,
    )
    assert (await blend.send("13800000000", None, {"code": "1&2"})).success
    body = form(seen[0])
    assert body["apikey"] == "apikey"
    assert body["tpl_value"] == "%23code%23=1%262"
    batch = await blend.mass_send(["13800000000", "13900000000"], None, {"code": "1"})
    assert not batch.success and batch.code == "22"


async def test_missing_credentials_raise() -> None:
    blend, _ = make({"supplier": "alibaba", "template_id": "t"}, lambda r: httpx.Response(500))
    with pytest.raises(SmsError, match="access_key_id"):
        await blend.send("13800000000")


async def test_retry_then_success() -> None:
    calls = iter(
        [httpx.Response(502, text="bad gateway"), httpx.Response(200, json={"Code": "OK"})]
    )
    blend, seen = make(
        {
            "supplier": "alibaba",
            "access_key_id": "ak",
            "access_key_secret": "sk",
            "signature": "s",
            "template_id": "t",
            "max_retries": 1,
            "retry_interval": 0.001,
        },
        lambda r: next(calls),
    )
    assert (await blend.send("13800000000")).success
    assert len(seen) == 2


async def test_network_error_becomes_failure() -> None:
    def boom(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    blend, _ = make(
        {
            "supplier": "alibaba",
            "access_key_id": "ak",
            "access_key_secret": "sk",
            "signature": "s",
            "template_id": "t",
        },
        boom,
    )
    resp = await blend.send("13800000000")
    assert not resp.success and "ConnectError" in str(resp.data)


def test_build_blend_rejects_unknown() -> None:
    with pytest.raises(SmsError, match="不支持"):
        build_blend({"supplier": "nope"})
    with pytest.raises(SmsError, match="不认识"):
        build_blend({"supplier": "alibaba", "bogus": 1})
    blend = build_blend({"supplier": "tencent", "configId": "tx", "sdkAppId": "1"})
    assert blend.config_id == "tx"
