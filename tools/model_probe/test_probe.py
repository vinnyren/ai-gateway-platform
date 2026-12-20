"""全部使用合成参数。网关和外部平台均为 MockTransport，仅本机中继使用回环套接字。"""

import io
import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from . import __main__ as cli
from . import gateway
from .bridge import ENDPOINTS, Relay
from .cases import CASES, DEFAULT_MODELS, MODELS, Model, Observation, measure

ARK = DEFAULT_MODELS[1]
KEYS = {"QF": "fake-qianfan-local", "ARK": "fake-ark-local"}
USAGE = {"prompt_tokens": 24, "completion_tokens": 12, "total_tokens": 36}


def _answer(text: str) -> dict[str, Any]:
    return {
        "model": ARK.route,
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": USAGE,
    }


def _stream(done: bool) -> str:
    text = json.dumps(CASES[1].expected)
    frames = [
        {"choices": [{"delta": {"content": text[:8]}}]},
        {"choices": [{"delta": {"content": text[8:]}, "finish_reason": "stop"}]},
        {"choices": [], "usage": USAGE},
    ]
    return "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames) + (
        "data: [DONE]\n\n" if done else ""
    )


def test_default_never_reads_environment_or_contacts_gateway(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "os", SimpleNamespace())
    monkeypatch.setattr(cli, "gateway", lambda *args: pytest.fail("unexpected startup"))
    assert cli.main([]) == 0
    plan = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert len(plan) == 12
    assert all(r["mode"] == "dry_run" and not r["pass"] and r["reason"] == "not_run" for r in plan)
    assert cli.main(["--model", "ark-1214", "--case", "logic"]) == 0
    assert json.loads(capsys.readouterr().out)["requested"] == "deepseek-v4-1-flash-1214"
    assert not any("1017" in row["requested"] for row in plan)


@pytest.mark.parametrize("alias", ["ark-1017", "ark-1017-case", "ark-1017-dot"])
def test_retired_models_are_not_routable(alias: str) -> None:
    with pytest.raises(SystemExit) as error:
        cli.main(["--model", alias, "--live"])
    assert error.value.code == 2


@pytest.mark.parametrize(
    "env", [{}, {"CI": "true"}, {"ARK_KEY": KEYS["ARK"]}, {k + "_KEY": v for k, v in KEYS.items()}]
)
def test_no_credentials_or_ci_prevents_execution(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "os", SimpleNamespace(environ=dict(env)))
    monkeypatch.setattr(cli, "serve", lambda _: pytest.fail("unexpected startup"))
    assert cli.main(["--live"]) == 2
    logs = capsys.readouterr()
    assert logs.out == "" and KEYS["ARK"] not in logs.err


def test_invalid_argument_is_not_echoed(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as error:
        cli.main(["--model", KEYS["ARK"]])
    logs = capsys.readouterr()
    assert error.value.code == 2 and KEYS["ARK"] not in logs.out + logs.err


@pytest.mark.parametrize(
    ("observed", "reason"),
    [
        (ARK.requested, "ok"),
        ("deepseek-v4-1-flash-261214", "version_mismatch"),
        ("DeepSeek-V4.1-Flash-1214", "version_mismatch"),
        (None, "upstream_unknown"),
        ("unknown", "upstream_unknown"),
        ("ernie-" + KEYS["QF"], "upstream_unknown"),
    ],
)
def test_alias_never_proves_upstream_version(observed: str | None, reason: str) -> None:
    obs = Observation(ARK, CASES[0], status=200)
    obs.observe({"model": observed}, tuple(KEYS.values()))
    frame = _answer(json.dumps(CASES[0].expected))
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=frame))
    with httpx.Client(base_url="http://fake", transport=transport) as client:
        row = measure(client, obs)
    assert row["alias"] == ARK.alias and row["route"] == ARK.route
    assert row["reason"] == reason and row["pass"] == (reason == "ok")
    assert row["upstream"] == (None if reason == "upstream_unknown" else observed)
    assert KEYS["QF"] not in json.dumps(row)


