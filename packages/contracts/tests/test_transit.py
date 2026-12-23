import os
from pathlib import Path

import pytest

from gw_contracts.content_archive import ContentArchiveError
from gw_contracts.content_transit import Transit


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org/v1/transit/a",
        "https://u@example.org/v1/transit/a",
        "https://example.org/v1/transit/a?token=x",
        "https://example.org/other/a",
        "http://127.0.0.1/v1/transit/../keys",
    ],
)
def test_restricted_endpoint(url: str) -> None:
    with pytest.raises(ValueError):
        Transit(url, "")


async def test_credential_rotation_and_strict_custody(tmp_path: Path) -> None:
    secret = tmp_path / "token"
    secret.write_text("first")
    secret.chmod(0o600)
    service = Transit("http://127.0.0.1:1/v1/transit/archive", str(secret))
    assert service.key_id == "transit/archive"
    secret.write_text("renewed")
    assert service.token() == "renewed"
    link = tmp_path / "shortcut"
    link.symlink_to(secret)
    with pytest.raises(ValueError):
        Transit(service.endpoint, str(link))
    secret.chmod(0o644)
    with pytest.raises(ContentArchiveError, match="未回退"):
        await service.apply("role/day", dek=os.urandom(32))
    with pytest.raises(ValueError):
        await service.apply("role/day")


@pytest.mark.skipif(
    not os.getenv("TEST_ARCHIVE_TRANSIT"), reason="explicit private Transit fixture only"
)
async def test_real_context_cannot_be_substituted() -> None:
    service = Transit(os.environ["TEST_ARCHIVE_TRANSIT"], os.environ["TEST_ARCHIVE_TOKEN_FILE"])
    key = os.urandom(32)
    blob = await service.apply("subject/day", dek=key)
    assert blob.startswith(b"vault:v") and key not in blob
    assert await service.apply("subject/day", ciphertext=blob) == key
    with pytest.raises(ContentArchiveError):
        await service.apply("other/day", ciphertext=blob)
