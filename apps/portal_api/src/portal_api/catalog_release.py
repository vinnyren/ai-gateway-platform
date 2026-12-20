"""目录发布的受控版本。报价来自已审批价目，供给证据来自渠道实际读回。"""

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.bundles import BundleConfig
from gw_contracts.publication import Publication
from gw_domain.catalog import ComplianceLevel
from gw_domain.price_book import DEFAULT_TIER, PriceBook, rule_to_spec
from portal_api import audit, price_book
from portal_api.api.schemas import ModelListingIn
from portal_api.models import Channel, ChannelStatus, ModelListing, Plan
from portal_api.probes import service
from portal_api.release_models import ReleaseBinding
from portal_api.settings import match_hosted


class ProductSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["single", "bundle", "plan"] = "single"
    version: str = Field(max_length=80, default="")
    members: list[str] = Field(default_factory=list, max_length=32)
    plan_code: str = Field(default="", max_length=64)
    threshold_bps: int = Field(default=-1500, ge=-10000, le=0)
    combination: Literal["router", "pipeline", "ensemble"] = "router"
    fallback: list[Literal["pack", "points", "block"]] = Field(default=["block"], max_length=3)
    rollout: int = Field(default=100, ge=1, le=100)
    audience: Literal["public", "customers", "preview"] = "public"
    announcement: str = Field(default="", max_length=600)
    migration: str = Field(default="", max_length=600)
    successor: str = Field(default="", max_length=200)
    contract_ref: str = Field(default="", max_length=160)
    release_notes: str = Field(default="", max_length=500)
    documentation: str = Field(default="", max_length=500)
    price_version: int = Field(ge=0)
    max_output: int | None = Field(default=None, ge=1, le=10000000)
    inputs: list[Literal["text", "image", "audio", "documents"]] = Field(
        default=["text"], max_length=4
    )
    outputs: list[Literal["text", "audio", "vector", "scores", "image"]] = Field(
        default=["text"], max_length=4
    )
    languages: list[Literal["zh", "en", "ja", "multilingual"]] = Field(
        default_factory=list, max_length=4
    )
    listing: ModelListingIn


class Feed(BaseModel):
    channel: str
    model: str
    version: str
    kind: str
    mode: str
    limits: int | None
    status: str
    reason: str
    evidence: str


class ProductLine(BaseModel):
    model: str
    price_in: int | None
    price_out: int | None
    price_fixed: int | None
    price_hit: int | None
    price_fill: int | None
    revision: int = 0
    legacy: bool = False
    status: str = "idle"
    author: str | None = None
    reviewer: str | None = None
    message: str | None = None
    updated_at: datetime | None = None
    live: ProductSpec | None = None
    draft: ProductSpec | None = None
    feeds: list[Feed] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    live_problems: list[str] = Field(default_factory=list)


class PlanOption(BaseModel):
    code: str
    name: str
    days: int
    price_micros: int
    members: list[str]
    limits: list[str]


class ProductDesk(BaseModel):
    version: int
    points_per_yuan: int
    lines: list[ProductLine]
    plans: list[PlanOption]


class ProductChange(BaseModel, extra="forbid"):
    model: str = Field(min_length=1, max_length=200)
    revision: int = Field(ge=0)
    action: Literal["check", "save", "submit", "approve", "reject", "withdraw", "retire"]
    spec: ProductSpec | None = None
    note: str = Field(min_length=1, max_length=500, pattern=r"\S")


