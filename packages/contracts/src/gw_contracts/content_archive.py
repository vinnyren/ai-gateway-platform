"""调用内容归档的共享约定（方案 5.13、ADR-0004、ADR-0016）。

portal_worker 写入，portal_api 调阅与销毁，两边必须对下列约定完全一致：

- 对象键：``{主体类型}/{主体 id}/{YYYY-MM-DD}/{call_id}``，日期取调用结束时刻的 UTC 日
- 数据密钥（DEK）：每个主体每个 UTC 日一把 AES-256 密钥，由主密钥（KEK）以 AES-GCM 包裹后
  存入门户库 content_key 表；附加数据为 ``主体类型/主体 id/日期``，
  包裹后的密钥不能挪给别的主体或日期
- 对象：``b"GWC1" + 12 字节 nonce + AES-GCM(gzip(JSON))``，附加数据为对象键，
  对象被复制到别的键下即无法解密
- 加密销毁：把 wrapped_dek 置空并记 destroyed_at，该主体该日的内容即不可恢复；之后再删除对象。
  已销毁的日期不会再生成新密钥，迟到的内容直接丢弃

content_key 表的 DDL 由 portal_api 的 Alembic 迁移维护，这里的 Table 定义必须与之一致
（portal_api 测试会比对）。
"""

import asyncio
import base64
import gzip
import os
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, cast

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Index,
    LargeBinary,
    MetaData,
    String,
    Table,
    and_,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts.content_transit import Transit
from gw_contracts.events import ContentRecord, PrincipalKind

MAGIC = b"GWC1"
NONCE_BYTES = 12
KEY_BYTES = 32


class ContentArchiveError(Exception):
    pass


# ---------- 对象键 ----------


def content_day(occurred_at: datetime) -> date:
    return occurred_at.astimezone(UTC).date()


def day_prefix(kind: PrincipalKind | str, principal_id: str, day: date) -> str:
    return f"{PrincipalKind(kind).value}/{principal_id}/{day.isoformat()}/"


def object_key(kind: PrincipalKind | str, principal_id: str, day: date, call_id: str) -> str:
    if "/" in call_id or "/" in principal_id:
        raise ContentArchiveError("principal_id and call_id must not contain '/'")
    return day_prefix(kind, principal_id, day) + call_id


def record_key(record: ContentRecord) -> str:
    return object_key(
        record.principal_kind,
        record.principal_id,
        content_day(record.occurred_at),
        record.call_id,
    )


# ---------- 主密钥 ----------


@dataclass(frozen=True, slots=True)
class KeyRing:
    """主密钥集合。第一把用于包裹新 DEK，其余只用于解开旧 DEK（轮换期间）。"""

    active_id: str
    keys: dict[str, bytes]

    @classmethod
    def parse(cls, spec: str) -> "KeyRing":
        """格式：``id:base64[,id:base64...]``，每把 32 字节。"""
        keys: dict[str, bytes] = {}
        for part in (p.strip() for p in spec.split(",")):
            if not part:
                continue
            kek_id, sep, encoded = part.partition(":")
            if not sep or not kek_id:
                raise ContentArchiveError("KEK spec must be id:base64[,id:base64...]")
            key = base64.b64decode(encoded, validate=True)
            if len(key) != KEY_BYTES:
                raise ContentArchiveError(f"KEK {kek_id} must be {KEY_BYTES} bytes")
            keys[kek_id] = key
        if not keys:
            raise ContentArchiveError("no KEK configured")
        return cls(active_id=next(iter(keys)), keys=keys)

    def wrap(self, dek: bytes, context: str) -> tuple[str, bytes]:
        nonce = os.urandom(NONCE_BYTES)
        sealed = AESGCM(self.keys[self.active_id]).encrypt(nonce, dek, context.encode())
        return self.active_id, nonce + sealed

    def unwrap(self, kek_id: str, wrapped: bytes, context: str) -> bytes:
        try:
            kek = self.keys[kek_id]
        except KeyError as exc:
            raise ContentArchiveError(f"KEK {kek_id} is not configured") from exc
        return AESGCM(kek).decrypt(wrapped[:NONCE_BYTES], wrapped[NONCE_BYTES:], context.encode())


