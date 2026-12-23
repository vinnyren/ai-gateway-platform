# 枢衡通知投递联调

2026-12-20 在隔离库与本机回环接收端执行。测试账号、收件地址、联系电话和密钥均为合成数据。SMTP 服务直接解析收到的 MIME 邮件，HTTPS 服务校验原始请求签名和幂等键，并按云片模板短信协议解析表单。测试进程临时信任接收端证书，保留 TLS 校验。生产网关仍只接受预置的 HTTPS 回调地址。

## 页面操作与结果

| 项目 | 页面操作 | 核对结果 |
| --- | --- | --- |
| OPS-02 告警中心 | 运行中心 → 值班与回执 → 安排值班。选择已登记的主备，勾选邮件和登记邮箱投递，发起演练，刷新后对失败项补发并核验。 | SMTP 451 后按退避计划自动重试，550 后由授权人员补发。两封演练邮件分别到达主备邮箱，两名任务消费者并发时没有重复收件。重复补发返回 409，审计角色补发返回 403。另以六次连续失败和一次恢复触发实际值班路由，收到 P2 一封、P1 两封、P3 一封，主班三封、备班一封。关闭内控时未投递内控任务。 |
| BIL-12 账单订阅与预算预测 | 我的账单 → 选择每月、管理员邮箱和签名回调 → 保存 → 最近投递记录。核对 7 天、30 天预测与导出，从通知链接返回账单。 | 在测试库把订阅起点提前 40 天，运行两次账单任务只产生一个上月摘要。邮箱收到含账期的邮件。接收端先返回 503，再以 204 确认。两次签名均正确，幂等键相同。页面展示投递次数与 HTTP 204。 |
| POR-06 消息中心 | 通知 → 分级提醒与回执 → 调整分级提醒。分别勾选风险外发和本地测试渠道，立即检查，刷新后核对投递及已读。 | 钱包风险重复扫描只生成一条提醒。邮件、签名回调与短信均由本机接收端核对。短信首次业务码 22，重试收到 0，两次模板、号码和变量一致。未签名回调返回 401。关闭全部外发后本地渠道仍收到记录，旧客户端修改阈值也不会重启外发。跨组织读取被拒。 |

站内已读、运营核验、SMTP 受理、短信协议应答与回调 HTTP 响应分别记录。浏览器点击测试使用真实门户、PostgreSQL、Valkey 和 ClickHouse，由测试台手动推进一次任务。客户点击“测试接收”只写站内和本地记录，实际风险外发由“立即检查”或调度触发。短信协议、自动重试与并发抢占由后端集成测试覆盖。

## 复现

在仓库根目录使用已有 Python、前端依赖与本机 Chrome。下列容器只映射回环端口，使用独立测试数据库。先确认容器名和端口尚未占用。

```bash
docker run -d --rm --name sh21delivery-pg-fast -e POSTGRES_HOST_AUTH_METHOD=trust \
  --tmpfs /var/lib/postgresql/data:rw,size=660m -p 127.0.0.1:38204:5432 postgres:17-alpine
docker run -d --rm --name sh21delivery-vk -p 127.0.0.1:38202:6379 valkey/valkey:8
docker run -d --rm --name sh21delivery-ch -e CLICKHOUSE_SKIP_USER_SETUP=1 \
  -p 127.0.0.1:38203:8123 clickhouse/clickhouse-server:25.8

export E2E_ADMIN_URL=postgresql://postgres@127.0.0.1:38204/postgres
export PORTAL_TEST_ADMIN_URL="$E2E_ADMIN_URL" PORTAL_REQUIRE_DB=1
export WORKER_TEST_VALKEY_URL=redis://127.0.0.1:38202/8
export PORTAL_VALKEY_URL="$WORKER_TEST_VALKEY_URL"
export E2E_VALKEY_URL=redis://127.0.0.1:38202/7 E2E_CLICKHOUSE_URL=http://127.0.0.1:38203
export E2E_PORT=38200 PW_SYSTEM_CHROME=1 E2E_DELIVERY=1
export NO_PROXY=localhost,127.0.0.1 LITELLM_LOCAL_MODEL_COST_MAP=True

uv run --no-sync python -m pytest -q \
  apps/portal_api/tests/{test_delivery21,test_alert_dispatch,test_run_center,test_notifications_api,test_sms_api,test_commerce,test_openapi,test_customer_alerts}.py \
  packages/gateway_ext/tests/test_portal_customer_gate.py
(
  cd apps/portal_web
  pnpm build && UV_NO_SYNC=1 pnpm e2e --grep '值班主备|客户分级提醒|站内月账单订阅'
)
docker stop sh21delivery-pg-fast sh21delivery-vk sh21delivery-ch
```

[投递集成测试](../../apps/portal_api/tests/test_delivery21.py)和[本机接收端](../../apps/portal_api/tests/delivery_inbox.py)保留实际断言。[浏览器夹具](../../tools/e2e/delivery_fixtures.py)只在隔离测试台显式启用。点击步骤见[值班与通知](../../apps/portal_web/e2e/alert-dispatch.e2e.ts)和[账单订阅](../../apps/portal_web/e2e/commerce.e2e.ts)。

本次后端与网关定向测试 52 项、Chromium 用例 3 项通过。改动涉及的 16 个 Python 文件通过 Ruff 和 mypy，前端类型检查与生产构建通过，Vite 仍提示主包超过 500 kB。空库已验证迁移升级、降级与再升级。有投递历史时迁移限制降级，以免丢失回执。

## 正式环境还需核验

- 门户和邮件任务需使用同一份 `PORTAL_DUTY_MAILBOXES` 登记名到邮箱的映射，以及正式 SMTP 配置。已有班次默认只写本地记录。值班 IM、电话和 Webhook 仍只演练本地路由。
- 客户邮件要求在职管理员具备已验证邮箱。短信要求已验证联系手机、厂商账号和已报备的 `usage_risk` 模板。需由授权收件人核实真实终端收件。
- 网关需预置 `GATEWAY_CUSTOMER_WEBHOOK_URL` 和 `GATEWAY_CUSTOMER_WEBHOOK_SECRET`，与门户使用同一网关 Valkey。正式接收端需支持账单和风险事件，按原始正文验签并以幂等键去重。风险回调不带令牌别名、手机号或组织名称。
- 生产还需确认 `notify-alerts`、`send-email`、`send-sms` 定时运行，以及网关签名消费者和回执回写。此次未等待真实月末或触达公网服务，未验证正式邮箱、运营商终端、第三方业务处理或生产时延。
