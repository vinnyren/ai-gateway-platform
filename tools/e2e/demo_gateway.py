"""Durable loopback deployment. Only proxy inference, never management credentials or paths."""

import hashlib
import json
import os
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select

from gw_contracts.litellm_admin import LiteLLMAdmin
from portal_api import projection
from portal_api.models import CustomerOrg, CustomerOrgStatus, Department, DepartmentStatus
from portal_api.settings import HostedArtifact

ENDPOINTS = {
    "chat/completions",
    "completions",
    "messages",
    "embeddings",
    "models",
    "responses",
    "rerank",
    "rank",
    "images/generations",
    "audio/transcriptions",
}
ATTRIBUTION = {
    f"x-{brand}-customer-{field}"
    for brand in ("litellm", "shuheng")
    for field in ("org-alias", "member-id", "team-id")
}
BATCH = "shuheng/batches"
UUID_PATH = r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"
BATCH_ITEM = re.compile(rf"{BATCH}/{UUID_PATH}(?:/results)?")
BATCH_SUBMIT = re.compile(rf"{BATCH}/files/{UUID_PATH}/submit")
BATCH_CANCEL = re.compile(rf"{BATCH}/{UUID_PATH}/cancel")
AGENT = re.compile(r"shuheng/a2a/[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}/message/send")


def permitted(method: str, operation: str, v1: bool) -> bool:
    if operation in ENDPOINTS:
        return method == ("GET" if operation == "models" else "POST")
    if not v1 or any(part in ("", ".", "..") for part in operation.split("/")):
        return False
    if method == "GET":
        return BATCH_ITEM.fullmatch(operation) is not None
    return method == "POST" and (
        operation in {BATCH, BATCH + "/files", "shuheng/agent", "shuheng/mcp"}
        or any(p.fullmatch(operation) for p in (BATCH_SUBMIT, BATCH_CANCEL, AGENT))
    )


FORWARD = {
    *ATTRIBUTION,
    "authorization",
    "content-type",
    "anthropic-version",
    "anthropic-beta",
    "accept",
    "idempotency-key",
    "x-request-id",
    "x-api-key",
}
RETURN = {
    "x-shuheng-api-version",
    "x-shuheng-cache",
    "x-shuheng-fallback",
    "x-shuheng-usage-unit",
    "x-shuheng-usage-quantity",
    "x-shuheng-harness",
    "x-shuheng-attempts",
    "content-type",
    "retry-after",
    "x-request-id",
    "x-litellm-call-id",
    "x-correlation-id",
    "deprecation",
    "sunset",
    "link",
    "traceparent",
}


def artifact() -> HostedArtifact | None:
    location = os.getenv("E2E_WEIGHT_FILE")
    if not location:
        return None
    model = os.environ["E2E_WEIGHT_ALIAS"]
    port = int(os.environ["E2E_WEIGHT_PORT"])
    if not (1024 <= port <= 65535 and model and not model.startswith("exp/")):
        raise ValueError("无效的本机推理部署")
    with Path(location).open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != os.environ["E2E_WEIGHT_SHA256"]:
        raise ValueError("本机模型文件与部署记录不符")
    return HostedArtifact(
        base_url=f"http://host.docker.internal:{port}/v1", model=model, digest=digest
    )


def replicas(primary: HostedArtifact | None) -> tuple[HostedArtifact, ...]:
    """Extra listeners share the verified installation, never trust a form-supplied host."""
    ports = os.environ.get("E2E_WEIGHT_REPLICA_PORTS", "").strip()
    manifest = os.environ.get("E2E_INFERENCE_MANIFEST")
    if not ports and not manifest:
        return ()
    if not primary:
        raise ValueError("请先核验主节点权重")
    result: list[HostedArtifact] = []
    seen = {primary.base_url}
    for item in ports.split(",") if ports else []:
        port = int(item)
        url = f"http://host.docker.internal:{port}/v1"
        if not 1024 <= port <= 65535 or url in seen or len(result) >= 7:
            raise ValueError("推理节点端口无效、重复或超过上限")
        seen.add(url)
        result.append(primary.model_copy(update={"base_url": url}))
    if manifest:
        items = json.loads(Path(manifest).read_text())
        if not isinstance(items, list):
            raise ValueError("部署清单应为列表")
        for config in items:
            port = int(config["port"])
            url = f"http://host.docker.internal:{port}/v1"
            if not 1024 <= port <= 65535 or url in seen or len(result) >= 7:
                raise ValueError("无效的推理节点")
            with Path(config["file"]).open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != config["digest"]:
                raise ValueError("模型部署文件与声明不符")
            seen.add(url)
            result.append(
                HostedArtifact(
                    base_url=url, model=config["model"], kind=config["kind"], digest=digest
                )
            )
    return tuple(result)


