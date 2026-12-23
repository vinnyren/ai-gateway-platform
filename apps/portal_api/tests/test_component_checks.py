import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM

from gw_contracts import valkey


async def test_current_component_state_and_broken_dependency(
    report_client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "/api/v1/integrations/checks"

    def unreachable(*args: object, **kwargs: object) -> None:
        raise OSError("sensitive-connection-string")

    monkeypatch.setattr(valkey, "connect", unreachable)
    for denied in [idp.customer_headers("admin"), idp.headers("dept", ["dept_admin"])]:
        assert (await report_client.get(url, headers=denied)).status_code == 403
    headers = idp.headers("audit", ["auditor"])
    r = await report_client.get(url, headers=headers)
    assert r.status_code == 200, r.text
    checks = {item["component"]: item for item in r.json()}
    assert checks["Valkey"]["state"] == "unavailable"
    assert checks["LiteLLM"]["state"] == "matched"
    for key in ("ClickHouse", "PostgreSQL"):
        assert checks[key]["state"] == "matched", checks[key]
    assert "sensitive-connection-string" not in r.text
    assert "http://" not in r.text
    litellm.lose_response["/model/info"] = httpx.ConnectError("test-timeout")
    after = await report_client.get(url, headers=headers)
    assert next(it for it in after.json() if it["component"] == "LiteLLM")["state"] == "unavailable"
    assert "test-timeout" not in after.text
