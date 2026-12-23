"""通过回环 gRPC、真实门户鉴权和 PG 检验管理协议。"""

from typing import Any

import grpc
import httpx
import pytest
from portal_fakes import FakeIdP

from portal_api import grpc_server
from portal_api import management_messages as pb


async def test_management_rpc(
    client: httpx.AsyncClient, idp: FakeIdP, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="TLS"):
        await grpc_server.start(client, "0.0.0.0", 0)
    server, port = await grpc_server.start(client, "127.0.0.1", 0)
    admin = idp.headers("ops", ["platform_admin"])
    reader = idp.headers("readonly", ["auditor"])
    finance = idp.headers("finance", ["finance"])
    target = f"127.0.0.1:{port}"
    monkeypatch.setenv("PORTAL_GRPC_PROBE", target)
    try:
        async with grpc.aio.insecure_channel(target) as channel:

            def call(method: str, req: Any, out: Any, headers: Any = admin) -> Any:
                rpc = channel.unary_unary(
                    f"/{grpc_server.SERVICE}/{method}",
                    request_serializer=type(req).SerializeToString,
                    response_deserializer=out.FromString,
                )
                return rpc(req, metadata=[(k.lower(), v) for k, v in headers.items()], timeout=5)

            async def denied(headers: Any, expected: Any) -> None:
                with pytest.raises(grpc.aio.AioRpcError) as err:
                    await call("ListChannels", pb.Empty(), pb.Channels, headers)
                assert err.value.code() == expected

            await denied({}, grpc.StatusCode.UNAUTHENTICATED)
            await denied({"Authorization": "Bearer invalid"}, grpc.StatusCode.UNAUTHENTICATED)
            await denied(idp.customer_headers("intruder"), grpc.StatusCode.PERMISSION_DENIED)
            info = (await client.get("/api/v1/gateway/management", headers=admin)).json()
            assert info["state"] == "ready" and "Quote" in info["operations"]
            schema = await client.get("/api/v1/gateway/management/schema", headers=admin)
            assert "rpc GetBalance" in schema.text
            result = await client.post(
                "/api/v1/channels",
                headers=admin,
                json={
                    "model": "model",
                    "name": "channel-test",
                    "provider": "openai",
                    "upstream_model": "secret-deployment",
                    "compliance_level": "official",
                },
            )
            assert result.status_code == 201, result.text
            channel_id = result.json()["id"]
            rows = await call("ListChannels", pb.Empty(), pb.Channels)
            assert rows.items[0].id == channel_id and "secret-deployment" not in str(rows)
            change = pb.Weight(channel_id=channel_id, weight=5, note="路由调整")
            with pytest.raises(grpc.aio.AioRpcError) as err:
                await call("SetChannelWeight", change, pb.Channel, reader)
            assert err.value.code() == grpc.StatusCode.PERMISSION_DENIED
            updated = await call("SetChannelWeight", change, pb.Channel)
            assert updated.weight == 5
            assert (await client.get("/api/v1/channels", headers=admin)).json()[0]["weight"] == 5
            await client.get("/api/v1/me", headers=admin)
            users = await call("ListStaff", pb.StaffPage(), pb.Staff)
            assert users.total >= 1
            price = await client.post(
                "/api/v1/price-books/publish-requests",
                headers=idp.headers("maker", ["operations"]),
                json={
                    "content": {
                        "fx_rates": {},
                        "tiers": {"standard": 1000000},
                        "models": {
                            "model": {
                                "base_cost": {
                                    "currency": "CNY",
                                    "input": 1000000,
                                    "output": 2000000,
                                },
                                "ratio_ppm": 1000000,
                            }
                        },
                        "channels": {},
                    },
                    "reason": "测试调价",
                },
            )
            assert price.status_code == 201, price.text
            approval = await client.post(
                f"/api/v1/approvals/{price.json()['id']}/approve", headers=finance, json={}
            )
            assert approval.status_code == 200, approval.text
            versions = await call("ListPriceBooks", pb.Empty(), pb.PriceBooks, finance)
            assert versions.items[0].version == 1
            quoted = await call(
                "Quote",
                pb.QuoteInput(model="model", input_tokens=5, output_tokens=2),
                pb.QuoteResult,
                finance,
            )
            assert quoted.sell_micros == 9 and not quoted.HasField("cost_micros")
            org = await client.post(
                "/api/v1/customer-orgs",
                headers=idp.customer_headers("owner"),
                json={"display_name": "负责人", "org_name": "测试公司"},
            )
            org_id = org.json()["id"]
            balance = await call("GetBalance", pb.Organization(org_id=org_id), pb.Balance, finance)
            assert balance.paid_micros == 0
            ledger = await call("ListLedger", pb.LedgerPage(org_id=org_id), pb.Ledger, finance)
            assert not ledger.items
    finally:
        await server.stop(0)
