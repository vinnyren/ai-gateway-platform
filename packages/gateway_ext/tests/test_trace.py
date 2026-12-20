"""真实 LiteLLM Router，拦截 HTTP 传输。入口和终态走生产 CustomLogger 回调。"""

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import litellm
import pytest
from litellm.exceptions import ServiceUnavailableError
from litellm.proxy._types import ProxyException
from litellm.router import Router

from gateway_ext.hooks import GatewayHooks
from gw_contracts.request_trace import RequestTrace

AUTH = SimpleNamespace(metadata={"token_id": "token", "department_id": "dept", "kind": "internal"})


def _deployment(alias: str) -> dict[str, Any]:
    return {
        "model_name": alias,
        "litellm_params": {
            "model": "openai/gpt-4o-mini",
            "api_key": "secret-value",
            "api_base": f"https://{alias}.invalid/v1",
            "max_retries": 0,
            "timeout": 1,
        },
        "model_info": {"id": alias + "-channel"},
    }


@pytest.mark.parametrize("recover", [False, True])
async def test_router_retries_failure_without_usage_then_fallback(
    monkeypatch: pytest.MonkeyPatch, recover: bool
) -> None:
    events: list[RequestTrace] = []
    calls = []
    usage = AsyncMock()
    hooks = GatewayHooks(
        publisher=usage, content_publisher=AsyncMock(), trace_publisher=events.append
    )

    async def send(_: Any, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "primary.invalid" or not recover:
            return httpx.Response(503, request=request, json={"error": {"message": "secret-value"}})
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "chatcmpl-123",
                "object": "chat.completion",
                "model": "gpt-4o-mini",
                "created": 12345,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "private-output"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    # Router 会向全局回调集合追加监听器。隔离同一进程内其他用例的异步发布器。
    for attr in (
        "success_callback",
        "failure_callback",
        "_async_success_callback",
        "_async_failure_callback",
    ):
        monkeypatch.setattr(litellm, attr, [])
    monkeypatch.setattr(litellm, "callbacks", [hooks])
    monkeypatch.setenv("DISABLE_AIOHTTP_TRANSPORT", "true")
    router = Router(
        model_list=[_deployment("primary"), _deployment("backup")],
        num_retries=1,
        fallbacks=[{"primary": ["backup"]}],
        disable_cooldowns=True,
    )
    hooks.proxy = SimpleNamespace(llm_router=router)
    request: dict[str, Any] = {
        "model": "primary",
        "messages": [{"role": "user", "content": "private-input"}],
        "litellm_call_id": "shared",
        "metadata": {"gw_request_id": "forged", "user_api_key_auth_metadata": AUTH.metadata},
    }
    await hooks.async_pre_call_hook(AUTH, None, request, "acompletion")
    if recover:
        response = await asyncio.create_task(router.acompletion(**request))
        await hooks.async_post_call_success_hook(request, AUTH, response)
    else:
        with pytest.raises(ServiceUnavailableError) as error:
            await asyncio.create_task(router.acompletion(**request))
        await hooks.async_post_call_failure_hook(request, error.value, AUTH)
    *attempts, final = events
    assert calls == ["primary.invalid"] * 2 + ["backup.invalid"] * (1 if recover else 2)
    assert [e.channel_id for e in attempts] == [
        host.replace(".invalid", "-channel") for host in calls
    ]
    assert [e.stage for e in attempts] == ["upstream", "retry", "fallback"] + (
        [] if recover else ["retry"]
    )
    assert [e.sequence for e in attempts] == list(range(1, len(calls) + 1))
    assert all(e.kind == "attempt" and e.attempt_id for e in attempts)
    assert len({e.attempt_id for e in attempts}) == len(calls)
    assert {e.error_code for e in attempts[:-1]} == {"http_503"}
    assert attempts[-1].succeeded is recover
    assert final.kind == "request" and final.sequence == len(calls)
    assert final.succeeded is recover and final.target_model == "backup"
    assert final.channel_id == "backup-channel" and final.model == "primary"
    assert final.upstream_version == "openai/gpt-4o-mini"
    assert {e.request_id for e in events} == {final.request_id}
    assert {e.call_id for e in events} == {"shared"}
    assert all(e.duration_ms is not None for e in events)
    assert all(s not in str(events) for s in ("secret-value", "private-", "forged", ".invalid"))
    usage.publish.assert_not_awaited()


async def test_rejection_is_one_request_and_no_attempt_or_charge() -> None:
    events: list[RequestTrace] = []
    usage = AsyncMock()
    hooks = GatewayHooks(
        publisher=usage, content_publisher=AsyncMock(), trace_publisher=events.append
    )
    auth = SimpleNamespace(metadata=AUTH.metadata | {"allowed_cidrs": ["192.0.2.1/32"]})
    data = {"model": "chat", "litellm_call_id": "shared", "metadata": {"gw_billing": "forged"}}
    with pytest.raises(ProxyException) as blocked:
        await hooks.async_pre_call_hook(auth, None, data, "acompletion")
    await hooks.async_post_call_failure_hook(data, blocked.value, auth)
    await hooks.async_log_failure_event(
        {
            "litellm_call_id": "shared",
            "standard_logging_object": {"metadata": {"user_api_key_auth_metadata": auth.metadata}},
        },
        None,
        None,
        None,
    )
    [event] = events
    assert (event.kind, event.sequence, event.channel_id) == ("request", 0, "")
    assert (event.stage, event.error_code, event.succeeded) == (
        "source_ip",
        "ip_not_allowed",
        False,
    )
    assert not event.hold_id
    usage.publish.assert_not_awaited()


@pytest.mark.parametrize("error", ["", "timeout", "client_disconnected", "content_filter"])
async def test_stream_records_real_outcome_once(error: str) -> None:
    events: list[RequestTrace] = []
    hooks = GatewayHooks(trace_publisher=events.append)
    data = {"model": "m", "stream": True}
    await hooks.async_pre_call_hook(AUTH, None, data, "acompletion")
    await hooks.async_pre_call_deployment_hook({"model_info": {"id": "chan"}}, "acompletion")

    async def stream() -> AsyncIterator[Any]:
        yield SimpleNamespace(choices=[])
        if error == "timeout":
            raise TimeoutError("sensitive")
        if error == "content_filter":
            yield SimpleNamespace(choices=[SimpleNamespace(finish_reason="content_filter")])

    chunks = hooks.async_post_call_streaming_iterator_hook(AUTH, stream(), data)
    await anext(chunks)
    assert not events
    if error == "client_disconnected":
        await chunks.aclose()
    elif error == "timeout":
        with pytest.raises(TimeoutError):
            await anext(chunks)
        await hooks.async_post_call_failure_hook(data, TimeoutError(), AUTH)
    else:
        async for _ in chunks:
            pass
    attempt, final = events
    assert attempt.stream and final.stream
    assert attempt.channel_id == final.channel_id == "chan"
    assert attempt.first_byte_ms is not None and final.first_byte_ms is not None
    assert attempt.error_code == final.error_code == error
    assert final.succeeded is (not error)
    assert final.stage == (
        "output" if error == "content_filter" else "stream" if error else "complete"
    )


async def test_concurrent_requests_with_same_call_id_keep_independent_owners() -> None:
    events: list[RequestTrace] = []
    hooks = GatewayHooks(trace_publisher=events.append)

    async def run(name: str) -> None:
        auth = SimpleNamespace(metadata=AUTH.metadata | {"department_id": name})
        data = {"model": "chat", "litellm_call_id": "same"}
        await hooks.async_pre_call_hook(auth, None, data, "acompletion")
        await asyncio.sleep(0)
        await hooks.async_pre_call_deployment_hook({"model_info": {"id": name}}, None)
        await hooks.async_post_call_success_deployment_hook({}, None, None)
        await hooks.async_post_call_success_hook(data, auth, None)

    await asyncio.gather(run("one"), run("two"))
    assert len(events) == 4 and len({e.request_id for e in events}) == 2
    assert [(e.principal_id, e.channel_id) for e in events if e.kind == "request"] == [
        ("one", "one"),
        ("two", "two"),
    ]


@pytest.mark.parametrize("stream", [True, False])
async def test_cache_hit_has_no_deployment_attempt(stream: bool) -> None:
    events: list[RequestTrace] = []
    hooks = GatewayHooks(trace_publisher=events.append)
    data = {"model": "sample", "stream": stream}
    await hooks.async_pre_call_hook(AUTH, None, data, "acompletion")
    await hooks.async_pre_call_deployment_hook({"model_info": {"id": "chan"}}, None)

    async def cached() -> AsyncIterator[Any]:
        yield SimpleNamespace(choices=[])

    if stream:
        data["litellm_logging_obj"] = SimpleNamespace(caching_details={"cache_hit": True})
        async for _ in hooks.async_post_call_streaming_iterator_hook(AUTH, cached(), data):
            pass
    else:
        response = SimpleNamespace(_hidden_params={"cache_hit": True})
        await hooks.async_post_call_success_hook(data, AUTH, response)
    [event] = events
    assert event.kind == "request" and event.succeeded and event.sequence == 0
    assert not event.channel_id


async def test_observation_failure_preserves_gateway_response() -> None:
    def fail(_: RequestTrace) -> None:
        raise RuntimeError("publisher offline")

    hooks = GatewayHooks(trace_publisher=fail)
    data = {"model": "chat"}
    await hooks.async_pre_call_hook(AUTH, None, data, "acompletion")
    await hooks.async_pre_call_deployment_hook({"model_info": {"id": "chan"}}, None)
    response = SimpleNamespace(choices=[])
    await hooks.async_post_call_success_deployment_hook(data, response, None)
    assert await hooks.async_post_call_success_hook(data, AUTH, response) is response


async def test_authenticated_early_rejection_excludes_anonymous_probes() -> None:
    events: list[RequestTrace] = []
    hooks = GatewayHooks(trace_publisher=events.append)
    data = {"model": "sample"}
    error = ProxyException(message="private", type="rate_limit_exceeded", param=None, code=429)
    await hooks.async_post_call_failure_hook(data, error, None)
    await hooks.async_post_call_failure_hook(data, error, AUTH)
    [event] = events
    assert (event.kind, event.stage, event.error_code) == (
        "request",
        "admission",
        "rate_limit_exceeded",
    )
    assert not event.channel_id and event.duration_ms is None


@pytest.mark.parametrize(("child", "attempt_count"), [("same", 1), ("different", 2)])
async def test_messages_conversion_counts_only_physical_attempts(
    child: str, attempt_count: int
) -> None:
    events: list[RequestTrace] = []
    hooks = GatewayHooks(trace_publisher=events.append)
    data = {"model": "chat", "litellm_call_id": "client-call"}
    await hooks.async_pre_call_hook(AUTH, None, data, "anthropic_messages")
    await hooks.async_pre_call_deployment_hook(
        {"model_info": {"id": "same"}}, SimpleNamespace(value="anthropic_messages")
    )
    await hooks.async_pre_call_deployment_hook({"model_info": {"id": child}}, "acompletion")
    await hooks.async_post_call_success_deployment_hook({}, None, "acompletion")
    await hooks.async_post_call_success_deployment_hook({}, None, "anthropic_messages")
    await hooks.async_post_call_success_hook(data, AUTH, None)
    assert sum(e.kind == "request" for e in events) == 1
    assert sum(e.kind == "attempt" for e in events) == attempt_count
    if child == "same":
        assert all(e.succeeded for e in events)


async def test_same_channel_after_failed_messages_deployment_still_counts_retry() -> None:
    events: list[RequestTrace] = []
    hooks = GatewayHooks(trace_publisher=events.append)
    data = {"model": "chat"}
    info = {"model_info": {"id": "one"}}
    await hooks.async_pre_call_hook(AUTH, None, data, "anthropic_messages")
    await hooks.async_pre_call_deployment_hook(info, "anthropic_messages")
    await hooks.async_post_call_failure_deployment_hook({}, TimeoutError(), "anthropic_messages")
    await hooks.async_pre_call_deployment_hook(info, "acompletion")
    await hooks.async_post_call_success_deployment_hook({}, None, "acompletion")
    await hooks.async_post_call_success_hook(data, AUTH, None)
    assert [e.succeeded for e in events if e.kind == "attempt"] == [False, True]
