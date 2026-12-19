"""用服务端条件阻止跳过复核，覆盖稳定分组与套餐、组合条件。"""

import uuid
from copy import deepcopy

import httpx
import pytest
from portal_fakes import FakeIdP
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import catalog_release as release


def _fixtures() -> tuple[release.ProductDesk, release.ProductSpec]:
    desk = release.ProductDesk(
        version=4,
        points_per_yuan=100,
        plans=[],
        lines=[
            release.ProductLine(
                model=m,
                price_in=1,
                price_out=1,
                price_fixed=100,
                price_hit=None,
                price_fill=None,
                feeds=[
                    release.Feed(
                        model=m,
                        channel="supply-" + m,
                        version="5",
                        kind="large_chat",
                        mode="chat",
                        limits=4096,
                        status="ready",
                        reason="成功",
                        evidence="5",
                    )
                ],
            )
            for m in ("doc", "translate", "summary")
        ],
    )
    spec = release.ProductSpec.model_validate(
        dict(
            version="2.0",
            announcement="开放试用",
            release_notes="新增",
            price_version=4,
            contract_ref="2026-ABC",
            listing=dict(
                display_name="文档助手", vendor="示例", capabilities=["chat"], context_tokens=4096
            ),
        )
    )
    return desk, spec


def test_member_and_coverage() -> None:
    board, spec = _fixtures()
    assert not release.checks(board, "doc", spec)
    spec.kind = "bundle"
    assert release.checks(board, "doc", spec)
    spec.members = ["translate", "summary"]
    assert not release.checks(board, "doc", spec)
    board.lines[1].feeds[0].status = "blocked"
    assert release.checks(board, "doc", spec)
    board.lines[1].feeds[0].status = "ready"
    spec.kind = "plan"
    assert release.checks(board, "doc", spec)
    board.plans.append(
        release.PlanOption(
            code="B", name="文档包", days=30, price_micros=100, members=spec.members, limits=["100"]
        )
    )
    spec.plan_code = "B"
    assert not release.checks(board, "doc", spec)
    spec.fallback = ["block", "points"]
    assert release.checks(board, "doc", spec)
    spec.rollout = 20
    assert not release.exposure("doc", spec, None)
    orgs = [uuid.UUID(int=i) for i in range(128)]
    chosen = [o for o in orgs if release.exposure("doc", spec, o)]
    assert 0 < len(chosen) < 128
    spec.rollout = 50
    assert all(release.exposure("doc", spec, o) for o in chosen)
    spec.audience = "preview"
    assert not any(release.exposure("doc", spec, o) for o in orgs)


async def test_release_revision_and_separation(
    client: httpx.AsyncClient, idp: FakeIdP, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, spec = _fixtures()
    from sqlalchemy import text

    async def desk(session: AsyncSession) -> release.ProductDesk:
        board = deepcopy(base)
        row = (
            (await session.execute(text("SELECT * FROM catalog_release WHERE model='doc'")))
            .mappings()
            .first()
        )
        if row:
            board.lines[0] = release.ProductLine.model_validate(
                board.lines[0].model_dump() | dict(row)
            )
        return board

    monkeypatch.setattr(release, "desk", desk)
    a = idp.headers("a", ["operations"])
    b = idp.headers("b", ["platform_admin"])
    request = dict(
        model="doc", revision=0, action="submit", spec=spec.model_dump(mode="json"), note="提交"
    )
    route = "/api/v1/catalog/products"
    for who in (idp.customer_headers("a"), idp.headers("c", ["auditor"])):
        assert (await client.post(route, headers=who, json=request)).status_code == 403
    assert (await client.post(route, headers=a, json=request)).status_code == 200
    assert (await client.post(route, headers=a, json=request)).status_code == 409
    approve = dict(model="doc", action="approve", revision=1, note="同意")
    assert (await client.post(route, headers=a, json=approve)).status_code == 403
    base.lines[0].feeds[0].evidence = "changed"
    assert (await client.post(route, headers=b, json=approve)).status_code == 409
    base.lines[0].feeds[0].evidence = "5"
    live = await client.post(route, headers=b, json=approve)
    assert live.status_code == 200
    assert live.json()["live"]["listing"]["display_name"] == "文档助手"
