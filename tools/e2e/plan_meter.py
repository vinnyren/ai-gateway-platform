"""本机演示重放。使用实测时间、版本和用量，价格与部门身份仅为演示数据。"""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator

from gw_contracts.events import PrincipalKind, UsageEvent, normalize_usage
from gw_contracts.valkey import connect
from portal_api.price_book import latest
from portal_api.probes import receipts
from portal_worker.settlement import Settler
from portal_worker.usage_sink import to_row


class ReceiptIds(RandomIdGenerator):
    current: int

    def generate_trace_id(self) -> int:
        return self.current


def spans(file: str) -> bytes | None:
    rows = receipts.load(file, 1000000, 3000000)
    ids = ReceiptIds()
    provider = TracerProvider(id_generator=ids, shutdown_on_exit=False)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("shuheng.opencode.receipt")
    for r, raw in zip(rows, Path(file).read_bytes().splitlines(), strict=True):
        if not timedelta(0) <= datetime.now(UTC) - r.at < timedelta(days=14):
            continue
        ids.current = int(r.trace_id, 16)
        item = json.loads(raw)
        start, end = item["gateway_ns"]
        begin, finish = item["upstream_ns"]
        session = {"gen_ai.conversation.id": r.route, "gen_ai.operation.name": "chat"}
        parent = tracer.start_span(
            "chat " + r.route,
            start_time=start,
            attributes={
                **session,
                "gen_ai.request.model": r.route,
                "gen_ai.usage.input_tokens": r.usage.prompt_tokens,
                "gen_ai.usage.output_tokens": r.usage.completion_tokens,
                "gateway.cost_micros": r.amount_micros,
            },
        )
        child = tracer.start_span(
            "chat " + r.upstream,
            start_time=begin,
            context=trace.set_span_in_context(parent),
            attributes={**session, "gen_ai.response.model": r.upstream},
        )
        child.end(end_time=finish)
        parent.end(end_time=end)
    result = exporter.get_finished_spans()
    provider.shutdown()
    return encode_spans(result).SerializeToString() if result else None


async def import_spans(app: Any, idp: Any, base_url: str) -> None:
    settings = app.state.settings
    if (
        settings.env != "e2e"
        or not settings.probe_receipts_file
        or not settings.internal_control_enabled
    ):
        return
    payload = spans(settings.probe_receipts_file)
    if not payload:
        return
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=base_url
    ) as client:
        result = await client.post(
            "/api/v1/lens/v1/traces",
            headers={**idp.headers("staff", "admin"), "Content-Type": "application/x-protobuf"},
            content=payload,
        )
        result.raise_for_status()


def plan_book(book: dict[str, Any], file: str = "") -> None:
    if os.getenv("E2E_DATA_DIR") or os.getenv("E2E_WHITE_LABEL") == "1":
        return
    for name in sorted({r.alias for r in receipts.load(file, 1000000, 3000000)}):
        book["channels"]["lab-" + name] = {
            "model": "exp/" + name,
            "cost": {"currency": "CNY", "input": 1000000, "output": 3000000},
        }


async def replay_costs(app: Any, identity: dict[str, Any]) -> None:
    settings = app.state.settings
    if settings.env != "e2e":
        raise ValueError("实验回放仅允许隔离环境")
    if (
        getattr(app.state, "personal_lock", None) is not None
        or not settings.internal_control_enabled
    ):
        return
    records = receipts.load(settings.probe_receipts_file, 1000000, 3000000)
    factory = app.state.sessionmaker
    async with factory() as session:
        price = await latest(session)
        assert price
        version = price.version
    usage = []
    chain = []
    async with connect(settings.valkey_url) as vk:
        settler = Settler(factory.kw["bind"], vk)
        for record in records:
            if datetime.now(UTC) - record.at >= timedelta(days=14):
                continue
            event = UsageEvent(
                call_id="lab-" + record.trace_id,
                principal_kind=PrincipalKind.DEPARTMENT,
                principal_id=identity["principal_id"],
                project_id=identity["project_id"],
                token_id=identity["token_id"],
                employee_id=identity["employee_id"],
                model=record.route,
                channel_id="lab-" + record.alias,
                occurred_at=record.at,
                duration_ms=record.duration_ms,
                first_byte_ms=record.first_ms,
                succeeded=True,
                usage=normalize_usage(record.usage.model_dump()),
                price_version=version,
            )
            amount = await settler.department_cost(event)
            assert amount.cost_micros == record.amount_micros
            row = to_row(event, amount)
            usage.append(row)
            base = {
                key: row[key]
                for key in (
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
                )
            }
            base.update(
                request_id=event.call_id,
                stream=record.case == "stream",
                target_model=record.upstream,
                upstream_version=record.upstream,
                error_code="",
                attempt_id="1",
                sequence=1,
            )
            chain.extend(
                [
                    dict(base, kind="request", stage="complete"),
                    dict(
                        base,
                        kind="attempt",
                        stage="upstream",
                        duration_ms=record.supplier_ms,
                        first_byte_ms=None,
                    ),
                ]
            )
    if usage:
        await app.state.clickhouse.insert("usage_event", usage)
        await app.state.clickhouse.insert("request_trace", chain)
