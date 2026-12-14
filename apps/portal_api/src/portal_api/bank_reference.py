"""银行流水号的全局唯一（方案 5.8、5.9）：一笔到账只能用于对公转账入账或账单核销之一，且只用一次。

两条入账路径各自锁的是自己的行（支付单、账单），两张表上的唯一约束也只管各自表内，所以「先查
再写」在并发下不够：两个复核同时通过存在性检查，各自提交，一笔到账就被记成余额和还款两份。
这里按流水号取事务级 advisory 锁，两条路径在检查前都先拿同一把锁；锁随事务提交或回滚释放，
后到的事务在 READ COMMITTED 下能看到先到者已提交的记录。
"""

import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.payments import Channel
from portal_api.models import PaymentOrder, StatementPayment

# advisory 锁的命名空间（两参数形式的第一个参数），与审计链等其他 advisory 锁区分
_LOCK_NAMESPACE = 0x6277_7266  # "bwrf"


async def lock(session: AsyncSession, reference: str) -> None:
    """在当前事务内独占该流水号，直到提交或回滚。"""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:ns, hashtext(:ref))"),
        {"ns": _LOCK_NAMESPACE, "ref": reference},
    )


async def used(
    session: AsyncSession, reference: str, *, except_order: uuid.UUID | None = None
) -> bool:
    """流水号是否已用于对公转账入账（不算 except_order 自己）或账单核销。须先 lock。"""
    query = select(PaymentOrder.id).where(
        PaymentOrder.channel == Channel.BANK_TRANSFER.value,
        PaymentOrder.provider_trade_no == reference,
    )
    if except_order is not None:
        query = query.where(PaymentOrder.id != except_order)
    if await session.scalar(query) is not None:
        return True
    taken = await session.scalar(
        select(StatementPayment.id).where(StatementPayment.bank_reference == reference)
    )
    return taken is not None


async def claim(
    session: AsyncSession, reference: str, *, except_order: uuid.UUID | None = None
) -> bool:
    """加锁并检查；返回 True 表示可以使用（调用方在同一事务里写入后提交）。"""
    await lock(session, reference)
    return not await used(session, reference, except_order=except_order)
