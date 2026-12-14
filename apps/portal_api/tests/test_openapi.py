"""前端用的 OpenAPI 副本必须与代码一致：改了接口就重新导出（见 portal_api.openapi）。"""

from pathlib import Path

from portal_api.openapi import render

COPY = Path(__file__).parents[2] / "portal_web" / "src" / "api" / "openapi.json"


def test_openapi_is_current() -> None:
    assert COPY.read_text(encoding="utf-8") == render(), (
        "apps/portal_web/src/api/openapi.json 已过期：执行 "
        "uv run python -m portal_api.openapi > apps/portal_web/src/api/openapi.json，"
        "再在 apps/portal_web 执行 pnpm gen:api"
    )
