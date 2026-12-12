"""内容归档的加密格式与对象键。不依赖外部服务。"""

import base64
import os
from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from cryptography.exceptions import InvalidTag

from gw_contracts.content_archive import (
    ContentArchiveError,
    KeyRing,
    content_day,
    object_key,
    record_key,
    seal,
    unseal,
)
from gw_contracts.events import ContentRecord, PrincipalKind


def _b64(key: bytes) -> str:
    return base64.b64encode(key).decode()


def _record(**overrides: object) -> ContentRecord:
    fields: dict[str, object] = {
        "call_id": "call-1",
        "principal_kind": PrincipalKind.DEPARTMENT,
        "principal_id": "dep-1",
        "token_id": "tok-1",
        "model": "fake-chat",
        "succeeded": True,
        "occurred_at": datetime(2026, 12, 12, 23, 59, 59, tzinfo=UTC),
        "request": [{"role": "user", "content": "机密内容"}],
        "response": {"choices": [{"message": {"content": "pong"}}]},
    }
    return ContentRecord.model_validate(fields | overrides)


def test_object_key_uses_utc_day() -> None:
    east8 = timezone(timedelta(hours=8))
    record = _record(occurred_at=datetime(2026, 12, 13, 7, 0, tzinfo=east8))
    assert content_day(record.occurred_at) == date(2026, 12, 12)
    assert record_key(record) == "department/dep-1/2026-12-12/call-1"


def test_object_key_rejects_path_separators() -> None:
    with pytest.raises(ContentArchiveError):
        object_key(PrincipalKind.DEPARTMENT, "dep-1", date(2026, 1, 1), "../x")


def test_seal_roundtrip_and_ciphertext_hides_content() -> None:
    dek = os.urandom(32)
    record = _record()
    key = record_key(record)
    blob = seal(dek, key, record)
    assert "机密内容".encode() not in blob and b"pong" not in blob
    assert unseal(dek, key, blob) == record


def test_object_bound_to_its_key_and_dek() -> None:
    dek = os.urandom(32)
    record = _record()
    blob = seal(dek, record_key(record), record)
    with pytest.raises(InvalidTag):
        unseal(dek, "department/dep-2/2026-12-12/call-1", blob)  # 挪到别的主体下
    with pytest.raises(InvalidTag):
        unseal(os.urandom(32), record_key(record), blob)


def test_keyring_wrap_unwrap_and_rotation() -> None:
    old, new = os.urandom(32), os.urandom(32)
    dek = os.urandom(32)
    kek_id, wrapped = KeyRing.parse(f"k1:{_b64(old)}").wrap(dek, "department/dep-1/2026-12-12")
    assert kek_id == "k1"
    rotated = KeyRing.parse(f"k2:{_b64(new)},k1:{_b64(old)}")
    assert rotated.active_id == "k2"
    assert rotated.unwrap("k1", wrapped, "department/dep-1/2026-12-12") == dek
    with pytest.raises(InvalidTag):  # 包裹后的密钥不能挪给别的主体或日期
        rotated.unwrap("k1", wrapped, "department/dep-1/2026-12-13")
    with pytest.raises(ContentArchiveError):
        KeyRing.parse(f"k2:{_b64(new)}").unwrap("k1", wrapped, "department/dep-1/2026-12-12")


@pytest.mark.parametrize("spec", ["", "k1", f"k1:{_b64(os.urandom(16))}", ":abc"])
def test_keyring_rejects_bad_spec(spec: str) -> None:
    with pytest.raises((ContentArchiveError, ValueError)):
        KeyRing.parse(spec)