async def feed(
    session: AsyncSession, c: Channel, b: ReleaseBinding | None, price_version: int
) -> Feed:
    now = datetime.now(UTC)
    mode = c.model_kind.mode
    evidence = ""
    verified_artifact = False
    if c.status != ChannelStatus.ACTIVE:
        reason = "渠道已停用"
    elif c.secret_expires_at and c.secret_expires_at <= now:
        reason = "凭据已到期"
    elif c.projection_error or not c.projected_at:
        reason = "网关投影尚未成功"
    elif not b or not b.observed or not b.read_at:
        reason = "尚未绑定共享连接或未完成回读"
    elif not b.trial or not b.trial.get("ok") or b.candidate != c.upstream_model:
        reason = "当前上游版本缺少通过的试跑"
    elif session.info.get("real_gateway") and b.trial.get("simulated") is not False:
        reason = "正式部署须重新执行真实试跑"
    elif b.price_version != price_version:
        reason = "试跑使用了旧价目，请在当前价格下重新试跑"
    elif not b.trial.get("checked_at") or datetime.fromisoformat(
        b.trial["checked_at"]
    ) < now - timedelta(days=7):
        reason = "试跑已超过七天"
    elif not b.trial.get("estimated_micros") and b.trial.get("estimated_micros") != 0:
        reason = "试跑缺少计费证据"
    elif b.stage not in ("live", "stable"):
        reason = "渠道仍在测试组或灰度中"
    else:
        reason = ""
        evidence = str(b.revision)
        if mode == "chat":
            board = await service.board(session, c, now)
            local = match_hosted(
                session.info.get("local_artifacts", ()), c.base_url, c.upstream_model
            )
            verified_artifact = bool(
                local
                and not board.profile
                and not board.pending
                and not board.reviewed
                and not board.awaiting
                and b.trial.get("simulated") is False
                and c.base_url == local.base_url
                and c.upstream_model == local.model
                and b.trial.get("artifact_digest") == local.digest
            )
            if verified_artifact and local is not None:
                evidence += ":local:" + local.digest
            elif board.admission != "eligible":
                reason = {
                    "expired": "缺少有效的正式验真基线",
                    "sandbox": "沙箱不能作为正式验真",
                    "hold": "存在未解决的验真异常",
                    "awaiting": "待完成全量探针",
                }.get(board.admission, "待验真")
            evidence += ":" + str(board.revision)
    return Feed(
        channel=c.name,
        model=c.model,
        version=c.upstream_model,
        kind=c.model_kind.value,
        mode=mode,
        limits=c.context_tokens,
        status="blocked" if reason else "ready",
        reason=reason
        or (
            "本机部署 · 权重核对及真实试跑通过，未作厂商验真"
            if verified_artifact
            else "试跑与回读通过"
        ),
        evidence=evidence,
    )


