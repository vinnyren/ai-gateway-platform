import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts import metrics as metrics_port
from gw_contracts.clickhouse import ClickHouse
from gw_contracts.content_archive import ContentKeyStore, ObjectStore
from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.payments import Channel
from portal_api import channels, circuit_orders, kyc, metrics, sms, team_alerts
from portal_api.api import (
    approval_routes,
    audit_routes,
    catalog_routes,
    channel_routes,
    compliance_routes,
    component_routes,
    content_routes,
    credit_routes,
    customer_management_routes,
    customer_routes,
    downstream_routes,
    endpoint_routes,
    gateway_routes,
    governance_routes,
    insight_routes,
    integration_routes,
    intelligence_routes,
    key_policy_routes,
    ledger_routes,
    lens_insight_routes,
    lens_routes,
    local_lab_routes,
    moderation_routes,
    notification_routes,
    offline_lab_routes,
    org_routes,
    partner_routes,
    payment_routes,
    plan_routes,
    price_routes,
    report_routes,
    routing_routes,
    run_routes,
    sms_routes,
    staff_routes,
    status_routes,
    traffic_routes,
)
from portal_api.api.routes import router
from portal_api.audit_anchor import AnchorStore, anchor_store
from portal_api.auth import (
    CUSTOMER_REALM,
    STAFF_REALM,
    JwksCache,
    MultiRealmVerifier,
    TokenVerifier,
    http_jwks_fetcher,
)
from portal_api.authz import load_enforcer
from portal_api.content import ContentArchive
from portal_api.db import make_engine, make_sessionmaker
from portal_api.payments.base import PaymentGateway
from portal_api.payments.gateways import build_gateways
from portal_api.settings import Settings

logger = logging.getLogger("portal_api.main")


def _verifier(settings: Settings) -> MultiRealmVerifier:
    verifiers = [
        TokenVerifier(
            JwksCache(http_jwks_fetcher(settings.oidc_jwks_url)),
            issuer=settings.oidc_issuer,
            audience=settings.oidc_audience,
            realm=STAFF_REALM,
        )
    ]
    if settings.oidc_customer_issuer:
        verifiers.append(
            TokenVerifier(
                JwksCache(http_jwks_fetcher(settings.oidc_customer_jwks_url)),
                issuer=settings.oidc_customer_issuer,
                audience=settings.oidc_audience,
                trust_roles=False,
                realm=CUSTOMER_REALM,
            )
        )
    if settings.recovery_issuer:
        if (
            settings.recovery_issuer in {settings.oidc_issuer, settings.oidc_customer_issuer}
            or not settings.recovery_issuer.startswith("https://")
            or not settings.recovery_jwks_url.startswith("https://")
            or len(set(settings.recovery_accounts.values())) < 2
            or len(set(settings.recovery_accounts.values())) != len(settings.recovery_accounts)
        ):
            raise ValueError("应急身份源必须独立、使用 HTTPS 并一对一配置至少两名管理员")
        verifiers.append(
            TokenVerifier(
                JwksCache(http_jwks_fetcher(settings.recovery_jwks_url)),
                issuer=settings.recovery_issuer,
                audience=settings.oidc_audience,
                realm="recovery",
            )
        )
    return MultiRealmVerifier(verifiers)


