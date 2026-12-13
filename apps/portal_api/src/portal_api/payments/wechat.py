"""微信支付 API v3：Native 扫码下单、回调验签与解密、查单、退款、下载交易账单。

依据微信支付 v3 公开文档独立实现：
- 请求签名：「方法\\nURL 路径(含查询串)\\n时间戳\\n随机串\\n请求体\\n」
  用商户私钥 SHA256withRSA，放进 Authorization 头：
  WECHATPAY2-SHA256-RSA2048 mchid=…,nonce_str=…,signature=…,timestamp=…,serial_no=…
- 应答与回调验签：「时间戳\\n随机串\\n应答体\\n」用微信支付公钥（或平台证书）验签，
  Wechatpay-Serial 须与配置的公钥编号一致；时间戳与本机相差超过 5 分钟视为重放
- 回调 resource 用 APIv3 密钥 AES-256-GCM 解密
金额单位为「分」。
"""

import base64
import csv
import io
import json
import secrets
import time
from collections.abc import Mapping
from datetime import date
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from gw_domain.payments import Channel, from_fen, from_yuan, to_fen
from portal_api.payments.base import (
    Ack,
    BillKind,
    BillRow,
    Checkout,
    Notice,
    NoticeError,
    PaymentChannelError,
    RefundOutcome,
    TradeQuery,
    TradeState,
)
from portal_api.payments.keys import load_private_key, load_public_key, sign, verify

BASE_URL = "https://api.mch.weixin.qq.com"
MAX_SKEW_S = 300


