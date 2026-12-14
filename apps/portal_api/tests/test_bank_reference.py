"""银行流水号跨两条入账路径串行（对公转账入账、账单核销共用一把锁）。"""

import asyncio
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api import bank_reference
from portal_api.models import CustomerOrg, PaymentOrder


async def test_second_claim_waits_and_then_sees_the_first(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """两个复核同时用同一流水号：后到的等先到的提交，然后看到流水号已被占用。"""
    org = uuid.uuid4()
    async with sessionmaker() as session, session.begin():
        session.add(CustomerOrg(id=org, name="o"))

    async def second() -> bool:
        async with sessionmaker() as session, session.begin():
            return await bank_reference.claim(session, "BANK-RACE")

    async with sessionmaker() as first:
        async with first.begin():
            assert await bank_reference.claim(first, "BANK-RACE")
            waiting = asyncio.create_task(second())
            await asyncio.sleep(0.5)
            assert not waiting.done()  # 被流水号锁挡住，而不是各自通过检查
            first.add(
                PaymentOrder(
                    out_trade_no="GW-RACE",
                    customer_org_id=org,
                    channel="bank_transfer",
                    amount_micros=1_000_000,
                    status="submitted",
                    provider_trade_no="BANK-RACE",
                    created_by="t",
                )
            )
        assert await waiting is False

    # 不同流水号互不影响；同一张单复核自己的流水号不算占用
    async with sessionmaker() as session, session.begin():
        assert await bank_reference.claim(session, "BANK-OTHER")
        order = await session.scalar(
            select(PaymentOrder.id).where(PaymentOrder.out_trade_no == "GW-RACE")
        )
        assert order is not None
        assert await bank_reference.claim(session, "BANK-RACE", except_order=order)
