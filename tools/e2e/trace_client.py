"""Loopback-only integration client. One local inference, then a metadata-only OTLP export."""

import sys

import httpx
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor


def main() -> None:
    port = int(sys.argv[1])
    if port < 1024 or port > 65535 or port == 8890:
        raise ValueError("use an isolated loopback portal")
    model = sys.argv[2]
    origin = f"http://localhost:{port}"
    operator, key = sys.stdin.read().splitlines()
    exporter = OTLPSpanExporter(
        endpoint=origin + "/api/v1/lens/v1/traces",
        headers={"Authorization": operator, "Origin": origin},
    )
    provider = TracerProvider(resource=Resource.create({"service.name": "local-inference-client"}))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        with provider.get_tracer("gateway").start_as_current_span("chat") as span:
            response = httpx.post(
                origin + "/v1/chat/completions",
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": "Return 7"}],
                    "max_tokens": 20,
                },
                headers={"Authorization": "Bearer " + key},
                timeout=45,
                trust_env=False,
            )
            usage = response.raise_for_status().json()["usage"]
            span.set_attribute("gen_ai.request.model", model)
            span.set_attribute("gen_ai.usage.input_tokens", usage["prompt_tokens"])
            span.set_attribute("gen_ai.usage.output_tokens", usage["completion_tokens"])
            trace = format(span.get_span_context().trace_id, "032x")
    finally:
        provider.shutdown()
    with httpx.Client(
        base_url=origin, trust_env=False, headers={"authorization": operator}
    ) as client:
        steps = client.get("/api/v1/lens/traces/" + trace).raise_for_status().json()
    assert len(steps) == 1 and steps[0]["source"] == "otel" and steps[0]["model"] == model
    assert steps[0]["input_tokens"] == usage["prompt_tokens"] > 0
    assert steps[0]["output_tokens"] == usage["completion_tokens"] > 0
    print(trace)


if __name__ == "__main__":
    main()
