import json
from pathlib import Path
from typing import Any

import pytest

from portal_api.probes import receipts
from portal_api.supplier import capacity

REPORT = Path(__file__).resolve().parents[3] / "docs/verification/model-1214-live.jsonl"


def test_paid_test_credits_are_not_invoices() -> None:
    entries = receipts.load(str(REPORT), 1000000, 3000000)
    assert len(entries) == len({x.trace_id for x in entries}) == 12
    assert all(
        r.amount_micros == r.usage.prompt_tokens + 3 * r.usage.completion_tokens for r in entries
    )
    assert sum(x.usage.total_tokens for x in entries) == 3106
    assert {r.upstream for r in entries if "deepseek" in r.upstream} == {"deepseek-v4-1-flash-1214"}


@pytest.mark.parametrize(
    "change",
    [
        {"upstream": "incorrect"},
        {"route": "other"},
        {"done": False},
        {"first_ms": None},
        {"upstream_usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}},
        {"pass": False},
        {"mode": "dry_run"},
        {"client": "unverified"},
        {"upstream_ns": [1, 2]},
    ],
)
def test_invalid_receipt(tmp_path: Path, change: dict[str, Any]) -> None:
    data = next(
        r for r in map(json.loads, REPORT.read_text().splitlines()) if r["case"] == "stream"
    )
    path = tmp_path / "report"
    path.write_text(json.dumps(data | change))
    with pytest.raises(ValueError):
        receipts.load(str(path), 1, 2)


def test_new_receipt_model_without_catalog_fixture(tmp_path: Path) -> None:
    item = json.loads(REPORT.read_text().splitlines()[0])
    item.update(
        alias="preview",
        provider="OTHER",
        route="exp/preview",
        requested="new-chat.x",
        upstream="new-chat.x",
    )
    file = tmp_path / "offline"
    file.write_text(json.dumps(item))
    assert receipts.load(str(file), 1, 2)[0].upstream == "new-chat.x"
    file.write_text(json.dumps(dict(item, requested="mismatch")))
    with pytest.raises(ValueError):
        receipts.load(str(file), 1, 2)


def test_serving_capacity_excludes_other_models_and_checks_double_counting() -> None:
    raw = (
        'vllm:num_requests_running{model_name="chat",engine="0"} 3.0\n'
        'vllm:num_requests_running{model_name="chat",engine="1"} 4.0\n'
        'vllm:num_requests_running{model_name="code"} 21\n'
        'vllm:num_requests_waiting{model_name="chat"} 2.0\n'
    )
    value = capacity(raw, "chat")
    assert (value.queued, value.concurrent) == (2, 7)
    assert capacity("sglang:num_running_reqs 12.0\n", "chat").queued is None
    with pytest.raises(ValueError):
        capacity(raw + raw, "chat")
    with pytest.raises(ValueError):
        capacity(raw, "other")