def checks(desk: ProductDesk, model: str, spec: ProductSpec) -> list[str]:
    issues = []
    lines = {r.model: r for r in desk.lines}
    line = lines[model]
    if spec.price_version != desk.version or not desk.version:
        issues.append("价目版本已变化，请重新绑定")
    if line.price_in is None:
        issues.append("缺少当前标准售价")
    if not spec.version or not spec.announcement or not spec.release_notes:
        issues.append("填写发布版本、变更说明和客户公告")
    if spec.documentation and not spec.documentation.startswith("https://"):
        issues.append("文档链接必须为 HTTPS 地址")
    if (
        spec.listing.hidden
        or not spec.listing.display_name.strip()
        or not spec.listing.vendor.strip()
    ):
        issues.append("展示名称、厂商为必填项，发布时不可隐藏")
    inputs, outputs = set(spec.inputs), set(spec.outputs)
    caps = set(spec.listing.capabilities)
    if len(inputs) != len(spec.inputs) or len(outputs) != len(spec.outputs):
        issues.append("输入和输出模态不可重复")
    if "image_generation" in caps:
        if inputs != {"text"} or outputs != {"image"}:
            issues.append("图片生成须使用文本输入和图片输出")
    elif "audio_transcription" in caps:
        if inputs != {"audio"} or outputs != {"text"}:
            issues.append("转写须使用音频输入和文本输出")
    elif "embedding" in caps:
        if inputs != {"text"} or outputs != {"vector"}:
            issues.append("向量模型须设置文本输入和向量输出")
    elif "rerank" in caps:
        if inputs != {"text", "documents"} or outputs != {"scores"}:
            issues.append("重排须设置查询文本、文档列表输入和相关性评分输出")
    else:
        if (
            "text" not in inputs
            or "text" not in outputs
            or "documents" in inputs
            or outputs - {"text", "audio"}
        ):
            issues.append("对话模型需要文本输入和输出，不可声明重排或向量协议")
        if ("image" in inputs) != ("vision" in caps):
            issues.append("图片输入和图像理解需同时设置")
        if ("audio" in inputs | outputs) != ("audio" in caps):
            issues.append("音频模态和语音能力需同时设置")
    if not spec.listing.capabilities:
        issues.append("请声明模型能力")
    if not spec.contract_ref:
        issues.append("填写授权或供给合同凭据编号")
    names = spec.members
    if len(set(names)) != len(names) or model in names:
        issues.append("成员不能重复或引用商品本身")
    if spec.kind == "single" and (names or spec.plan_code):
        issues.append("单模型不可附带成员或套餐")
    if spec.kind == "bundle" and (len(names) < 2 or not line.price_fixed or spec.plan_code):
        issues.append("组合需至少两个成员、独立可试跑的组合别名及按次售价")
    if spec.kind == "bundle":
        if (
            inputs != {"text"}
            or outputs != {"text"}
            or caps.intersection({"tools", "audio", "vision"})
        ):
            issues.append("组合仅支持非流式文本对话，不可声明工具或其他模态")
        if (
            line.live
            and line.live.version == spec.version
            and (line.live.members != names or spec.combination != line.live.combination)
        ):
            issues.append("成员或组合方式变更后请更新发布版本及公告")
        for other in desk.lines:
            if other.live and other.live.kind == "bundle" and model in other.live.members:
                issues.append(f"当前模型仍属于 {other.model}，暂不可改为组合")
    if spec.kind == "plan":
        plan = next((p for p in desk.plans if p.code == spec.plan_code), None)
        if not plan or not names or set(names) != set(plan.members) or "*" in names:
            issues.append("请选择成员范围明确且与授权模型完全匹配的在售套餐")
        if (
            not spec.fallback
            or len(set(spec.fallback)) != len(spec.fallback)
            or spec.fallback[-1] != "block"
        ):
            issues.append("兜底链应无重复并以拦截结束")
    for name in dict.fromkeys([model, *names]):
        target = lines.get(name)
        if not target or target.price_in is None or not target.feeds:
            issues.append(f"{name} 缺少有效定价或授权渠道")
            continue
        if spec.kind == "bundle" and name != model and target.live and target.live.kind == "bundle":
            issues.append(f"{name} 已是组合，不能再作为成员")
        for item in target.feeds:
            if spec.kind == "bundle" and item.mode != "chat":
                issues.append(f"{name} 仅支持对话渠道参与组合")
            if ":local:" in item.evidence and spec.audience == "public":
                issues.append("本机权重仅可向已登录的本地体验组织开放，请调整发布范围")
            if item.status != "ready":
                issues.append(f"{item.channel} · {item.reason}")
            if name == model:
                caps = set(spec.listing.capabilities)
                if (item.mode != "chat" and caps != {item.mode}) or (
                    item.mode == "chat"
                    and (
                        "chat" not in caps
                        or caps.intersection(
                            {"embedding", "rerank", "image_generation", "audio_transcription"}
                        )
                    )
                ):
                    issues.append(f"{item.channel} 声明能力与协议不一致")
                if item.limits and (spec.listing.context_tokens or 0) > item.limits:
                    issues.append(f"{item.channel} 上下文超出上游限制")
    if (
        spec.max_output
        and spec.listing.context_tokens
        and spec.max_output > spec.listing.context_tokens
    ):
        issues.append("输出上限不能高于上下文")
    if spec.successor and (spec.successor == model or spec.successor not in lines):
        issues.append("替代模型无效")
    return list(dict.fromkeys(issues))


def bundle_manifest(board: ProductDesk, model: str, spec: ProductSpec) -> BundleConfig:
    names = {model, *spec.members}
    rows = [row for row in board.lines if row.model in names]
    return BundleConfig(
        version=spec.version,
        members=spec.members,
        channels={row.model: [f.channel for f in row.feeds] for row in rows},
        revisions={f.channel: f.evidence.split(":", 1)[0] for row in rows for f in row.feeds},
        combination=spec.combination,
        threshold_bps=spec.threshold_bps,
        rollout=spec.rollout,
        audience=spec.audience,
    )


