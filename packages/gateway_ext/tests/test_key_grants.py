from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from litellm.proxy._types import ProxyException

from gateway_ext.key_grants import check_grant


def test_closed_until_expired_grant_reconciled() -> None:
    now = datetime.now(UTC)
    check_grant(SimpleNamespace(metadata={}))

    def key(until: str) -> SimpleNamespace:
        return SimpleNamespace(metadata={"portal_policy": {"until": until}})

    check_grant(key((now + timedelta(minutes=1)).isoformat()))
    for bad in [now.isoformat(), "pending", now.replace(tzinfo=None).isoformat()]:
        with pytest.raises(ProxyException):
            check_grant(key(bad))
