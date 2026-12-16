"""签名算法对照厂商文档里的公开示例。"""

from __future__ import annotations

import base64
import hashlib
import hmac
from datetime import UTC, datetime

from gw_sms.providers.aliyun import rpc_signature
from gw_sms.providers.baidu import bce_authorization
from gw_sms.providers.ctyun import eop_headers
from gw_sms.providers.huawei import wsse_header
from gw_sms.providers.tencent import tc3_authorization


def test_aliyun_rpc_signature_matches_doc_example() -> None:
    # 阿里云短信 API「签名机制」文档示例
    params = {
        "AccessKeyId": "testId",
        "Action": "SendSms",
        "Format": "XML",
        "OutId": "123",
        "PhoneNumbers": "15300000001",
        "RegionId": "cn-hangzhou",
        "SignName": "阿里云短信测试专用",
        "SignatureMethod": "HMAC-SHA1",
        "SignatureNonce": "45e25e9b-0a6f-4070-8c85-2956eda1b466",
        "SignatureVersion": "1.0",
        "TemplateCode": "SMS_71390007",
        "TemplateParam": '{"customer":"test"}',
        "Timestamp": "2017-07-12T02:42:19Z",
        "Version": "2017-05-25",
    }
    assert rpc_signature("GET", params, "testSecret") == "zJDF+Lrzhj/ThnlvIToysFRq6t4="


def test_tencent_tc3_matches_official_sdk() -> None:
    # 输入取自腾讯云「签名方法 v3」文档示例（CVM DescribeInstances，只签 content-type;host）；
    # 期望值由官方 tencentcloud-sdk-python-common 3.1.227 的规范请求与 Sign.sign_tc3 算出
    # （该版本 SDK 也只签 content-type;host）。
    payload = (
        b'{"Limit": 1, "Filters": [{"Values": ["\\u672a\\u547d\\u540d"], "Name": "instance-name"}]}'
    )
    auth = tc3_authorization(
        secret_id="AKIDz8krbsJ5yKBZQpn74WFkmLPx3EXAMPLE",
        secret_key="Gu5t9xGARNpq86cd98joQYCN3EXAMPLE",
        host="cvm.tencentcloudapi.com",
        service="cvm",
        timestamp=1551113065,
        payload=payload,
    )
    assert auth == (
        "TC3-HMAC-SHA256 Credential=AKIDz8krbsJ5yKBZQpn74WFkmLPx3EXAMPLE"
        "/2019-02-25/cvm/tc3_request, "
        "SignedHeaders=content-type;host, "
        "Signature=72e494ea809ad7a8c8f7a4507b9bddcbaa8e581f516e8da2f66e2c5a96525168"
    )


def test_huawei_wsse_digest() -> None:
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    header = wsse_header("key", "secret", "abc", now)
    digest = base64.b64encode(hashlib.sha256(b"abc2026-01-02T03:04:05Zsecret").digest()).decode()
    assert header == (
        f'UsernameToken Username="key",PasswordDigest="{digest}",'
        'Nonce="abc",Created="2026-01-02T03:04:05Z"'
    )


def test_baidu_bce_auth_signs_host_only() -> None:
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    auth, date = bce_authorization(
        access_key="ak",
        secret_key="sk",
        host="smsv3.bj.baidubce.com",
        path="/api/v3/sendSms",
        query={},
        now=now,
    )
    prefix = "bce-auth-v1/ak/2026-01-02T03:04:05Z/1800"
    key = hmac.new(b"sk", prefix.encode(), hashlib.sha256).hexdigest()
    canonical = "POST\n/api/v3/sendSms\n\nhost:smsv3.bj.baidubce.com"
    sig = hmac.new(key.encode(), canonical.encode(), hashlib.sha256).hexdigest()
    assert date == "2026-01-02T03:04:05Z"
    assert auth == f"{prefix}/host/{sig}"


def test_ctyun_eop_uses_beijing_time_and_derived_key() -> None:
    now = datetime(2026, 1, 2, 20, 0, 0, tzinfo=UTC)  # 北京时间次日 04:00
    headers = eop_headers(access_key="ak", secret_key="sk", body=b"{}", request_id="rid", now=now)
    assert headers["Eop-date"] == "20260103T040000Z"

    def h(k: bytes, m: str) -> bytes:
        return hmac.new(k, m.encode(), hashlib.sha256).digest()

    k_date = h(h(h(b"sk", "20260103T040000Z"), "ak"), "20260103")
    to_sign = (
        "ctyun-eop-request-id:rid\neop-date:20260103T040000Z\n\n\n"
        + hashlib.sha256(b"{}").hexdigest()
    )
    sig = base64.b64encode(h(k_date, to_sign)).decode()
    assert headers["Eop-Authorization"] == (
        f"ak Headers=ctyun-eop-request-id;eop-date Signature={sig}"
    )
