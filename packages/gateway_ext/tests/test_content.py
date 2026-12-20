"""内容记录构建。输入形状取自 LiteLLM 1.113.3 实测的 StandardLoggingPayload。"""

from typing import Any

from gateway_ext.content import build_content_record
from gw_contracts.events import PrincipalKind

INTERNAL_KEY = {
    "kind": "internal",
    "token_id": "tok-1",
    "department_id": "dep-1",
    "employee_id": "emp-1",
    "project_id": "prj-1",
}


def _kwargs(key_meta: dict[str, Any] | None = None, **slo: Any) -> dict[str, Any]:
    payload = {
        "id": "chatcmpl-1",
        "model_group": "fake-chat",
        "status": "success",
        "endTime": 1797105245.472778,
        "messages": [{"role": "user", "content": "你好"}],
        "response": {"choices": [{"message": {"role": "assistant", "content": "pong"}}]},
        "error_str": None,
        "metadata": {"user_api_key_auth_metadata": INTERNAL_KEY if key_meta is None else key_meta},
    } | slo
    return {"litellm_call_id": "call-1", "standard_logging_object": payload}


def test_department_record() -> None:
    record = build_content_record(_kwargs())
    assert record is not None
    assert (record.principal_kind, record.principal_id) == (PrincipalKind.DEPARTMENT, "dep-1")
    assert (record.token_id, record.employee_id, record.project_id) == ("tok-1", "emp-1", "prj-1")
    assert record.request == [{"role": "user", "content": "你好"}]
    assert record.response["choices"][0]["message"]["content"] == "pong"
    assert record.succeeded and record.oversize_bytes is None
    assert record.occurred_at.isoformat() == "2026-12-12T19:54:05.472778+00:00"


def test_failed_call_keeps_request_and_error() -> None:
    record = build_content_record(
        _kwargs(status="failure", response={}, error_str="400: invalid model")
    )
    assert record is not None and not record.succeeded
    assert record.response is None and record.error == "400: invalid model"
    assert record.request is not None


def test_oversize_record_drops_body() -> None:
    record = build_content_record(_kwargs(), max_bytes=100)
    assert record is not None
    assert record.request is None and record.response is None
    assert record.oversize_bytes is not None and record.oversize_bytes > 100


def test_skipped_for_keys_not_issued_by_portal() -> None:
    assert build_content_record(_kwargs(key_meta={})) is None
    assert build_content_record({"litellm_call_id": "x"}) is None


def test_customer_record() -> None:
    record = build_content_record(
        _kwargs(key_meta={"kind": "customer", "token_id": "t", "gw_customer_org_id": "org-1"})
    )
    assert record is not None and record.principal_kind == PrincipalKind.CUSTOMER_ORG


def test_authenticated_sampling_ignores_client_override(monkeypatch: Any) -> None:
    from types import SimpleNamespace

    from gateway_ext.content import mark_retention, opted_out

    for index in [0, 24, 25, 99]:
        monkeypatch.setattr("gateway_ext.content.secrets.randbelow", lambda _, i=index: i)
        for percent in [0, 25, 100, 150, False]:
            key = SimpleNamespace(
                metadata=INTERNAL_KEY,
                team_metadata={"retain_content": True, "content_sample_percent": percent},
            )
            data: dict[str, Any] = {
                "metadata": {"content_sample_percent": 100, "gw_content_opt_out": "bad"}
            }
            mark_retention(key, data)
            assert opted_out({"litellm_params": data}) is (
                not (percent in [25, 100] and index < percent)
            )


def test_org_sampling_is_bound_and_expires(monkeypatch: Any) -> None:
    from types import SimpleNamespace

    from gateway_ext.content import OPT_OUT_FIELD, mark_retention

    monkeypatch.setattr("gateway_ext.content.secrets.randbelow", lambda _: 85)
    key = {"kind": "customer", "token_id": "t", "gw_customer_org_id": "org-A"}
    team = key | {"gw_sample_percent": 20, "gw_sample_until": "2090-01-01T00:00:00+00:00"}
    data: dict[str, Any] = {"metadata": {OPT_OUT_FIELD: "forged"}}
    auth = SimpleNamespace(metadata=key, team_metadata=team)
    mark_retention(auth, data)
    payload = _kwargs(key) | {"litellm_params": data}
    assert build_content_record(payload) is None
    assert build_content_record(
        _kwargs(key | {"gw_customer_org_id": "org-B"}) | {"litellm_params": data}
    )
    for patch in (
        {"gw_sample_until": "2020-01-01T00:00:00+00:00"},
        {"gw_sample_percent": 0},
        {"gw_customer_org_id": "org-B"},
    ):
        auth.team_metadata = team | patch
        mark_retention(auth, data)
        assert build_content_record(payload)
