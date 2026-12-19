"""从标准输入接收 kubectl get hpa NAME -o json 的结果，原子替换脱离集群的只读投影。"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile


def main() -> None:
    out = Path(sys.argv[1])
    src = json.load(sys.stdin)
    if src["kind"] != "HorizontalPodAutoscaler" or src["apiVersion"] != "autoscaling/v2":
        raise ValueError("requires a single autoscaling/v2 HPA")
    data = {k: src[k] for k in ("kind", "apiVersion", "spec", "status")}
    data["observed_at"] = datetime.now(UTC).isoformat()
    data["metadata"] = {"name": src["metadata"]["name"]}
    with NamedTemporaryFile(mode="w", dir=out.parent, delete=False) as file:
        json.dump(data, file)
    Path(file.name).replace(out)


if __name__ == "__main__":
    main()
