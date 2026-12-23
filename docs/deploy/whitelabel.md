# 白牌实例部署手册

一个品牌一套独立部署（ADR-0003），与自营实例用**同一套镜像和 chart**，差别只在 values。
本文只写白牌特有的步骤；Operator、镜像构建、通用密钥与安装见 [`deploy/helm/README.md`](../../deploy/helm/README.md)。
参考 values：[`ci/whitelabel-values.yaml`](../../deploy/helm/gateway-platform/ci/whitelabel-values.yaml)（CI 每次以它渲染并断言）。

## 1. 准备清单

| 项 | 说明 |
| --- | --- |
| 域名与证书 | 门户（`ingress.portalHost`）、API（`ingress.apiHost`）、单点登录（`ingress.ssoHost`），TLS 证书放进 `ingress.tlsSecret` |
| ICP 备案号 | 填 `brand.icp`，显示在页脚 |
| 品牌素材 | 产品名、主色（`#rrggbb`）、Logo（建议 SVG，或 PNG）、浏览器图标、版权文字、服务条款与隐私政策链接、客服邮箱与电话 |
| 支付商户 | 品牌自己的支付宝应用、微信支付商户号与证书（`portal.payments`、`secrets.payments`） |
| 短信账号 | 品牌自己的短信厂商账号、已报备的签名与四个模板（见第 4 节） |
| 内容安全、实名 | 品牌自己的云厂商账号（`litellm.moderation`、`portal.kyc`） |
| 对象存储 | 必须有；无现成的启用 SeaweedFS（`contentStore`） |
| 邮件 | 客户注册邮箱验证与通知邮件（出账、授信暂停、冻结，发给组织管理员已验证的登录邮箱）共用一套 SMTP（`keycloak.customerRealm.smtp`），发件人名称自动取品牌名；邮件末尾的控制台链接取 `portal.consoleUrl`，为空时由 `ingress.portalHost` 推出 |

## 2. 品牌 values

```yaml
brand:
  name: 星河智算                     # 页头、浏览器标题、登录页标题、邮件发件人名称
  primaryColor: "#0EA5E9"
  footerText: © 2026 星河智算科技有限公司
  icp: 京ICP备00000000号-1
  links:
    - { label: 服务条款, url: "https://www.example.com/terms" }
    - { label: 隐私政策, url: "https://www.example.com/privacy" }
  supportEmail: support@example.com
  supportPhone: 400-000-0000
  logo: logo.svg                     # /brand/ 下的文件名
  favicon: favicon.png
internalControl:
  enabled: false                     # 白牌关闭内控（ADR-0019）
secrets:
  sms: { name: brand-sms, key: suppliers.json }
```

素材文件不必写进 values 文件，安装时传入：

```bash
helm upgrade --install brand-a deploy/helm/gateway-platform -n brand-a \
  -f brand-a-values.yaml \
  --set-file 'brand.files.logo\.svg=./brand-a/logo.svg' \
  --set "brand.binaryFiles.favicon\.png=$(base64 -w0 ./brand-a/favicon.png)"
```

- 文本素材（SVG）放 `brand.files`，二进制（PNG、ICO）base64 后放 `brand.binaryFiles`；文件名不能含 `/`、不能以 `.` 开头。ConfigMap 总大小上限 1 MiB。
- `logo` / `favicon` 留空则用镜像里的默认 Logo；`favicon` 留空时跟 `logo` 相同。
- Logo 与图标只能放在 `/brand/` 下（同源），链接只能是 http(s)，主色只能是十六进制色值；不合法的字段前端忽略并用默认值。
- 改品牌后 `helm upgrade` 即可，portal-web 会滚动重启。

**Keycloak 登录页**：realm 显示名在首次导入时设为「品牌名」（客户）与「品牌名 运营」（员工）。realm 导入只在首次创建时生效，实例运行后改品牌名要在 Keycloak 控制台 → Realm settings → Display name 同步修改。自定义登录主题（Logo、配色）需按 Keycloak 文档把主题挂进 Keycloak，本 chart 不提供。

## 3. 关闭内控后的样子

- 门户的部门、员工、项目、部门令牌、部门预算、内容留存开关与调阅、成本分摊接口返回 404；前端不显示「内控后台」。
- 不部署 `budget-guard`、`sync-staff` 定时任务（`portal.idpSync.enabled` 也应保持关闭）。保留 `shred-content` 以处理客户内容和历史存量。
- `staff` realm 保留，只给品牌方运营人员用：在 Keycloak 里建账号并分配 `operations`、`finance`、`compliance`、`platform_admin`、`auditor` 等角色，登录强制 2FA。
- 价目表、开户、授信、内容安全处置、渠道管理、对账等运营能力照常可用，在运营后台（`/ops`）操作；员工首次登录后出现在「系统管理 → 员工账号」，可在「角色」页用自定义角色细分权限（ADR-0022）；合规确认单（方案 13.2）须由品牌方合规人员签齐后才能打开开户。

## 4. 短信

### 4.1 厂商配置 Secret

一个 JSON 数组，每项一个厂商账号，含密钥，整体放进 Secret：

