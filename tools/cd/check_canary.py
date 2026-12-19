"""根据 Prometheus 分结果预扣增量判断灰度是否满足全量条件。"""

import json
import math
import sys
from typing import Any


def check(response: dict[str, Any], maximum: float, minimum: int) -> float:
    if not 0 <= maximum <= 1 or minimum < 1:
        raise ValueError("灰度阈值无效")
    if response.get("status") != "success" or response.get("warnings"):
        raise ValueError("Prometheus 查询失败或数据不完整")
    counts: dict[str, float] = {}
    for row in response["data"]["result"]:
        label = row["metric"]["result"]
        value = float(row["value"][1])
        if not label or label in counts or not math.isfinite(value) or value < 0:
            raise ValueError("灰度指标无效")
        counts[label] = value
    total = sum(counts.values())
    if not math.isfinite(total) or total < minimum:
        raise ValueError(f"灰度预扣样本不足（需要至少 {minimum} 次），请检查流量与采集")
    ratio = counts.get("billing_unavailable", 0) / total
    if ratio > maximum:
        raise ValueError(f"灰度系统性拒绝比例 {ratio:.2%} 超过上限 {maximum:.2%}")
    return ratio


if __name__ == "__main__":
    try:
        result = check(json.load(sys.stdin), float(sys.argv[1]), int(sys.argv[2]))
    except (ValueError, KeyError, TypeError, IndexError) as error:
        sys.exit(f"灰度验证未通过。{error}")
    print(f"灰度系统性拒绝比例为 {result:.2%}")
