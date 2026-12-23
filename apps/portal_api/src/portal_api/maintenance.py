"""门户维护任务（由 K8s CronJob 周期执行）：

    python -m portal_api.maintenance reconcile
    python -m portal_api.maintenance shred-content
    python -m portal_api.maintenance budget-guard
    python -m portal_api.maintenance sync-staff
    python -m portal_api.maintenance anchor-audit
    python -m portal_api.maintenance retry-checks
    python -m portal_api.maintenance reconcile-ledger
    python -m portal_api.maintenance poll-payments
    python -m portal_api.maintenance reconcile-payments [--date YYYY-MM-DD]
    python -m portal_api.maintenance issue-statements [--period YYYY-MM]
    python -m portal_api.maintenance overdue-guard
    python -m portal_api.maintenance moderation-guard
    python -m portal_api.maintenance prune-usage-records
    python -m portal_api.maintenance prune-moderation-events
    python -m portal_api.maintenance project-channels
    python -m portal_api.maintenance experiment-guard

reconcile：
- 收尾超时仍为 pending 的令牌（删除 LiteLLM 中的孤儿 key，标记 failed）
- 重放停在 approved 的审批单（把已生效的门户变更再投影到 LiteLLM）

shred-content（每日执行）：留存期满的调用内容先销毁数据密钥，再删除对象（方案 5.13）。

budget-guard（每小时执行）：按门户用量汇总核对部门本周期花费，超额停用 team 并以非零退出告警，
进入新周期或预算调高后恢复（方案 5.4，见 budget_guard.py）。

sync-staff（每小时执行）：Keycloak 中已禁用或删除的员工 → 门户停用并吊销其全部令牌 → 审计
（方案 5.10，见 offboarding.py）。

anchor-audit（每日执行）：校验审计链与历史锚点，再把链尾写入开启对象锁定的桶（方案 5.11，
见 audit_anchor.py）。校验不通过时不写入并非零退出告警。

reconcile-ledger（每小时执行）：账本自洽对账，余额缓存 = 分录合计、每笔交易借贷平衡、
全账本合计为零（方案 5.8，见 ledger.py）。有任何差异即非零退出告警，只报告、不自动修正。

poll-payments（每 2 分钟执行）：回调 5 分钟未到的线上支付单主动查单（已付即入账、金额不符挂起、
超时关单），并执行已批准的原路退款（方案 5.8，见 payments/service.py）。

reconcile-payments（每日执行，默认核对前一个北京时间自然日）：三方对账，渠道账单 / 支付单 / 账本
逐笔核对，退款同理。有差异即非零退出告警，只报告、不自动修正。

issue-statements（每月 1 日执行，默认上一个北京时间自然月）：为有应收的客户组织出月结账单
（方案 5.9，见 credit.py）。同一账期只出一次；因已有更晚账单而无法补出时非零退出。

overdue-guard（每小时执行）：逾期未结清（过付款期限再宽限 N 天、不在豁免期）的组织逾期停用、
授信降为零；结清、豁免或宽限天数调大后恢复。本次有新停用即非零退出告警。

moderation-guard（每分钟执行）：24 小时内内容安全命中达到阈值的客户组织自动冻结（方案 5.12，
见 moderation.py）。本次有新冻结即非零退出，通知运营复核。

prune-usage-records（每日执行）：删除早于 N 天（默认 90）的客户组织结算明细 usage_record，
历史在 ClickHouse usage_event。逐批确认 ClickHouse 已有才删，没有的保留并非零退出告警；
订阅仍有效的套餐用量不删；删除的令牌消费累加到 api_token.pruned_spend_micros（见 retention.py）。

prune-moderation-events（每日执行）：删除早于 N 个月（默认 6）的内容安全命中记录。

project-channels（每 10 分钟执行）：把全部渠道按门户状态与当前价目表的成本价重放为 LiteLLM 部署，
再把部门、客户组织 team 的模型白名单改回门户状态（见 channels.py、projection.py）。
有渠道投影失败即非零退出告警。

experiment-guard（每 5 分钟执行）：内部实验渠道隔离巡检（ADR-0018，见 experiment_guard.py）。
有违规即写审计并非零退出告警。

都幂等，可安全重复执行。portal_worker 按分层约束不能依赖 portal_api，
待持久化模型抽成共享包后再迁入 worker。
"""

