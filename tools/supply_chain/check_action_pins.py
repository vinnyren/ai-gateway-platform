"""检查工作流里每个 `uses:` 都钉在完整提交 SHA 上，并注明版本。

可变标签（如 `@v4`）被上游改写后，持有仓库写权限或 OIDC 令牌的作业会换代码跑。
本仓库自己的复用工作流（`./` 开头）和 `docker://…@sha256:` 不在此列。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(?P<ref>\S+)(?P<rest>.*)$")
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
VERSION_COMMENT = re.compile(r"^\s+#\s*v\d")


def problems(path: Path) -> list[str]:
    found = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = USES.match(line)
        if not m:
            continue
        ref = m["ref"].strip("'\"")
        if ref.startswith("./") or re.match(r"^docker://.+@sha256:[0-9a-f]{64}$", ref):
            continue
        if not PINNED.match(ref):
            found.append(f"{path}:{lineno}: {ref} 未钉到完整提交 SHA")
        elif not VERSION_COMMENT.match(m["rest"]):
            found.append(f"{path}:{lineno}: {ref} 缺少版本注释（如 `# v4.4.0`）")
    return found


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(".github/workflows")
    files = sorted([*root.glob("*.yml"), *root.glob("*.yaml")])
    if not files:
        print(f"{root} 下没有工作流", file=sys.stderr)
        return 1
    found = [p for f in files for p in problems(f)]
    for p in found:
        print(p, file=sys.stderr)
    if found:
        return 1
    print(f"{len(files)} 个工作流的 Action 都已钉到提交 SHA")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
