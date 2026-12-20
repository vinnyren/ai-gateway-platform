"""Provision a private localhost shortcut without embedding supplier credentials."""

import os
import secrets
from pathlib import Path

from .store import private


def shortcut(root: Path) -> None:
    os.umask(0o077)
    owner = root / "owner"
    if not owner.exists():
        owner.write_text(secrets.token_urlsafe(32))
    launcher = root.parent / "打开内部 Playground.html"
    with launcher.open("w") as fp:
        os.fchmod(fp.fileno(), 0o600)
        fp.write(
            '<!doctype html><meta charset="UTF-8"><meta name="referrer" content="no-referrer">'
            "<title>枢衡 · 本机内部测试</title><script>location.replace("
            '"http://localhost:8890/admin/runtime?lab=1#owner=' + private(owner) + '")</script>'
        )


if __name__ == "__main__":
    shortcut(Path.home() / ".local/share/ai-gateway-platform/unified/live")
