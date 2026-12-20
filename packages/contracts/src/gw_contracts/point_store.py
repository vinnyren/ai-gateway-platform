"""事务边界由调用方持有。按组织串行，批次只追加，余额由流水聚合。

资金记录是本地试运行的元对价，绝不投递支付、转账或现金调账。
"""

import json
import uuid
from calendar import monthrange
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from gw_contracts.bundles import BundleEvidence
from gw_contracts.ledger_store import Db
from gw_contracts.price_release import effective_version
from gw_domain.plans import BILLING_TZ, billing_date
from gw_domain.point_wallet import Batch, Entry, WalletError, allocate, value
from gw_domain.points import PointQuote
from gw_domain.price_book import PriceBook
from gw_domain.pricing import Usage


async def lock(db: Db, org: uuid.UUID) -> None:
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 39))"),
        {"name": f"points:{org}"},
    )


async def batches(db: Db, org: uuid.UUID) -> list[Batch]:
    rows = await db.execute(
        text("""
        SELECT b.id,b.source,b.unit,b.quantity,sum(e.units)::bigint remaining,
               b.price_micros,b.starts,b.expires,b.models,r.rate,r.id rate_id
        FROM point_batch b JOIN point_entry e ON (e.org,e.batch)=(b.org,b.id)
        JOIN point_txn t ON (b.org,b.id)=(t.org,t.key)
        JOIN point_rate r ON r.id=t.rate_id
        WHERE b.org=:org GROUP BY b.org,b.id,r.id
        ORDER BY b.starts DESC,b.id
    """),
        {"org": org},
    )
    return [Batch(**row) for row in rows.mappings()]


async def _rate(db: Db, version: int) -> tuple[int, int]:
    row = (
        await db.execute(
            text("""
        SELECT id, rate FROM point_rate WHERE since_version<=:version
        ORDER BY since_version DESC LIMIT 1
    """),
            {"version": version},
        )
    ).one()
    return row.id, row.rate


async def _start(
    db: Db,
    org: uuid.UUID,
    key: str,
    kind: str,
    body: dict[str, Any],
) -> bool:
    await lock(db, org)
    prior = (
        await db.execute(
            text("SELECT kind,body FROM point_txn WHERE org=:org AND key=:key"),
            {"org": org, "key": key},
        )
    ).first()
    if prior:
        if prior.kind != kind or prior.body != body:
            raise WalletError("请求号已被其他操作占用")
        return False
    if await db.scalar(
        text("SELECT 1 FROM point_check WHERE org=:org AND mismatches>0 LIMIT 1"), {"org": org}
    ):
        raise WalletError("点点账户对账存在差异，已冻结")
    return True


async def _post(
    db: Db,
    org: uuid.UUID,
    key: str,
    kind: str,
    version: int,
    rate_id: int,
    at: datetime,
    body: dict[str, Any],
    entries: list[Entry],
    *,
    batch: Batch | None = None,
    funds: int | None = None,
    quote: PointQuote | None = None,
) -> None:
    params = {"org": org, "key": key}
    await db.execute(
        text("""
        INSERT INTO point_txn(org,key,kind,at,version,rate_id,body,quote)
        VALUES (:org,:key,:kind,:at,:v,:r,cast(:body AS jsonb),cast(:quote AS jsonb))
    """),
        {
            **params,
            "kind": kind,
            "at": at,
            "v": version,
            "r": rate_id,
            "body": json.dumps(body),
            "quote": json.dumps(asdict(quote)) if quote else None,
        },
    )
    if batch:
        await db.execute(
            text("""
            INSERT INTO point_batch(org,id,source,unit,quantity,price_micros,starts,expires,models)
            VALUES (:org,:id,:source,:unit,:quantity,:price_micros,:starts,:expires,:models)
        """),
            {"org": org, **asdict(batch)},
        )
    if entries:
        await db.execute(
            text("""
            INSERT INTO point_entry(org,key,batch,units,covered)
            VALUES (:org,:key,:batch,:units,:covered)
        """),
            [{**params, **asdict(e)} for e in entries],
        )
    if funds is not None:
        await db.execute(
            text("INSERT INTO point_funds(org,key,micros) VALUES (:org,:key,:amount)"),
            {**params, "amount": funds},
        )
    if quote is not None:
        await db.execute(
            text("INSERT INTO point_rounding(org,key,residue) VALUES (:org,:key,:tail)"),
            {**params, "tail": Decimal(quote.residue)},
        )