@pytest.mark.parametrize(
    ("frame", "reason"),
    [
        (_answer('{"balance_fen":3975.0,"count":3}'), "answer_mismatch"),
        (_answer('{"balance_fen":3975,"count":0,"count":3}'), "invalid_response"),
        (_answer("raw error details"), "invalid_response"),
        (_answer(json.dumps(CASES[0].expected)) | {"usage": {}}, "invalid_usage"),
        ({"error": {"message": "raw error details"}}, "invalid_response"),
    ],
)
def test_invalid_json_and_usage_fail_without_echo(frame: dict[str, Any], reason: str) -> None:
    obs = Observation(ARK, CASES[0], status=200, upstream=ARK.requested)
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=frame))
    with httpx.Client(base_url="http://fake", transport=transport) as client:
        row = measure(client, obs)
    assert not row["pass"] and row["reason"] == reason
    assert "raw error details" not in json.dumps(row)


@pytest.mark.parametrize(
    ("upstream_done", "gateway_done"), [(False, True), (True, False), (True, True)]
)
def test_stream_requires_done_and_includes_usage(upstream_done: bool, gateway_done: bool) -> None:
    obs = Observation(ARK, CASES[1], status=200, upstream=ARK.requested, done=upstream_done)
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=_stream(gateway_done)))
    with httpx.Client(base_url="http://fake", transport=transport) as client:
        row = measure(client, obs)
    done = upstream_done and gateway_done
    assert row["pass"] == row["done"] == done
    assert row["reason"] == ("ok" if done else "incomplete_stream")
    assert row["first_ms"] is not None and row["usage"] == USAGE


def test_relay_only_accepts_the_current_fixed_request_once() -> None:
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(500))) as stub:
        relay = Relay(KEYS, stub)
        relay.current = Observation(ARK, CASES[0])
        path, token = "/ARK/chat/completions", "Bearer " + relay.tokens["ARK"]
        body = CASES[0].request(ARK.requested)
        assert relay.claim(path, "", body) is None
        assert relay.claim("/QF/chat/completions", token, body) is None
        assert relay.claim(path, token, body | {"messages": []}) is None
        assert relay.claim(path, token, body | {"model": "other"}) is None
        assert relay.claim(path, token, body) is relay.current
        assert relay.claim(path, token, body) is None


