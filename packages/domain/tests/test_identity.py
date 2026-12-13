from datetime import date

import pytest

from gw_domain.identity import (
    IdentityError,
    SubjectType,
    credit_code_check,
    mask_id,
    normalize_name,
    resident_id_check,
    validate_credit_code,
    validate_id,
    validate_resident_id,
)

TODAY = date(2026, 12, 13)


def resident_id(body: str) -> str:
    return body + resident_id_check(body)


def credit_code(body: str) -> str:
    return body + credit_code_check(body)


def test_published_resident_id_example_checks() -> None:
    # GB 11643-1999 附录中的示例号码
    assert validate_resident_id("11010519491231002X", TODAY) == "11010519491231002X"


def test_resident_id_normalizes_full_width_and_lowercase_x() -> None:
    assert validate_resident_id("１１０１０５ 19491231002x", TODAY) == "11010519491231002X"


@pytest.mark.parametrize(
    ("number", "message"),
    [
        ("1101051949123100", "18 位"),
        ("01010519491231002X", "18 位"),
        ("110105194912310021", "校验位"),
        (resident_id("11010519490230002"), "出生日期"),
        (resident_id("11010518991231002"), "出生日期"),
        (resident_id("11010520270101002"), "出生日期"),
    ],
)
def test_resident_id_rejects(number: str, message: str) -> None:
    with pytest.raises(IdentityError, match=message):
        validate_resident_id(number, TODAY)


def test_resident_id_error_does_not_echo_the_number() -> None:
    with pytest.raises(IdentityError) as exc:
        validate_resident_id("110105194912310021", TODAY)
    assert "110105" not in str(exc.value)


def test_published_credit_code_example_checks() -> None:
    # GB 32100-2015 附录中的示例代码
    assert validate_credit_code("91350100M000100Y43") == "91350100M000100Y43"


def test_credit_code_rejects_bad_check_and_charset() -> None:
    with pytest.raises(IdentityError, match="校验位"):
        validate_credit_code("91350100M000100Y44")
    with pytest.raises(IdentityError, match="不含 I"):
        validate_credit_code("91350100I000100Y43")


def test_credit_code_check_can_be_zero() -> None:
    # 校验和恰好被 31 整除时校验位是 0 而不是越界
    for n in range(10_000):
        body = f"9135010000{n:07d}"
        if credit_code_check(body) == "0":
            assert validate_credit_code(body + "0") == body + "0"
            return
    pytest.fail("no body with check 0 found")


def test_validate_id_dispatches_on_subject_type() -> None:
    assert validate_id(SubjectType.ENTERPRISE, credit_code("91110000600037341")).startswith("911")
    with pytest.raises(IdentityError):
        validate_id(SubjectType.INDIVIDUAL, credit_code("91110000600037341"), TODAY)


def test_normalize_name() -> None:
    assert normalize_name(" 阿卜杜•热合曼 ", max_len=30) == "阿卜杜·热合曼"
    with pytest.raises(IdentityError):
        normalize_name("张", max_len=30)
    with pytest.raises(IdentityError):
        normalize_name("张​三", max_len=30)


def test_mask_id() -> None:
    assert mask_id("11010519491231002X") == "110***********002X"
    assert mask_id("1234") == "****"
