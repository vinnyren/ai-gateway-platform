"""支付宝开放平台（RSA2）：当面付扫码下单、异步通知验签、查单、退款、下载对账单。

依据支付宝开放平台公开文档独立实现：
- 请求签名：除 sign 外的非空参数按键名排序，以 k=v&k=v 拼接，SHA256withRSA，Base64
- 异步通知：除 sign、sign_type 外的参数同样拼接后用支付宝公钥验签；应答纯文本 success
- 同步应答：对 <方法名>_response 节点的原始 JSON 文本验签
金额单位为「元」字符串（两位小数）。
"""

import csv
import io
import json
import zipfile
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any
from urllib.parse import parse_qsl

import httpx

from gw_domain.payments import Channel, from_yuan, to_yuan
from gw_domain.plans import BILLING_TZ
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

GATEWAY_URL = "https://openapi.alipay.com/gateway.do"
_PAID = {"TRADE_SUCCESS", "TRADE_FINISHED"}


def sign_content(params: Mapping[str, str], *, exclude: tuple[str, ...] = ("sign",)) -> str:
    return "&".join(
        f"{k}={params[k]}" for k in sorted(params) if k not in exclude and params[k] not in ("",)
    )


def _response_node(raw: str, method: str) -> tuple[dict[str, Any], str, str | None]:
    """(节点内容, 节点原始文本, 签名)。验签必须用原始文本，不能重新序列化。"""
    key = f'"{method.replace(".", "_")}_response"'
    start = raw.find(key)
    if start < 0:
        raise PaymentChannelError(f"alipay response lacks {key}")
    colon = raw.index(":", start + len(key))
    begin = colon + 1
    while raw[begin] in " \t\r\n":
        begin += 1
    node, end = json.JSONDecoder().raw_decode(raw, begin)
    signature = json.loads(raw).get("sign")
    return node, raw[begin:end], signature


