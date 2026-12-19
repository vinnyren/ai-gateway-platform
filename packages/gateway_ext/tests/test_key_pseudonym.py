from types import SimpleNamespace

import pytest
from litellm.proxy._types import ProxyException

from gateway_ext.key_grants import check_grant


def test_only_replace_user_from_authenticated_identity() -> None:
    payload = {"user": "private", "metadata": {"token_id": "forged"}}
    check_grant(SimpleNamespace(metadata={}), payload)
    assert payload["user"] == "private"
    auth = SimpleNamespace(metadata={"portal_policy": {"pseudonym": True}, "token_id": "a"})
    check_grant(auth, payload)
    alias = payload["user"]
    assert isinstance(alias, str) and len(alias) == 64
    check_grant(auth, payload)
    assert payload["user"] == alias
    auth.metadata["token_id"] = "b"
    check_grant(auth, payload)
    assert payload["user"] != alias
    del auth.metadata["token_id"]
    with pytest.raises(ProxyException):
        check_grant(auth, payload)
