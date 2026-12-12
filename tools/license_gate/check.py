"""许可门禁：扫描运行时依赖，拒绝与「零商业许可、不引入 AGPL/LGPL」冲突的许可证。

用法：
    python tools/license_gate/check.py python   # 需在 uv 环境中运行
    python tools/license_gate/check.py npm      # 需在 apps/portal_web 中已 pnpm install
    python tools/license_gate/check.py images rendered.yaml   # helm template 渲染结果

只扫描运行时依赖（随产品分发的部分）；开发工具不分发，不在扫描范围。
例外须经法务审批后写入同目录 allow.toml。
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent

# 命中即拒绝。GPL 一词同时覆盖 AGPL/LGPL。
DENY = re.compile(
    r"GPL|SSPL|Server Side Public|BUSL|Business Source|Commons[- ]Clause|RSAL|"
    r"Redis Source Available|Elastic License|Prosperity|PolyForm|Non[- ]?Commercial",
    re.IGNORECASE,
)
UNKNOWN = re.compile(r"^\s*(UNKNOWN|UNLICENSED|NONE)?\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class Package:
    name: str
    version: str
    license: str


def _alternatives(expr: str) -> list[str]:
    """SPDX 的 OR 表示可任选其一；其余分隔（; , AND）一律保守地视为同时适用。"""
    expr = expr.strip().strip("()")
    return [part.strip() for part in re.split(r"\s+OR\s+", expr, flags=re.IGNORECASE)]


def verdict(license_expr: str) -> str | None:
    """返回拒绝原因；可接受时返回 None。"""
    if UNKNOWN.match(license_expr):
        return "许可证未知"
    alternatives = _alternatives(license_expr)
    if any(not DENY.search(alt) and not UNKNOWN.match(alt) for alt in alternatives):
        return None
    return f"受限许可证：{license_expr}"


def load_allowlist() -> dict[str, str]:
    path = HERE / "allow.toml"
    if not path.exists():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return {name.lower(): str(entry["reason"]) for name, entry in data.get("allow", {}).items()}


def python_packages() -> list[Package]:
    exported = subprocess.run(
        ["uv", "export", "--no-dev", "--no-hashes", "--no-emit-workspace", "--frozen"],
        check=True,
        capture_output=True,
        text=True,
        cwd=REPO,
    ).stdout
    names = [
        re.split(r"[=<>;\[ ]", line, maxsplit=1)[0]
        for line in exported.splitlines()
        if line and not line.startswith(("#", " ", "-"))
    ]
    report = subprocess.run(
        ["pip-licenses", "--format=json", "--from=mixed", "--packages", *names],
        check=True,
        capture_output=True,
        text=True,
        cwd=REPO,
    ).stdout
    return [Package(p["Name"], p["Version"], p["License"]) for p in json.loads(report)]


def npm_packages() -> list[Package]:
    report = subprocess.run(
        ["pnpm", "licenses", "list", "--json", "--prod"],
        check=True,
        capture_output=True,
        text=True,
        cwd=REPO / "apps" / "portal_web",
    ).stdout
    packages: list[Package] = []
    for license_expr, entries in json.loads(report or "{}").items():
        for entry in entries:
            for version in entry.get("versions", []):
                packages.append(Package(entry["name"], version, license_expr))
    return packages


IMAGE_FIELD = re.compile(r"^\s*-?\s*(?:image|imageName):\s*[\"']?([^\s\"'#]+)", re.MULTILINE)


def image_repository(ref: str) -> str:
    """去掉 tag 与 digest：registry/ns/name:tag@sha256:... → registry/ns/name。"""
    ref = ref.split("@", 1)[0]
    last = ref.rsplit("/", 1)
    if ":" in last[-1]:
        ref = ref[: ref.rfind(":")]
    return ref


def image_packages(manifest: str) -> list[Package]:
    """部署清单里的容器镜像，许可证取自 images.toml 的登记（镜像没有可机读的许可证元数据）。"""
    registry = tomllib.loads((HERE / "images.toml").read_text(encoding="utf-8")).get("images", {})
    packages = []
    for ref in sorted(set(IMAGE_FIELD.findall(manifest))):
        repo = image_repository(ref)
        entry = registry.get(repo, {})
        packages.append(Package(repo, ref, str(entry.get("license", ""))))
    return packages


def main(argv: list[str]) -> int:
    if not (
        (len(argv) == 2 and argv[1] in {"python", "npm"})
        or (len(argv) == 3 and argv[1] == "images")
    ):
        print(__doc__, file=sys.stderr)
        return 2
    if argv[1] == "images":
        packages = image_packages(Path(argv[2]).read_text(encoding="utf-8"))
    elif argv[1] == "python":
        packages = python_packages()
    else:
        packages = npm_packages()
    allow = load_allowlist()

    failures: list[str] = []
    for pkg in sorted(packages, key=lambda p: p.name.lower()):
        reason = verdict(pkg.license)
        if reason is None:
            continue
        if pkg.name.lower() in allow:
            print(f"例外放行 {pkg.name} {pkg.version}（{pkg.license}）：{allow[pkg.name.lower()]}")
            continue
        failures.append(f"  {pkg.name} {pkg.version}：{reason}")

    kind = "容器镜像" if argv[1] == "images" else f"{argv[1]} 运行时依赖"
    print(f"已扫描 {len(packages)} 个 {kind}")
    if failures:
        print("许可门禁未通过：", *failures, sep="\n")
        return 1
    print("许可门禁通过")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