class AlipayGateway:
    channel = Channel.ALIPAY

    def __init__(
        self,
        *,
        app_id: str,
        private_key: str,
        alipay_public_key: str,
        notify_url: str,
        gateway_url: str = GATEWAY_URL,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.app_id = app_id
        self._private = load_private_key(private_key)
        self._public = load_public_key(alipay_public_key)
        self.notify_url = notify_url
        self.gateway_url = gateway_url
        self._client = client or httpx.AsyncClient(timeout=10.0)

    async def aclose(self) -> None:
        await self._client.aclose()

    def _params(self, method: str, biz: dict[str, Any], *, notify: bool = False) -> dict[str, str]:
        params = {
            "app_id": self.app_id,
            "method": method,
            "format": "JSON",
            "charset": "utf-8",
            "sign_type": "RSA2",
            "timestamp": datetime.now(BILLING_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            "version": "1.0",
            "biz_content": json.dumps(biz, ensure_ascii=False, separators=(",", ":")),
        }
        if notify and self.notify_url:
            params["notify_url"] = self.notify_url
        params["sign"] = sign(self._private, sign_content(params))
        return params

    async def _call(
        self, method: str, biz: dict[str, Any], *, notify: bool = False
    ) -> dict[str, Any]:
        try:
            response = await self._client.post(
                self.gateway_url, data=self._params(method, biz, notify=notify)
            )
        except httpx.HTTPError as exc:
            raise PaymentChannelError(f"alipay {method}: {exc}") from exc
        if response.status_code != 200:
            raise PaymentChannelError(f"alipay {method}: HTTP {response.status_code}")
        node, raw_node, signature = _response_node(response.text, method)
        # 网关级错误（如 app_id 无效）可能不带签名；业务应答必须验签
        signed = signature is not None and verify(self._public, raw_node, signature)
        if not signed and node.get("code") == "10000":
            raise PaymentChannelError(f"alipay {method}: response signature invalid")
        return dict(node)

    async def create(self, out_trade_no: str, amount_micros: int, subject: str) -> Checkout:
        node = await self._call(
            "alipay.trade.precreate",
            {
                "out_trade_no": out_trade_no,
                "total_amount": to_yuan(amount_micros),
                "subject": subject,
                "timeout_express": "90m",
            },
            notify=True,
        )
        if node.get("code") != "10000" or not node.get("qr_code"):
            raise PaymentChannelError(f"alipay precreate failed: {node.get('sub_msg') or node}")
        return Checkout(code_url=str(node["qr_code"]))

    def parse_notice(self, headers: Mapping[str, str], body: bytes) -> Notice:
        try:
            params = dict(parse_qsl(body.decode(), keep_blank_values=True, strict_parsing=True))
        except (UnicodeDecodeError, ValueError) as exc:
            raise NoticeError("malformed alipay notice") from exc
        signature = params.get("sign", "")
        content = sign_content(params, exclude=("sign", "sign_type"))
        if not signature or not verify(self._public, content, signature):
            raise NoticeError("alipay notice signature invalid")
        if params.get("app_id") != self.app_id:
            raise NoticeError("alipay notice for another app")
        try:
            return Notice(
                out_trade_no=params["out_trade_no"],
                provider_trade_no=params["trade_no"],
                amount_micros=from_yuan(params["total_amount"]),
                paid=params.get("trade_status") in _PAID,
            )
        except (KeyError, ValueError) as exc:
            raise NoticeError(f"alipay notice incomplete: {exc}") from exc

    def ack(self) -> Ack:
        return Ack(200, "text/plain", "success")

    async def query(self, out_trade_no: str) -> TradeQuery:
        node = await self._call("alipay.trade.query", {"out_trade_no": out_trade_no})
        if node.get("code") != "10000":
            if node.get("sub_code") == "ACQ.TRADE_NOT_EXIST":
                return TradeQuery(TradeState.PENDING)
            raise PaymentChannelError(f"alipay query failed: {node.get('sub_msg') or node}")
        status = node.get("trade_status")
        if status in _PAID:
            return TradeQuery(
                TradeState.PAID, from_yuan(str(node["total_amount"])), str(node["trade_no"])
            )
        if status == "TRADE_CLOSED":
            return TradeQuery(TradeState.CLOSED)
        return TradeQuery(TradeState.PENDING)

    async def refund(
        self, out_trade_no: str, refund_no: str, amount_micros: int, total_micros: int
    ) -> RefundOutcome:
        node = await self._call(
            "alipay.trade.refund",
            {
                "out_trade_no": out_trade_no,
                "refund_amount": to_yuan(amount_micros),
                "out_request_no": refund_no,
            },
        )
        # 同一 out_request_no 重复请求返回成功（fund_change=N），所以 10000 即视为已退
        if node.get("code") == "10000":
            return RefundOutcome(True, False, str(node.get("trade_no") or "") or None)
        raise PaymentChannelError(f"alipay refund failed: {node.get('sub_msg') or node}")

    async def bill(self, day: date) -> list[BillRow]:
        node = await self._call(
            "alipay.data.dataservice.bill.downloadurl.query",
            {"bill_type": "trade", "bill_date": day.isoformat()},
        )
        if node.get("code") != "10000":
            if node.get("sub_code") == "isp.bill_not_exist":
                return []  # 当日无交易
            raise PaymentChannelError(f"alipay bill url failed: {node.get('sub_msg') or node}")
        try:
            response = await self._client.get(str(node["bill_download_url"]))
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise PaymentChannelError(f"alipay bill download: {exc}") from exc
        return parse_bill_zip(response.content)


def parse_bill_zip(content: bytes) -> list[BillRow]:
    """对账单是 zip，内含「业务明细」与「汇总」两个 GBK 编码的 CSV；只读业务明细。"""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        names = [n for n in archive.namelist() if n.endswith(".csv") and "汇总" not in n]
        rows: list[BillRow] = []
        for name in names:
            rows.extend(parse_bill_csv(archive.read(name).decode("gbk")))
    return rows


def parse_bill_csv(text: str) -> list[BillRow]:
    header: list[str] | None = None
    rows: list[BillRow] = []
    for record in csv.reader(io.StringIO(text)):
        cells = [c.strip() for c in record]
        if header is None:
            if "支付宝交易号" in cells and "商户订单号" in cells:
                header = cells
            continue
        if not cells or cells[0].startswith("#") or len(cells) < len(header):
            continue
        row = dict(zip(header, cells, strict=False))
        kind = BillKind.REFUND if row.get("业务类型") == "退款" else BillKind.PAYMENT
        amount = abs(from_yuan(row["订单金额（元）"].lstrip("-")))
        rows.append(
            BillRow(
                out_trade_no=row["商户订单号"],
                provider_trade_no=row["支付宝交易号"],
                kind=kind,
                amount_micros=amount,
                refund_no=row.get("退款批次号/请求号") or None,
            )
        )
    return rows