def test_local_relay_measures_before_gateway_rewrites_and_stops_after_429(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        name = json.loads(request.content)["model"]
        provider = next(m.provider for m in MODELS if m.requested == name)
        assert str(request.url) == ENDPOINTS[provider]
        assert request.headers["authorization"] == "Bearer " + KEYS[provider]
        calls.append(provider)
        if provider == "QF":
            return httpx.Response(429, text="private error details")
        frame = _answer(json.dumps(CASES[0].expected))
        return httpx.Response(200, json=frame | {"model": "deepseek-v4-1-flash-261214"})

    @contextmanager
    def local(
        models: Sequence[Model], port: int, tokens: Mapping[str, str], image: str
    ) -> Iterator[httpx.Client]:
        assert not set(KEYS.values()).intersection(tokens.values())

        def dispatch(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            m = next(m for m in models if m.route == body["model"])
            r = httpx.post(
                f"http://127.0.0.1:{port}/{m.provider}/chat/completions",
                headers={"Authorization": "Bearer " + tokens[m.provider]},
                json=body | {"model": m.requested},
                trust_env=False,
            )
            if r.status_code == 429:
                return httpx.Response(502, text="rewritten gateway error")
            return httpx.Response(200, json=r.json() | {"model": m.route})

        with httpx.Client(
            base_url="http://fake", transport=httpx.MockTransport(dispatch)
        ) as client:
            yield client

    env = {k + "_KEY": v for k, v in KEYS.items()}
    env["PROBE_OPENCODE"] = str(Path(__file__).resolve())
    monkeypatch.setattr(cli.opencode, "run", lambda _, client, obs: measure(client, obs))
    monkeypatch.setattr(cli, "os", SimpleNamespace(environ=env))
    monkeypatch.setattr(cli, "gateway", local)
    fake = httpx.Client(transport=httpx.MockTransport(upstream), trust_env=False)
    monkeypatch.setattr(cli, "httpx", SimpleNamespace(Client=lambda **kwargs: fake))
    args = [
        "--live",
        "--case",
        "json",
        "--model",
        "ernie-preview",
        "--model",
        ARK.alias,
        "--model",
        "ernie-light",
    ]
    assert cli.main(args) == 1
    logs = capsys.readouterr()
    rows = [json.loads(s) for s in logs.out.splitlines()]
    assert calls == ["QF", "ARK"]
    assert [r["reason"] for r in rows] == ["rate_limited", "version_mismatch", "not_run"]
    assert all(not r["pass"] for r in rows)
    assert rows[0]["http"] == 502 and rows[0]["upstream_http"] == 429
    assert rows[1]["upstream"].endswith("261214")
    assert set(env) == {"PROBE_OPENCODE"} and all(
        v not in logs.out + logs.err for v in (*KEYS.values(), "error details")
    )


def test_gateway_configuration_and_subprocess_are_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    stdin = io.BytesIO()
    process = MagicMock(stdin=stdin)
    process.poll.return_value = None
    start, stop = MagicMock(return_value=process), MagicMock()
    monkeypatch.setattr(
        gateway, "subprocess", SimpleNamespace(Popen=start, run=stop, PIPE=-1, DEVNULL=-3)
    )
    monkeypatch.setattr(gateway, "shutil", SimpleNamespace(which=lambda _: "/bin/docker"))
    monkeypatch.setattr(Path, "is_socket", lambda _: True)
    transport = httpx.MockTransport(lambda _: httpx.Response(200))
    client = httpx.Client(base_url="http://fake", transport=transport)
    monkeypatch.setattr(gateway, "httpx", SimpleNamespace(Client=lambda **kwargs: client))
    with gateway.gateway(MODELS, 57615, {"QF": "temporary", "ARK": "ephemeral"}, cli._image()):
        pass
    cmd = start.call_args.args[0]
    assert "--pull=never" in cmd and "--log-driver=none" in cmd
    assert "127.0.0.1:57613:4000" in cmd and cmd[2].startswith("unix://")
    assert set(start.call_args.kwargs["env"]) == set(stop.call_args.kwargs["env"]) == {"PATH"}
    assert "temporary" not in str(cmd)
    for item in gateway.configuration(MODELS, 57615)["model_list"]:
        assert item["model_name"].startswith("exp/")
        assert item["model_info"]["mode"] == "chat"
        assert item["model_info"]["gw_model_kind"] == (
            "small_chat" if item["model_name"] == "exp/ernie-light" else "large_chat"
        )
        assert item["model_info"]["access_groups"] == ["internal-experiment"]
        assert item["litellm_params"]["api_base"].startswith("http://host.docker.internal:57615/")
        assert item["litellm_params"]["api_key"] in ("os.environ/QF_RELAY", "os.environ/ARK_RELAY")
    stop.assert_called_once()


def test_opencode_accepts_only_one_matching_user_case() -> None:
    obs = Observation(ARK, CASES[0])
    message = {"role": "user", "content": [{"type": "text", "text": obs.case.prompt}]}
    body = {"model": ARK.route, "messages": [message]}
    assert cli.opencode.selected(body, obs)
    assert not cli.opencode.selected(body | {"model": "other"}, obs)
    assert not cli.opencode.selected(body | {"messages": [message, message]}, obs)
    assert not cli.opencode.selected(
        body | {"messages": [{"role": "user", "content": "other"}]}, obs
    )


@pytest.mark.parametrize("detail", [None, {**USAGE, "total_tokens": 37}])
def test_no_pass_if_gateway_usage_missing_on_supplier_side(detail: dict[str, int] | None) -> None:
    obs = Observation(ARK, CASES[0])
    obs.started_ns = 1
    obs.ended_ns = 2
    obs.status = 200
    obs.upstream = ARK.requested
    obs.upstream_usage = detail
    data = _answer(json.dumps(CASES[0].expected))
    with httpx.Client(
        base_url="http://fake",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=data)),
    ) as client:
        row = measure(client, obs)
    assert not row["pass"] and row["reason"] == "invalid_usage"
