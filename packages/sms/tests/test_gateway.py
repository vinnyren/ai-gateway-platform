from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from gw_sms import (
    Blacklist,
    Limits,
    MemoryDao,
    ParamValidator,
    Restricted,
    SmoothWeightedLoad,
    SmsError,
    SmsGateway,
    SmsRateLimited,
    build_blend,
    normalize_phone,
)
from gw_sms.providers.memory import MemorySms


def mem(config_id: str, weight: int = 1, *, fail: bool = False) -> MemorySms:
    blend = build_blend(
        {
            "supplier": "memory",
            "config_id": config_id,
            "weight": weight,
            "fail": fail,
            "templates": {"verify": f"{config_id}-T"},
        }
    )
    assert isinstance(blend, MemorySms)
    return blend


def test_smooth_weighted_order() -> None:
    load: SmoothWeightedLoad[MemorySms] = SmoothWeightedLoad()
    for blend in (mem("a", 5), mem("b"), mem("c")):
        load.add(blend)
    picks = [load.pick() for _ in range(7)]
    assert [p.config_id for p in picks if p] == list("aabacaa")


async def test_failover_and_template_mapping() -> None:
    bad, good = mem("bad", 10, fail=True), mem("good")
    gw = SmsGateway([bad, good])
    resp = await gw.send("13800000000", "verify", {"code": "1"})
    assert resp.success and resp.config_id == "good"
    assert good.sent[0].template_id == "good-T"


async def test_failover_on_supplier_config_error() -> None:
    # 缺 access_key 的阿里云配置在发送时才报错：只影响这一家，照常切到下一家
    broken = build_blend(
        {"supplier": "alibaba", "config_id": "ali", "weight": 10, "templates": {"verify": "T"}}
    )
    good = mem("good")
    gw = SmsGateway([broken, good])
    resp = await gw.send("13800000000", "verify", {"code": "1"})
    assert resp.success and resp.config_id == "good"
    resp = await gw.send("13800000000", "verify", config_id="ali")
    assert not resp.success and resp.code == "CONFIG"


def test_normalize_phone_canonical() -> None:
    for raw in ("13800000000", "+8613800000000", "8613800000000", "+86 138-0000-0000"):
        assert normalize_phone(raw) == "13800000000"
    assert normalize_phone("+14155550100") == "+14155550100"
    assert normalize_phone("+86 10 1234 5678") == "+861012345678"  # 固话不是手机号，原样保留


async def test_pinned_config_does_not_failover() -> None:
    bad, good = mem("bad", fail=True), mem("good")
    gw = SmsGateway([bad, good])
    resp = await gw.send("13800000000", "verify", config_id="bad")
    assert not resp.success and not good.sent


async def test_validation_and_blacklist() -> None:
    dao = MemoryDao()
    blacklist = Blacklist(dao)
    gw = SmsGateway([mem("a")], [blacklist, ParamValidator()])
    with pytest.raises(SmsError, match="格式"):
        await gw.send("12345", "verify")
    await blacklist.add(["138-0000-0000"])
    with pytest.raises(SmsError, match="黑名单"):
        await gw.send("13800000000", "verify")
    with pytest.raises(SmsError, match="黑名单"):  # 带 +86 的写法是同一个号码
        await gw.send("+8613800000000", "verify")
    await blacklist.remove(["13800000000"])
    assert (await gw.send("13800000000", "verify")).success


async def test_restricted_limits_and_rollback() -> None:
    clock = [0.0]
    dao = MemoryDao(clock=lambda: clock[0])
    tz = ZoneInfo("Asia/Shanghai")
    limits = Restricted(
        dao, Limits(per_day=3, per_minute=1), now=lambda: datetime(2026, 12, 16, 10, 0, tzinfo=tz)
    )
    ok, bad = mem("ok"), mem("bad", fail=True)

    gw_bad = SmsGateway([bad], [limits])
    # 发送失败撤销计数：连续失败不占用分钟额度
    for _ in range(3):
        assert not (await gw_bad.send("13800000000", "verify")).success

    gw = SmsGateway([ok], [limits])
    assert (await gw.send("13800000000", "verify")).success
    with pytest.raises(SmsRateLimited, match="频繁") as minute:
        await gw.send("+8613800000000", "verify")  # 换个写法也算同一个号码的额度
    assert minute.value.retry_after == 60
    clock[0] += 61
    assert (await gw.send("13800000000", "verify")).success
    clock[0] += 61
    assert (await gw.send("13800000000", "verify")).success
    clock[0] += 61
    with pytest.raises(SmsRateLimited, match="今日") as day:
        await gw.send("13800000000", "verify")
    assert day.value.retry_after == 14 * 3600  # 到上海时间次日零点
    # 被拒的那次没有占用分钟计数
    assert (await gw.send("13900000000", "verify")).success


async def test_send_text_and_mass_limit() -> None:
    blend = mem("a")
    blend.config.maximum = 2
    blend.config.template_id = "T"
    assert (await blend.send_text("13800000000", "hello")).success
    assert blend.sent[0].params == {"content": "hello"}
    with pytest.raises(SmsError, match="上限"):
        await blend.mass_send(["1", "2", "3"])


def test_gateway_needs_blends() -> None:
    with pytest.raises(SmsError):
        SmsGateway([])
