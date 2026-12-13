"""审计链尾锚定（方案 5.11）：每日把审计哈希链的链尾写入开启对象锁定（WORM）的对象存储。

数据库管理员可以绕过 append-only 触发器重写整条链（重算每一行的哈希），库内自校验发现不了；
链尾一旦写进锁定期内不可删改的对象存储，重写过的链就对不上历史锚点。

- 锚点对象 `anchors/<UTC 日期>.json`：{tail_id, tail_hash, anchored_at, checked, previous}
- 写锚点前先校验：上一个锚点那一行的哈希必须没变，再从那里往后复算到链尾；不通过就不写、告警
- 存储桶须在创建时开启对象锁定；写入带 COMPLIANCE 保留期（默认 3 年，与审计留存一致），
  保留期内任何人（含根账号）都删不掉该版本。同名对象被覆盖只会多出新版本，
  所以校验时一个锚点有多个版本即视为被篡改，读取一律取最早的版本
"""

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.content_archive import ObjectStore
from portal_api import audit
from portal_api.models import AuditLog
from portal_api.settings import Settings

PREFIX = "anchors/"


class AnchorError(Exception):
    pass


@dataclass(frozen=True)
class Anchor:
    key: str
    tail_id: int
    tail_hash: str
    anchored_at: str
    checked: int
    previous: str | None

    def body(self) -> bytes:
        return json.dumps(
            {
                "tail_id": self.tail_id,
                "tail_hash": self.tail_hash,
                "anchored_at": self.anchored_at,
                "checked": self.checked,
                "previous": self.previous,
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode()


class AnchorStore:
    """锚点对象的读写。client 为 boto3 S3 客户端（同步，调用放线程池）。"""

    def __init__(self, client: Any, bucket: str, retention_days: int, root: str = "") -> None:
        """root 为桶内根前缀（测试用，多个测试共用一个桶）。"""
        self.client = client
        self.bucket = bucket
        self.retention_days = retention_days
        self.root = root

    async def ensure_bucket(self) -> None:
        """不存在时以对象锁定模式建桶。已存在的桶必须已开启对象锁定（无法事后补开）。"""

        def _ensure() -> None:
            from botocore.exceptions import ClientError

            try:
                self.client.head_bucket(Bucket=self.bucket)
            except ClientError:
                self.client.create_bucket(
                    Bucket=self.bucket, ObjectLockEnabledForBucket=self.retention_days > 0
                )
            if self.retention_days > 0:
                config = self.client.get_object_lock_configuration(Bucket=self.bucket)
                enabled = config.get("ObjectLockConfiguration", {}).get("ObjectLockEnabled")
                if enabled != "Enabled":
                    raise AnchorError(f"bucket {self.bucket} has no object lock enabled")

        await asyncio.to_thread(_ensure)

    async def put(self, anchor: Anchor) -> None:
        kwargs: dict[str, Any] = {}
        if self.retention_days > 0:
            kwargs = {
                "ObjectLockMode": "COMPLIANCE",
                "ObjectLockRetainUntilDate": datetime.now(UTC)
                + timedelta(days=self.retention_days),
            }
        await asyncio.to_thread(
            self.client.put_object,
            Bucket=self.bucket,
            Key=self.root + anchor.key,
            Body=anchor.body(),
            ContentType="application/json",
            **kwargs,
        )

    async def versions(self) -> dict[str, list[str]]:
        """锚点键 → 版本 id（从旧到新）。未开启版本控制的桶版本 id 为 "null"。"""

        def _list() -> dict[str, list[str]]:
            found: dict[str, list[tuple[datetime, str]]] = {}
            paginator = self.client.get_paginator("list_object_versions")
            prefix = self.root + PREFIX
            try:
                pages = list(paginator.paginate(Bucket=self.bucket, Prefix=prefix))
            except self.client.exceptions.NoSuchBucket:
                return {}  # 首次锚定任务运行前桶还不存在
            for page in pages:
                for v in page.get("Versions", []):
                    key = v["Key"][len(self.root) :]
                    found.setdefault(key, []).append((v["LastModified"], v["VersionId"]))
                for m in page.get("DeleteMarkers", []):
                    key = m["Key"][len(self.root) :]
                    found.setdefault(key, []).append((m["LastModified"], "delete-marker"))
            return {k: [vid for _, vid in sorted(vs)] for k, vs in found.items()}

        return await asyncio.to_thread(_list)

    async def read(self, key: str, version_id: str) -> Anchor:
        def _get() -> bytes:
            kwargs = {} if version_id == "null" else {"VersionId": version_id}
            response = self.client.get_object(Bucket=self.bucket, Key=self.root + key, **kwargs)
            return cast(bytes, response["Body"].read())

        data = json.loads(await asyncio.to_thread(_get))
        return Anchor(
            key=key,
            tail_id=int(data["tail_id"]),
            tail_hash=str(data["tail_hash"]),
            anchored_at=str(data["anchored_at"]),
            checked=int(data["checked"]),
            previous=data.get("previous"),
        )


def anchor_store(settings: Settings) -> AnchorStore:
    """与调用内容共用对象存储服务和凭据，单独一个开启对象锁定的桶。"""
    objects = ObjectStore.create(
        settings.s3_endpoint,
        settings.audit_anchor_bucket,
        settings.s3_access_key,
        settings.s3_secret_key.get_secret_value(),
        settings.s3_region,
    )
    return AnchorStore(
        objects.client, settings.audit_anchor_bucket, settings.audit_anchor_retention_days
    )


def anchor_key(day: date) -> str:
    return f"{PREFIX}{day.isoformat()}.json"


@dataclass
class AnchorCheck:
    ok: bool = True
    checked: int = 0
    latest: Anchor | None = None
    problems: list[str] = field(default_factory=list)


async def check_anchors(session: AsyncSession, store: AnchorStore) -> AnchorCheck:
    """逐个核对已写入的锚点：每个锚点只能有一个版本，且所指那一行的哈希未变。"""
    result = AnchorCheck()
    versions = await store.versions()
    for key in sorted(versions):
        ids = versions[key]
        if len(ids) != 1 or ids[0] == "delete-marker":
            result.problems.append(f"{key}: {len(ids)} versions")
            result.ok = False
            continue
        anchor = await store.read(key, ids[0])
        row_hash = (
            await session.scalar(select(AuditLog.hash).where(AuditLog.id == anchor.tail_id))
            if anchor.tail_id
            else audit.GENESIS_HASH  # 锚定时链为空
        )
        if row_hash != anchor.tail_hash:
            result.problems.append(f"{key}: row {anchor.tail_id} hash mismatch")
            result.ok = False
        result.checked += 1
        result.latest = anchor
    return result


@dataclass(frozen=True)
class AnchorResult:
    written: Anchor | None
    chain: audit.ChainReport
    anchors: AnchorCheck


async def anchor_tail(session: AsyncSession, store: AnchorStore, today: date) -> AnchorResult:
    """校验后写入今天的锚点。今天已有锚点时只校验不写（锚点不可覆盖）。"""
    anchors = await check_anchors(session, store)
    if not anchors.ok:
        return AnchorResult(None, audit.ChainReport(False, 0, None, ""), anchors)
    latest = anchors.latest
    chain = await audit.verify_chain(
        session,
        after_id=latest.tail_id if latest else 0,
        after_hash=latest.tail_hash if latest else audit.GENESIS_HASH,
    )
    key = anchor_key(today)
    if not chain.ok or (latest is not None and latest.key >= key):
        return AnchorResult(None, chain, anchors)
    tail_id = (
        await session.scalar(select(AuditLog.id).where(AuditLog.hash == chain.tail_hash))
        if chain.checked
        else (latest.tail_id if latest else 0)
    )
    anchor = Anchor(
        key=key,
        tail_id=tail_id or 0,
        tail_hash=chain.tail_hash,
        anchored_at=datetime.now(UTC).isoformat(),
        checked=chain.checked,
        previous=latest.key if latest else None,
    )
    await store.put(anchor)
    return AnchorResult(anchor, chain, anchors)
