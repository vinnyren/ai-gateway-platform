"""生成第三方许可声明（方案 §9：每次发版提供 /about/licenses 页，履行版权声明义务）。

    uv run python tools/license_gate/notices.py          # 写 portal_web 的 public/ 下的声明文件
    uv run python tools/license_gate/notices.py --check  # 与仓库里的文件比对，不一致即失败（CI）

收录范围与许可门禁一致：随产品分发的 Python 运行时依赖（门户、worker 与网关镜像）、
前端打包进页面的 npm 运行时依赖，以及部署清单里的第三方容器镜像（只列许可证名，
镜像自带其声明）。许可证原文按内容去重，组件只引用原文的编号。
输出不含时间戳，依赖不变时文件不变，便于 CI 比对。
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tomllib
from importlib import metadata
from pathlib import Path

from check import HERE, REPO, python_packages

OUTPUT = REPO / "apps" / "portal_web" / "public" / "third-party-licenses.json"
LICENSE_FILES = ("LICENSE", "LICENCE", "COPYING", "NOTICE")
OWN_IMAGES = {"gateway-litellm", "gateway-portal", "gateway-portal-web"}
# 按平台分发的原生绑定包（pnpm 只装本机平台那一个）：收录会让结果随生成机器变化
# fsevents 是 Vite 的 macOS 专用可选文件监听器，不进入浏览器产物。
PLATFORM_BINDING = re.compile(
    r"^fsevents$|-(linux|darwin|win32|android|freebsd|openbsd|sunos|wasm32)-"
)


def _text_id(texts: dict[str, str], text: str) -> str | None:
    text = text.strip()
    if not text or text.upper() == "UNKNOWN":
        return None
    key = hashlib.sha256(text.encode()).hexdigest()[:12]
    texts[key] = text
    return key


def _dist_texts(name: str, texts: dict[str, str]) -> list[str]:
    """从已安装发行包的文件清单里取许可证与 NOTICE 原文（含 PEP 639 的 licenses/ 目录）。"""
    try:
        dist = metadata.distribution(name)
    except metadata.PackageNotFoundError:
        return []
    ids = []
    for file in sorted(dist.files or [], key=str):
        if not Path(str(file)).name.upper().startswith(LICENSE_FILES):
            continue
        path = Path(str(dist.locate_file(file)))
        if path.is_file():
            text_id = _text_id(texts, path.read_text(encoding="utf-8", errors="replace"))
            if text_id and text_id not in ids:
                ids.append(text_id)
    return ids


def python_components(texts: dict[str, str]) -> list[dict[str, object]]:
    return [
        {
            "ecosystem": "PyPI",
            "name": p.name,
            "version": p.version,
            "license": p.license,
            "texts": _dist_texts(p.name, texts),
        }
        for p in python_packages()
    ]


def _package_texts(path: Path, texts: dict[str, str]) -> list[str]:
    ids = []
    for file in sorted(path.iterdir()) if path.is_dir() else []:
        if file.is_file() and file.name.upper().startswith(LICENSE_FILES):
            text_id = _text_id(texts, file.read_text(encoding="utf-8", errors="replace"))
            if text_id:
                ids.append(text_id)
    return ids


def npm_components(texts: dict[str, str]) -> list[dict[str, object]]:
    report = subprocess.run(
        ["pnpm", "licenses", "list", "--json", "--prod"],
        check=True,
        capture_output=True,
        text=True,
        cwd=REPO / "apps" / "portal_web",
    ).stdout
    out = []
    for license_expr, entries in json.loads(report or "{}").items():
        for entry in entries:
            if PLATFORM_BINDING.search(entry["name"]):
                continue
            for version, path in zip(
                entry.get("versions", []), entry.get("paths", []), strict=False
            ):
                out.append(
                    {
                        "ecosystem": "npm",
                        "name": entry["name"],
                        "version": version,
                        "license": license_expr,
                        "texts": _package_texts(Path(path), texts),
                    }
                )
    return out


def image_components() -> list[dict[str, object]]:
    registry = tomllib.loads((HERE / "images.toml").read_text(encoding="utf-8")).get("images", {})
    return [
        {"ecosystem": "container", "name": repo, "license": str(entry.get("license", ""))}
        for repo, entry in registry.items()
        if repo not in OWN_IMAGES
    ]


def build() -> str:
    texts: dict[str, str] = {}
    components = python_components(texts) + npm_components(texts)
    components.sort(key=lambda c: (str(c["ecosystem"]), str(c["name"]).lower(), str(c["version"])))
    document = {
        "components": components,
        "images": sorted(image_components(), key=lambda c: str(c["name"])),
        "texts": dict(sorted(texts.items())),
    }
    return json.dumps(document, ensure_ascii=False, indent=1) + "\n"


def main(argv: list[str]) -> int:
    content = build()
    if "--check" in argv:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if current != content:
            print(
                f"{OUTPUT.relative_to(REPO)} 与依赖不一致，"
                "请运行 uv run python tools/license_gate/notices.py 后提交"
            )
            return 1
        print("第三方许可声明是最新的")
        return 0
    OUTPUT.write_text(content, encoding="utf-8")
    print(f"已写入 {OUTPUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