def _dek_context(kind: PrincipalKind | str, principal_id: str, day: date) -> str:
    return day_prefix(kind, principal_id, day).rstrip("/")


# ---------- 对象加解密 ----------


def seal(dek: bytes, key: str, record: ContentRecord) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    body = gzip.compress(record.model_dump_json().encode(), compresslevel=6)
    return MAGIC + nonce + AESGCM(dek).encrypt(nonce, body, key.encode())


def unseal(dek: bytes, key: str, blob: bytes) -> ContentRecord:
    if not blob.startswith(MAGIC):
        raise ContentArchiveError("not a content archive object")
    nonce = blob[len(MAGIC) : len(MAGIC) + NONCE_BYTES]
    body = AESGCM(dek).decrypt(nonce, blob[len(MAGIC) + NONCE_BYTES :], key.encode())
    return ContentRecord.model_validate_json(gzip.decompress(body))


# ---------- 数据密钥表 ----------

metadata = MetaData()

content_key = Table(
    "content_key",
    metadata,
    Column("principal_kind", String(20), primary_key=True),
    Column("principal_id", String(64), primary_key=True),
    Column("day", Date, primary_key=True),
    Column("kek_id", String(32), nullable=False),
    Column("wrapped_dek", LargeBinary),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    Column("destroyed_at", DateTime(timezone=True)),
    Column("purged_at", DateTime(timezone=True)),
    CheckConstraint(
        "(wrapped_dek IS NULL) = (destroyed_at IS NOT NULL)", name="ck_content_key_destroyed"
    ),
    Index("ix_content_key_day", "day"),
)


def _key_filter(kind: PrincipalKind | str, principal_id: str, day: date) -> Any:
    return and_(
        content_key.c.principal_kind == PrincipalKind(kind).value,
        content_key.c.principal_id == principal_id,
        content_key.c.day == day,
    )


class ContentKeyStore:
    """content_key 表的读写。DEK 只以包裹形式落库，明文只存在于进程内存。"""

    def __init__(
        self, engine: AsyncEngine, keyring: KeyRing | None, transit: Transit | None = None
    ) -> None:
        if not keyring and not transit:
            raise ContentArchiveError("未设置归档主密钥")
        self.engine = engine
        self.keyring = keyring
        self.transit = transit

    @classmethod
    def configured(
        cls, engine: AsyncEngine, local: str, endpoint: str, token_file: str, ca: str
    ) -> "ContentKeyStore":
        if not endpoint and (token_file or ca):
            raise ContentArchiveError("归档 Transit 配置不完整")
        return cls(
            engine,
            KeyRing.parse(local) if local else None,
            Transit(endpoint, token_file, ca) if endpoint else None,
        )

    async def data_key(
        self, kind: PrincipalKind | str, principal_id: str, day: date, *, create: bool
    ) -> bytes | None:
        """返回明文 DEK；已销毁返回 None。create=False 且不存在时也返回 None。

        并发创建由主键冲突裁决：后到者放弃自己生成的密钥，读回先到者的。
        """
        context = _dek_context(kind, principal_id, day)
        lookup = select(content_key.c.kek_id, content_key.c.wrapped_dek).where(
            _key_filter(kind, principal_id, day)
        )
        async with self.engine.connect() as conn:
            row = (await conn.execute(lookup)).first()
        if row is None and create:
            dek = os.urandom(KEY_BYTES)
            if self.transit:
                kek_id = self.transit.key_id
                wrapped = await self.transit.apply(context, dek=dek)
            elif self.keyring:
                kek_id, wrapped = self.keyring.wrap(dek, context)
            else:
                raise ContentArchiveError("归档密钥不可用")
            async with self.engine.begin() as conn:
                await conn.execute(
                    insert(content_key)
                    .values(
                        principal_kind=PrincipalKind(kind).value,
                        principal_id=principal_id,
                        day=day,
                        kek_id=kek_id,
                        wrapped_dek=wrapped,
                    )
                    .on_conflict_do_nothing()
                )
                row = (await conn.execute(lookup)).first()
        if row is None or row.wrapped_dek is None:
            return None
        if row.kek_id.startswith("transit/"):
            if not self.transit or self.transit.key_id != row.kek_id:
                raise ContentArchiveError("归档 Transit 密钥不可用")
            return await self.transit.apply(context, ciphertext=bytes(row.wrapped_dek))
        if not self.keyring:
            raise ContentArchiveError("缺少历史归档密钥")
        return self.keyring.unwrap(row.kek_id, bytes(row.wrapped_dek), context)