def _header(headers: Mapping[str, str], name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return ""


class WechatPayGateway:
    channel = Channel.WECHAT

    def __init__(
        self,
        *,
        mchid: str,
        appid: str,
        serial_no: str,
        private_key: str,
        platform_public_key: str,
        platform_serial: str,
        apiv3_key: str,
        notify_url: str,
        base_url: str = BASE_URL,
        client: httpx.AsyncClient | None = None,
        clock: Any = time.time,
    ) -> None:
        if len(apiv3_key.encode()) != 32:
            raise ValueError("wechat APIv3 key must be 32 bytes")
        self.mchid, self.appid, self.serial_no = mchid, appid, serial_no
        self._private = load_private_key(private_key)
        self._platform = load_public_key(platform_public_key)
        self.platform_serial = platform_serial
        self._aead = AESGCM(apiv3_key.encode())
        self.notify_url = notify_url
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=10.0)
        self._clock = clock

    async def aclose(self) -> None:
        await self._client.aclose()

    def authorization(self, method: str, url: str, body: str) -> str:
        parts = urlsplit(url)
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        timestamp, nonce = str(int(self._clock())), secrets.token_hex(16)
        signature = sign(self._private, f"{method}\n{path}\n{timestamp}\n{nonce}\n{body}\n")
        return (
            f'WECHATPAY2-SHA256-RSA2048 mchid="{self.mchid}",nonce_str="{nonce}",'
            f'signature="{signature}",timestamp="{timestamp}",serial_no="{self.serial_no}"'
        )

    def _verify(self, headers: Mapping[str, str], body: str) -> bool:
        timestamp = _header(headers, "Wechatpay-Timestamp")
        nonce = _header(headers, "Wechatpay-Nonce")
        signature = _header(headers, "Wechatpay-Signature")
        serial = _header(headers, "Wechatpay-Serial")
        if not (timestamp.isdigit() and nonce and signature) or serial != self.platform_serial:
            return False
        if abs(self._clock() - int(timestamp)) > MAX_SKEW_S:
            return False
        return verify(self._platform, f"{timestamp}\n{nonce}\n{body}\n", signature)

    async def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None, *, raw: bool = False
    ) -> httpx.Response:
        url = self.base_url + path
        body = "" if payload is None else json.dumps(payload, separators=(",", ":"))
        headers = {
            "Authorization": self.authorization(method, url, body),
            "Accept": "application/json",
        }
        if payload is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = await self._client.request(
                method, url, content=body or None, headers=headers
            )
        except httpx.HTTPError as exc:
            raise PaymentChannelError(f"wechat {method} {path}: {exc}") from exc
        # 下载账单文件的应答没有签名；其余 2xx 应答都要验签
        signed_reply = 200 <= response.status_code < 300 and not raw
        if signed_reply and not self._verify(response.headers, response.text):
            raise PaymentChannelError(f"wechat {method} {path}: response signature invalid")
        return response

    async def create(self, out_trade_no: str, amount_micros: int, subject: str) -> Checkout:
        response = await self._request(
            "POST",
            "/v3/pay/transactions/native",
            {
                "appid": self.appid,
                "mchid": self.mchid,
                "description": subject,
                "out_trade_no": out_trade_no,
                "notify_url": self.notify_url,
                "amount": {"total": to_fen(amount_micros), "currency": "CNY"},
            },
        )
        if response.status_code != 200:
            raise PaymentChannelError(f"wechat native order failed: {response.text}")
        return Checkout(code_url=str(response.json()["code_url"]))

    def parse_notice(self, headers: Mapping[str, str], body: bytes) -> Notice:
        text = body.decode(errors="replace")
        if not self._verify(headers, text):
            raise NoticeError("wechat notice signature invalid or stale")
        try:
            envelope = json.loads(text)
            resource = envelope["resource"]
            plain = self._aead.decrypt(
                resource["nonce"].encode(),
                base64.b64decode(resource["ciphertext"]),
                (resource.get("associated_data") or "").encode(),
            )
            trade = json.loads(plain)
        except (KeyError, ValueError, TypeError) as exc:
            raise NoticeError("malformed wechat notice") from exc
        except Exception as exc:  # cryptography.exceptions.InvalidTag
            raise NoticeError("wechat notice cannot be decrypted") from exc
        if trade.get("mchid") != self.mchid:
            raise NoticeError("wechat notice for another merchant")
        try:
            return Notice(
                out_trade_no=str(trade["out_trade_no"]),
                provider_trade_no=str(trade["transaction_id"]),
                amount_micros=from_fen(int(trade["amount"]["total"])),
                paid=trade.get("trade_state") == "SUCCESS",
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise NoticeError(f"wechat notice incomplete: {exc}") from exc

    def ack(self) -> Ack:
        return Ack(204, "text/plain", "")

    async def query(self, out_trade_no: str) -> TradeQuery:
        response = await self._request(
            "GET", f"/v3/pay/transactions/out-trade-no/{out_trade_no}?mchid={self.mchid}"
        )
        if response.status_code == 404:
            return TradeQuery(TradeState.PENDING)
        if response.status_code != 200:
            raise PaymentChannelError(f"wechat query failed: {response.text}")
        trade = response.json()
        state = trade.get("trade_state")
        if state in ("SUCCESS", "REFUND"):
            return TradeQuery(
                TradeState.PAID,
                from_fen(int(trade["amount"]["total"])),
                str(trade["transaction_id"]),
            )
        if state in ("CLOSED", "REVOKED", "PAYERROR"):
            return TradeQuery(TradeState.CLOSED)
        return TradeQuery(TradeState.PENDING)

    async def refund(
        self, out_trade_no: str, refund_no: str, amount_micros: int, total_micros: int
    ) -> RefundOutcome:
        response = await self._request(
            "POST",
            "/v3/refund/domestic/refunds",
            {
                "out_trade_no": out_trade_no,
                "out_refund_no": refund_no,
                "amount": {
                    "refund": to_fen(amount_micros),
                    "total": to_fen(total_micros),
                    "currency": "CNY",
                },
            },
        )
        if response.status_code == 403 or response.status_code >= 500:
            raise PaymentChannelError(f"wechat refund failed: {response.text}")
        if response.status_code != 200:
            # 同一退款单号重复申请会报错：查一次退款单的真实状态
            return await self._refund_status(refund_no)
        return _refund_outcome(response.json())

    async def _refund_status(self, refund_no: str) -> RefundOutcome:
        response = await self._request("GET", f"/v3/refund/domestic/refunds/{refund_no}")
        if response.status_code != 200:
            raise PaymentChannelError(f"wechat refund query failed: {response.text}")
        return _refund_outcome(response.json())

    async def bill(self, day: date) -> list[BillRow]:
        response = await self._request(
            "GET", f"/v3/bill/tradebill?bill_date={day.isoformat()}&bill_type=ALL"
        )
        if response.status_code == 400 and "NO_STATEMENT_EXIST" in response.text:
            return []
        if response.status_code != 200:
            raise PaymentChannelError(f"wechat bill failed: {response.text}")
        url = str(response.json()["download_url"])
        path = url[len(self.base_url) :] if url.startswith(self.base_url) else urlsplit(url).path
        download = await self._request("GET", path, raw=True)
        if download.status_code != 200:
            raise PaymentChannelError(f"wechat bill download failed: HTTP {download.status_code}")
        return parse_bill_csv(download.content.decode("utf-8-sig"))


def _refund_outcome(refund: dict[str, Any]) -> RefundOutcome:
    status = refund.get("status")
    if status == "SUCCESS":
        return RefundOutcome(True, False, str(refund.get("refund_id") or "") or None)
    if status == "PROCESSING":
        return RefundOutcome(False, True, str(refund.get("refund_id") or "") or None)
    raise PaymentChannelError(f"wechat refund {status}: {refund}")


def parse_bill_csv(text: str) -> list[BillRow]:
    """交易账单：首行表头，数据行每个字段以反引号开头，末尾两行是汇总。"""
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if header is None:
        return []
    header = [h.strip() for h in header]
    rows: list[BillRow] = []
    for record in reader:
        cells = [c.strip().lstrip("`") for c in record]
        if len(cells) < len(header) or not cells[0][:1].isdigit():
            break  # 汇总行
        row = dict(zip(header, cells, strict=False))
        if row.get("交易状态") == "REFUND":
            rows.append(
                BillRow(
                    out_trade_no=row["商户订单号"],
                    provider_trade_no=row["微信订单号"],
                    kind=BillKind.REFUND,
                    amount_micros=from_yuan(row["退款金额"]),
                    refund_no=row.get("商户退款单号") or None,
                )
            )
        elif row.get("交易状态") == "SUCCESS":
            rows.append(
                BillRow(
                    out_trade_no=row["商户订单号"],
                    provider_trade_no=row["微信订单号"],
                    kind=BillKind.PAYMENT,
                    amount_micros=from_yuan(row["订单金额"]),
                )
            )
    return rows
