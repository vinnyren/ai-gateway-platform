"""python -m tools.model_probe 默认只展示计划，--live 才允许启动本地网关并向上游发题。"""

import argparse
import json
import os
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, Never

import httpx

from . import opencode
from .bridge import ENDPOINTS, Relay, serve
from .cases import CASES, DEFAULT_MODELS, MODELS, Case, Model, Observation, measure, result
from .gateway import ROOT, gateway


def _image() -> str:
    # 与部署所用的 LiteLLM 基础镜像保持同一 digest，无本地缓存时不拉取。
    for line in (ROOT / "deploy/litellm/Dockerfile").read_text().splitlines():
        if line.startswith("FROM ghcr.io/berriai/litellm@sha256:"):
            return line.split()[1]
    raise RuntimeError("missing image")


def _live(models: Sequence[Model], cases: Sequence[Case]) -> Iterator[dict[str, Any]]:
    if os.environ.get("CI"):
        raise RuntimeError("local only")
    keys = {provider: os.environ.pop(provider + "_KEY", "") for provider in ENDPOINTS}
    if any(
        not key or not key.isascii() or not key.isprintable() or " " in key for key in keys.values()
    ):
        raise RuntimeError("missing credential")
    with httpx.Client(timeout=75, trust_env=False, follow_redirects=False) as upstream:
        relay = Relay(keys, upstream)
        with serve(relay) as port, gateway(models, port, relay.tokens, _image()) as client:
            limited: set[str] = set()
            for case in cases:
                for model in models:
                    obs = Observation(model, case)
                    if model.provider in limited:
                        # 同平台出现限流即停止，剩余案例明确标记未发出。
                        yield result(obs, live=True)
                        continue
                    relay.current = obs
                    try:
                        binary = os.environ.get("PROBE_OPENCODE")
                        row = (
                            opencode.run(Path(binary), client, obs)
                            if binary
                            else measure(client, obs)
                        )
                    finally:
                        relay.current = None
                    if row["reason"] == "rate_limited":
                        limited.add(model.provider)
                    yield row


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        # argparse 默认回显非法参数，用户误传凭证时也不能将参数写入日志。
        self.exit(2, "参数无效。请使用 --help 查看允许的型号和场景。\n")


def main(args: Sequence[str] | None = None) -> int:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live", action="store_true", help="本机实测，可能产生上游费用")
    parser.add_argument("--model", action="append", choices=[m.alias for m in MODELS])
    parser.add_argument("--case", action="append", choices=[c.name for c in CASES])
    options = parser.parse_args(args)
    models = [m for m in MODELS if m.alias in options.model] if options.model else DEFAULT_MODELS
    cases = [c for c in CASES if not options.case or c.name in options.case]
    if not options.live:
        for case in cases:
            for model in models:
                print(json.dumps(result(Observation(model, case), live=False)))
        return 0
    failures = 0
    try:
        for row in _live(models, cases):
            print(json.dumps(row), flush=True)
            failures += not row["pass"]
    except (Exception, KeyboardInterrupt):
        # 不回显异常对象、原始响应或鉴权参数。
        print("实测未完成。请核对本机模式、凭证、Docker 和测试网络。", file=sys.stderr)
        return 2
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(main())