def period_end(at: datetime, months: int) -> datetime:
    start = at.astimezone(BILLING_TZ)
    year, month = divmod(start.year * 12 + start.month - 1 + months, 12)
    return start.replace(
        year=year, month=month + 1, day=min(start.day, monthrange(year, month + 1)[1])
    )


@dataclass(frozen=True, slots=True)
class Order:
    kind: str
    version: int
    units: int = 0
    unit: str = "points"
    price_micros: int = 0
    months: int = 1
    days: int = 30
    batch: str = ""
    model: str = "*"
    name: str = ""
    trial_days: int = 0
    models: list[str] | None = None


def _order(
    key: str,
    order: Order,
    lots: list[Batch],
    at: datetime,
    rate: int,
    rate_id: int,
) -> tuple[list[Entry], Batch | None, int | None]:
    entries: list[Entry] = []
    units, source = order.units, order.kind
    target = next((b for b in lots if b.id == order.batch), None)
    if source in ("refund", "cancel", "upgrade", "renew", "downgrade"):
        if not target or not target.active(at):
            raise WalletError("未找到有效的原批次")
        if source == "refund":
            return [Entry(target.id, -units)], None, -target.refund(units)
        if target.source != "plan":
            raise WalletError("非套餐批次")
        if source == "cancel":
            if not target.remaining:
                raise WalletError("已用完的套餐无可退额度")
            return [Entry(target.id, -target.remaining)], None, -target.unused_credit
    if units <= 0 or order.unit not in ("points", "requests", "tokens"):
        raise WalletError("额度和单位无效")
    starts = at
    expires: datetime | None = None
    funds: int | None = None
    price = 0
    models = ["*"]
    if source in ("paid", "gift"):
        if order.unit != "points":
            raise WalletError("付费和赠送批次须以点点计量")
        if source == "gift":
            if order.days <= 0:
                raise WalletError("赠点有效期无效")
            expires = starts + timedelta(days=order.days)
        else:
            if (units * 10000) % rate:
                raise WalletError("折合微元不是整数，请调整点数")
            funds = price = value(units, rate)
    elif source in ("plan", "renew", "downgrade", "upgrade", "addon"):
        if order.months not in (1, 3, 12) or order.price_micros < 0:
            raise WalletError("周期或套餐金额无效")
        models = order.models or [order.model]
        funds = price = order.price_micros
        if source in ("renew", "downgrade"):
            assert target and target.expires
            starts = target.expires
            if source == "downgrade" and price >= target.price_micros:
                raise WalletError("降级后的价格须更低")
            if source == "renew" and (
                target.unit,
                target.quantity,
                target.price_micros,
                target.models,
            ) != (order.unit, units, price, models):
                raise WalletError("续订必须沿用原额度、单位、价格和模型")
        if source == "upgrade":
            assert target
            if price <= target.price_micros:
                raise WalletError("升级须选择更高价格的套餐")
            funds -= target.upgrade_credit(at)
            if target.remaining:
                entries.append(Entry(target.id, -target.remaining))
        expires = (
            starts + timedelta(days=order.trial_days)
            if order.trial_days
            else period_end(starts, order.months)
        )
        if source != "addon":
            for lot in lots:
                if lot.source != "plan" or not lot.expires:
                    continue
                if source == "upgrade" and lot.id == order.batch:
                    continue
                if lot.starts < expires and lot.expires > starts and lot.remaining:
                    raise WalletError("该周期已存在套餐，请检查升级或续订安排")
            source = "plan"
    else:
        raise WalletError("未知点点操作")
    batch = Batch(
        key, source, order.unit, units, units, price, starts, expires, models, rate, rate_id
    )
    entries.append(Entry(key, units))
    return entries, batch, funds


