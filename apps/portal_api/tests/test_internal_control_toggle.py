"""白牌实例关闭内控模块（ADR-0003）：内控接口 404，web-config 告诉前端隐藏内控后台。"""

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from portal_api.api.deps import internal_control_enabled
from portal_api.main import create_app
from portal_api.settings import Settings

INTERNAL = [
    ("GET", "/api/v1/reports/departments"),
    ("GET", "/api/v1/governance/months/2026-11"),
    ("GET", "/api/v1/governance/months/2026-11/allocation.csv"),
    ("POST", "/api/v1/governance/months/2026-11/invoice"),
    ("POST", "/api/v1/governance/months/2026-11/decision"),
    ("GET", "/api/v1/governance/retention"),
    ("POST", "/api/v1/governance/retention/review"),
    ("GET", "/api/v1/departments"),
    ("POST", "/api/v1/departments"),
    ("GET", "/api/v1/departments/00000000-0000-0000-0000-000000000001/employees"),
    ("POST", "/api/v1/departments/00000000-0000-0000-0000-000000000001/budget-requests"),
    ("POST", "/api/v1/departments/00000000-0000-0000-0000-000000000001/content-retention-requests"),
    ("POST", "/api/v1/content-access-requests"),
    ("GET", "/api/v1/content-access/00000000-0000-0000-0000-000000000001"),
    ("GET", "/api/v1/reports/department-costs"),
    ("GET", "/api/v1/reports/department-costs.csv"),
]


@pytest.fixture
def whitelabel() -> TestClient:
    # 不进 lifespan：开关检查在鉴权与数据库之前，不需要外部服务
    return TestClient(create_app(Settings(internal_control_enabled=False)))


@pytest.mark.parametrize(("method", "path"), INTERNAL)
def test_internal_control_routes_hidden(whitelabel: TestClient, method: str, path: str) -> None:
    r = whitelabel.request(method, path, json={})
    assert r.status_code == 404, r.text


def test_internal_control_enabled_by_default() -> None:
    app = create_app(Settings())
    request = Request({"type": "http", "app": app})
    internal_control_enabled(request)  # 不抛 404
    assert TestClient(app).get("/api/v1/web-config").json()["internal_control_enabled"] is True


def test_web_config_reports_toggle(whitelabel: TestClient) -> None:
    assert whitelabel.get("/api/v1/web-config").json()["internal_control_enabled"] is False