def create_app(
    settings: Settings | None = None,
    *,
    sessionmaker: async_sessionmaker[AsyncSession] | None = None,
    token_verifier: TokenVerifier | MultiRealmVerifier | None = None,
    litellm: LiteLLMAdmin | None = None,
    content: ContentArchive | None = None,
    clickhouse: ClickHouse | None = None,
    anchors: AnchorStore | None = None,
    payment_gateways: dict[Channel, PaymentGateway] | None = None,
    vouchers: ObjectStore | None = None,
    sms_service: sms.Sms | None = None,
) -> FastAPI:
    """依赖可注入，便于测试；未注入的按 settings 在启动时创建。"""
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = None
        owned_litellm = None
        if sessionmaker is None:
            engine = make_engine(settings.database_url)
            app.state.sessionmaker = make_sessionmaker(engine)
        owned_sms = None
        if app.state.sms is None:
            owned_sms = app.state.sms = sms.Sms.create(settings, app.state.sessionmaker)
        if litellm is None:
            owned_litellm = LiteLLMAdmin.create(
                settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
            )
            app.state.litellm = owned_litellm
        if content is None and (
            settings.content_kek.get_secret_value()
            or settings.content_transit_url
            or settings.content_transit_token_file
        ):
            content_engine = make_engine(settings.database_url)
            app.state.content = ContentArchive(
                ContentKeyStore.configured(
                    content_engine,
                    settings.content_kek.get_secret_value(),
                    settings.content_transit_url,
                    settings.content_transit_token_file,
                    settings.content_transit_ca,
                ),
                ObjectStore.create(
                    settings.s3_endpoint,
                    settings.s3_bucket,
                    settings.s3_access_key,
                    settings.s3_secret_key.get_secret_value(),
                    settings.s3_region,
                ),
            )
        if anchors is None and settings.audit_anchor_bucket:
            app.state.anchors = anchor_store(settings)
        owned_gateways: list[PaymentGateway] = []
        if payment_gateways is None:
            app.state.payment_gateways = build_gateways(settings)
            owned_gateways = list(app.state.payment_gateways.values())
        if vouchers is None and settings.voucher_bucket and settings.s3_access_key:
            app.state.vouchers = ObjectStore.create(
                settings.s3_endpoint,
                settings.voucher_bucket,
                settings.s3_access_key,
                settings.s3_secret_key.get_secret_value(),
                settings.s3_region,
            )
            try:
                await app.state.vouchers.ensure_bucket()
            except Exception:
                logger.exception("voucher bucket unavailable; bank transfer uploads will fail")
        owned_clickhouse = None
        if clickhouse is None:
            owned_clickhouse = ClickHouse.create(
                settings.clickhouse_url,
                settings.clickhouse_database,
                settings.clickhouse_user,
                settings.clickhouse_password.get_secret_value(),
            )
            app.state.clickhouse = owned_clickhouse
        metrics_port.serve()
        stop_metrics = asyncio.Event()
        job_metrics = asyncio.create_task(
            metrics.run_periodic(
                app.state.sessionmaker, stop_metrics, interval=settings.job_metrics_interval_s
            )
        )
        budget_task = None
        circuit_task = None
        if settings.litellm_master_key.get_secret_value():
            circuit_task = asyncio.create_task(
                circuit_orders.consume(
                    app.state.sessionmaker,
                    settings.gateway_valkey_url or settings.valkey_url,
                    stop_metrics,
                )
            )
        if settings.internal_control_enabled and settings.litellm_master_key.get_secret_value():
            budget_task = asyncio.create_task(
                team_alerts.consume(
                    app.state.sessionmaker,
                    settings.gateway_valkey_url or settings.valkey_url,
                    stop_metrics,
                )
            )
        try:
            yield
        finally:
            stop_metrics.set()
            await job_metrics
            if budget_task:
                await budget_task
            if circuit_task:
                await circuit_task
            for gateway in owned_gateways:
                await gateway.aclose()
            if owned_sms is not None:
                await owned_sms.aclose()
            if owned_clickhouse is not None:
                await owned_clickhouse.aclose()
            if owned_litellm is not None:
                await owned_litellm.aclose()
            if engine is not None:
                await engine.dispose()
            if content is None and app.state.content is not None:
                await app.state.content.keys.engine.dispose()

    app = FastAPI(title="AI Gateway Portal", version="0.0.0", lifespan=lifespan)
    metrics.instrument(app)
    app.state.settings = settings
    app.state.enforcer = load_enforcer()
    app.state.sessionmaker = sessionmaker
    app.state.litellm = litellm
    app.state.content = content
    app.state.clickhouse = clickhouse
    app.state.anchors = anchors
    app.state.payment_gateways = payment_gateways if payment_gateways is not None else {}
    app.state.vouchers = vouchers
    # 注入了 sessionmaker（测试）就地创建；否则在 lifespan 里随数据库连接创建
    app.state.sms = sms_service or (
        sms.Sms.create(settings, sessionmaker) if sessionmaker is not None else None
    )
    app.state.token_verifier = token_verifier or _verifier(settings)
    app.state.kyc_vault = kyc.Vault.from_settings(settings)
    app.state.channel_box = channels.SecretBox.from_settings(settings)
    app.state.kyc_verifier = kyc.build_verifier(settings)
    app.include_router(router)
    app.include_router(run_routes.router)
    app.include_router(partner_routes.router)
    app.include_router(status_routes.router)
    app.include_router(insight_routes.router)
    app.include_router(intelligence_routes.router)
    app.include_router(lens_routes.router)
    app.include_router(traffic_routes.router)
    app.include_router(integration_routes.router)
    app.include_router(component_routes.router)
    app.include_router(endpoint_routes.router)
    app.include_router(gateway_routes.router)
    app.include_router(key_policy_routes.router)
    app.include_router(lens_insight_routes.router)
    app.include_router(governance_routes.router)
    app.include_router(approval_routes.router)
    app.include_router(content_routes.router)
    app.include_router(report_routes.router)
    app.include_router(audit_routes.router)
    app.include_router(price_routes.router)
    app.include_router(customer_management_routes.router)
    app.include_router(customer_routes.router)
    app.include_router(downstream_routes.router)
    app.include_router(ledger_routes.router)
    app.include_router(plan_routes.router)
    app.include_router(payment_routes.router)
    app.include_router(credit_routes.router)
    app.include_router(moderation_routes.router)
    app.include_router(catalog_routes.router)
    app.include_router(compliance_routes.router)
    app.include_router(channel_routes.router)
    app.include_router(routing_routes.router)
    app.include_router(sms_routes.router)
    app.include_router(notification_routes.router)
    app.include_router(offline_lab_routes.router)
    app.include_router(local_lab_routes.router)
    app.include_router(staff_routes.router)
    app.include_router(org_routes.router)
    if settings.personal_opencode and settings.internal_control_enabled:
        from portal_api.personal import mount

        mount(app, settings.personal_opencode, settings.personal_origin)

    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
