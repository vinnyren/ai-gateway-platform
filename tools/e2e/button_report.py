"""从隔离构建清单与通过的 Playwright trace 中统计业务按钮触发情况。"""

import argparse
import json
import re
from collections import Counter
from pathlib import Path
from zipfile import ZipFile


def report(manifest: Path, dirs: list[Path]) -> str:
    inventory = set(json.loads(manifest.read_text()))
    if not inventory:
        raise ValueError("缺少按钮清单")
    totals: Counter[str] = Counter()
    for folder in dirs:
        run = json.loads((folder / ".last-run.json").read_text())
        if run["status"] != "passed" or run["failedTests"]:
            raise ValueError("需要通过的运行记录")
        traces = list(folder.glob("*/trace.zip"))
        if not traces:
            raise ValueError("需要 --trace on")
        for trace in traces:
            with ZipFile(trace) as archive:
                for name in archive.namelist():
                    if not re.fullmatch(r"\d+-trace\.trace", name):
                        continue
                    with archive.open(name) as records:
                        for line in records:
                            if b"portal-control " not in line:
                                continue
                            event = json.loads(line)
                            if event["type"] != "console" or event.get("messageType") != "debug":
                                continue
                            text = event["text"]
                            if text.startswith("portal-control "):
                                totals[text.removeprefix("portal-control ")] += 1
    if totals.keys() - inventory:
        raise ValueError("跟踪中的按钮与清单版本不一致")
    lines = [
        "# 工作台按钮覆盖",
        "",
        f"共 {len(inventory)} 个业务模板位置，实际触发 {len(totals)} 个。",
        "",
        "以应用 .vue 文件中的 button、SButton 和 ActionDialog 为清单，排除 UI 组件库内部。",
        "同一位置循环渲染的行、不同授权与条件共用一个编号。打开操作弹窗同时计入对应入口和公共触发器。",
        "仅记录可信点击。业务结果由场景断言验证。链接、选择框和键盘操作另见场景测试。",
        "",
        "| 源文件 | 控件 | 触发次数 |",
        "| --- | --- | ---: |",
    ]
    for key in sorted(inventory):
        file, line, tag = key.rsplit(":", 2)
        path = f"../../apps/portal_web/src/{file}#L{line}"
        lines.append(f"| [{file} 第 {line} 行]({path}) | {tag} | {totals[key]} |")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("dirs", nargs="+", type=Path)
    args = parser.parse_args()
    print(report(args.manifest, args.dirs))
