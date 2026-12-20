"""演练专用的 OpenAI 兼容网关。传输层必须显式注入，默认演练只走内存。"""

import json
import re
import uuid
from datetime import datetime
from typing import Literal

import httpx

from portal_api.probes.banks import ProbeTrace, Question, Sample, Scope, questions

Scenario = Literal["normal", "degraded", "mixed", "quota", "mismatch", "slow"]


def simulator(scenario: Scenario) -> httpx.MockTransport:
    def reply(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        key = body["metadata"]["item"]
        prompt = body["messages"][0]["content"]
        index = int(key[1:])
        bad = scenario == "degraded"
        if scenario == "quota":
            return httpx.Response(429)
        if key[0] == "F":
            answer = "plain" if bad else json.dumps([index + 2, 2 * (index + 2)])
        elif key[0] == "S":
            answer = "A" if bad else "ABC"[index % 3]
        elif key[0] == "R":
            answer = "55" if (bad or scenario == "mixed") and index % 2 else "56"
        else:
            values = [int(v) for v in re.findall(r"[0-9]+", prompt)]
            a, b = values[:2]
            if "余数" in prompt:
                number = (a * b + values[2]) % values[3]
            elif "×" in prompt or "print(" in prompt:
                number = a * b - values[2]
            else:
                number = a + b
            answer = str(number + int(bad and index % 2 == 0))
        version = body["metadata"]["version"]
        if scenario == "mismatch":
            version = "unexpected-v2" if version != "unexpected-v2" else "unexpected-v3"
        return httpx.Response(
            200,
            json={
                "model": version,
                "choices": [{"message": {"content": answer}}],
                "usage": {"completion_tokens": 12},
                "first_ms": 1500 if scenario == "slow" else 70,
                "elapsed_ms": 6000 if scenario == "slow" else 300,
            },
        )

    return httpx.MockTransport(reply)


def collect(
    transport: httpx.BaseTransport,
    channel_id: uuid.UUID,
    model: str,
    version: str,
    at: datetime,
    scope: Scope,
    custom: list[Question] | None = None,
    dataset: str | None = None,
) -> ProbeTrace:
    month = at.strftime("%Y-%m")
    samples = []
    with httpx.Client(
        transport=transport, base_url="https://probe.invalid", trust_env=False
    ) as client:
        for item in custom or questions(month, scope):
            response = client.post(
                "/v1/chat/completions",
                json={
                    "model": model,
                    "temperature": 0,
                    "seed": 7,
                    "messages": [{"role": "user", "content": item.prompt}],
                    "metadata": {
                        "tag": "probe",
                        "channel": str(channel_id),
                        "item": item.key,
                        "version": version,
                    },
                },
            )
            if response.status_code != 200:
                samples.append(
                    Sample(
                        key=item.key,
                        http=response.status_code,
                        upstream=None,
                        feature=None,
                        elapsed_ms=1,
                        first_ms=None,
                        tokens=0,
                        cost_micros=0,
                    )
                )
                break
            data = response.json()
            answer = data["choices"][0]["message"]["content"].strip()
            feature: str | int | None
            if item.bank == "F":
                feature = (
                    "list"
                    if answer.startswith("[")
                    else "json"
                    if answer.startswith("{")
                    else "text"
                )
            elif item.bank == "S":
                feature = answer if answer in ("A", "B", "C") else "other"
            else:
                feature = int(answer) if re.fullmatch(r"-?[0-9]{1,9}", answer) else None
            samples.append(
                Sample.model_validate(
                    {
                        "key": item.key,
                        "http": 200,
                        "upstream": data["model"],
                        "feature": feature,
                        "elapsed_ms": data["elapsed_ms"],
                        "first_ms": data["first_ms"],
                        "tokens": data["usage"]["completion_tokens"],
                        "cost_micros": 0,
                    }
                )
            )
    return ProbeTrace(
        trace_id=uuid.uuid4(),
        channel_id=channel_id,
        model=model,
        version=version,
        dataset=dataset or f"banks-1/{month}",
        captured_at=at,
        samples=samples,
    )
