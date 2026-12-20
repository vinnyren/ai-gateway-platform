"""门户管理 gRPC。独立进程，对固定路径复用门户的认证、权限、业务和审计。"""

import asyncio
import ipaddress
import os
import signal
import uuid
from pathlib import Path
from typing import Any

import grpc
import httpx

from portal_api import management_messages as pb

SERVICE = pb.SERVICE.full_name
_STATUS = {
    400: grpc.StatusCode.INVALID_ARGUMENT,
    401: grpc.StatusCode.UNAUTHENTICATED,
    403: grpc.StatusCode.PERMISSION_DENIED,
    404: grpc.StatusCode.NOT_FOUND,
    409: grpc.StatusCode.ABORTED,
    422: grpc.StatusCode.INVALID_ARGUMENT,
    429: grpc.StatusCode.RESOURCE_EXHAUSTED,
    503: grpc.StatusCode.UNAVAILABLE,
}


def _channel(row: dict[str, Any]) -> Any:
    return pb.Channel(
        id=row["id"],
        name=row["name"],
        provider=row["provider"],
        model=row["model"],
        status=row["status"],
        weight=row["weight"],
        priority=row["priority"],
        projected=bool(row.get("projected_at") and not row.get("projection_error")),
    )


async def _dispatch(
    method: str, message: Any, client: httpx.AsyncClient, headers: dict[str, str]
) -> Any:
    async def request(path: str, verb: str = "GET", **options: Any) -> Any:
        response = await client.request(verb, "/api/v1" + path, headers=headers, **options)
        response.raise_for_status()
        return response.json()

    if method == "ListChannels":
        return pb.Channels(items=[_channel(r) for r in await request("/channels")])
    if method == "SetChannelWeight":
        channel = uuid.UUID(message.channel_id)
        if not message.note.strip():
            raise ValueError("请填写调整原因")
        row = await request(
            f"/channels/{channel}", "PATCH", json={"weight": message.weight, "note": message.note}
        )
        return _channel(row)
    if method == "ListPriceBooks":
        return pb.PriceBooks(
            items=[
                pb.PriceBook(version=r["version"], published_at=r["published_at"])
                for r in await request("/price-books")
            ]
        )
    if method == "Quote":
        version = message.version or "current"
        if not (message.model or message.channel):
            raise ValueError("试算须提供模型或渠道")
        result = await request(
            f"/price-books/{version}/quote",
            "POST",
            json={
                "model": message.model or None,
                "channel": message.channel or None,
                "tier": message.tier or "standard",
                "usage": {
                    k: getattr(message, k)
                    for k in (
                        "input_tokens",
                        "output_tokens",
                        "reasoning_tokens",
                        "cache_read_tokens",
                        "cache_write_tokens",
                    )
                },
            },
        )
        return pb.QuoteResult(
            **{
                k: result[k]
                for k in ("version", "sell_micros", "cost_micros")
                if result.get(k) is not None
            }
        )
    if method == "ListStaff":
        users = await request(
            "/staff/accounts",
            params={
                "q": message.search,
                "page": message.page or 1,
                "page_size": message.page_size or 20,
            },
        )
        return pb.Staff(
            total=users["total"],
            items=[
                pb.Account(id=r["id"], username=r["username"] or "", disabled=r["disabled"])
                for r in users["items"]
            ],
        )
    org = uuid.UUID(message.org_id)
    if method == "GetBalance":
        return pb.Balance(**await request(f"/customer-orgs/{org}/balance"))
    if method == "ListLedger":
        params = {"limit": message.limit or 100}
        if message.before:
            params["before"] = message.before
        rows = await request(f"/customer-orgs/{org}/ledger", params=params)
        return pb.Ledger(
            items=[
                pb.Entry(
                    entry_id=r["entry_id"],
                    txn_id=r["txn_id"],
                    kind=r["kind"],
                    account=r["account"],
                    delta_micros=r["delta_micros"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]
        )
    raise ValueError("不支持的管理操作")


def handler(client: httpx.AsyncClient, method: str) -> Any:
    async def serve(message: Any, context: Any) -> Any:
        if method == "Check":
            return pb.Status(version=SERVICE)
        credentials = [v for k, v in context.invocation_metadata() if k == "authorization"]
        if len(credentials) != 1 or not credentials[0].startswith("Bearer "):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "请提供门户令牌")
        request_id = uuid.uuid4().hex
        context.set_trailing_metadata((("x-request-id", request_id),))
        try:
            return await _dispatch(
                method,
                message,
                client,
                {"authorization": credentials[0], "x-request-id": request_id},
            )
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            await context.abort(
                _STATUS.get(code, grpc.StatusCode.INTERNAL),
                f"门户请求未通过（HTTP {code}），请核对权限和参数",
            )
        except (ValueError, OverflowError):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "请核对标识、金额或变更原因")
        except Exception:
            await context.abort(grpc.StatusCode.INTERNAL, "管理请求未完成，请凭请求号排查")

    return serve


async def start(
    client: httpx.AsyncClient,
    host: str,
    port: int,
    *,
    tls: Any = None,
) -> tuple[Any, int]:
    ip = ipaddress.ip_address(host)
    if not ip.is_loopback and tls is None:
        raise ValueError("非回环监听必须配置 TLS 证书和私钥")
    address = f"[{ip}]:{port}" if ip.version == 6 else f"{ip}:{port}"
    server = grpc.aio.server(
        maximum_concurrent_rpcs=100,
        options=[("grpc.max_receive_message_length", 65536), ("grpc.so_reuseport", 0)],
    )
    methods = {
        method.name: grpc.unary_unary_rpc_method_handler(
            handler(client, method.name),
            request_deserializer=getattr(pb, method.input_type.name).FromString,
            response_serializer=getattr(pb, method.output_type.name).SerializeToString,
        )
        for method in pb.SERVICE.methods
    }
    server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(SERVICE, methods),))
    listen = server.add_secure_port(address, tls) if tls else server.add_insecure_port(address)
    await server.start()
    return server, listen


async def main() -> None:
    from portal_api.main import app

    host = os.getenv("PORTAL_GRPC_HOST", "127.0.0.1")
    port = int(os.getenv("PORTAL_GRPC_PORT", "50051"))
    tls = None
    cert, key = os.getenv("PORTAL_GRPC_CERT"), os.getenv("PORTAL_GRPC_KEY")
    if cert or key:
        if not cert or not key:
            raise ValueError("请同时配置 TLS 证书和私钥")
        priv = await asyncio.to_thread(Path(key).read_bytes)
        chain = await asyncio.to_thread(Path(cert).read_bytes)
        tls = grpc.ssl_server_credentials(((priv, chain),))
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://portal.internal"
        ) as client,
    ):
        server, _ = await start(client, host, port, tls=tls)
        try:
            await stop.wait()
        finally:
            await server.stop(10)


if __name__ == "__main__":
    asyncio.run(main())
