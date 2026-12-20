"""个人套餐固定题实测的只读投影。不会创建客户商品、供应商报价或资金分录。"""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from gw_domain.pricing import PriceRule, TokenPrices, Usage, compute_amount

PLANS = {
    "ernie-preview": ("QF", "ernie-5.5-flash-preview"),
    "ernie-light": ("QF", "ernie-light-dt-1.0"),
    "ark-1214": ("ARK", "deepseek-v4-1-flash-1214"),
    "ark-glm": ("ARK", "glm-5.3"),
}


class Counts(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    prompt_tokens: int = Field(gt=0, le=10**7)
    completion_tokens: int = Field(gt=0, le=10**7)
    total_tokens: int = Field(gt=0, le=2 * 10**7)

    @model_validator(mode="after")
    def check(self) -> "Counts":
        if self.prompt_tokens + self.completion_tokens != self.total_tokens:
            raise ValueError("用量总数不符")
        return self


class Receipt(BaseModel):
    alias: str
    route: str
    upstream: str
    case: str
    at: datetime
    duration_ms: int
    first_ms: int | None
    supplier_ms: int
    usage: Counts
    trace_id: str
    amount_micros: int


def project(r: dict[str, Any], rule: PriceRule) -> Receipt:
    alias = r["alias"]
    provider, model = PLANS[alias]
    case = r["case"]
    start, end = r["gateway_ns"]
    begin, finish = r["upstream_ns"]
    first = r.get("first_ms")
    counts = Counts.model_validate(r["usage"])
    if (
        r.get("schema_version") != 1
        or r.get("mode") != "live"
        or r.get("client") != "opencode"
        or r["provider"] != provider
        or r["route"] != "exp/" + alias
        or r["requested"] != model
        or r["upstream"] != model
        or case not in ("json", "stream", "logic")
        or r.get("reason") != "ok"
        or r.get("pass") is not True
        or r.get("finish") != "stop"
        or r.get("http") != 200
        or r.get("upstream_http") != 200
        or Counts.model_validate(r["upstream_usage"]) != counts
        or any(type(v) is not int for v in (start, end, begin, finish, r["ms"]))
        or not 0 < start <= begin < finish <= end < 2**63
        or abs(round((end - start) / 1e6) - r["ms"]) > 2
        or not 0 < r["ms"] <= 600000
        or (
            case == "stream"
            and (r.get("done") is not True or type(first) is not int or not 0 <= first <= r["ms"])
        )
        or (case != "stream" and first is not None)
    ):
        raise ValueError("版本、路由、时序或计量不匹配")
    usage = Usage(input_tokens=counts.prompt_tokens, output_tokens=counts.completion_tokens)
    return Receipt(
        alias=alias,
        route=r["route"],
        upstream=model,
        case=case,
        at=datetime.fromtimestamp(start / 1e9, UTC),
        duration_ms=r["ms"],
        first_ms=first,
        supplier_ms=round((finish - begin) / 1e6),
        usage=counts,
        trace_id=hashlib.sha256(f"{alias}/{case}/{start}".encode()).hexdigest()[:32],
        amount_micros=int(compute_amount(rule, usage)),
    )


def load(file: str, input_micros: int, output_micros: int) -> list[Receipt]:
    if not file:
        return []
    rule = PriceRule(TokenPrices(input_micros, output_micros))
    with Path(file).open("rb") as handle:
        raw = handle.read(131073)
    if len(raw) > 131072:
        raise ValueError
    rows = [project(json.loads(line), rule) for line in raw.splitlines()]
    if len({(r.alias, r.case) for r in rows}) != len(rows):
        raise ValueError("重复记录")
    return rows
