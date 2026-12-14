"""实名核验的纯计算部分（方案 5.10、7.1）：证件号规范化、校验位、脱敏。

送云厂商核验前先在本地校验格式与校验位：明显错误的号码不必花一次核验费用，也挡住随手乱填。
本地校验通过不代表实名通过，是否「人证一致」只有核验接口能回答。

- 个人：中国大陆居民身份证 18 位（GB 11643-1999，ISO 7064 MOD 11-2 校验位，出生日期须真实）。
  港澳台居民居住证与外国人永久居留身份证同为 18 位、同一校验算法，一并接受；其他证件走人工。
- 企业：统一社会信用代码 18 位（GB 32100-2015，31 个字符的字符集，MOD 31 校验位）。
"""

import unicodedata
from datetime import date
from enum import StrEnum

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK = "10X98765432"

USCC_CHARSET = "0123456789ABCDEFGHJKLMNPQRTUWXY"
_USCC_WEIGHTS = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)


class SubjectType(StrEnum):
    INDIVIDUAL = "individual"
    ENTERPRISE = "enterprise"


class IdentityError(ValueError):
    """证件号或姓名格式不对。消息面向用户，不含号码本身。"""


def normalize_id(raw: str) -> str:
    """全角转半角、去空白与连字符、转大写。"""
    text = unicodedata.normalize("NFKC", raw)
    return "".join(ch for ch in text if not ch.isspace() and ch != "-").upper()


def resident_id_check(body: str) -> str:
    """前 17 位的校验位。"""
    total = sum(int(ch) * w for ch, w in zip(body, _ID_WEIGHTS, strict=True))
    return _ID_CHECK[total % 11]


def validate_resident_id(raw: str, today: date | None = None) -> str:
    """返回规范化后的身份证号；格式、出生日期或校验位不对时抛 IdentityError。"""
    number = normalize_id(raw)
    if len(number) != 18 or not number[:17].isdigit() or number[0] == "0":
        raise IdentityError("身份证号须为 18 位")
    try:
        born = date(int(number[6:10]), int(number[10:12]), int(number[12:14]))
    except ValueError as exc:
        raise IdentityError("身份证号中的出生日期无效") from exc
    if born.year < 1900 or born > (today or date.today()):
        raise IdentityError("身份证号中的出生日期无效")
    if number[17] != resident_id_check(number[:17]):
        raise IdentityError("身份证号校验位不正确")
    return number


def credit_code_check(body: str) -> str:
    """统一社会信用代码前 17 位的校验位。"""
    total = sum(USCC_CHARSET.index(ch) * w for ch, w in zip(body, _USCC_WEIGHTS, strict=True))
    return USCC_CHARSET[(31 - total % 31) % 31]


def validate_credit_code(raw: str) -> str:
    """返回规范化后的统一社会信用代码；格式或校验位不对时抛 IdentityError。"""
    code = normalize_id(raw)
    if len(code) != 18 or any(ch not in USCC_CHARSET for ch in code):
        raise IdentityError("统一社会信用代码须为 18 位数字或大写字母（不含 I、O、Z、S、V）")
    if code[17] != credit_code_check(code[:17]):
        raise IdentityError("统一社会信用代码校验位不正确")
    return code


def validate_id(subject_type: SubjectType, raw: str, today: date | None = None) -> str:
    if subject_type == SubjectType.INDIVIDUAL:
        return validate_resident_id(raw, today)
    return validate_credit_code(raw)


def normalize_name(raw: str, *, max_len: int) -> str:
    """姓名或企业名称：NFKC、去首尾空白、把间隔号统一为「·」。"""
    name = unicodedata.normalize("NFKC", raw).strip().replace("•", "·").replace("・", "·")
    if len(name) < 2 or len(name) > max_len:
        raise IdentityError(f"名称须为 2–{max_len} 个字符")
    if any(unicodedata.category(ch).startswith("C") for ch in name):
        raise IdentityError("名称含有不可见字符")
    return name


def mask_id(number: str) -> str:
    """脱敏显示：保留前 3 位与后 4 位。"""
    if len(number) <= 7:
        return "*" * len(number)
    return number[:3] + "*" * (len(number) - 7) + number[-4:]
