"""Persist the in-memory demo doubles alongside durable databases. No personal deployments."""

import base64
import json
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet

_FIELDS = (
    "teams",
    "keys",
    "deployments",
    "router_settings",
    "profiles",
    "routing_runtime",
    "cache_settings",
    "priority",
    "limit",
)


def save(app: Any, fake: Any, root: Path, key: bytes) -> None:
    data = {name: getattr(fake, name) for name in _FIELDS}
    data.update(
        resources=fake.resources.docs,
        downstream=vars(fake.downstream),
        target=getattr(app.state, "demo_target", ""),
    )
    tmp = root / "standins.tmp"
    tmp.write_bytes(
        Fernet(base64.urlsafe_b64encode(key)).encrypt(json.dumps(data, default=str).encode())
    )
    tmp.chmod(0o600)
    tmp.replace(root / "initialized")


async def resume(app: Any, fake: Any, root: Path, key: bytes) -> None:
    data = json.loads(
        Fernet(base64.urlsafe_b64encode(key)).decrypt((root / "initialized").read_bytes())
    )
    for name in _FIELDS:
        setattr(fake, name, data[name])
    fake.resources.docs = data["resources"]
    vars(fake.downstream).update(data["downstream"])
    app.state.demo_target = data["target"]
    if hasattr(app.state, "resume_background"):
        await app.state.resume_background(app)