# ---------- 对象存储 ----------


class ObjectStore:
    """S3 兼容对象存储（SeaweedFS 或已有对象存储）。boto3 是同步客户端，调用放到线程池。

    root 是桶内的根前缀（如复用已有桶时划出的目录），对调用方透明：传入和返回的都是归档键。
    """

    def __init__(self, client: Any, bucket: str, root: str = "") -> None:
        if root and not root.endswith("/"):
            root += "/"
        self.client = client
        self.bucket = bucket
        self.root = root

    @classmethod
    def create(
        cls,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str = "us-east-1",
        root: str = "",
    ) -> "ObjectStore":
        import boto3
        from botocore.config import Config

        client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
            config=Config(
                s3={"addressing_style": "path"},
                retries={"max_attempts": 3, "mode": "standard"},
                max_pool_connections=32,
            ),
        )
        return cls(client, bucket, root)

    async def ensure_bucket(self) -> None:
        def _ensure() -> None:
            from botocore.exceptions import ClientError

            try:
                self.client.head_bucket(Bucket=self.bucket)
            except ClientError:
                self.client.create_bucket(Bucket=self.bucket)

        await asyncio.to_thread(_ensure)

    async def put(self, key: str, body: bytes) -> None:
        await asyncio.to_thread(
            self.client.put_object,
            Bucket=self.bucket,
            Key=self.root + key,
            Body=body,
            ContentType="application/octet-stream",
        )

    async def put_file(self, key: str, path: str) -> None:
        """上传本地文件（大对象自动分段上传，不整体读入内存）。"""
        await asyncio.to_thread(
            self.client.upload_file,
            path,
            self.bucket,
            self.root + key,
            ExtraArgs={"ContentType": "application/octet-stream"},
        )

    async def get_file(self, key: str, path: str) -> None:
        """下载对象到本地文件（流式）。"""
        await asyncio.to_thread(self.client.download_file, self.bucket, self.root + key, path)

    async def get(self, key: str) -> bytes | None:
        def _get() -> bytes | None:
            try:
                response = self.client.get_object(Bucket=self.bucket, Key=self.root + key)
            except self.client.exceptions.NoSuchKey:
                return None
            return cast(bytes, response["Body"].read())

        return await asyncio.to_thread(_get)

    async def keys(self, prefix: str) -> list[str]:
        def _list() -> list[str]:
            found: list[str] = []
            paginator = self.client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=self.root + prefix):
                found.extend(obj["Key"][len(self.root) :] for obj in page.get("Contents", []))
            return found

        return await asyncio.to_thread(_list)

    async def delete(self, keys: Iterable[str]) -> int:
        batch = list(keys)

        def _delete() -> int:
            deleted = 0
            for start in range(0, len(batch), 1000):
                chunk = batch[start : start + 1000]
                response = self.client.delete_objects(
                    Bucket=self.bucket,
                    Delete={"Objects": [{"Key": self.root + k} for k in chunk], "Quiet": True},
                )
                if response.get("Errors"):
                    raise ContentArchiveError(f"delete failed: {response['Errors'][:3]}")
                deleted += len(chunk)
            return deleted

        return await asyncio.to_thread(_delete)

    async def delete_prefix(self, prefix: str) -> int:
        return await self.delete(await self.keys(prefix))
