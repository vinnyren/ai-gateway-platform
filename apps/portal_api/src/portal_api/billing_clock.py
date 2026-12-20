"""Calendar for closing, dunning and financial review. Never used for credentials or retention."""

from contextvars import ContextVar
from datetime import UTC, datetime

as_of: ContextVar[datetime | None] = ContextVar("billing_as_of", default=None)


def now() -> datetime:
    return as_of.get() or datetime.now(UTC)