async def order(
    db: Db,
    org: uuid.UUID,
    key: str,
    request: Order,
    at: datetime,
) -> bool:
    body = asdict(request)
    if not await _start(db, org, key, request.kind, body):
        return False
    if request.kind in ("upgrade", "renew", "downgrade", "cancel") and await db.scalar(
        text("""
        SELECT 1 FROM point_txn WHERE org=:org AND kind IN ('cancel','upgrade')
        AND body->>'batch'=:old
        """),
        {"org": org, "old": request.batch},
    ):
        raise WalletError("原订阅已结束")
    if request.kind in ("upgrade", "refund", "cancel"):
        await require_drained(db, org)
    latest = await effective_version(db, org)
    if request.version != latest:
        raise WalletError("价目已变更，请刷新后确认")
    rate_id, rate = await _rate(db, request.version)
    lots = await batches(db, org)
    entries, batch, funds = _order(key, request, lots, at, rate, rate_id)
    if request.kind in ("refund", "cancel"):
        rate_id = next(b.rate_id for b in lots if b.id == request.batch)
    await _post(
        db,
        org,
        key,
        request.kind,
        request.version,
        rate_id,
        at,
        body,
        entries,
        batch=batch,
        funds=funds,
    )
    return True


async def require_drained(db: Db, org: uuid.UUID) -> None:
    if await db.scalar(
        text("""
        SELECT 1 FROM point_policy WHERE org=:org AND (enabled OR revision<>synced OR held>0)
    """),
        {"org": org},
    ):
        raise WalletError("请先在点点账户关闭预扣，待同步且在途请求结清后操作")


async def consume(
    db: Db,
    org: uuid.UUID,
    key: str,
    version: int,
    quote: PointQuote,
    model: str,
    tokens: int,
    at: datetime,
    *,
    trial: bool = False,
    bundle: BundleEvidence | None = None,
    reserved: dict[str, int] | None = None,
    addon_first: bool = False,
    usage: dict[str, int],
    group: str,
    channel: str,
    succeeded: bool,
) -> bool:
    kind = "trial" if trial else "usage"
    body = {
        "version": version,
        "model": model,
        "tokens": tokens,
        "usage": usage,
        "channel": channel,
        "group": group,
        "succeeded": succeeded,
    }
    if bundle:
        body["bundle"] = bundle.model_dump(mode="json")
    if reserved is not None:
        body.update(reserved=reserved, addon_first=addon_first)
    if not await _start(db, org, key, kind, body):
        return False
    rate_id, rate = await _rate(db, version)
    if rate != quote.points_per_yuan:
        raise WalletError("计量汇率与价目不符")
    if trial:
        await require_drained(db, org)
    charged = int(Decimal(quote.charged) * 100)
    entries = allocate(
        await batches(db, org),
        at,
        model,
        tokens,
        charged,
        reserved=reserved,
        addon_first=addon_first,
    )
    await _post(db, org, key, kind, version, rate_id, at, body, entries, quote=quote)
    return True


