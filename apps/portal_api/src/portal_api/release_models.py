"""共享凭证单独加密，发布记录仅保存引用、版本和脱敏检查结果。"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from portal_api.models import Base


class ProviderConnection(Base):
    __tablename__ = "provider_connection"
    personal_owner: Mapped[str | None] = mapped_column(String(255))
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    provider: Mapped[str] = mapped_column(String(64))
    base_url: Mapped[str] = mapped_column(String(500))
    compliance_level: Mapped[str] = mapped_column(String(32))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    secret_kek: Mapped[str]
    secret_sealed: Mapped[bytes]
    revision: Mapped[int] = mapped_column(default=1)


class QuotaPool(Base):
    __tablename__ = "quota_pool"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    connection_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("provider_connection.id"))
    name: Mapped[str] = mapped_column(String(64), unique=True)
    rpm: Mapped[int]
    tpm: Mapped[int]


class ReleaseContract(Base):
    __tablename__ = "release_contract"
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str]
    dimensions: Mapped[int | None]
    max_documents: Mapped[int | None]
    unit: Mapped[str]


class ReleaseBinding(Base):
    __tablename__ = "release_binding"
    channel_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("channel.id"), primary_key=True)
    connection_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("provider_connection.id"))
    pool_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("quota_pool.id"))
    contract: Mapped[str] = mapped_column(ForeignKey("release_contract.name"))
    price_version: Mapped[int | None] = mapped_column(ForeignKey("price_book.version"))
    revision: Mapped[int] = mapped_column(default=1)
    stage: Mapped[str] = mapped_column(default="stable")
    previous_model: Mapped[str | None]
    candidate: Mapped[str | None]
    test_group: Mapped[str | None]
    percent: Mapped[int] = mapped_column(default=0)
    trial: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    observed: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
