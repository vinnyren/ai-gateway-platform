"""净室记录检查（方案 8.2、9）：触及计费敏感模块的 PR，描述中必须链接一份已存在的净室规格。

用法（CI）：python tools/cleanroom_check.py <base-ref>，PR 描述经环境变量 PR_BODY 传入。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SENSITIVE = re.compile(r"^packages/domain/src/gw_domain/(billing|pricing|entitlement)(/|\.py$|_)")
LINK = re.compile(r"cleanroom:\s*(docs/cleanroom/[\w./-]+\.md)")


def changed_files(base: str) -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...HEAD"],
        check=True,
        capture_output=True,
        text=True,
        cwd=REPO,
    ).stdout
    return [line for line in out.splitlines() if line]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    touched = [f for f in changed_files(argv[1]) if SENSITIVE.match(f)]
    if not touched:
        print("未触及计费敏感模块，跳过净室检查")
        return 0
    links = LINK.findall(os.environ.get("PR_BODY", ""))
    existing = [link for link in links if (REPO / link).is_file()]
    if not existing:
        print("以下文件属于计费敏感模块：", *touched, sep="\n  ")
        print("PR 描述须包含一行 `cleanroom: docs/cleanroom/<规格>.md`，且该文件存在于仓库中。")
        return 1
    print("净室规格：", ", ".join(existing))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