import argparse
import asyncio
import logging
import sys
import uuid
from datetime import UTC, date, datetime, timedelta

from gw_contracts import job_runs
from gw_contracts.clickhouse import ClickHouse
from gw_contracts.content_archive import ObjectStore
from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.plans import BILLING_TZ
from gw_domain.statements import Period, last_closed_period
from portal_api import (
    alerts,
    billing_clock,
    channels,
    closing,
    notifications,
    point_maintenance,
    run_center,
    sms,
)
from portal_api import experiment_guard as guard
from portal_api.approvals import reapply_approved
from portal_api.audit_anchor import anchor_store, anchor_tail
from portal_api.budget import DEPARTMENT_BUDGET  # noqa: F401  注册审批类型（reconcile 重放要用）
from portal_api.budget_guard import enforce, local_today
from portal_api.content import shred_expired
from portal_api.credit import (  # noqa: F401  注册审批类型
    CREDIT_SET,
    OVERDUE_WAIVER,
    STATEMENT_SETTLE,
    issue_statements,
    overdue_guard,
)
from portal_api.db import make_engine, make_sessionmaker
from portal_api.ledger import reconcile as reconcile_ledger_check
from portal_api.lens_policy import LENS_GUARD  # noqa: F401  注册审批类型
from portal_api.moderation import ORG_UNFREEZE, moderation_guard  # noqa: F401  注册审批类型
from portal_api.offboarding import DirectoryError, KeycloakDirectory, sync_staff
from portal_api.payments import service as payments
from portal_api.payments.approvals import (  # noqa: F401  注册审批类型
    PAYMENT_CREDIT,
    REFUND_APPROVE,
)
from portal_api.payments.gateways import build_gateways
from portal_api.payments.redeem import REDEEM_BATCH_CREATE  # noqa: F401  注册审批类型
from portal_api.payments.vouchers import reclaim as reclaim_vouchers
from portal_api.plans import PLAN_PUBLISH  # noqa: F401  注册审批类型
from portal_api.price_book import PRICE_BOOK_PUBLISH  # noqa: F401  注册审批类型
from portal_api.projection import reconcile_pending_tokens, sync_team_models
from portal_api.retention import prune_moderation_events, prune_usage_records
from portal_api.retention_matrix import effective as retention_periods
from portal_api.settings import Settings

logger = logging.getLogger("portal_api.maintenance")


