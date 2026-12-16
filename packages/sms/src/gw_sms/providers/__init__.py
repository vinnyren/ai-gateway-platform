"""厂商实现注册表：厂商名 → 实现类。"""

from __future__ import annotations

from gw_sms.core import SmsBlend
from gw_sms.providers.aliyun import AliyunSms
from gw_sms.providers.baidu import BaiduSms
from gw_sms.providers.ctyun import CtyunSms
from gw_sms.providers.huawei import HuaweiSms
from gw_sms.providers.memory import MemorySms
from gw_sms.providers.tencent import TencentSms
from gw_sms.providers.yunpian import YunpianSms

SUPPLIERS: dict[str, type[SmsBlend]] = {
    cls.supplier: cls
    for cls in (AliyunSms, TencentSms, HuaweiSms, BaiduSms, CtyunSms, YunpianSms, MemorySms)
}

__all__ = ["SUPPLIERS"]
