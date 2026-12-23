"""按改动路径决定 CI 跑哪些重任务，省 Actions 分钟数。

用法：git diff --name-only <基线>...HEAD | python3 tools/ci/changed_areas.py
每行输出 ``<区域>=true|false``，可直接追加到 $GITHUB_OUTPUT。
只用于 PR：主干推送与手动触发一律全跑，不经过这里。

规则宁多勿少：拿不准的路径（工作流本身、本脚本、根目录配置）一律全跑。
"""

import re
import sys
from collections.abc import Iterable

# 后端代码与依赖：Python 测试、Web E2E 的真实后端、镜像内容都依赖它们
_BACKEND = (
    r"^packages/",
    r"^apps/portal_api/",
    r"^apps/portal_worker/",
    r"^pyproject\.toml$",
    r"^uv\.lock$",
)

AREAS: dict[str, tuple[str, ...]] = {
    "python": (*_BACKEND, r"^tools/(e2e|license_gate|loadtest|model_probe|supply_chain|ci)/"),
    "web": (r"^apps/portal_web/",),
    "web_e2e": (*_BACKEND, r"^apps/portal_web/", r"^tools/e2e/"),
    "helm": (r"^deploy/", r"^tools/license_gate/"),
    "k8s": (*_BACKEND, r"^apps/portal_web/", r"^deploy/", r"^tools/(e2e|cd)/"),
    "litellm": (r"^packages/", r"^deploy/litellm/", r"^pyproject\.toml$", r"^uv\.lock$"),
}

# 这些路径一变，哪个区域受影响说不清，全跑
_RUN_ALL = (
    r"^\.github/workflows/ci\.yml$",
    r"^tools/ci/",
    r"^\.python-version$",
)


def changed_areas(paths: Iterable[str]) -> dict[str, bool]:
    files = [p.strip() for p in paths if p.strip()]
    if any(re.search(rule, f) for f in files for rule in _RUN_ALL):
        return dict.fromkeys(AREAS, True)
    return {
        area: any(re.search(rule, f) for f in files for rule in rules)
        for area, rules in AREAS.items()
    }


def main() -> int:
    for area, hit in changed_areas(sys.stdin).items():
        print(f"{area}={'true' if hit else 'false'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