async def expire(db: Db, org: uuid.UUID, at: datetime) -> int:
    await lock(db, org)
    # 预扣期间的到期批次须保留至在途调用结清，网关已按到期时刻停止新分配。
    # 不用 PostgreSQL 的 -infinity 表示暂停。驱动可能把它解码成无时区的 datetime.min。
    policy = (
        await db.execute(
            text("""
        SELECT held, revision, synced, enabled, observed_at FROM point_policy WHERE org=:org
        """),
            {"org": org},
        )
    ).one_or_none()
    if policy and (
        policy.held
        or policy.revision != policy.synced
        or (policy.enabled and not policy.observed_at)
    ):
        return 0
    last_safe = policy.observed_at if policy and policy.enabled else None
    count = 0
    for b in await batches(db, org):
        if last_safe and b.expires and b.expires > last_safe:
            continue
        if b.expires and b.expires <= at and b.remaining > 0:
            key = f"expiry:{b.id}"
            version = await db.scalar(
                text("SELECT version FROM point_txn WHERE org=:org AND key=:id"),
                {"org": org, "id": b.id},
            )
            await _post(
                db, org, key, "expiry", int(version), b.rate_id, at, {}, [Entry(b.id, -b.remaining)]
            )
            count += 1
    return count


@dataclass(frozen=True, slots=True)
class PointCheck:
    transactions: int
    measured: int
    funds_micros: int
    residue: str
    discrepancies: list[str]


