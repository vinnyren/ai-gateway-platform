import pytest

from gw_domain.points import PointPolicy


def test_point_policy_uses_one_final_rounding() -> None:
    policy = PointPolicy.parse({"contract_ppm": 900000, "period_ppm": 800000, "group_ppm": 950000})
    value = policy.convert(5000)
    assert (value.exact, value.charged, value.residue, value.micros) == (
        "0.342",
        "0.34",
        "0.002",
        3400,
    )
    assert policy.convert(0).charged == "0.00"
    assert PointPolicy.parse({}).convert(50).charged == "0.01"
    assert PointPolicy.parse({"rounding": "up"}).convert(1).residue == "-0.0099"
    assert PointPolicy.parse({"points_per_yuan": 150}).convert(1000000).charged == "150.00"


@pytest.mark.parametrize(
    "bad",
    [
        {"points_per_yuan": False},
        {"contract_ppm": 1.5},
        {"period_ppm": 0},
        {"rounding": "truncate"},
        {"fee": 10},
        {"a": None},
        None,
        [],
        {"group_ppm": 5_000_000, "period_ppm": 3_000_000},
    ],
)
def test_bad_policy_is_not_published(bad: object) -> None:
    with pytest.raises(ValueError):
        PointPolicy.parse(bad)