def bundle_changes(
    board: ProductDesk, model: str, spec: ProductSpec, published: BundleConfig | None
) -> str:
    """Compare the *live* routing snapshot only. A corrected draft must still be approvable."""
    if published is None:
        return "缺少组合发布记录，请检查配置并重新提交复核"
    current = bundle_manifest(board, model, spec)
    changed: set[str] = set()
    for name in current.channels.keys() | published.channels.keys():
        changed.update(set(current.channels.get(name, [])) ^ set(published.channels.get(name, [])))
    for channel, revision in current.revisions.items():
        # Empty evidence is already explained by the admission checks.
        if revision and published.revisions.get(channel) != revision:
            changed.add(channel)
    if not changed:
        return ""
    affected = "、".join(sorted(changed))
    return f"组合绑定已变化（{affected}），调用可能被拒绝。请核对路由与试跑，重新检查配置并提交复核"


async def desk(session: AsyncSession) -> ProductDesk:
    latest = await price_book.latest(session)
    book = PriceBook.parse(latest.content) if latest else None
    entries = {
        r.model: r
        for r in (await session.execute(text("SELECT * FROM catalog_release"))).mappings()
    }
    listings = set(await session.scalars(select(ModelListing.model)))
    groups: dict[str, list[Feed]] = {}
    for c, b in await session.execute(
        select(Channel, ReleaseBinding)
        .outerjoin(ReleaseBinding, ReleaseBinding.channel_id == Channel.id)
        .where(
            Channel.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT,
            Channel.status != ChannelStatus.ARCHIVED,
        )
        .order_by(Channel.name)
    ):
        if c.status == ChannelStatus.ACTIVE:
            groups.setdefault(c.model, []).append(
                await feed(session, c, b, latest.version if latest else 0)
            )
    lines = []
    for model in sorted(set(entries) | listings | set(groups) | set(book.models if book else {})):
        if model.startswith("exp/"):
            continue
        rule = book.sell_rule(model, DEFAULT_TIER, None) if book and model in book.models else None
        price = rule_to_spec(rule) if rule else {}
        lines.append(
            ProductLine.model_validate(
                dict(entries.get(model, {}))
                | {
                    "model": model,
                    "price_in": price.get("input"),
                    "price_out": price.get("output"),
                    "price_fixed": price.get("per_request"),
                    "price_hit": price.get("cache_read"),
                    "price_fill": price.get("cache_write"),
                    "feeds": groups.get(model, []),
                }
            )
        )
    plans = []
    for p in await session.scalars(select(Plan).where(Plan.status == "active").order_by(Plan.code)):
        plans.append(
            PlanOption(
                code=p.code,
                name=p.name,
                days=p.duration_days,
                price_micros=p.price_micros,
                members=sorted({n for bucket in p.buckets for n in bucket["models"]}),
                limits=[f"{b['limit']} {b['unit']} / {b['window']}" for b in p.buckets],
            )
        )
    result = ProductDesk(
        version=latest.version if latest else 0,
        points_per_yuan=book.points.points_per_yuan if book else 100,
        lines=lines,
        plans=plans,
    )
    manifests: dict[str, BundleConfig] = {}
    if any(line.live and line.live.kind == "bundle" for line in lines):
        snapshots = await session.execute(text("SELECT model, config FROM bundle_manifest"))
        manifests = {model: BundleConfig.model_validate(config) for model, config in snapshots}
    for line in lines:
        if line.draft:
            line.problems = checks(result, line.model, line.draft)
        if line.live:
            line.live_problems = checks(result, line.model, line.live)
            if line.live.kind == "bundle":
                warning = bundle_changes(result, line.model, line.live, manifests.get(line.model))
                if warning:
                    line.live_problems.insert(0, warning)
    return result


def exposure(model: str, spec: ProductSpec, org_id: uuid.UUID | None) -> bool:
    return Publication(audience=spec.audience, rollout=spec.rollout).allows(
        model, str(org_id) if org_id else None
    )


def fingerprint(line: ProductLine, spec: ProductSpec, board: ProductDesk) -> str:
    names = {line.model, *spec.members}
    data = [f.model_dump() for row in board.lines if row.model in names for f in row.feeds]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