```json
[
  {
    "supplier": "alibaba", "config_id": "ali", "weight": 3,
    "access_key_id": "LTAI...", "access_key_secret": "...",
    "signature": "星河智算",
    "templates": {
      "verify_code": "SMS_100000001", "statement_issued": "SMS_100000002",
      "overdue_suspended": "SMS_100000003", "frozen": "SMS_100000004"
    }
  },
  {
    "supplier": "tencent", "config_id": "tx", "weight": 1,
    "access_key_id": "AKID...", "access_key_secret": "...",
    "sdk_app_id": "1400000000", "signature": "星河智算",
    "templates": {
      "verify_code": "2000001", "statement_issued": "2000002",
      "overdue_suspended": "2000003", "frozen": "2000004"
    }
  }
]
```

```bash
kubectl -n brand-a create secret generic brand-sms --from-file=suppliers.json=./brand-a/sms.json
```

- `supplier` 可选 `alibaba`、`tencent`、`huawei`（另需 `url`、`sender`）、`baidu`、`ctyun`、`yunpian`（只需 `access_key_id` 填 apikey）。各厂商其余字段见 `packages/sms/src/gw_sms/providers/`。
- 多个厂商按 `weight` 平滑轮询；一家失败自动换下一家。只配一家也可以。
- 生产环境（`PORTAL_ENV=prod`）不允许 `memory` 厂商；不建 Secret（`secrets.sms.name` 为空）则不发短信：验证码接口返回 503，通知记为 skipped。
- 限额与验证码参数在 `portal.sms`：单号码每日 `dailyLimit`（默认 10）、每分钟 `minuteLimit`（默认 1）条，验证码有效期 `codeTtlSeconds`（300）与可试次数 `codeMaxAttempts`（5）。

### 4.2 报备的模板

变量**顺序**要与下表一致（腾讯云、华为云按位置取值）；阿里云、百度云、天翼云、云片按变量名取值。文案只是建议，以厂商审核通过的为准。

| 业务模板名 | 变量（按顺序） | 建议文案 |
| --- | --- | --- |
| `verify_code` | `code`, `minutes` | 您的验证码为 ${code}，${minutes} 分钟内有效，请勿泄露。 |
| `statement_issued` | `org`, `period`, `amount`, `due_date` | ${org} 您好，${period} 月结账单已出，应付 ${amount} 元，请于 ${due_date} 前付款。 |
| `overdue_suspended` | `org` | ${org} 您好，您的账户因账单逾期已暂停调用，付清后自动恢复。 |
| `frozen` | `org` | ${org} 您好，您的账户因违反内容安全规定已被冻结，请联系客服。 |

下面几种是选报的：没在 `templates` 里配置的不发短信（记为 `skipped`，错误写「未报备短信模板」），站内信与通知邮件照发。实名驳回的原因只在站内信与邮件里，短信不带自由文本。

| 业务模板名 | 变量（按顺序） | 建议文案 |
| --- | --- | --- |
| `top_up_credited` | `org`, `amount` | ${org} 您好，充值 ${amount} 元已到账。 |
| `balance_low` | `org`, `balance`, `threshold` | ${org} 您好，您的可用余额 ${balance} 元，已低于提醒阈值 ${threshold} 元，请及时充值。 |
| `credit_near_limit` | `org`, `used`, `limit` | ${org} 您好，您的授信额度已用 ${used} 元（额度 ${limit} 元），即将用尽。 |
| `plan_expiring` | `org`, `plan`, `expires_on` | ${org} 您好，您的套餐「${plan}」有效期至 ${expires_on}，请及时续购。 |
| `kyc_verified` | `org` | ${org} 您好，您的实名认证已通过。 |
| `kyc_rejected` | `org` | ${org} 您好，您的实名认证未通过，请登录控制台查看原因。 |

### 4.3 上线前验证

1. 客户控制台 → 概览 → 联系手机：发送验证码、填码保存，确认收到短信且页面显示脱敏号码。
2. 运营接口查看发送记录：`GET /api/v1/sms-messages`（`operations` 角色），确认 `status=sent`、`config_id` 为预期厂商。
3. 对测试组织人工冻结（`POST /api/v1/customer-orgs/{id}/freeze`，`operations` 角色），下一分钟内应收到 `frozen` 通知，`send-sms` Job 日志有 `sent=1`；之后按解除冻结审批流程恢复。
4. 每个厂商都要实发一次（可临时把其他厂商的 `weight` 调成 1、或单独只配一家），确认签名与模板变量正确。

`send-sms` Job 失败（有通知重试 5 次仍失败）即告警，按 `GET /api/v1/sms-messages?status=failed` 的 `error` 与 `result_code` 排查。

## 5. 验收

| 项 | 方法 |
| --- | --- |
| 品牌 | 打开门户首页：标题、Logo、主色、页脚（版权、ICP、链接、客服）均为品牌值；登录页显示品牌名 |
| 内控关闭 | `curl -s https://<portalHost>/api/v1/web-config` 中 `internal_control_enabled` 为 `false`；`/control` 跳回模型广场；`kubectl get cronjob` 中无 `budget-guard`、`sync-staff`，仍有 `shred-content` |
| 短信 | 第 4.3 节 |
| 支付 | 用品牌商户号走一遍支付四件套（方案 7.3） |
| 合规 | 合规确认单签齐后开户开关才能打开 |
