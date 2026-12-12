from check import verdict


def test_permissive_licenses_pass() -> None:
    permissive = ["MIT", "Apache-2.0", "BSD-3-Clause", "ISC", "Apache Software License"]
    for expr in permissive:
        assert verdict(expr) is None, expr


def test_copyleft_and_source_available_rejected() -> None:
    for expr in ["AGPL-3.0", "GPL-3.0-only", "LGPL-2.1", "SSPL-1.0", "BUSL-1.1", "RSALv2"]:
        assert verdict(expr) is not None, expr


def test_or_picks_permissive_alternative() -> None:
    assert verdict("(MIT OR GPL-3.0)") is None
    assert verdict("GPL-2.0 OR LGPL-3.0") is not None


def test_unknown_rejected() -> None:
    assert verdict("UNKNOWN") is not None
    assert verdict("") is not None
