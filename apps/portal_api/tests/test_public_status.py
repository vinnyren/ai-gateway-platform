from xml.etree import ElementTree as ET

import httpx
from portal_fakes import FakeIdP


async def test_status_approval_scope_and_minimal_feed(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    api = "/api/v1/status"
    data = {
        "component": "管理工作台",
        "state": "处理中",
        "note": "仅限内部",
        "message": "示例 <计划> & 后续",
        "revision": 0,
    }
    admin = idp.headers("a", ["platform_admin"])
    assert (await client.post(api, json=data, headers=idp.headers("b", []))).status_code == 403
    assert (
        await client.post(api, json=data | {"state": "计划维护"}, headers=admin)
    ).status_code == 422
    assert (await client.post(api, json=data, headers=admin)).status_code == 200
    assert (await client.post(api, json=data, headers=admin)).status_code == 409
    result = await client.get(api)
    assert result.json()["events"][0]["message"] == data["message"]
    assert "仅限内部" not in result.text
    assert "actor" not in result.text
    feed = await client.get(api + "/feed.xml")
    assert "仅限内部" not in feed.text
    assert ET.fromstring(feed.content).findtext(".//{*}content") == data["message"]
    assert (await client.get(api + "/verification")).json() == []