async def reconcile(db: Db, org: uuid.UUID, at: datetime, *, save: bool = False) -> PointCheck:
    """从原始订单及计量重放每笔分摊，对照批次、资金、汇率和尾差。"""
    await lock(db, org)
    lots = {b.id: b for b in await batches(db, org)}
    movements: dict[str, list[Entry]] = {}
    for e in await db.execute(text("SELECT * FROM point_entry WHERE org=:org"), {"org": org}):
        movements.setdefault(e.key, []).append(Entry(e.batch, e.units, e.covered))
    seen: dict[str, Batch] = {}
    errors: list[str] = []
    measured = total = funds_total = 0
    books: dict[int, PriceBook] = {}
    rows = await db.execute(
        text("""
        SELECT t.*,f.micros,r.residue,fx.rate,fx.id fx_id,
               u.point_quote,u.price_version,u.bill_micros,u.ledger_txn_id,u.usage,
               u.model,u.channel_id,u.price_tier,u.succeeded,u.budget_at,archive.archived_at
        FROM point_txn t
        LEFT JOIN point_funds f USING(org,key)
        LEFT JOIN point_rounding r USING(org,key)
        JOIN LATERAL (SELECT * FROM point_rate
             WHERE since_version<=t.version ORDER BY since_version DESC LIMIT 1) fx ON true
        LEFT JOIN point_archived archive ON archive.org=t.org AND archive.key=t.key
        LEFT JOIN usage_record u ON u.settle_key=t.key AND u.customer_org_id=t.org
        WHERE t.org=:org ORDER BY t.seq
    """),
        {"org": org},
    )
    for row in rows:
        total += 1
        key, kind, body = row.key, row.kind, row.body
        actual = movements.get(key, [])
        funds_total += row.micros or 0
        funds = None
        grant = None
        rid = row.fx_id
        try:
            if kind in ("usage", "trial"):
                if kind == "usage":
                    measured += 1
                    if not (row.archived_at and row.bill_micros is None) and not (
                        row.bill_micros == 0
                        and row.ledger_txn_id is None
                        and row.price_version == row.version
                        and row.model == body["model"]
                        and row.usage == body["usage"]
                        and row.channel_id == body["channel"]
                        and row.price_tier == body["group"]
                        and row.succeeded == body["succeeded"]
                        and row.budget_at == row.at
                        and row.point_quote == {**row.quote, "wallet": True}
                    ):
                        raise WalletError("计量与点账不符")
                if row.version not in books:
                    books[row.version] = PriceBook.parse(
                        await db.scalar(
                            text("SELECT content FROM price_book WHERE version=:v"),
                            {"v": row.version},
                        )
                    )
                book = books[row.version]
                usage = Usage(**body["usage"])
                rule = book.sell_rule(body["model"], body["group"], str(org))
                if rule is None:
                    raise WalletError("模型没有定价")
                quote = book.points.convert(
                    BundleEvidence.model_validate(body["bundle"]).sale(
                        rule.per_request, body["succeeded"]
                    )
                    if body.get("bundle")
                    else book.billing.amount(rule, usage, body["succeeded"]),
                    model=body["model"],
                    channel=body["channel"],
                    group=body["group"],
                    at=row.at,
                    tokens=usage.total_tokens,
                )
                if (
                    row.quote != json.loads(json.dumps(asdict(quote)))
                    or row.residue != Decimal(quote.residue)
                    or quote.points_per_yuan != row.rate
                ):
                    raise WalletError("汇率、报价或尾差不符")
                expected = allocate(
                    list(seen.values()),
                    row.at,
                    body["model"],
                    usage.total_tokens,
                    int(Decimal(quote.charged) * 100),
                    reserved=body.get("reserved"),
                    addon_first=body.get("addon_first", False),
                )
            elif kind == "expiry":
                target = seen[actual[0].batch]
                if target.expires is None or target.expires > row.at:
                    raise WalletError("未到期")
                expected = [Entry(target.id, -target.remaining)]
                rid = target.rate_id
            else:
                expected, grant, funds = _order(
                    key, Order(**body), list(seen.values()), row.at, row.rate, row.fx_id
                )
                if kind in ("refund", "cancel"):
                    rid = seen[body["batch"]].rate_id
                if body["kind"] != kind or body["version"] != row.version:
                    raise WalletError("原始订单不符")
            if grant:
                seen[key] = replace(grant, remaining=0)
            if (
                set(expected) != set(actual)
                or funds != row.micros
                or rid != row.rate_id
                or (kind not in ("trial", "usage") and (row.quote or row.residue is not None))
            ):
                raise WalletError("分账或资金差异")
            for entry in actual:
                lot = seen[entry.batch]
                seen[lot.id] = replace(lot, remaining=lot.remaining + entry.units)
        except (ValueError, KeyError, TypeError, IndexError):
            errors.append(key)
    errors.extend(k for k, b in lots.items() if seen.get(k) != b and k not in errors)
    orphaned = await db.scalars(
        text("""
        SELECT settle_key FROM usage_record u WHERE customer_org_id=:org
        AND u.point_quote->>'wallet'='true' AND NOT EXISTS (
            SELECT 1 FROM point_txn t WHERE t.org=:org AND t.key=u.settle_key AND t.kind='usage')
    """),
        {"org": org},
    )
    errors.extend(orphaned)
    unbalanced = await db.scalars(
        text("""
        SELECT f.key FROM point_funds f
        LEFT JOIN point_payment p USING(org,key)
        LEFT JOIN ledger_txn l ON l.id=p.ledger_txn_id
        LEFT JOIN ledger_entry e ON e.txn_id=l.id
        LEFT JOIN ledger_account a ON a.id=e.account_id
        WHERE f.org=:org AND (p.ledger_txn_id IS NOT NULL OR
              ((f.key LIKE 'wallet-plan:%' OR f.key LIKE 'wallet-refill:%') AND f.micros<>0))
        GROUP BY f.org,f.key,f.micros,l.id
        HAVING l.customer_org_id IS DISTINCT FROM f.org OR l.kind<>'plan_purchase'
          OR sum(e.amount_micros) FILTER (WHERE a.code='org_paid' AND a.customer_org_id=f.org)
             IS DISTINCT FROM f.micros
          OR sum(e.amount_micros) FILTER (WHERE a.code='revenue') IS DISTINCT FROM -f.micros
    """),
        {"org": org},
    )
    errors.extend(k for k in unbalanced if k not in errors)
    if save:
        await db.execute(
            text("""
            INSERT INTO point_check(org,day,mismatches) VALUES(:org,:day,:n)
            ON CONFLICT(org,day) DO UPDATE SET mismatches=excluded.mismatches,checked_at=now()
        """),
            {"org": org, "day": billing_date(at), "n": len(errors)},
        )
    residue = await db.scalar(
        text("SELECT coalesce(sum(residue),0)::text FROM point_rounding WHERE org=:org"),
        {"org": org},
    )
    return PointCheck(total, measured, funds_total, str(residue), errors)
