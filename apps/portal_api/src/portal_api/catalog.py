"""模型广场（方案 5.16、cleanroom/marketplace.md）：价目表 × 运营维护的展示信息。

广场上的价格与网关结算用同一个函数（PriceBook.sell_rule）从当前价目表算出，不另存一份。
"""

import uuid

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.catalog import ComplianceLevel
from gw_domain.price_book import PriceBook, rule_to_spec
from portal_api.api.schemas import MarketplaceModelOut, MarketplaceOut, SellPriceOut
from portal_api.catalog_release import ProductSpec, exposure
from portal_api.models import Channel, ChannelStatus, ModelListing
from portal_api.price_book import latest


async def marketplace(
    session: AsyncSession,
    tier: str,
    org_id: uuid.UUID | None = None,
    *,
    deployed: set[tuple[str, str]] | None = None,
) -> MarketplaceOut:
    """tier 等级（及该客户组织的专属价）下可调用的模型与售价；hidden 的模型不列出。"""
    row = await latest(session, org_id)
    if row is None:
        return MarketplaceOut(price_version=None, price_tier=tier, models=[])
    book = PriceBook.parse(row.content)
    listings = {item.model: item for item in await session.scalars(select(ModelListing))}
    # 仅公开接口参数，避免读取密钥、渠道地址等内部字段。同一组的上限取最小值。
    query = (
        select(
            Channel.model,
            Channel.model_kind,
            func.min(Channel.context_tokens).label("context_tokens"),
            func.min(Channel.dimensions).label("dimensions"),
            func.min(Channel.max_documents).label("max_documents"),
        )
        .where(
            Channel.status == ChannelStatus.ACTIVE,
            Channel.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT,
            Channel.secret_expires_at.is_(None) | (Channel.secret_expires_at > func.now()),
        )
        .group_by(Channel.model, Channel.model_kind)
    )
    if deployed is not None:
        from sqlalchemy import tuple_

        query = query.where(
            tuple_(Channel.name, Channel.model).in_(deployed),
            Channel.projected_at.is_not(None),
            Channel.projection_error.is_(None),
        )
    groups = {r.model: r for r in await session.execute(query)}
    org = str(org_id) if org_id is not None else None
    exclusive = book.exclusive.get(org, {}) if org is not None else {}
    entries: list[tuple[int, str, MarketplaceModelOut]] = []
    published = {
        r.model: r
        for r in (
            await session.execute(
                text(
                    "SELECT model,legacy,live FROM catalog_release WHERE legacy OR live IS NOT NULL"
                )
            )
        ).mappings()
    }
    for model in book.models:
        entry = published.get(model)
        if session.info.get("real_gateway") and (
            model not in groups or not entry or not entry.live
        ):
            continue
        if not entry or model.startswith("exp/"):
            continue
        spec_product = ProductSpec.model_validate(entry.live) if entry.live else None
        if spec_product:
            if not exposure(model, spec_product, org_id) or model not in groups:
                continue
            if any(name not in groups for name in spec_product.members):
                continue
        listing = spec_product.listing if spec_product else listings.get(model)
        if listing is not None and listing.hidden:
            continue
        rule = book.sell_rule(model, tier, org)
        if rule is None:
            continue
        group = groups.get(model)
        caps = list(listing.capabilities) if listing else []
        context = listing.context_tokens if listing else None
        if group is not None:
            mode = group.model_kind.mode
            if mode == "chat":
                caps = list(
                    dict.fromkeys(
                        [
                            "chat",
                            *(
                                c
                                for c in caps
                                if c
                                not in (
                                    "rerank",
                                    "embedding",
                                    "image_generation",
                                    "audio_transcription",
                                )
                            ),
                        ]
                    )
                )
            else:
                caps = [mode]
            context = (
                min(group.context_tokens, context)
                if group.context_tokens and context
                else (group.context_tokens or context)
            )
        spec = rule_to_spec(rule)
        spec.pop("currency")
        if spec_product and spec_product.kind == "bundle":
            if not rule.per_request:
                continue
            spec.update(
                input=0, output=0, cache_read=None, cache_write=None, reasoning=None, tiers=[]
            )
        entries.append(
            (
                listing.sort_order if listing else 0,
                model,
                MarketplaceModelOut(
                    model=model,
                    inputs=list(spec_product.inputs) if spec_product else [],
                    outputs=list(spec_product.outputs) if spec_product else [],
                    product_kind=spec_product.kind if spec_product else None,
                    release_version=spec_product.version if spec_product else None,
                    announcement=spec_product.announcement if spec_product else None,
                    members=spec_product.members if spec_product else [],
                    max_output=spec_product.max_output if spec_product else None,
                    languages=list(spec_product.languages) if spec_product else [],
                    documentation=spec_product.documentation if spec_product else None,
                    plan_code=spec_product.plan_code if spec_product else None,
                    display_name=listing.display_name if listing else model,
                    vendor=listing.vendor if listing else None,
                    description=listing.description if listing else "",
                    model_kind=group.model_kind if group else None,
                    dimensions=group.dimensions if group else None,
                    max_documents=group.max_documents if group else None,
                    context_tokens=context,
                    capabilities=caps,
                    price=SellPriceOut.model_validate(spec),
                    exclusive=model in exclusive,
                ),
            )
        )
    entries.sort(key=lambda e: (e[0], e[1]))
    return MarketplaceOut(
        price_version=row.version, price_tier=tier, models=[e[2] for e in entries]
    )
