"""只读抽检最新归档批次。只保留核验结果，不保存或返回调用行。"""

import asyncio
import calendar
import gzip
import hashlib
import json
import re
import zlib
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from gw_contracts.content_archive import ObjectStore
from portal_api.settings import Settings


class Check(BaseModel):
    label: str
    state: Literal["ok", "failed", "unknown"]
    detail: str


class Inspection(BaseModel):
    basis: str
    checked_at: datetime
    valid_until: datetime
    checks: list[Check]


class ArchiveDay(BaseModel):
    day: date
    key: str
    rows: int = Field(ge=0, strict=True)
    sha256: str = Field(pattern="^[a-f0-9]{64}$")


class Manifest(BaseModel):
    table: Literal["usage_event"]
    month: int
    rows: int
    days: list[ArchiveDay]


def _lifecycle(store: ObjectStore, label: str) -> Check:
    try:
        result = store.client.get_bucket_lifecycle_configuration(Bucket=store.bucket)
        rules = [r for r in result["Rules"] if r["Status"] == "Enabled"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchLifecycleConfiguration":
            rules = []
        else:
            return Check(label=label, state="failed", detail="无法回读，请核实存储权限或兼容性")
    except (BotoCoreError, KeyError, TypeError):
        return Check(label=label, state="failed", detail="无法连接对象存储")
    expiry = sum("Expiration" in r or "NoncurrentVersionExpiration" in r for r in rules)
    return Check(
        label=label,
        state="failed" if expiry else "ok",
        detail=f"启用 {len(rules)} 条规则，其中 {expiry} 条可能自动删除对象",
    )


def _read_manifest(store: ObjectStore, batch: dict[str, Any]) -> tuple[Manifest, str]:
    prefix = batch["prefix"]
    month = int(batch["month"])
    if not re.fullmatch(
        rf"usage-event/{month}/[0-9]{{8}}T[0-9]{{6}}Z(?:-[0-9a-f]{{32}})?/", prefix
    ):
        raise ValueError("非法归档路径")
    data = store.client.get_object(Bucket=store.bucket, Key=store.root + prefix + "manifest.json")
    with closing(data["Body"]) as stream:
        raw = stream.read(1_048_577)
    if len(raw) > 1_048_576:
        raise ValueError("清单过大")
    manifest = Manifest.model_validate_json(raw)
    count = calendar.monthrange(month // 100, month % 100)[1]
    if (
        month != manifest.month
        or int(batch["days"]) != count
        or len(manifest.days) != count
        or int(batch["rows"]) != manifest.rows
        or sum(day.rows for day in manifest.days) != manifest.rows
    ):
        raise ValueError("批次记录与清单不一致")
    for i, day in enumerate(manifest.days, 1):
        expected = date(month // 100, month % 100, i)
        if day.day != expected or day.key != f"{prefix}{expected}.jsonl.gz":
            raise ValueError("日期或路径不匹配")
    return manifest, hashlib.sha256(raw).hexdigest()


def _recover(store: ObjectStore, sample: ArchiveDay) -> Check:
    digest = hashlib.sha256()
    rows = 0
    source = store.client.get_object(Bucket=store.bucket, Key=store.root + sample.key)
    with closing(source["Body"]) as body, gzip.GzipFile(fileobj=body) as archive:
        while line := archive.readline(1_048_577):
            if len(line) > 1_048_576 or archive.tell() > 256 * 1024**2:
                return Check(
                    label="恢复抽检", state="unknown", detail="超出在线抽检上限，须离线核验"
                )
            row = json.loads(line)
            if (
                not isinstance(row, dict)
                or not row.get("call_id")
                or not row.get("principal_id")
                or str(row.get("occurred_at"))[:10] != sample.day.isoformat()
            ):
                raise ValueError("抽检行不匹配")
            digest.update(line)
            rows += 1
    if digest.hexdigest() != sample.sha256 or rows != sample.rows:
        raise ValueError("行数或摘要不一致")
    return Check(
        label="恢复抽检", state="ok", detail=f"{sample.day} · {rows} 行 · SHA-256 {sample.sha256}"
    )


async def verify_archive(store: ObjectStore, batch: dict[str, Any]) -> list[Check]:
    checks = []
    try:
        manifest, digest = await asyncio.to_thread(_read_manifest, store, batch)
        keys = set(await store.keys(batch["prefix"]))
        if any(day.key not in keys for day in manifest.days):
            raise ValueError("缺少对象")
        checks.append(
            Check(
                label="用量归档清单",
                state="ok",
                detail=f"{batch['prefix']} · {len(manifest.days)} 天 · {manifest.rows} 行 "
                f"· SHA-256 {digest}",
            )
        )
        sample = next((day for day in manifest.days if day.rows), None)
        if sample:
            checks.append(await asyncio.to_thread(_recover, store, sample))
        else:
            checks.append(Check(label="恢复抽检", state="unknown", detail="本批次无非空样本"))
    except (BotoCoreError, ClientError, OSError, EOFError, ValueError, zlib.error):
        if not checks:
            checks.append(
                Check(label="用量归档清单", state="failed", detail="清单不匹配或归档对象缺失")
            )
        checks.append(Check(label="恢复抽检", state="failed", detail="无法恢复或行数、摘要不匹配"))
    return checks


async def collect(
    session: AsyncSession, settings: Settings, ch: ClickHouse | None, basis: str
) -> Inspection:
    now = datetime.now(UTC)
    checks = []
    pg_timezone = await session.scalar(text("SHOW timezone"))
    batch = None
    if ch:
        try:
            zone = (await ch.query("SELECT timezone() AS zone"))[0]["zone"]
            utc = {"UTC", "Etc/UTC", "GMT"}
            checks.append(
                Check(
                    label="存储时区",
                    state="ok" if zone in utc and pg_timezone in utc else "failed",
                    detail=f"PostgreSQL {pg_timezone} · ClickHouse {zone}",
                )
            )
            parts = await ch.query("""
                SELECT table, partition, sum(rows) AS n FROM system.parts
                WHERE active AND database = currentDatabase()
                AND table IN ('usage_event','usage_event_archiving','usage_daily',
                              'audit_log','request_trace')
                GROUP BY table, partition ORDER BY table, partition DESC
            """)
            staging = any(r["table"] == "usage_event_archiving" for r in parts)
            checks.append(
                Check(
                    label="实际分区",
                    state="failed" if staging else "ok" if parts else "unknown",
                    detail=" · ".join(
                        f"{r['table']} / {r['partition']} ({r['n']} 行)" for r in parts
                    )
                    or "未找到活跃分区",
                )
            )
            batches = await ch.query("""
                SELECT month,prefix,days,rows FROM usage_archive FINAL
                ORDER BY archived_at DESC,prefix DESC LIMIT 1
            """)
            batch = batches[0] if batches else None
        except (ClickHouseError, httpx.HTTPError):
            checks.append(Check(label="用量库", state="failed", detail="分区或归档记录查询失败"))
    else:
        checks.append(Check(label="实际分区", state="unknown", detail="未配置用量库"))
    access = settings.s3_access_key and settings.s3_secret_key.get_secret_value()
    if not access:
        checks.append(Check(label="对象生命周期", state="unknown", detail="未配置对象存储访问凭据"))
    else:
        store = ObjectStore.create(
            settings.s3_endpoint,
            settings.usage_archive_bucket,
            settings.s3_access_key,
            access,
            settings.s3_region,
        )
        try:
            for bucket, label in [
                (settings.s3_bucket, "内容桶生命周期"),
                (settings.usage_archive_bucket, "用量桶生命周期"),
                (settings.audit_anchor_bucket, "审计锚点桶生命周期"),
            ]:
                if bucket:
                    checks.append(
                        await asyncio.to_thread(
                            _lifecycle, ObjectStore(store.client, bucket), label
                        )
                    )
            if batch:
                checks.extend(await verify_archive(store, batch))
        finally:
            await asyncio.to_thread(store.client.close)
    if not batch or not access:
        for label in ("用量归档清单", "恢复抽检"):
            checks.append(Check(label=label, state="unknown", detail="暂无可读取的归档批次"))
    return Inspection(
        basis=basis,
        checked_at=now,
        valid_until=now + timedelta(hours=settings.retention_evidence_hours),
        checks=checks,
    )
