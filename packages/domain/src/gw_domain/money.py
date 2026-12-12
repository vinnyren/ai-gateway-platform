"""金额单位。

平台内一切金额都是整数「微元」：1 微元 = 10⁻⁶ 元（人民币）。禁止用 float 表示金额。
"""

from typing import NewType

Micro = NewType("Micro", int)
"""整数微元。"""

MICRO_PER_YUAN = 1_000_000


def ceil_div(numerator: int, denominator: int) -> int:
    """整数向上取整除法，要求分母为正。"""
    if denominator <= 0:
        raise ValueError("denominator must be positive")
    return -(-numerator // denominator)