def credentials(origin: str, path: Path) -> tuple[str, str]:
    parts = urlsplit(origin)
    if (
        parts.scheme != "http"
        or parts.hostname not in ("localhost", "127.0.0.1")
        or not parts.port
        or parts.netloc != f"{parts.hostname}:{parts.port}"
        or parts.query
        or parts.fragment
        or parts.path not in ("", "/")
    ):
        raise ValueError("持久演示须指定本机 LiteLLM 服务地址")
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError("请提供仅当前用户可读的网关部署凭据文件")
    keys = [
        line.partition("=")[2].strip()
        for line in path.read_text().splitlines()
        if line.startswith("LITELLM_MASTER_KEY=")
    ]
    if len(keys) != 1 or not keys[0].startswith("sk-") or len(keys[0]) < 32:
        raise ValueError("缺少有效的本机管理凭据")
    return origin.rstrip("/"), keys[0]


async def restore_teams(app: FastAPI) -> None:
    """Recover existing active tenants, without importing any stand-in keys or deployments."""
    admin: LiteLLMAdmin = app.state.litellm
    await admin.liveliness()
    async with app.state.sessionmaker() as db:
        for dept in await db.scalars(
            select(Department).where(
                Department.status == DepartmentStatus.ACTIVE,
                Department.litellm_team_id.is_not(None),
            )
        ):
            if not await admin.team_exists(projection.team_id_for(dept.id)):
                await projection.project_department(admin, dept)
        for org in await db.scalars(
            select(CustomerOrg).where(
                CustomerOrg.status == CustomerOrgStatus.ACTIVE,
                CustomerOrg.litellm_team_id.is_not(None),
            )
        ):
            if not await admin.team_exists(projection.team_id_for_org(org.id)):
                await projection.project_customer_org(admin, org)


@asynccontextmanager
async def connected(app: FastAPI) -> AsyncIterator[None]:
    await restore_teams(app)
    async with httpx.AsyncClient(
        base_url=app.state.settings.litellm_base_url,
        trust_env=False,
        timeout=httpx.Timeout(180, connect=5),
    ) as client:
        app.state.inference_client = client
        yield


def mount(app: FastAPI) -> None:
    async def forward(request: Request, operation: str) -> Response:
        if not permitted(request.method, operation, request.url.path.startswith("/v1/")):
            return Response(status_code=404)
        settings = request.app.state.settings
        master = settings.litellm_master_key.get_secret_value()
        for header in ("authorization", "x-api-key"):
            values = request.headers.getlist(header)
            if len(values) > 1 or any(
                secrets.compare_digest(value.strip().split(" ")[-1].encode(), master.encode())
                for value in values
            ):
                return Response(status_code=403)
        if any(len(request.headers.getlist(name)) > 1 for name in ATTRIBUTION):
            return Response(status_code=400)
        params = {}
        if operation == BATCH or BATCH_SUBMIT.fullmatch(operation):
            for name in ("model", "max_tokens"):
                supplied = request.query_params.getlist(name)
                if len(supplied) > 1:
                    return Response(status_code=400)
                if supplied:
                    params[name] = supplied[0]
        headers = {k: v for k, v in request.headers.items() if k in FORWARD}
        # No redirect following, cookie jar, master key fallback or caller-supplied destination.
        client: httpx.AsyncClient = request.app.state.inference_client
        upstream = httpx.Request(
            request.method,
            client.base_url.copy_with(path=request.url.path),
            params=params or None,
            headers=headers,
            content=request.stream() if request.method == "POST" else None,
        )
        try:
            result = await client.send(upstream, stream=True, follow_redirects=False)
        except httpx.TransportError:
            return JSONResponse({"error": {"message": "真实推理网关暂不可用"}}, status_code=503)

        async def body() -> AsyncIterator[bytes]:
            try:
                async for chunk in result.aiter_bytes():
                    yield chunk
            finally:
                await result.aclose()

        filtered = {
            k: v for k, v in result.headers.items() if k in RETURN or k.startswith("x-ratelimit-")
        }
        filtered["cache-control"] = "no-store"
        return StreamingResponse(body(), status_code=result.status_code, headers=filtered)

    for version in ("v1", "v2"):
        app.add_api_route(
            "/" + version + "/{operation:path}",
            forward,
            methods=["GET", "POST"],
            include_in_schema=False,
        )
