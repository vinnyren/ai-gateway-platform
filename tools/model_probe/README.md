# 本机模型接入检查

从仓库根目录运行。默认只打印计划，不读上游凭证、不启动容器、不发请求。离线测试通过模拟网关和上游验证判定逻辑。

```sh
.venv/bin/python -m tools.model_probe
.venv/bin/python -m tools.model_probe --model ark-1214 --case json
.venv/bin/python -m pytest -q tools/model_probe
```

默认对四个模型依次检查流水计算 `json`、流式去重 `stream` 和预算判断 `logic`，共 12 例。`--model` 和 `--case` 可以重复指定，仅执行所选项。

| 别名 | 平台 | 请求型号 | 默认 |
| --- | --- | --- | --- |
| ernie-preview | 千帆 | ernie-5.5-flash-preview | 是 |
| ark-1214 | 火山 | deepseek-v4-1-flash-1214 | 是 |
| ernie-light | 千帆 | ernie-light-dt-1.0 | 是 |
| ark-glm | 火山 | glm-5.3 | 是 |

## 经授权的实测

**实测可能计费。** 仅限本机显式指定 `--live`。设置了非空 `CI` 时拒绝执行。请通过本机凭证管理器仅向本次进程注入 `ARK_KEY` 和 `QF_KEY`，勿将密钥写入命令行、文件或日志。

设置 `PROBE_OPENCODE` 为本机 OpenCode 可执行文件的绝对路径。工具以空目录和隔离配置逐题启动 OpenCode，只允许当前模型和固定合成题，通过本机适配器构造网关请求，并核对客户端收到的答案。未设置路径则停止。

准备本机 Docker Unix 套接字、`deploy/litellm/Dockerfile` 锁定摘要的基础镜像缓存、独立网络 `gw-delivery-local` 及其测试 Valkey `gw-delivery-vk:6379/2`。确保 `127.0.0.1:57613` 空闲，容器可通过 `host.docker.internal` 访问本机回环中继。不自动拉取镜像。

```sh
.venv/bin/python -m tools.model_probe --live --model ark-1214 --case json
```

脚本按门户的实验渠道规则创建临时 LiteLLM 网关，挂载仓库的网关插件，走 `exp/<别名>` 路由。上游密钥只由本机中继使用，容器只收到临时令牌。仅允许向下列地址发送固定题目，不使用环境代理或跟随重定向。

- `https://ark.cn-beijing.volces.com/api/coding/v3/chat/completions`
- `https://qianfan.baidubce.com/v2/tokenplan/personal/chat/completions`

## 结果

标准输出每行一条 JSON，脚本不保存报告，不打印原始响应。`alias` 是网关别名，`requested` 是请求型号，`upstream` 来自上游直接返回的 `model` 字段。该字段无法独立证明服务商后台实际使用的模型。

网关与上游的输入、输出及总量须逐一相等，时间范围须能配对。两端 HTTP 均为 200、型号逐字匹配、答案与用量符合预期、正常结束才记录 `pass=true`。流式还要求两端均收到 `[DONE]`。型号不一致标为 `version_mismatch`，无法辨认型号标为 `upstream_unknown`。429 标为 `rate_limited`，同平台剩余案例标为 `not_run`。以上情况均未通过。

退出码 0 表示演练成功或实测全通过，1 表示有实测未通过，2 表示参数错误或实测未完成。`dry_run` 仅供核对计划。
