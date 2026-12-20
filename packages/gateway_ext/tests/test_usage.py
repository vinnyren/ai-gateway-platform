"""结算事件构建。输入形状取自 LiteLLM 1.113.3 实测的 StandardLoggingPayload。"""

from typing import Any

from gateway_ext.usage import build_usage_event, normalize_usage
from gw_contracts.events import PrincipalKind, UsageSource

INTERNAL_KEY = {
    "kind": "internal",
    "token_id": "tok-1",
    "department_id": "dep-1",
    "employee_id": "emp-1",
    "project_id": "prj-1",
}

USAGE = {
    "completion_tokens": 100,
    "prompt_tokens": 50,
    "total_tokens": 150,
    "completion_tokens_details": {"reasoning_tokens": 7, "audio_tokens": None},
    "prompt_tokens_details": {"cached_tokens": 20, "audio_tokens": None},
}


def _kwargs(
    key_meta: dict[str, Any] | None = None, usage: dict[str, Any] | None = None, **slo: Any
) -> dict[str, Any]:
    payload = {
        "id": "chatcmpl-1",
        "model": "openai/fake-chat",
        "model_group": "fake-chat",
        "model_id": "chan-fake-1",
        "response_cost": 0.00165,
        "status": "success",
        "endTime": 1797105245.472778,
        "metadata": {
            "user_api_key_auth_metadata": INTERNAL_KEY if key_meta is None else key_meta,
            "usage_object": USAGE if usage is None else usage,
        },
    } | slo
    return {"litellm_call_id": "call-1", "standard_logging_object": payload}


def test_normalize_openai_usage() -> None:
    tokens = normalize_usage(USAGE)
    assert tokens.model_dump() == {
        "input_tokens": 30,
        "cache_read_tokens": 20,
        "cache_write_tokens": 0,
        "output_tokens": 93,
        "reasoning_tokens": 7,
    }


def test_normalize_anthropic_style_cache_fields() -> None:
    tokens = normalize_usage(
        {
            "prompt_tokens": 1000,
            "completion_tokens": 10,
            "cache_read_input_tokens": 600,
            "cache_creation_input_tokens": 300,
        }
    )
    assert (tokens.input_tokens, tokens.cache_read_tokens, tokens.cache_write_tokens) == (
        100,
        600,
        300,
    )


def test_normalize_never_negative() -> None:
    tokens = normalize_usage({"prompt_tokens": 5, "prompt_tokens_details": {"cached_tokens": 9}})
    assert tokens.input_tokens == 0


def test_department_event() -> None:
    event = build_usage_event(_kwargs())
    assert event is not None
    assert event.call_id == "call-1"
    assert event.principal_kind == PrincipalKind.DEPARTMENT and event.principal_id == "dep-1"
    assert (event.token_id, event.project_id, event.employee_id) == ("tok-1", "prj-1", "emp-1")
    assert (event.model, event.channel_id) == ("fake-chat", "chan-fake-1")
    assert event.response_cost == 0.00165 and event.succeeded
    assert event.usage_source == UsageSource.UPSTREAM
    assert event.occurred_at.isoformat() == "2026-12-12T19:54:05.472778+00:00"


def test_failed_call_with_usage_is_billed() -> None:
    event = build_usage_event(_kwargs(status="failure"))
    assert event is not None and not event.succeeded


def test_skipped_without_usage() -> None:
    assert build_usage_event(_kwargs(usage={"prompt_tokens": 0, "completion_tokens": 0})) is None
    assert build_usage_event(_kwargs(usage={})) is None


def test_skipped_for_keys_not_issued_by_portal() -> None:
    assert build_usage_event(_kwargs(key_meta={})) is None  # master key
    assert build_usage_event(_kwargs(key_meta={"kind": "internal", "token_id": "t"})) is None
    assert build_usage_event({"litellm_call_id": "x"}) is None


def test_customer_org_event() -> None:
    event = build_usage_event(
        _kwargs(key_meta={"kind": "customer", "token_id": "t", "gw_customer_org_id": "org-1"})
    )
    assert event is not None
    assert event.principal_kind == PrincipalKind.CUSTOMER_ORG and event.principal_id == "org-1"


def test_latency_only_counts_observed_stream_starts() -> None:
    params: dict[str, Any] = {"startTime": 100.125, "endTime": 101.5}
    event = build_usage_event(_kwargs(**params, stream=True, completionStartTime=100.375))
    assert event is not None
    assert (event.duration_ms, event.first_byte_ms) == (1375, 250)
    for stream, first in [(False, 100.25), (True, 101.5), (True, 0), (True, "bad"), (True, 102)]:
        event = build_usage_event(_kwargs(**params, stream=stream, completionStartTime=first))
        assert event is not None
        assert (event.duration_ms, event.first_byte_ms) == (1375, None)


def test_missing_or_invalid_timing_does_not_drop_usage() -> None:
    for start in [None, False, "bad", 120, float("nan"), float("inf")]:
        event = build_usage_event(_kwargs(startTime=start, endTime=101.5, stream=True))
        assert event is not None and event.duration_ms is None and event.first_byte_ms is None
    event = build_usage_event(_kwargs(startTime=101.5, endTime=101.5))
    assert event is not None and event.duration_ms == 0


def test_per_request_usage_for_successful_vector_and_rerank_calls() -> None:
    for kind in ("embedding", "aembedding", "rerank", "arerank"):
        event = build_usage_event(_kwargs(usage={}, call_type=kind))
        assert event is not None and event.succeeded
        assert sum(event.usage.model_dump().values()) == 0
        assert build_usage_event(_kwargs(usage={}, call_type=kind, status="failure")) is None
    assert build_usage_event(_kwargs(usage={}, call_type="acompletion")) is None


def test_full_response_cache_prices_input_once() -> None:
    from gw_domain.pricing import PriceRule, TokenPrices, Usage, compute_amount

    original = _kwargs()
    original["standard_logging_object"]["metadata"]["cache_hit"] = True
    fresh = build_usage_event(original)
    assert fresh and fresh.usage.output_tokens == 93
    cached = build_usage_event(_kwargs(cache_hit=True))
    assert cached and cached.response_cost == 0
    assert cached.usage.cache_read_tokens == 50
    rule = PriceRule(
        TokenPrices(input=10_000_000, output=20_000_000, cache_read=1_000_000), per_request=5
    )
    assert compute_amount(rule, Usage(**cached.usage.model_dump())) == 55


def test_semantic_cache_hit_uses_current_question_not_original_prompt() -> None:
    from gateway_ext.billing import BILLING_FIELD

    for hit in (True, False):
        data = _kwargs(cache_hit=hit)
        data["litellm_params"] = {"metadata": {BILLING_FIELD: {"semantic_tokens": 12}}}
        event = build_usage_event(data)
        assert event
        if hit:
            assert event.usage.cache_read_tokens == 12 and event.usage.output_tokens == 0
            assert event.usage_source == UsageSource.ESTIMATED and event.response_cost == 0
        else:
            assert event.usage.input_tokens == 30 and event.usage.output_tokens == 93
            assert event.usage_source == UsageSource.UPSTREAM
