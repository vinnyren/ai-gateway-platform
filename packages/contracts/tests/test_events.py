from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from gw_contracts.events import PrincipalKind, UsageEvent, UsageTokens


def _event(**overrides: object) -> UsageEvent:
    data: dict[str, object] = {
        "call_id": "c-1",
        "principal_kind": PrincipalKind.CUSTOMER_ORG,
        "principal_id": "org-1",
        "token_id": "tok-1",
        "model": "deepseek-chat",
        "channel_id": "ch-1",
        "usage": UsageTokens(input_tokens=10, output_tokens=5),
        "succeeded": True,
        "occurred_at": datetime(2026, 12, 13, tzinfo=UTC),
    }
    data.update(overrides)
    return UsageEvent.model_validate(data)


def test_round_trips_through_json() -> None:
    event = _event()
    assert UsageEvent.model_validate_json(event.model_dump_json()) == event


def test_rejects_empty_call_id() -> None:
    with pytest.raises(ValidationError):
        _event(call_id="")


def test_rejects_negative_tokens() -> None:
    with pytest.raises(ValidationError):
        UsageTokens(input_tokens=-1)