async def persist_release(session: AsyncSession, values: dict[str, Any]) -> None:
    for key in ("live", "draft"):
        values[key] = values[key].model_dump_json() if values[key] else None
    await session.execute(
        text("""
        INSERT INTO catalog_release(model,revision,legacy,live,draft,status,author,
          reviewer,message,proof)
        VALUES(:model,1,:legacy,CAST(:live AS jsonb),CAST(:draft AS jsonb),
          :status,:author,:reviewer,:message,:proof)
        ON CONFLICT(model) DO UPDATE SET revision=catalog_release.revision+1,legacy=EXCLUDED.legacy,
        live=EXCLUDED.live,draft=EXCLUDED.draft,status=EXCLUDED.status,author=EXCLUDED.author,
        reviewer=EXCLUDED.reviewer,message=EXCLUDED.message,proof=EXCLUDED.proof,updated_at=now()
    """),
        values,
    )


async def change(session: AsyncSession, actor: audit.Actor, body: ProductChange) -> ProductLine:
    await session.execute(text("SELECT pg_advisory_xact_lock(7929,1)"))
    board = await desk(session)
    line = next((x for x in board.lines if x.model == body.model), None)
    if not line:
        raise HTTPException(404, "模型不在授权供给或价目中")
    if body.revision != line.revision:
        raise HTTPException(409, "版本已更新，请刷新后再操作")
    action = body.action
    spec = body.spec
    values: dict[str, Any] = {
        "model": body.model,
        "author": line.author,
        "status": line.status,
        "legacy": line.legacy,
        "reviewer": line.reviewer,
        "message": body.note.strip(),
        "draft": line.draft,
        "live": line.live,
        "proof": None,
    }
    if action in ("save", "check", "submit"):
        if not spec:
            raise HTTPException(422, "缺少商品配置")
        line.problems = checks(board, line.model, spec)
        if action == "check":
            return line
        if line.status == "review":
            raise HTTPException(409, "待复核版本须先撤回")
        if action == "submit" and line.problems:
            raise HTTPException(409, "；".join(line.problems))
        values.update(
            author=actor.subject,
            draft=spec,
            reviewer=None,
            status="review" if action == "submit" else "draft",
            proof=fingerprint(line, spec, board),
        )
    elif action == "retire":
        if any(
            row.live and row.live.kind == "bundle" and line.model in row.live.members
            for row in board.lines
        ):
            raise HTTPException(409, "仍有在架组合使用此成员，请先发布替代版本或下架组合")
        if not line.live and not line.legacy:
            raise HTTPException(409, "没有在架版本")
        if not spec or not spec.announcement or not spec.migration:
            raise HTTPException(422, "需要下架公告和存量迁移方案")
        if line.status == "review":
            raise HTTPException(409, "请先撤回待复核变更")
        if (
            line.live
            and line.live.kind == "plan"
            and (
                not spec.successor
                or not any(
                    row.model == spec.successor
                    and row.model != line.model
                    and row.live
                    and row.live.kind == "plan"
                    and row.live.plan_code != line.live.plan_code
                    and not row.live_problems
                    for row in board.lines
                )
            )
        ):
            raise HTTPException(422, "需指定在架替代套餐")
        values.update(legacy=False, live=None, status="retired", draft=spec, author=actor.subject)
    elif action == "withdraw":
        if line.status != "review" or line.author != actor.subject:
            raise HTTPException(403, "仅申请人可撤回待审版本")
        values.update(status="draft")
    else:
        if line.status != "review" or not line.draft:
            raise HTTPException(409, "没有待审版本")
        if line.author == actor.subject:
            raise HTTPException(403, "申请人不可自行复核")
        if action == "approve":
            proof = await session.scalar(
                text("SELECT proof FROM catalog_release WHERE model=:m"), {"m": body.model}
            )
            if line.problems or proof != fingerprint(line, line.draft, board):
                raise HTTPException(409, "准入证据变化，请撤回后重新检查")
            values.update(live=line.draft, legacy=False, draft=None, status="live")
        else:
            values.update(status="rejected")
        values.update(reviewer=actor.subject)
    await persist_release(session, values)
    if action == "approve" and line.draft:
        published = line.draft
        await session.execute(
            text("DELETE FROM bundle_manifest WHERE model=:model"), {"model": line.model}
        )
        if published.kind == "bundle":
            manifest = bundle_manifest(board, line.model, published)
            await session.execute(
                text(
                    "INSERT INTO bundle_manifest(model,config) VALUES(:model,CAST(:cfg AS jsonb))"
                ),
                {"model": line.model, "cfg": manifest.model_dump_json()},
            )
    if action == "retire" and spec:
        # 已下架组合继续拒绝直接调用，避免在售别名悄然退化为裸模型。
        await session.execute(
            text("""
            UPDATE bundle_manifest SET config=config || '{"audience":"preview"}'::jsonb
            WHERE model=:model
        """),
            {"model": line.model},
        )
        if line.live and line.live.kind == "plan":
            successor = next(x.live for x in board.lines if x.model == spec.successor and x.live)
            await transitions(
                session, line.model, line.live.plan_code, spec.successor, successor.plan_code
            )
        # 仅提醒用过该别名或仍持有对应套餐的组织，不公开内部草稿和合同号。
        await session.execute(
            text("""
          INSERT INTO customer_notification(id,customer_org_id,kind,title,body)
          SELECT gen_random_uuid(),org,'model_retired','模型下架与迁移通知',:message FROM (
             SELECT DISTINCT customer_org_id org FROM usage_record
             WHERE model=:model AND occurred_at>=now()-interval '90 days'
             UNION
             SELECT s.customer_org_id FROM plan_subscription s JOIN plan p ON s.plan_id=p.id
             WHERE p.code=:plan AND s.expires_at>now()
          ) affected
        """),
            {
                "model": body.model,
                "plan": line.live.plan_code if line.live else "",
                "message": f"{body.model} · {spec.announcement}\n{spec.migration}"
                + (f"\n替代商品 {spec.successor}" if spec.successor else ""),
            },
        )
    await audit.append(
        session,
        actor,
        "catalog." + action,
        "catalog_release",
        body.model,
        after={
            "revision": line.revision + 1,
            "status": values["status"],
            "spec": json.loads(values["draft"] or values["live"] or "null"),
        },
        note=body.note.strip(),
    )
    await session.commit()
    return next(x for x in (await desk(session)).lines if x.model == body.model)


