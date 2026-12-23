"""对公回单的临时登记与回收。订单和登记的移除在同一事务提交。

删除只能针对仍有登记且无订单引用的对象。即使 COMMIT 应答丢失或进程中断，也能据此
区分已提交回单和孤儿文件；清理失败保留登记，poll-payments 下次重试。
"""

import logging
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Protocol

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.payments import Channel, OrderStatus
from portal_api import audit
from portal_api.models import PaymentOrder, PendingVoucher
from portal_api.payments import limits, service

logger = logging.getLogger("portal_api.payments")


class VoucherStore(Protocol):
    async def put(self, key: str, body: bytes) -> None: ...
    async def delete(self, keys: Iterable[str]) -> int: ...


async def reclaim(
    session: AsyncSession,
    store: VoucherStore,
    *,
    key: str | None = None,
    now: datetime | None = None,
) -> int:
    """默认回收超过一小时的登记。指定 key 时仅立即回收该笔失败上传。调用方提交。"""
    cutoff = (now or datetime.now(UTC)) - timedelta(hours=1)
    pending = list(
        await session.scalars(
            select(PendingVoucher)
            .where(
                PendingVoucher.key == key
                if key is not None
                else PendingVoucher.created_at <= cutoff
            )
            .order_by(PendingVoucher.created_at)
            .with_for_update(skip_locked=True)
            .limit(100)
        )
    )
    if not pending:
        return 0
    keys = {item.key for item in pending}
    referenced = await session.scalars(
        select(PaymentOrder.voucher_key).where(PaymentOrder.voucher_key.in_(keys))
    )
    keys.difference_update(referenced)
    if keys:
        await store.delete(keys)
    for item in pending:
        await session.delete(item)
    return len(keys)


async def submit_transfer(
    session: AsyncSession,
    actor: audit.Actor,
    org_id: uuid.UUID,
    amount_micros: int,
    payer_note: str,
    store: VoucherStore,
    data: bytes,
) -> PaymentOrder:
    service.validate_amount(amount_micros)
    # 上传前提前拒绝超限请求。建单时仍在组织锁内复查。
    await limits.check_topup(session, actor, org_id, amount_micros, Channel.BANK_TRANSFER.value)
    order_id = uuid.uuid4()
    key = f"{org_id}/{order_id}"
    session.add(PendingVoucher(key=key))
    await session.commit()

    # 仅持有临时登记锁等待对象存储，避免回收与上传并发，不阻塞同组织其他交易。
    item = await session.get(PendingVoucher, key, with_for_update=True, populate_existing=True)
    if item is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "voucher upload expired")
    await store.put(key, data)
    try:
        order = await service.new_order(
            session,
            actor,
            org_id,
            Channel.BANK_TRANSFER,
            amount_micros,
            order_status=OrderStatus.SUBMITTED,
            voucher_key=key,
            payer_note=payer_note,
            order_id=order_id,
        )
        await session.delete(item)
        await session.commit()
        return order
    except Exception:
        try:
            await session.rollback()
            await reclaim(session, store, key=key)
            await session.commit()
        except Exception:
            logger.exception("voucher cleanup deferred to poll-payments for order %s", order_id)
        raise
