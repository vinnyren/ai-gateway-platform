"""基于下载的当月题集，离线生成待填写的授权证据。空模板无法通过导入。"""

import argparse
import json
import uuid
from pathlib import Path
from typing import Any

from portal_api.probes.banks import SCORER, Question, Scope, dataset_name, questions


def templates(
    dataset: dict[str, Any], direct: uuid.UUID, control: uuid.UUID, control_version: str
) -> dict[str, Any]:
    target = uuid.UUID(dataset["channel_id"])
    if len({target, direct, control}) != 3 or control_version == dataset["version"]:
        raise ValueError("须指定不同的基准、对照和被测渠道，对照版本必须不同")
    month = dataset["dataset"].removeprefix("banks-1/")
    month = month.split(".r")[0]
    items = [
        Question(item["key"], q.bank, item["prompt"])
        for item, q in zip(dataset["items"], questions(month), strict=True)
    ]
    if (
        dataset["scorer"] != SCORER
        or dataset_name(month, items) != dataset["dataset"]
        or ([q.key for q in items] != [q.key for q in questions(month)])
    ):
        raise ValueError("题集内容或评分版本与本地程序不一致")

    def trace(channel: uuid.UUID, version: str, scope: Scope = "full") -> dict[str, Any]:
        return {
            "trace_id": str(uuid.uuid4()),
            "channel_id": str(channel),
            "model": dataset["model"],
            "version": version,
            "dataset": dataset["dataset"],
            "captured_at": None,
            "samples": [
                {
                    "key": q.key,
                    "http": None,
                    "upstream": None,
                    "feature": None,
                    "first_ms": None,
                    "elapsed_ms": None,
                    "tokens": None,
                    "cost_micros": None,
                }
                for q in questions(month, scope)
            ],
        }

    version = dataset["version"]
    return {
        "reference": {
            "baseline": trace(direct, version),
            "positive": trace(direct, version),
            "negative": trace(control, control_version),
        },
        "daily": trace(target, version, "daily"),
        "full": trace(target, version),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path, help="下载的当月题集")
    parser.add_argument("--direct", type=uuid.UUID, required=True, help="官方直连渠道 UUID")
    parser.add_argument("--control", type=uuid.UUID, required=True, help="负样本渠道 UUID")
    parser.add_argument("--control-version", required=True, help="负样本版本")
    parser.add_argument("--output", type=Path, required=True, help="新建目录")
    args = parser.parse_args()
    result = templates(
        json.loads(args.dataset.read_text(encoding="utf-8")),
        args.direct,
        args.control,
        args.control_version,
    )
    args.output.mkdir(mode=0o700)
    for name, data in result.items():
        with (args.output / f"{name}.json").open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
