"""内控接口拒绝记录只保留路径模板、关联号及状态，不记请求正文。"""

from collections.abc import AsyncIterator

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError

from portal_api import audit
from portal_api.api.deps import ActorDep, SessionDep


async def audit_refusals(
    request: Request, actor: ActorDep, session: SessionDep
) -> AsyncIterator[None]:
    try:
        yield
    except (HTTPException, RequestValidationError) as exc:
        await session.rollback()
        route = request.scope["route"].path
        target = next(iter(request.path_params.values()), "policy")
        await audit.append(
            session,
            actor,
            "content.denied" if route.startswith("/api/v1/content") else "governance.denied",
            "access_denial",
            str(target)[:100],
            after={
                "method": request.method,
                "route": route,
                "status": exc.status_code if isinstance(exc, HTTPException) else 422,
            },
        )
        await session.commit()
        raise
