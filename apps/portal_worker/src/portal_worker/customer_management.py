"""与余额一起从同一 PG 快照投影门户客户身份与三级预算。"""

from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from gw_contracts.customer_management import intersect_products
from gw_domain.plans import spend_fields

_KEYS = text("""
    SELECT o.id AS org, o.attribution_alias AS alias, o.require_attribution AS strict,
        m.id AS member, m.attribution_alias AS member_alias, g.code AS team,
        k.id AS token, k.litellm_key_hash AS digest
    FROM customer_org o
    LEFT JOIN member m ON m.customer_org_id = o.id AND m.status = 'active'
    LEFT JOIN customer_team g ON g.id = m.customer_team_id
    LEFT JOIN api_token k ON k.member_id = m.id AND k.customer_org_id = o.id
        AND k.status = 'ACTIVE' AND (k.expires_at IS NULL OR k.expires_at > :now)
    WHERE o.attribution_alias IS NOT NULL
""")

# 成员映射不依赖令牌列表、团队编号或归因头开关。空字符串表示在职但未分组。
_MEMBERS = text("""
    WITH restricted AS (
        SELECT id AS org FROM customer_org WHERE product_models IS NOT NULL
        UNION SELECT customer_org_id FROM customer_team WHERE product_models IS NOT NULL
        UNION SELECT customer_org_id FROM member
               WHERE product_models IS NOT NULL AND status = 'active'
    )
    SELECT o.id AS org, m.id AS member, m.customer_team_id AS team,
        r.org IS NOT NULL AS restricted, o.product_models AS org_scope,
        t.product_models AS team_scope, m.product_models AS member_scope
    FROM customer_org o LEFT JOIN restricted r ON r.org=o.id
    LEFT JOIN member m ON m.customer_org_id=o.id AND m.status='active'
    LEFT JOIN customer_team t ON t.id=m.customer_team_id AND t.customer_org_id=o.id
    WHERE r.org IS NOT NULL OR EXISTS (SELECT FROM customer_team WHERE customer_org_id=o.id)
""")

_RULES = text("""
    WITH rules AS (
        SELECT DISTINCT ON (customer_org_id, subject_id) *,
            date_trunc(CASE period WHEN 'daily' THEN 'day' ELSE 'month' END,
                CAST(:now AS timestamptz), 'Asia/Shanghai') AS period_start
        FROM customer_budget_version
        ORDER BY customer_org_id, subject_id, version DESC
    )
    SELECT r.*, COALESCE(spent.total, 0) AS spent,
        COALESCE(spent.centipoints, 0) AS centipoints FROM rules r
    LEFT JOIN LATERAL (
        SELECT SUM(CASE WHEN u.point_quote->>'wallet'='true'
            THEN (u.point_quote->>'sale_micros')::bigint ELSE u.bill_micros END) AS total,
            sum(d.points)*100 AS centipoints
        FROM usage_record u
        LEFT JOIN point_usage_debit d ON r.cap_centipoints IS NOT NULL
            AND d.org=r.customer_org_id AND d.key=u.settle_key
        LEFT JOIN api_token k ON k.id::text = u.token_id AND k.customer_org_id = r.customer_org_id
        WHERE u.customer_org_id = r.customer_org_id
          AND (CASE WHEN r.is_team THEN u.budget_team_id = r.subject_id
                    WHEN r.tag IS NOT NULL THEN r.tag=ANY(u.billing_tags)
                    ELSE r.subject_id = r.customer_org_id OR k.member_id = r.subject_id END)
          AND coalesce(u.budget_at, u.occurred_at) >= greatest(r.period_start, r.reset_at)
    ) spent ON true
""")


async def project_customers(conn: AsyncConnection, now: datetime) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"managed": True, "strict": False, "keys": {}, "rules": {}}
    )
    for k in await conn.execute(_KEYS, {"now": now}):
        config = out[str(k.org)]
        config["strict"] = k.strict
        if k.digest:
            config["keys"][k.digest] = {
                "org": str(k.org),
                "member": str(k.member),
                "token": str(k.token),
                "alias": k.alias,
                "member_alias": k.member_alias or str(k.member),
                "team": k.team,
            }
    for row in await conn.execute(_MEMBERS):
        members = out[str(row.org)].setdefault("members", {})
        if row.member:
            members[str(row.member)] = str(row.team) if row.team else ""
        if row.restricted:
            products = out[str(row.org)].setdefault("products", {})
            if row.member:
                allowed = intersect_products(row.org_scope, row.team_scope, row.member_scope)
                products[str(row.member)] = (
                    True if allowed is None else dict.fromkeys(allowed, True)
                )
    day, month, _ = spend_fields(now)
    for r in await conn.execute(_RULES, {"now": now}):
        subject = f"tag:{r.customer_org_id}:{r.tag}" if r.tag else str(r.subject_id)
        out[str(r.customer_org_id)]["rules"][subject] = {
            "is_team": r.is_team,
            "period": r.period,
            "version": r.version,
            "cap": r.cap_micros or 0,
            "point_cap": r.cap_centipoints or 0,
            "point_spent": int(r.centipoints),
            "rpm": r.rpm or 0,
            "tpm": r.tpm or 0,
            "webhook": r.webhook,
            "field": day if r.period == "daily" else month,
            "spent": int(r.spent),
            "reset": int(r.reset_at.timestamp() * 1000) if r.reset_at else 0,
        }
    return out
