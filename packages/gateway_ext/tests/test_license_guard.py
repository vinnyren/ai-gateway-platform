import os
import subprocess
import sys

import pytest

from gateway_ext.license_guard import (
    EXIT_CODE,
    EnterpriseLicenseDetectedError,
    assert_no_enterprise_license,
    enforce,
)


def test_passes_without_license() -> None:
    assert_no_enterprise_license({})


def test_passes_with_empty_value() -> None:
    assert_no_enterprise_license({"LITELLM_LICENSE": ""})


def test_refuses_enterprise_license() -> None:
    with pytest.raises(EnterpriseLicenseDetectedError):
        assert_no_enterprise_license({"LITELLM_LICENSE": "abc"})


def test_enforce_exits_with_config_error_code() -> None:
    with pytest.raises(SystemExit) as info:
        enforce({"LITELLM_LICENSE": "abc"})
    assert info.value.code == EXIT_CODE


def test_entrypoint_exits_78_when_license_present() -> None:
    env = {**os.environ, "LITELLM_LICENSE": "dummy"}
    result = subprocess.run(
        [sys.executable, "-m", "gateway_ext.launch"], env=env, capture_output=True, text=True
    )
    assert result.returncode == EXIT_CODE
    assert "LITELLM_LICENSE" in result.stderr
