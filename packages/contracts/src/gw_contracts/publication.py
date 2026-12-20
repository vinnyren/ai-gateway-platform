"""Model visibility shared by the catalog and customer gateway."""

import hashlib
from typing import Literal

from pydantic import BaseModel, Field, TypeAdapter

PUBLICATION_KEY = "gw:catalog:published:v1"


class Publication(BaseModel, frozen=True, extra="forbid"):
    audience: Literal["public", "customers", "preview"]
    rollout: int = Field(ge=1, le=100, strict=True)

    def allows(self, model: str, org: str | None) -> bool:
        if not org:
            return self.audience == "public" and self.rollout == 100
        if self.audience == "preview":
            return False
        bucket = int.from_bytes(hashlib.sha256(f"{model}:{org}".encode()).digest()[:8], "big") % 100
        return bucket < self.rollout


CATALOG = TypeAdapter(dict[str, Publication])
