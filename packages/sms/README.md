# gw-sms

外部短信网关客户端，[dromara/sms4j](https://gitee.com/dromara/sms4j)（Apache-2.0）的 Python 移植。
许可与改动说明见 `LICENSE`、`NOTICE`；本包按 Apache-2.0 发布，只依赖 httpx，不引用本仓库其他包
（import-linter 合约保证）。

## 已移植的厂商

| supplier | 厂商 | 认证方式 |
| --- | --- | --- |
| `alibaba` | 阿里云短信 | RPC 签名 HMAC-SHA1 |
| `tencent` | 腾讯云短信 | TC3-HMAC-SHA256 |
| `huawei` | 华为云消息&短信 | WSSE UsernameToken |
| `baidu` | 百度智能云短信 | bce-auth-v1 |
| `ctyun` | 天翼云短信 | EOP 签名 |
| `yunpian` | 云片 | apikey |
| `memory` | 不发送，只记录（开发、测试、未配厂商时） | — |

sms4j 其余 19 家（budingyun、chuanglan、cloopen、danmi、dingzhong、emay、huyi、jdcloud、jg、
lianlu、luosimao、mas、montnets、netease、qiniu、submail、unisms、yixintong、zhutong）未移植：
按需照 `providers/` 下任一文件加一个
`SmsBlend` 子类并登记到 `providers/__init__.py`。

## 用法

```python
from gw_sms import Limits, ParamValidator, RedisDao, Restricted, Blacklist, SmsGateway

dao = RedisDao(valkey_client, prefix="portal:")
gateway = SmsGateway.from_config(
    [
        {
            "supplier": "alibaba",
            "config_id": "ali",
            "weight": 3,
            "access_key_id": "...",
            "access_key_secret": "...",
            "signature": "品牌名",
            "templates": {"verify_code": "SMS_123"},
        },
        {
            "supplier": "tencent",
            "config_id": "tx",
            "sdk_app_id": "1400...",
            "access_key_id": "...",
            "access_key_secret": "...",
            "signature": "品牌名",
            "templates": {"verify_code": "1234567"},
        },
    ],
    [ParamValidator(), Blacklist(dao), Restricted(dao, Limits(per_day=10, per_minute=1))],
)
resp = await gateway.send("13800000000", "verify_code", {"code": "123456"})
```

- `template` 传业务模板名，各厂商用自己的 `templates` 换算成报备过的模板 ID。腾讯云、华为云按
  **位置**取变量，`params` 的顺序要与模板一致。
- 多个厂商按权重平滑轮询；某个厂商失败时换下一个（`config_id=` 指定厂商时不切换）。
- 拦截器拒发抛 `SmsError`；厂商返回失败时得到 `success=False`，并撤销本次计入的限额。

与 sms4j 的差别：全异步；异步、延时发送交给调用方的任务队列；计数用原子自增；
签名对实际发出的请求体计算。真实厂商接口未在 CI 里调用，签名算法用厂商文档示例或官方 SDK
算出的值做了对照（见 `tests/test_signatures.py`）。
