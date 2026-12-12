import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from loadgen import Config, Sample, percentile, run, summarize

HERE = Path(__file__).parent


def test_percentile_nearest_rank() -> None:
    values = [float(v) for v in range(1, 101)]
    assert percentile(values, 0.50) == 50
    assert percentile(values, 0.99) == 99
    assert percentile(values, 1.0) == 100
    assert percentile([7.0], 0.99) == 7
    assert percentile([], 0.5) == 0


def test_summarize_excludes_warmup_and_counts_errors() -> None:
    samples = [
        Sample(0.5, 999.0, "200"),  # 预热期内，不计
        Sample(1.0, 10.0, "200", ttft_ms=3.0),
        Sample(1.5, 20.0, "200", ttft_ms=4.0),
        Sample(2.0, 5.0, "429"),
        Sample(2.5, 0.0, "client_overload"),
        Sample(3.5, 30.0, "200"),  # 窗口之后，不计
    ]
    out = summarize(samples, warmup=1.0, duration=2.0)
    assert out["requests"] == 4
    assert out["ok"] == 2
    assert out["qps"] == 1.0
    assert out["error_rate"] == 0.5
    assert out["statuses"] == {"200": 2, "429": 1, "client_overload": 1}
    assert out["latency_ms"]["p50"] == 10.0
    assert out["latency_ms"]["max"] == 20.0
    assert out["ttft_ms"]["p99"] == 4.0


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def fake_upstream() -> Iterator[str]:
    port = _free_port()
    env = {**os.environ, "FAKE_LATENCY_MS": "5", "FAKE_TTFT_MS": "5", "FAKE_CHUNKS": "3"}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "fake_upstream:app",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=HERE,
        env=env,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    proc.terminate()
    proc.wait(timeout=10)


@pytest.mark.parametrize("stream", [False, True])
def test_against_fake_upstream(fake_upstream: str, stream: bool) -> None:
    """负载生成器与假上游联调：闭环与开环都能跑通，流式能测到首字时延。"""

    def cfg(concurrency: int, rate: float) -> Config:
        return Config(
            url=fake_upstream,
            keys=["k"],
            model="m",
            stream=stream,
            concurrency=concurrency,
            rate=rate,
            duration=1.0,
            warmup=0.2,
            max_inflight=50,
            timeout=10,
            prompt_chars=20,
            max_tokens=8,
        )

    closed = summarize(run(cfg(5, 0), procs=1), 0.2, 1.0)
    assert closed["ok"] > 10 and closed["error_rate"] == 0
    opened = summarize(run(cfg(0, 40), procs=1), 0.2, 1.0)
    assert 15 < opened["ok"] < 80 and opened["error_rate"] == 0
    if stream:
        assert closed["ttft_ms"]["p50"] > 0
