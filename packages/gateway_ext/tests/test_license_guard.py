import pytest

from gateway_ext.license_guard import EnterpriseLicenseDetectedError, assert_no_enterprise_license


def test_passes_without_license() -> None:
    assert_no_enterprise_license({})


def test_passes_with_empty_value() -> None:
    assert_no_enterprise_license({"LITELLM_LICENSE": ""})


def test_refuses_enterprise_license() -> None:
    with pytest.raises(EnterpriseLicenseDetectedError):
        assert_no_enterprise_license({"LITELLM_LICENSE": "abc"})
