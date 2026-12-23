"""账本 API（方案 5.8）：客户组织的余额与分录，以及经审批的手工调账。

调账批准走通用审批（/api/v1/approvals/{id}/approve）；批准时在同一事务内入账。
"""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import select

from gw_domain.ledger import Account, customer_view
from portal_api import approvals, customer, ledger
from portal_api.api import (
    closing_routes,
    commerce_routes,
    digest_routes,
    offer_routes,
    point_routes,
)
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.schemas import ApprovalOut, BalanceOut, LedgerAdjustIn, LedgerEntryOut
from portal_api.models import Approval, LedgerAccount, LedgerEntry, LedgerTxn

router = APIRouter(prefix="/api/v1")
router.include_router(closing_routes.router)
router.include_router(point_routes.router)
router.include_router(commerce_routes.router)
router.include_router(offer_routes.router)
router.include_router(digest_routes.router)

_NAMES = {
    Account.ORG_PAID: "paid",
    Account.ORG_GIFTED: "gifted",
    Account.ORG_RECEIVABLE: "receivable",
    Account.ORG_REFUNDING: "refunding",
}


@router.get("/customer-orgs/{org_id}/balance", response_model=BalanceOut)
async def get_balance(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> BalanceOut:
    org = await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "ledger", "read")
    current = await ledger.balances(session, org_id)
    return BalanceOut(
        **ledger.balances_state(current),
        credit_limit_micros=org.credit_limit_micros,
        available_micros=current.available(org.credit_limit_micros),
    )


@router.get("/customer-orgs/{org_id}/ledger", response_model=list[LedgerEntryOut])
async def list_entries(
    org_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    limit: int = Query(default=100, ge=1, le=500),
    before: int | None = Query(default=None, description="分页：只返回 entry_id 小于它的分录"),
) -> list[dict[str, Any]]:
    await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "ledger", "read")
    query = (
        select(LedgerEntry, LedgerAccount.code, LedgerTxn)
        .join(LedgerAccount, LedgerAccount.id == LedgerEntry.account_id)
        .join(LedgerTxn, LedgerTxn.id == LedgerEntry.txn_id)
        .where(LedgerAccount.customer_org_id == org_id)
        .order_by(LedgerEntry.id.desc())
        .limit(limit)
    )
    if before is not None:
        query = query.where(LedgerEntry.id < before)
    out = []
    for entry, code, txn in await session.execute(query):
        account = Account(code)
        out.append(
            {
                "entry_id": entry.id,
                "txn_id": txn.id,
                "kind": txn.kind.value,
                "account": _NAMES[account],
                "delta_micros": customer_view(account, entry.amount_micros),
                "memo": txn.memo,
                "created_at": entry.created_at,
            }
        )
    return out


@router.post(
    "/customer-orgs/{org_id}/ledger-adjustments",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
async def request_adjustment(
    org_id: uuid.UUID,
    body: LedgerAdjustIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    await customer.load_org(session, org_id)
    await require(request, session, principal, None, *ledger.LEDGER_ADJUST.submit_permission)
    try:
        payload = approvals.parse_payload(
            ledger.LEDGER_ADJUST,
            body.model_dump(
                include={"account", "delta_micros", "memo", "statement_id", "statement_revision"},
                exclude_none=True,
            ),
        )
        if body.statement_id or body.statement_revision is not None:
            await require(request, session, principal, None, "statement", "read")
            await ledger.check_statement(
                session, org_id, ledger.LedgerAdjust.model_validate(body.model_dump())
            )
        approval = await approvals.submit(
            session, actor, ledger.LEDGER_ADJUST, str(org_id), payload, body.reason
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    await session.commit()
    return approval