async def transitions(
    session: AsyncSession, model: str, code: str, successor: str, replacement: str
) -> None:
    """按订阅实付金额和剩余时长给出迁移报价，保持既有权益不变。"""
    await session.execute(
        text("""
        WITH quotes AS (
          INSERT INTO catalog_transition(subscription,model,successor,replacement,
              remaining_micros,price_micros)
          SELECT s.id,:model,:successor,:replacement,
              floor(s.price_micros*least(1,extract(epoch FROM s.expires_at-now())/
                  extract(epoch FROM s.expires_at-s.starts_at)))::bigint, target.price_micros
          FROM plan_subscription s JOIN plan p ON p.id=s.plan_id
          JOIN plan target ON target.code=:replacement
          WHERE p.code=:code AND s.expires_at>now()
          ON CONFLICT(subscription) DO NOTHING RETURNING *
        )
        INSERT INTO customer_notification(id,customer_org_id,kind,title,body)
        SELECT gen_random_uuid(),s.customer_org_id,'model_retired','套餐下架折算清单',
            q.model||' → '||q.successor||'（'||q.replacement||'） · 按剩余周期可折 '||
            round(q.remaining_micros/1000000.0,6)||' 元，替代套餐价格 '||
            round(q.price_micros/1000000.0,6)||' 元，预计需补 '||
            round(greatest(q.price_micros-q.remaining_micros,0)/1000000.0,6)||
            ' 元。原权益保留至到期，报价仅供核对，请联系运营确认迁移。不会自动扣款。'
        FROM quotes q JOIN plan_subscription s ON s.id=q.subscription
    """),
        dict(model=model, code=code, successor=successor, replacement=replacement),
    )
