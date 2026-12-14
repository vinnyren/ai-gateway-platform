"""导出门户 API 的 OpenAPI 文档，供前端生成类型（apps/portal_web/src/api/）。

    python -m portal_api.openapi > apps/portal_web/src/api/openapi.json

测试 test_openapi_is_current 保证仓库里的副本与代码一致。
"""

import json
import sys
from typing import Any

from portal_api.main import create_app
from portal_api.settings import Settings


def spec() -> dict[str, Any]:
    # 与部署无关的固定设置：文档内容不随环境变化
    return create_app(Settings()).openapi()


def render() -> str:
    return json.dumps(spec(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    sys.stdout.write(render())
