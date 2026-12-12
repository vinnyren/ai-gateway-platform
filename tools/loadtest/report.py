"""把 suite.py 输出的 JSON Lines 整理成 Markdown 表格，供压测报告引用。

python tools/loadtest/report.py loadtest-results.jsonl
"""

import json
import sys
from typing import Any


def _dist(d: dict[str, Any] | None) -> str:
    return f"{d['p50']:.0f} / {d['p99']:.0f}" if d else "—"


def _drained(r: dict[str, Any]) -> str:
    if "drained_after_s" not in r:
        return "—"
    return "超时未清零" if r["drained_after_s"] is None else str(r["drained_after_s"])


def render(rows: list[dict[str, Any]]) -> str:
    out = []
    scenarios = [r for r in rows if r.get("kind") == "scenario"]
    if scenarios:
        out += [
            "| 场景 | 负载 | 流式 | 成功 QPS | 错误率 "
            "| 时延 p50 / p99 (ms) | 首字 p50 / p99 (ms) | 状态码 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for r in scenarios:
            statuses = ", ".join(f"{k}:{v}" for k, v in r["statuses"].items())
            out.append(
                f"| {r['label']} | {r['mode']} | {'是' if r['stream'] else '否'} | {r['qps']} "
                f"| {r['error_rate']:.2%} | {_dist(r['latency_ms'])} | {_dist(r.get('ttft_ms'))} "
                f"| {statuses} |"
            )
    for r in rows:
        if r.get("kind") == "ratelimit":
            verdict = "通过" if r["passed"] else "**未通过**"
            out.append(
                f"\n多副本限流：{verdict}（{r['keys']} 个令牌，RPM 上限 {r['rpm_limit']}，"
                f"每令牌成功 {r['ok_min']}–{r['ok_max']}，异常状态 {r['unexpected_statuses']}）"
            )
    backlog = [r for r in rows if r.get("kind") == "backlog"]
    if backlog:
        out += [
            "",
            "| 事件流 | 消费组 | 压测结束时积压 | 现积压 | 清零耗时 (s) |",
            "|---|---|---|---|---|",
        ]
        for r in backlog:
            out.append(
                f"| {r['stream']} | {r.get('group') or '（无消费者）'} "
                f"| {r.get('lag_at_end_of_load', r.get('length'))} | {r.get('lag_now', '—')} "
                f"| {_drained(r)} |"
            )
    return "\n".join(out)


def main() -> None:
    with open(sys.argv[1], encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    print(render(rows))


if __name__ == "__main__":
    main()