async def reconcile(settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    sessionmaker = make_sessionmaker(engine)
    litellm = LiteLLMAdmin.create(
        settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
    )
    try:
        from portal_api.api.key_policy_routes import reconcile_grants

        tokens = await reconcile_pending_tokens(sessionmaker, litellm)
        applied, still_failing = await reapply_approved(
            sessionmaker,
            litellm,
            gateway_valkey_url=settings.gateway_valkey_url or settings.valkey_url,
        )
        still_failing += await reconcile_grants(sessionmaker, litellm)
        from portal_api.identity import monthly_review
        from portal_api.rotation import retire

        still_failing += await retire(sessionmaker, litellm)

        async with sessionmaker() as session, session.begin():
            await monthly_review(session, settings.internal_control_enabled)
    finally:
        await litellm.aclose()
        await engine.dispose()
    logger.info(
        "reconcile done: tokens_failed=%d approvals_applied=%d reconciliation_failures=%d",
        tokens,
        applied,
        still_failing,
    )
    # 仍有失败时以非零退出，让 CronJob 告警
    return 1 if still_failing else 0


async def shred_content(
    settings: Settings, as_of: date | None = None, department: uuid.UUID | None = None
) -> int:
    engine = make_engine(settings.database_url)
    objects = ObjectStore.create(
        settings.s3_endpoint,
        settings.s3_bucket,
        settings.s3_access_key,
        settings.s3_secret_key.get_secret_value(),
        settings.s3_region,
    )
    try:
        report = await shred_expired(
            make_sessionmaker(engine),
            objects,
            today=as_of,
            months=settings.content_retention_months,
            principal_id=str(department) if department else None,
            note=f"drill: as of {as_of}" if as_of else None,
        )
    finally:
        await engine.dispose()
    logger.info(
        "shred-content: destroyed=%d purged=%d objects=%d failures=%d held=%d",
        report.destroyed,
        report.purged_days,
        report.purged_objects,
        report.purge_failures,
        report.held_days,
    )
    return 1 if report.purge_failures else 0


async def budget_guard(settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    litellm = LiteLLMAdmin.create(
        settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
    )
    ch = ClickHouse.create(
        settings.clickhouse_url,
        settings.clickhouse_database,
        settings.clickhouse_user,
        settings.clickhouse_password.get_secret_value(),
    )
    try:
        report = await enforce(
            make_sessionmaker(engine),
            litellm,
            ch,
            local_today(settings.report_timezone),
            settings.report_timezone,
        )
    finally:
        await ch.aclose()
        await litellm.aclose()
        await engine.dispose()
    logger.info(
        "budget-guard done: checked=%d suspended=%d resumed=%d still_suspended=%d "
        "manually_blocked=%d failed=%d verification=%d",
        report.checked,
        len(report.suspended),
        len(report.resumed),
        len(report.still_suspended),
        len(report.manually_blocked),
        len(report.failed),
        len(report.verification),
    )
    # 新停用或网关调用失败时非零退出，让 CronJob 告警
    return 1 if report.alert else 0


async def sync_staff_task(settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    litellm = LiteLLMAdmin.create(
        settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
    )
    directory = KeycloakDirectory.create(
        settings.idp_admin_url,
        settings.idp_realm,
        settings.idp_sync_client_id,
        settings.idp_sync_client_secret.get_secret_value(),
    )
    try:
        report = await sync_staff(make_sessionmaker(engine), litellm, directory, settings)
    except DirectoryError as exc:
        logger.error("sync-staff: directory unavailable, nothing changed: %s", exc)
        return 1
    finally:
        await directory.aclose()
        await litellm.aclose()
        await engine.dispose()
    logger.info(
        "sync-staff done: checked=%d offboarded=%d tokens_revoked=%d failed=%d",
        report.checked,
        len(report.offboarded),
        report.tokens_revoked,
        len(report.failed),
    )
    return 1 if report.failed else 0


async def anchor_audit(settings: Settings) -> int:
    if not settings.audit_anchor_bucket:
        logger.error("anchor-audit: PORTAL_AUDIT_ANCHOR_BUCKET not set")
        return 1
    engine = make_engine(settings.database_url)
    store = anchor_store(settings)
    try:
        await store.ensure_bucket()
        async with make_sessionmaker(engine)() as session:
            result = await anchor_tail(session, store, datetime.now(UTC).date())
    finally:
        await engine.dispose()
    if not result.anchors.ok or not result.chain.ok:
        logger.error(
            "anchor-audit: verification failed, nothing written: anchors=%s first_bad_id=%s",
            result.anchors.problems,
            result.chain.first_bad_id,
        )
        return 1
    if result.written is None:
        logger.info("anchor-audit: today's anchor already exists, chain verified")
    else:
        logger.info(
            "anchor-audit done: %s tail_id=%d checked=%d",
            result.written.key,
            result.written.tail_id,
            result.written.checked,
        )
    return 0


async def reconcile_ledger(settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    try:
        async with make_sessionmaker(engine)() as session:
            check = await reconcile_ledger_check(session)
            exceptions, delta = await closing.recheck(session, datetime.now(BILLING_TZ).date())
            await session.commit()
        point_differences = await point_maintenance.run(
            engine, datetime.now(UTC), trial=settings.env in {"dev", "test", "e2e"}
        )
    finally:
        await engine.dispose()
    FINDINGS.differences = len(check.drifted_accounts) + len(check.unbalanced_txns)
    FINDINGS.difference_micros = abs(check.total_micros) + sum(
        abs(cached - actual) for _, cached, actual in check.drifted_accounts
    )
    FINDINGS.differences += point_differences + exceptions
    FINDINGS.difference_micros += delta
    if exceptions:
        logger.error(
            "reconcile-ledger: %d unmatched calls or entries, absolute delta=%d", exceptions, delta
        )
    if point_differences:
        logger.error("reconcile-ledger: %d point differences", point_differences)
    if not check.ok or point_differences or exceptions:
        logger.error(
            "reconcile-ledger: differences found: drifted_accounts=%s unbalanced_txns=%s total=%d",
            check.drifted_accounts,
            check.unbalanced_txns,
            check.total_micros,
        )
        return 1
    logger.info(
        "reconcile-ledger: zero difference, accounts=%d txns=%d", check.accounts, check.txns
    )
    return 0


async def poll_payments(settings: Settings) -> int:
    gateways = build_gateways(settings)
    engine = make_engine(settings.database_url)
    try:
        sessionmaker = make_sessionmaker(engine)
        polled = await payments.poll_pending(
            sessionmaker,
            gateways,
            query_after_s=settings.payment_query_after_s,
            close_after_s=settings.payment_close_after_s,
        )
        refunds = await payments.execute_refunds(sessionmaker, gateways)
        if settings.voucher_bucket and settings.s3_access_key:
            vouchers = ObjectStore.create(
                settings.s3_endpoint,
                settings.voucher_bucket,
                settings.s3_access_key,
                settings.s3_secret_key.get_secret_value(),
                settings.s3_region,
            )
            async with sessionmaker() as session, session.begin():
                removed = await reclaim_vouchers(session, vouchers)
            if removed:
                logger.info("poll-payments: reclaimed %d abandoned vouchers", removed)
    finally:
        for gateway in gateways.values():
            await gateway.aclose()
        await engine.dispose()
    logger.info("poll-payments: %s %s", polled, refunds)
    if polled.suspended:
        logger.error("poll-payments: %d orders suspended for amount mismatch", polled.suspended)
    return 1 if polled.suspended or refunds.failed else 0


async def reconcile_payments(settings: Settings, day: date | None) -> int:
    gateways = build_gateways(settings)
    engine = make_engine(settings.database_url)
    day = day or (datetime.now(BILLING_TZ).date() - timedelta(days=1))
    try:
        report = await payments.reconcile(make_sessionmaker(engine), gateways, day)
    finally:
        for gateway in gateways.values():
            await gateway.aclose()
        await engine.dispose()
    if report.skipped_channels:
        logger.info("reconcile-payments: channels not enabled: %s", report.skipped_channels)
    FINDINGS.differences = len(report.differences)
    if not report.ok:
        for diff in report.differences:
            logger.error("reconcile-payments %s: %s", day, diff)
        return 1
    logger.info("reconcile-payments %s: zero difference, %d bill rows", day, report.checked)
    return 0


async def issue_statements_task(settings: Settings, period: Period | None) -> int:
    engine = make_engine(settings.database_url)
    scheduled = period is None
    period = period or last_closed_period(billing_clock.now())
    try:
        run = await issue_statements(make_sessionmaker(engine), period, scheduled=scheduled)
    finally:
        await engine.dispose()
    logger.info("issue-statements %s: issued %d, empty %d", run.period, len(run.issued), run.empty)
    for skipped in run.skipped:
        logger.error("issue-statements %s: skipped %s", run.period, skipped)
    return 1 if run.skipped else 0


async def overdue_guard_task(settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    try:
        run = await overdue_guard(make_sessionmaker(engine))
    finally:
        await engine.dispose()
    logger.info("overdue-guard: suspended %s, restored %s", run.suspended, run.restored)
    return 1 if run.suspended else 0


async def moderation_guard_task(settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    try:
        run = await moderation_guard(make_sessionmaker(engine))
    finally:
        await engine.dispose()
    if run.frozen:
        logger.error("moderation-guard: frozen %s, operations review required", run.frozen)
        return 1
    logger.info("moderation-guard: nothing to freeze")
    return 0


async def prune_usage_records_task(settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    ch = ClickHouse.create(
        settings.clickhouse_url,
        settings.clickhouse_database,
        settings.clickhouse_user,
        settings.clickhouse_password.get_secret_value(),
    )
    try:
        async with make_sessionmaker(engine)() as session:
            periods = await retention_periods(session, settings)
        report = await prune_usage_records(make_sessionmaker(engine), ch, days=periods.usage)
    finally:
        await ch.aclose()
        await engine.dispose()
    logger.info(
        "prune-usage-records: deleted %d before %s", report.deleted, report.cutoff.isoformat()
    )
    if report.missing:
        logger.error(
            "prune-usage-records: %d records not yet in ClickHouse, kept (e.g. %s)",
            report.missing_count,
            report.missing[:5],
        )
        return 1
    return 0


async def prune_moderation_events_task(settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    try:
        async with make_sessionmaker(engine)() as session:
            periods = await retention_periods(session, settings)
        report = await prune_moderation_events(make_sessionmaker(engine), months=periods.review)
    finally:
        await engine.dispose()
    logger.info(
        "prune-moderation-events: deleted %d before %s",
        report.deleted,
        report.cutoff.isoformat(),
    )
    return 0


async def project_channels_task(settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    sessionmaker = make_sessionmaker(engine)
    litellm = LiteLLMAdmin.create(
        settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
    )
    try:
        from portal_api import supplier, supply_guard

        box = channels.SecretBox.from_settings(settings)
        await supplier.scheduled(sessionmaker, settings)
        await supply_guard.scheduled(
            sessionmaker,
            box,
            settings.env == "prod",
            settings.gateway_valkey_url or settings.valkey_url,
            settings.hosted(),
            local_only=settings.env == "e2e" and not settings.simulated_gateway,
        )
        errors = await channels.project_all(sessionmaker, litellm, box)
        fixed = await sync_team_models(sessionmaker, litellm)
    finally:
        await litellm.aclose()
        await engine.dispose()
    for name, error in sorted(errors.items()):
        logger.error("project-channels: %s failed: %s", name, error)
    logger.info("project-channels done: failed=%d teams_fixed=%d", len(errors), len(fixed))
    return 1 if errors else 0


async def send_sms_task(settings: Settings) -> int:
    """投递短信发件箱里到期的通知；重试用尽的记为 failed 并让 Job 失败告警。"""
    engine = make_engine(settings.database_url)
    sessionmaker = make_sessionmaker(engine)
    service = sms.Sms.create(settings, sessionmaker)
    try:
        run = await sms.deliver(sessionmaker, service)
        pruned = await sms.prune_counters(sessionmaker)
    finally:
        await service.aclose()
        await engine.dispose()
    for message_id in run.failed:
        logger.error("send-sms: %s gave up", message_id)
    logger.info(
        "send-sms done: sent=%d retrying=%d skipped=%d failed=%d counters_pruned=%d",
        run.sent,
        run.retrying,
        run.skipped,
        len(run.failed),
        pruned,
    )
    return 1 if run.failed else 0


async def send_email_task(settings: Settings) -> int:
    """投递通知邮件发件箱里到期的邮件；放弃的记为 failed 并让 Job 失败告警。"""
    from portal_api import duty_mail

    engine = make_engine(settings.database_url)
    try:
        factory = make_sessionmaker(engine)
        mailer = notifications.SmtpMailer.create(settings)
        duty = await duty_mail.deliver(factory, mailer, settings)
        run = await notifications.deliver(factory, mailer, settings)
        run.sent += duty.sent
        run.retrying += duty.retrying
        run.skipped += duty.skipped
        run.failed.extend(duty.failed)
    finally:
        await engine.dispose()
    for message_id in run.failed:
        logger.error("send-email: %s gave up", message_id)
    logger.info(
        "send-email done: sent=%d retrying=%d skipped=%d failed=%d",
        run.sent,
        run.retrying,
        run.skipped,
        len(run.failed),
    )
    return 1 if run.failed else 0


async def notify_alerts_task(settings: Settings, *, queue_external: bool = True) -> int:
    """余额不足、授信将用尽、套餐将到期提醒（只写通知，投递由 send-email、send-sms 负责）。"""
    engine = make_engine(settings.database_url)
    try:
        from portal_api import billing_delivery, cost_inbox
        from portal_api.api.digest_routes import deliver

        run = await alerts.scan(make_sessionmaker(engine), settings)
        await deliver(make_sessionmaker(engine), datetime.now(UTC))
        if queue_external:
            await billing_delivery.publish(
                make_sessionmaker(engine),
                settings.gateway_valkey_url or settings.valkey_url,
                datetime.now(UTC),
            )
        if settings.internal_control_enabled:
            ch = ClickHouse.create(
                settings.clickhouse_url,
                settings.clickhouse_database,
                settings.clickhouse_user,
                settings.clickhouse_password.get_secret_value(),
            )
            try:
                await cost_inbox.publish(
                    make_sessionmaker(engine),
                    ch,
                    local_today(settings.report_timezone),
                    settings.report_timezone,
                )
            finally:
                await ch.aclose()
    finally:
        await engine.dispose()
    logger.info(
        "notify-alerts done: balance_low=%d credit_near_limit=%d plan_expiring=%d rearmed=%d"
        " failed=%d",
        len(run.balance_low),
        len(run.credit_near_limit),
        len(run.plan_expiring),
        run.rearmed,
        len(run.failed),
    )
    return 1 if run.failed else 0


async def experiment_guard_task(settings: Settings) -> int:
    engine = make_engine(settings.database_url)
    litellm = LiteLLMAdmin.create(
        settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
    )
    ch = ClickHouse.create(
        settings.clickhouse_url,
        settings.clickhouse_database,
        settings.clickhouse_user,
        settings.clickhouse_password.get_secret_value(),
    )
    try:
        report = await guard.run(make_sessionmaker(engine), litellm, ch)
    finally:
        await ch.aclose()
        await litellm.aclose()
        await engine.dispose()
    for violation in report.violations:
        logger.error("experiment-guard: %s", violation)
    logger.info(
        "experiment-guard done: violations=%d teams_fixed=%d",
        len(report.violations),
        len(report.fixed_teams),
    )
    return 1 if report.violations else 0


# 对账类任务在运行中填写，main 结束时随运行结果一起记入 maintenance_run
FINDINGS = job_runs.Findings()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="portal_api.maintenance")
    # 加密销毁演练：把「今天」设到未来让指定部门的内容提前到期；必须同时指定部门，避免误销毁全部内容
    parser.add_argument(
        "--as-of", type=date.fromisoformat, help="shred-content 演练：按该日期判断到期"
    )
    parser.add_argument("--department", type=uuid.UUID, help="shred-content 演练：只销毁该部门")
    parser.add_argument(
        "task",
        choices=[
            "reconcile",
            "shred-content",
            "budget-guard",
            "sync-staff",
            "anchor-audit",
            "reconcile-ledger",
            "retry-checks",
            "poll-payments",
            "reconcile-payments",
            "issue-statements",
            "overdue-guard",
            "moderation-guard",
            "prune-usage-records",
            "prune-moderation-events",
            "project-channels",
            "experiment-guard",
            "send-sms",
            "send-email",
            "notify-alerts",
        ],
    )
    parser.add_argument("--period", type=Period.parse, help="issue-statements：账期 YYYY-MM")
    parser.add_argument(
        "--date", type=date.fromisoformat, help="reconcile-payments：核对的自然日（北京时间）"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    if (args.as_of or args.department) and (
        args.task != "shred-content" or not (args.as_of and args.department)
    ):
        parser.error("--as-of 与 --department 只用于 shred-content 演练，且必须同时给出")
    # 演练单独记一行，不冒充例行的 shred-content 成功
    task = f"{args.task}-drill" if args.as_of else args.task
    FINDINGS.differences = FINDINGS.difference_micros = None
    started = datetime.now(UTC)
    if args.task == "reconcile-payments":
        if args.date is not None:
            task = "reconcile-payments-manual"
        else:
            args.date = started.astimezone(BILLING_TZ).date() - timedelta(days=1)
    code = 1
    try:
        code = _dispatch(args)
        return code
    finally:
        asyncio.run(_record_run(task, started, code))


async def _record_run(task: str, started: datetime, code: int) -> None:
    try:
        engine = make_engine(Settings().database_url)
    except Exception:  # 配置不全时任务本身已失败，监控记录不再追加异常
        logger.exception("cannot record run of %s", task)
        return
    try:
        await job_runs.record(
            engine,
            task,
            started_at=started,
            finished_at=datetime.now(UTC),
            exit_code=code,
            findings=FINDINGS,
        )
    finally:
        await engine.dispose()


async def retry_checks(settings: Settings) -> int:
    """按原计划任务的账日核对。重试结果单独保存，避免掩盖定时任务停摆。"""
    engine = make_engine(settings.database_url)

    async def check(task: str, original: datetime) -> int:
        if task == "reconcile-ledger":
            return await reconcile_ledger(settings)
        if task == "reconcile-payments":
            day = original.astimezone(BILLING_TZ).date() - timedelta(days=1)
            return await reconcile_payments(settings, day)
        if (
            task == "hosted-health"
            and settings.env == "e2e"
            and not settings.simulated_gateway
            and settings.hosted()
        ):
            from portal_api import supply_guard

            return await supply_guard.recheck_hosted(
                make_sessionmaker(engine),
                channels.SecretBox.from_settings(settings),
                settings.hosted(),
            )
        raise ValueError("unexpected retry task")

    try:
        return await run_center.process_one(make_sessionmaker(engine), check)
    finally:
        FINDINGS.differences = FINDINGS.difference_micros = None
        await engine.dispose()


def _dispatch(args: argparse.Namespace) -> int:
    if args.task == "retry-checks":
        return asyncio.run(retry_checks(Settings()))
    if args.task == "shred-content":
        return asyncio.run(shred_content(Settings(), args.as_of, args.department))
    if args.task == "budget-guard":
        return asyncio.run(budget_guard(Settings()))
    if args.task == "sync-staff":
        return asyncio.run(sync_staff_task(Settings()))
    if args.task == "anchor-audit":
        return asyncio.run(anchor_audit(Settings()))
    if args.task == "reconcile-ledger":
        return asyncio.run(reconcile_ledger(Settings()))
    if args.task == "poll-payments":
        return asyncio.run(poll_payments(Settings()))
    if args.task == "reconcile-payments":
        return asyncio.run(reconcile_payments(Settings(), args.date))
    if args.task == "issue-statements":
        return asyncio.run(issue_statements_task(Settings(), args.period))
    if args.task == "overdue-guard":
        return asyncio.run(overdue_guard_task(Settings()))
    if args.task == "moderation-guard":
        return asyncio.run(moderation_guard_task(Settings()))
    if args.task == "prune-usage-records":
        return asyncio.run(prune_usage_records_task(Settings()))
    if args.task == "prune-moderation-events":
        return asyncio.run(prune_moderation_events_task(Settings()))
    if args.task == "project-channels":
        return asyncio.run(project_channels_task(Settings()))
    if args.task == "experiment-guard":
        return asyncio.run(experiment_guard_task(Settings()))
    if args.task == "send-sms":
        return asyncio.run(send_sms_task(Settings()))
    if args.task == "send-email":
        return asyncio.run(send_email_task(Settings()))
    if args.task == "notify-alerts":
        return asyncio.run(notify_alerts_task(Settings()))
    return asyncio.run(reconcile(Settings()))


if __name__ == "__main__":
    sys.exit(main())
