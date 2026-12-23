"""令牌签发三步走（方案 7.1），部门与客户组织共用。

1. 调用方已持归属主体（员工 / 成员、客户组织）的共享行锁并复核其可用；这里落库 pending 并提交，
   提交即释放锁。停用员工 / 成员的一方对同一行加排他锁，所以它要么等这条 pending 提交后将其吊销，
   要么先完成停用，让调用方的复核失败
2. 在 LiteLLM 签发（不持锁，避免长事务）
3. 加行锁复查后回写；签发期间令牌若已被吊销或被对账收尾，就删掉刚签发的 key
"""

from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.litellm_admin import LiteLLMAdmin, LiteLLMAdminError
from portal_api import audit, credit, rotation, token_guard
from portal_api.issue_policy import check_issue_policy
from portal_api.key_rules import approved_rules
from portal_api.models import ApiToken, TokenStatus
from portal_api.product_access import effective_models
from portal_api.projection import issue_key, token_snapshot
from portal_api.settings import Settings


@dataclass(frozen=True, slots=True)
class Issued:
    token: ApiToken
    plaintext: str


def upstream_error(exc: LiteLLMAdminError) -> HTTPException:
    return HTTPException(status.HTTP_502_BAD_GATEWAY, f"gateway projection failed ({exc.status})")


async def lock_token(session: AsyncSession, token_id: object) -> ApiToken:
    token = await session.get(ApiToken, token_id, with_for_update=True, populate_existing=True)
    if token is None:  # 令牌行不会被删除
        raise HTTPException(status.HTTP_404_NOT_FOUND, "token not found")
    return token


async def issue(
    session: AsyncSession,
    litellm: LiteLLMAdmin,
    actor: audit.Actor,
    token: ApiToken,
    *,
    daily_fuse_micros: int | None = None,
    plan: rotation.Rotation | None = None,
    settings: Settings | None = None,
) -> Issued:
    if (
        token.customer_org_id
        and not plan
        and await credit.restrict_new_access(session, token.customer_org_id)
    ):
        raise HTTPException(409, "账单已过付款期限，暂停新签令牌。请联系财务核销或申请宽限。")
    if token.customer_org_id:
        if not token.member_id:
            raise HTTPException(403, "客户令牌必须绑定有效成员")
        allowed = await effective_models(session, token.customer_org_id, token.member_id)
        if allowed is not None and (not allowed or set(token.models) - set(allowed)):
            raise HTTPException(403, "令牌申请超出持有人的产品授权范围")
    await check_issue_policy(session, token, actor)
    rules = await approved_rules(session)
    if not rules.valid(token.alias):
        raise HTTPException(
            422, f"令牌名不符合当前命名规范（{rules.style}），要求前缀 {rules.prefix or '不限'}"
        )
    if rules.pseudonym:
        token.portal_policy = {**(token.portal_policy or {}), "pseudonym": True}
    limits = rules.limits()
    if plan:
        for key, limit in plan.limits.items():
            limits[key] = min(limits.get(key, limit), limit)
    token.status = TokenStatus.PENDING
    session.add(token)
    await session.commit()

    try:
        issued = await issue_key(litellm, token, daily_fuse_micros=daily_fuse_micros, limits=limits)
    except LiteLLMAdminError as exc:
        # 失败不代表 LiteLLM 没建出 key（如超时）。先按 alias 清理可能的残留，
        # 清理成功才标记 failed；清理也失败则保持 pending，交给对账任务收尾
        try:
            orphan = await litellm.find_key_hash(str(token.id))
            if orphan:
                await litellm.delete_keys([orphan])
        except LiteLLMAdminError:
            raise upstream_error(exc) from exc
        locked = await lock_token(session, token.id)
        if locked.status == TokenStatus.PENDING:
            locked.status = TokenStatus.FAILED
            await audit.append(
                session,
                actor,
                "token.issue_failed",
                "api_token",
                str(locked.id),
                after=token_snapshot(locked),
                note=f"litellm {exc.status}" + ("; orphan key deleted" if orphan else ""),
            )
        await session.commit()
        raise upstream_error(exc) from exc

    old = await lock_token(session, plan.source) if plan else None
    locked = await lock_token(session, token.id)
    if locked.status != TokenStatus.PENDING:
        final_status = locked.status
        await session.rollback()
        try:
            await litellm.delete_keys([issued.key_hash])
        except LiteLLMAdminError as exc:
            raise upstream_error(exc) from exc
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"token became {final_status} during issuance"
        )
    if old and plan:
        try:
            old.expires_at = await rotation.cutoff(litellm, old, plan)
        except HTTPException as exc:
            try:
                await litellm.delete_keys([issued.key_hash])
                locked.status = TokenStatus.FAILED
            except LiteLLMAdminError:
                pass  # pending 保留给对账任务收尾
            await audit.append(
                session,
                actor,
                "token.rotation_failed",
                "api_token",
                str(old.id),
                after={"candidate": str(locked.id), "status": exc.status_code},
            )
            await session.commit()
            raise
        live = (
            await token_guard.contain(
                session,
                settings,
                old.id,
                "双钥轮换" if plan.seconds else "紧急换发",
                emergency=not plan.seconds,
                until=old.expires_at if plan.seconds else None,
            )
            if settings
            else None
        )
        await audit.append(
            session,
            actor,
            "token.rotate" if plan.seconds else "token.emergency_replace",
            "api_token",
            str(old.id),
            after={"replacement": str(locked.id), "cutoff": old.expires_at, "in_flight": live},
        )
    locked.status = TokenStatus.ACTIVE
    locked.litellm_key_hash = issued.key_hash
    await audit.append(
        session, actor, "token.issue", "api_token", str(locked.id), after=token_snapshot(locked)
    )
    await session.commit()
    return Issued(token=locked, plaintext=issued.plaintext)
