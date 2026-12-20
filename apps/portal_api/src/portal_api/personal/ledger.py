"""Reconcile each supplier receipt with the metering worker and persist its trace."""

import asyncio
import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from time import time_ns
from typing import Any

from gw_contracts.events import USAGE_STREAM, PrincipalKind, UsageEvent, UsageTokens
from gw_contracts.request_trace import TRACE_STREAM, RequestTrace
from gw_contracts.valkey import connect
from gw_domain.price_book import PriceBook
from gw_domain.pricing import Usage
from portal_api import lens_traces
from portal_api.api.lens_routes import store_spans
from portal_api.api.traffic_routes import _REF, _TENANT
from portal_api.models import PriceBookVersion

Record = dict[str, Any]


@contextmanager
def span(row: Record, name: str, parent: str = "root") -> Iterator[None]:
    step = dict(name=name, parent=parent, start=time_ns())
    row["steps"].append(step)
    failed = True
    try:
        yield
        failed = bool(row["error"])
    finally:
        step.update(end=time_ns(), failed=failed)


def timestamp(ns: int) -> datetime:
    return datetime.fromtimestamp(ns / 1e9, UTC)


def ms(step: Record) -> int:
    return round(float(step["end"] - step["start"]) / 1e6)


def lens_rows(row: Record, link: Record) -> list[Record]:
    def sid(name: str) -> str:
        return hashlib.sha256((row["id"] + "/" + name).encode()).hexdigest()[:16]

    result = []
    for s in [dict(row, name="root", failed=bool(row["error"])), *row["steps"]]:
        name = s["name"]
        attrs: Record = {
            "gen_ai.conversation.id": row["id"],
            "gateway.tenant_ref": link["tenant"],
            "gateway.trace_ref": link["ref"],
        }
        if name == "supplier":
            attrs.update({"gen_ai.request.model": row["model"]})
            if row["tokens"]:
                attrs.update(
                    {
                        "gen_ai.usage.input_tokens": row["prompt"],
                        "gen_ai.usage.output_tokens": row["completion"],
                        "gateway.cost_micros": row["amount"],
                    }
                )
        elif name == "root":
            attrs["gen_ai.operation.name"] = "invoke_agent"
        else:
            attrs["gen_ai.tool.name"] = {
                "auth": "access",
                "route": row["route"],
                "client": "OpenCode",
                "meter": "metering",
            }[name]
        result.append(
            lens_traces._project(
                {
                    "traceId": row["id"],
                    "spanId": sid(name),
                    "parentSpanId": sid(s["parent"]) if name != "root" else "",
                    "startTimeUnixNano": str(s["start"]),
                    "endTimeUnixNano": str(s["end"]),
                    "status": {"code": 2 if s["failed"] else 1},
                    "attributes": [
                        {"key": k, "value": {"stringValue": str(v)}} for k, v in attrs.items()
                    ],
                },
                time_ns() // 10**6,
            )
        )
    return result


async def wait_row(ch: Any, sql: str, params: dict[str, str]) -> Record:
    # Publication uses the normal worker. Never synthesize amounts if it is offline.
    for delay in [0.05, 0.1, 0.2, 0.4] + [0.5] * 13:
        await asyncio.sleep(delay)
        rows = await ch.query(sql, params)
        if rows:
            (row,) = rows
            return dict(row)
    raise TimeoutError("等待计量索引超时")


async def project(app: Any, identity: Record, row: Record, *, measure: bool = False) -> str:
    ch = app.state.clickhouse
    event = UsageEvent(
        call_id="live-" + row["id"],
        principal_kind=PrincipalKind.DEPARTMENT,
        principal_id=identity["principal_id"],
        project_id=identity["project_id"],
        employee_id=identity["employee_id"],
        token_id=identity["token_id"],
        model=row["route"],
        channel_id=row["channel"],
        price_version=row["priceVersion"],
        occurred_at=timestamp(row.get("meteredAt") or row["end"]),
        duration_ms=ms(dict(row, end=row.get("meteredAt") or row["end"])),
        first_byte_ms=row["first"],
        succeeded=not row["error"],
        usage=UsageTokens(**(row["tokens"] or {})),
    )
    async with connect(app.state.settings.valkey_url) as vk:
        if row["tokens"]:
            async with app.state.sessionmaker() as session:
                frozen = await session.get(PriceBookVersion, event.price_version)
                rule = PriceBook.parse(frozen.content).cost_rule(event.channel_id)
                if rule is None:
                    raise ValueError("missing channel price")
                rates = rule.prices_for(Usage(**event.usage.model_dump()))
                row.update(
                    inputRate=rates.input,
                    outputRate=rates.output,
                    rates=asdict(rates),
                    fixed=rule.per_request,
                )
            await vk.xadd(USAGE_STREAM, {"event": event.model_dump_json()})
            metered = await wait_row(
                ch,
                "SELECT cost_reported,cost_micros,price_version FROM usage_event FINAL "
                "WHERE call_id={id:String} AND token_id={token:String} "
                "AND principal_kind='department'",
                {"id": event.call_id, "token": event.token_id},
            )
            if not metered["cost_reported"] or int(metered["price_version"]) != event.price_version:
                raise ValueError("cost not reconciled")
            row["amount"] = int(metered["cost_micros"])
        if measure:
            row["end"] = time_ns()
            row["steps"][-1].update(end=row["end"], failed=not bool(row["tokens"]))
        base = event.model_dump(
            include={
                "call_id",
                "principal_kind",
                "principal_id",
                "token_id",
                "employee_id",
                "project_id",
                "model",
                "channel_id",
                "occurred_at",
                "succeeded",
                "first_byte_ms",
                "duration_ms",
            }
        )
        attempt = next((s for s in row["steps"] if s["name"] == "supplier"), None)
        base.update(
            request_id=row["id"],
            stream=True,
            target_model=row["model"],
            upstream_version=row["model"] if row["verified"] else "",
            error_code=row["error"],
            sequence=int(attempt is not None),
        )
        traces = [RequestTrace.model_validate(dict(base, kind="request", stage="complete"))]
        if attempt:
            traces.append(
                RequestTrace.model_validate(
                    dict(
                        base,
                        kind="attempt",
                        stage="upstream",
                        attempt_id="1",
                        duration_ms=ms(attempt),
                        occurred_at=timestamp(attempt["end"]),
                        first_byte_ms=None,
                    )
                )
            )
        for trace in traces:
            await vk.xadd(TRACE_STREAM, {"event": trace.model_dump_json()})
    link = await wait_row(
        ch,
        f"SELECT {_REF} ref, {_TENANT} tenant FROM request_trace FINAL "
        "WHERE kind='request' AND request_id={id:String} AND principal_id={dept:String}",
        {"id": row["id"], "dept": identity["principal_id"]},
    )
    steps = lens_rows(row, link)
    async with app.state.sessionmaker.begin() as session:
        await store_spans(session, ch, steps)
    return str(link["ref"])
