{{/* 名称与标签 */}}
{{- define "gw.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "gw.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 40 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 40 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 40 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "gw.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/name: {{ include "gw.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{/* 用法：include "gw.selector" (list . "litellm") */}}
{{- define "gw.selector" -}}
{{- $ctx := index . 0 -}}
app.kubernetes.io/name: {{ include "gw.name" $ctx }}
app.kubernetes.io/instance: {{ $ctx.Release.Name }}
app.kubernetes.io/component: {{ index . 1 }}
{{- end -}}

{{/* "30m" / "3h" / "32d" → 秒数（告警阈值用） */}}
{{- define "gw.durationSeconds" -}}
{{- $d := toString . -}}
{{- $unit := substr (int (sub (len $d) 1)) (len $d) $d -}}
{{- $n := int (trimSuffix $unit $d) -}}
{{- $mult := dict "s" 1 "m" 60 "h" 3600 "d" 86400 -}}
{{- if not (hasKey $mult $unit) -}}
{{- fail (printf "时长 %q 须以 s/m/h/d 结尾" $d) -}}
{{- end -}}
{{- mul $n (get $mult $unit) -}}
{{- end -}}

{{- define "gw.image" -}}
{{- $img := index . 0 -}}
{{- $ctx := index . 1 -}}
{{- printf "%s:%s" $img.repository (default $ctx.Chart.AppVersion $img.tag) -}}
{{- end -}}

{{- define "gw.required" -}}
{{- $_ := required "contentStore.endpoint 必填" .Values.contentStore.endpoint -}}
{{- if .Values.keycloak.enabled -}}
{{- $_ := required "keycloak.hostname 必填（含协议）" .Values.keycloak.hostname -}}
{{- end -}}
{{- if and (eq .Values.postgres.mode "cnpg") .Values.postgres.cnpg.backup.enabled -}}
{{- $_ := required "postgres.cnpg.backup.destinationPath 必填（或关闭 backup.enabled）" .Values.postgres.cnpg.backup.destinationPath -}}
{{- end -}}
{{- end -}}

{{/* ---------- 有状态组件地址 ---------- */}}

{{- define "gw.pgCluster" -}}{{ include "gw.fullname" . }}-pg{{- end -}}

{{- define "gw.pgHost" -}}
{{- if eq .Values.postgres.mode "cnpg" -}}
{{- printf "%s-rw" (include "gw.pgCluster" .) -}}
{{- else -}}
{{- required "postgres.external.host 必填" .Values.postgres.external.host -}}
{{- end -}}
{{- end -}}

{{/* 校验 PostgreSQL 服务端证书的 CA：CNPG 用 Operator 生成的 <cluster>-ca；外部实例可选配置 */}}
{{- define "gw.pgCaSecret" -}}
{{- if eq .Values.postgres.mode "cnpg" -}}
{{- printf "%s-ca" (include "gw.pgCluster" .) -}}
{{- else -}}
{{- .Values.postgres.external.caSecret.name -}}
{{- end -}}
{{- end -}}

{{- define "gw.pgCaKey" -}}
{{- if eq .Values.postgres.mode "cnpg" }}ca.crt{{ else }}{{ .Values.postgres.external.caSecret.key }}{{ end -}}
{{- end -}}

{{- define "gw.pgPort" -}}
{{- if eq .Values.postgres.mode "cnpg" -}}5432{{- else -}}{{ .Values.postgres.external.port }}{{- end -}}
{{- end -}}

{{- define "gw.valkeyHost" -}}
{{- if eq .Values.valkey.mode "bundled" -}}
{{- printf "%s-valkey" (include "gw.fullname" .) -}}
{{- else -}}
{{- required "valkey.external.host 必填" .Values.valkey.external.host -}}
{{- end -}}
{{- end -}}

{{- define "gw.valkeyPort" -}}
{{- if eq .Values.valkey.mode "bundled" -}}6379{{- else -}}{{ .Values.valkey.external.port }}{{- end -}}
{{- end -}}

{{/* 是否经 Sentinel 访问：内置 sentinel 模式，或外部实例配置了哨兵地址 */}}
{{- define "gw.valkeySentinel" -}}
{{- if or (eq .Values.valkey.mode "sentinel") (and (eq .Values.valkey.mode "external") .Values.valkey.external.sentinel.nodes) -}}true{{- end -}}
{{- end -}}

{{- define "gw.valkeyHeadless" -}}{{ include "gw.fullname" . }}-valkey-headless{{- end -}}

{{/* 内置 sentinel 模式下第 i 个 Pod 的稳定域名（带命名空间，不依赖集群域名后缀） */}}
{{- define "gw.valkeyPodHost" -}}
{{- $ctx := index . 0 -}}
{{- printf "%s-valkey-%v.%s.%s.svc" (include "gw.fullname" $ctx) (index . 1) (include "gw.valkeyHeadless" $ctx) $ctx.Release.Namespace -}}
{{- end -}}

{{/* 哨兵地址列表（JSON 数组，元素为 [主机, 端口]） */}}
{{- define "gw.valkeySentinelNodes" -}}
{{- $nodes := list -}}
{{- if eq .Values.valkey.mode "sentinel" -}}
{{- range $i := until (int .Values.valkey.sentinel.replicas) -}}
{{- $nodes = append $nodes (list (include "gw.valkeyPodHost" (list $ $i)) 26379) -}}
{{- end -}}
{{- else -}}
{{- range .Values.valkey.external.sentinel.nodes -}}
{{- $parts := splitList ":" . -}}
{{- $nodes = append $nodes (list (first $parts) (int (last $parts))) -}}
{{- end -}}
{{- end -}}
{{- toJson $nodes -}}
{{- end -}}

{{- define "gw.valkeyMasterName" -}}
{{- if eq .Values.valkey.mode "sentinel" -}}{{ .Values.valkey.sentinel.masterName }}{{- else -}}{{ required "valkey.external.sentinel.masterName 必填" .Values.valkey.external.sentinel.masterName }}{{- end -}}
{{- end -}}

{{/* 哨兵自身是否设了口令：内置模式与数据节点同一口令；外部模式由 secrets.valkey.sentinelPasswordKey 决定 */}}
{{- define "gw.valkeySentinelAuth" -}}
{{- if or (eq .Values.valkey.mode "sentinel") .Values.secrets.valkey.sentinelPasswordKey -}}true{{- end -}}
{{- end -}}

{{- define "gw.publisherMinReplicas" -}}
{{- $n := .Values.valkey.publisherMinReplicas -}}
{{- if eq (toString $n) "auto" -}}{{- if include "gw.valkeySentinel" . -}}1{{- else -}}0{{- end -}}{{- else -}}{{ int $n }}{{- end -}}
{{- end -}}

{{/* Valkey 连接串（gw_contracts.valkey 格式）；口令取自同一容器内先定义的环境变量 */}}
{{- define "gw.valkeyUrl" -}}
{{- $ctx := index . 0 -}}
{{- if include "gw.valkeySentinel" $ctx -}}
{{- $hosts := list -}}
{{- range (include "gw.valkeySentinelNodes" $ctx | fromJsonArray) -}}
{{- $hosts = append $hosts (printf "%v:%v" (index . 0) (index . 1)) -}}
{{- end -}}
{{- printf "redis+sentinel://:$(VALKEY_PASSWORD)@%s/%s/%v" (join "," $hosts) (include "gw.valkeyMasterName" $ctx) (index . 1) -}}
{{- if include "gw.valkeySentinelAuth" $ctx -}}?sentinel_password=$(VALKEY_SENTINEL_PASSWORD){{- end -}}
{{- else -}}
{{- printf "redis://:$(VALKEY_PASSWORD)@%s:%s/%v" (include "gw.valkeyHost" $ctx) (include "gw.valkeyPort" $ctx) (index . 1) -}}
{{- end -}}
{{- end -}}

{{- define "gw.chiName" -}}{{ include "gw.fullname" . }}-ch{{- end -}}

{{- define "gw.chkName" -}}{{ include "gw.fullname" . }}-keeper{{- end -}}

{{/* 复制集群名：非空时迁移以 ON CLUSTER 建 Replicated 库（Operator 的集群名固定为 default） */}}
{{- define "gw.clickhouseCluster" -}}
{{- if eq .Values.clickhouse.mode "operator" -}}
{{- if gt (int .Values.clickhouse.operator.replicas) 1 }}default{{ end -}}
{{- else -}}
{{- .Values.clickhouse.external.cluster -}}
{{- end -}}
{{- end -}}

{{- define "gw.clickhouseUrl" -}}
{{- if eq .Values.clickhouse.mode "operator" -}}
{{- printf "http://clickhouse-%s:8123" (include "gw.chiName" .) -}}
{{- else -}}
{{- required "clickhouse.external.url 必填" .Values.clickhouse.external.url -}}
{{- end -}}
{{- end -}}

{{- define "gw.keycloakName" -}}{{ include "gw.fullname" . }}-kc{{- end -}}

{{- define "gw.idpAdminUrl" -}}
{{- if .Values.portal.idpSync.adminUrl -}}
{{- .Values.portal.idpSync.adminUrl -}}
{{- else if .Values.keycloak.enabled -}}
{{- printf "http://%s-service:8080" (include "gw.keycloakName" .) -}}
{{- else -}}
{{- fail "portal.idpSync.enabled 时须设置 portal.idpSync.adminUrl（未启用内置 Keycloak）" -}}
{{- end -}}
{{- end -}}

{{- define "gw.oidcIssuer" -}}
{{- if .Values.portal.oidc.issuer -}}
{{- .Values.portal.oidc.issuer -}}
{{- else -}}
{{- printf "%s/realms/staff" (trimSuffix "/" (required "keycloak.hostname 或 portal.oidc.issuer 必填" .Values.keycloak.hostname)) -}}
{{- end -}}
{{- end -}}

{{- define "gw.oidcCustomerIssuer" -}}
{{- if .Values.portal.oidc.customer.issuer -}}
{{- .Values.portal.oidc.customer.issuer -}}
{{- else if .Values.keycloak.enabled -}}
{{- printf "%s/realms/customer" (trimSuffix "/" (required "keycloak.hostname 必填" .Values.keycloak.hostname)) -}}
{{- else -}}
{{- fail "portal.oidc.customer.enabled 时须设置 portal.oidc.customer.issuer（未启用内置 Keycloak）" -}}
{{- end -}}
{{- end -}}

{{/* 前端直连的 IdP 源（CSP connect-src）：staff 与 customer issuer 的 scheme://host[:port]，去重 */}}
{{- define "gw.idpOrigins" -}}
{{- $origins := list (regexFind "^https?://[^/]+" (include "gw.oidcIssuer" .)) -}}
{{- if .Values.portal.oidc.customer.enabled -}}
{{- $origins = append $origins (regexFind "^https?://[^/]+" (include "gw.oidcCustomerIssuer" .)) -}}
{{- end -}}
{{- $origins | compact | uniq | join " " -}}
{{- end -}}

{{/* 客户调用网关的公开地址（控制台「接入」示例）：显式配置优先，否则由 ingress.apiHost 推出 */}}
{{- define "gw.publicGatewayUrl" -}}
{{- if .Values.portal.publicGatewayUrl -}}
{{- .Values.portal.publicGatewayUrl -}}
{{- else if .Values.ingress.apiHost -}}
{{- printf "https://%s/v1" .Values.ingress.apiHost -}}
{{- end -}}
{{- end -}}

{{- define "gw.oidcCustomerJwksUrl" -}}
{{- if .Values.portal.oidc.customer.jwksUrl -}}
{{- .Values.portal.oidc.customer.jwksUrl -}}
{{- else if .Values.keycloak.enabled -}}
{{- printf "http://%s-service:8080/realms/customer/protocol/openid-connect/certs" (include "gw.keycloakName" .) -}}
{{- else -}}
{{- printf "%s/protocol/openid-connect/certs" (include "gw.oidcCustomerIssuer" .) -}}
{{- end -}}
{{- end -}}

{{- define "gw.oidcJwksUrl" -}}
{{- if .Values.portal.oidc.jwksUrl -}}
{{- .Values.portal.oidc.jwksUrl -}}
{{- else if .Values.keycloak.enabled -}}
{{- printf "http://%s-service:8080/realms/staff/protocol/openid-connect/certs" (include "gw.keycloakName" .) -}}
{{- else -}}
{{- printf "%s/protocol/openid-connect/certs" (include "gw.oidcIssuer" .) -}}
{{- end -}}
{{- end -}}

{{/* ---------- 环境变量片段 ---------- */}}

{{/* 数据库账号：DB_USER / DB_PASSWORD（必须排在引用它们的连接串之前） */}}
{{- define "gw.dbCredentialEnv" -}}
- name: DB_USER
  valueFrom:
    secretKeyRef: { name: {{ . }}, key: username }
- name: DB_PASSWORD
  valueFrom:
    secretKeyRef: { name: {{ . }}, key: password }
{{- end -}}

{{- define "gw.valkeyPasswordEnv" -}}
- name: VALKEY_PASSWORD
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.valkey.name }}, key: {{ .Values.secrets.valkey.passwordKey }} }
{{- if and (include "gw.valkeySentinel" .) (include "gw.valkeySentinelAuth" .) }}
- name: VALKEY_SENTINEL_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.secrets.valkey.name }}
      key: {{ eq .Values.valkey.mode "sentinel" | ternary .Values.secrets.valkey.passwordKey .Values.secrets.valkey.sentinelPasswordKey }}
{{- end }}
{{- end -}}

{{/* 门户 asyncpg 连接串（asyncpg 用 ssl= 而不是 sslmode=） */}}
{{- define "gw.portalDatabaseUrl" -}}
{{- printf "postgresql+asyncpg://$(DB_USER):$(DB_PASSWORD)@%s:%s/portal?ssl=%s" (include "gw.pgHost" .) (include "gw.pgPort" .) .Values.postgres.sslmode -}}
{{- end -}}

{{/* 客户控制台地址（通知邮件里的链接）：portal.consoleUrl，为空时由 ingress.portalHost 推出 */}}
{{- define "gw.consoleUrl" -}}
{{- if .Values.portal.consoleUrl -}}
{{- .Values.portal.consoleUrl -}}
{{- else if .Values.ingress.portalHost -}}
{{- printf "https://%s" .Values.ingress.portalHost -}}
{{- end -}}
{{- end -}}

{{/* 门户进程（api、迁移、维护任务）共用的环境变量 */}}
{{- define "gw.portalEnv" -}}
{{ include "gw.dbCredentialEnv" .Values.secrets.dbPortal }}
{{ include "gw.valkeyPasswordEnv" . }}
- name: PORTAL_ENV
  value: prod
- name: PORTAL_INTERNAL_CONTROL_ENABLED
  value: {{ .Values.internalControl.enabled | quote }}
- name: PORTAL_SMS_DAILY_LIMIT
  value: {{ .Values.portal.sms.dailyLimit | quote }}
- name: PORTAL_SMS_MINUTE_LIMIT
  value: {{ .Values.portal.sms.minuteLimit | quote }}
- name: PORTAL_SMS_CODE_TTL_S
  value: {{ .Values.portal.sms.codeTtlSeconds | quote }}
- name: PORTAL_SMS_CODE_MAX_ATTEMPTS
  value: {{ .Values.portal.sms.codeMaxAttempts | quote }}
- name: PORTAL_LOW_BALANCE_THRESHOLD_MICROS
  value: {{ mul (int .Values.portal.alerts.lowBalanceThresholdYuan) 1000000 | quote }}
- name: PORTAL_CREDIT_ALERT_RATIO
  value: {{ .Values.portal.alerts.creditAlertRatio | quote }}
- name: PORTAL_PLAN_EXPIRY_NOTICE_DAYS
  value: {{ .Values.portal.alerts.planExpiryNoticeDays | quote }}
{{- if .Values.secrets.sms.name }}
- name: PORTAL_SMS_SUPPLIERS
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.sms.name }}, key: {{ .Values.secrets.sms.key }} }
{{- end }}
{{- /* 通知邮件：与 customer realm 共用一套 SMTP（keycloak.customerRealm.smtp），发件人显示名取品牌名 */}}
{{- $smtp := .Values.keycloak.customerRealm.smtp }}
- name: PORTAL_BRAND_NAME
  value: {{ .Values.brand.name | quote }}
- name: PORTAL_CONSOLE_URL
  value: {{ include "gw.consoleUrl" . | quote }}
{{- if $smtp.host }}
- name: PORTAL_SMTP_HOST
  value: {{ $smtp.host | quote }}
- name: PORTAL_SMTP_PORT
  value: {{ $smtp.port | quote }}
- name: PORTAL_SMTP_SECURITY
  value: {{ ternary "ssl" "starttls" (eq (toString $smtp.ssl) "true") | quote }}
- name: PORTAL_SMTP_FROM
  value: {{ required "keycloak.customerRealm.smtp.from 必填" $smtp.from | quote }}
{{- if $smtp.user }}
- name: PORTAL_SMTP_USERNAME
  value: {{ $smtp.user | quote }}
- name: PORTAL_SMTP_PASSWORD
  valueFrom:
    secretKeyRef: { name: {{ required "keycloak.customerRealm.smtp.passwordSecret.name 必填" $smtp.passwordSecret.name }}, key: {{ $smtp.passwordSecret.key }} }
{{- end }}
{{- end }}
- name: PORTAL_DATABASE_URL
  value: {{ include "gw.portalDatabaseUrl" . | quote }}
- name: PORTAL_VALKEY_URL
  value: {{ include "gw.valkeyUrl" (list . 1) | quote }}
- name: PORTAL_GATEWAY_VALKEY_URL
  value: {{ include "gw.valkeyUrl" (list . 0) | quote }}
- name: PORTAL_GATEWAY_TARGETS
  value: {{ .Values.gatewayTargets | toJson | quote }}
- name: PORTAL_LITELLM_BASE_URL
  value: {{ printf "http://%s-litellm:%v" (include "gw.fullname" .) .Values.litellm.port | quote }}
- name: PORTAL_LITELLM_MASTER_KEY
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.litellm.name }}, key: {{ .Values.secrets.litellm.masterKeyKey }} }
- name: PORTAL_OIDC_REQUIRE_STAFF_MFA
  value: {{ .Values.portal.oidc.requireStaffMfa | quote }}
- name: PORTAL_OIDC_ISSUER
  value: {{ include "gw.oidcIssuer" . | quote }}
- name: PORTAL_PUBLIC_GATEWAY_URL
  value: {{ include "gw.publicGatewayUrl" . | quote }}
- name: PORTAL_OIDC_AUDIENCE
  value: {{ .Values.portal.oidc.audience | quote }}
- name: PORTAL_OIDC_JWKS_URL
  value: {{ include "gw.oidcJwksUrl" . | quote }}
{{- if .Values.portal.oidc.customer.enabled }}
- name: PORTAL_OIDC_CUSTOMER_ISSUER
  value: {{ include "gw.oidcCustomerIssuer" . | quote }}
- name: PORTAL_OIDC_CUSTOMER_JWKS_URL
  value: {{ include "gw.oidcCustomerJwksUrl" . | quote }}
{{- end }}
- name: PORTAL_S3_ENDPOINT
  value: {{ .Values.contentStore.endpoint | quote }}
- name: PORTAL_S3_BUCKET
  value: {{ .Values.contentStore.bucket | quote }}
- name: PORTAL_S3_REGION
  value: {{ .Values.contentStore.region | quote }}
- name: PORTAL_S3_ACCESS_KEY
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.contentS3.name }}, key: {{ .Values.secrets.contentS3.accessKeyKey }} }
- name: PORTAL_S3_SECRET_KEY
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.contentS3.name }}, key: {{ .Values.secrets.contentS3.secretKeyKey }} }
- name: PORTAL_CONTENT_KEK
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.contentKek.name }}, key: {{ .Values.secrets.contentKek.key }} }
- name: PORTAL_KYC_PROVIDER
  value: {{ .Values.portal.kyc.provider | quote }}
- name: PORTAL_KYC_DAILY_ATTEMPTS
  value: {{ .Values.portal.kyc.dailyAttempts | quote }}
- name: PORTAL_KYC_KEK
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.kyc.name }}, key: {{ .Values.secrets.kyc.kekKey }} }
- name: PORTAL_KYC_DIGEST_KEY
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.kyc.name }}, key: {{ .Values.secrets.kyc.digestKeyKey }} }
- name: PORTAL_CHANNEL_KEK
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.channelKek.name }}, key: {{ .Values.secrets.channelKek.key }} }
{{- with .Values.secrets.channelKek.transitDecryptUrl }}
- name: PORTAL_CHANNEL_TRANSIT_DECRYPT_URL
  value: {{ . | quote }}
- name: PORTAL_CHANNEL_TRANSIT_TOKEN
  valueFrom:
    secretKeyRef: { name: {{ $.Values.secrets.channelKek.name }}, key: {{ $.Values.secrets.channelKek.tokenKey }} }
{{- end }}
- name: PORTAL_CONTENT_RETENTION_MONTHS
  value: {{ .Values.portal.contentRetentionMonths | quote }}
- name: PORTAL_USAGE_ARCHIVE_BUCKET
  value: {{ .Values.contentStore.usageArchiveBucket | quote }}
- name: PORTAL_USAGE_RECORD_RETENTION_DAYS
  value: {{ .Values.portal.retention.usageRecordDays | quote }}
- name: PORTAL_MODERATION_RETENTION_MONTHS
  value: {{ .Values.portal.retention.moderationEventMonths | quote }}
- name: PORTAL_CLICKHOUSE_URL
  value: {{ include "gw.clickhouseUrl" . | quote }}
- name: PORTAL_CLICKHOUSE_USER
  value: gateway
- name: PORTAL_CLICKHOUSE_PASSWORD
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.clickhouse.name }}, key: {{ .Values.secrets.clickhouse.passwordKey }} }
- name: PORTAL_CLICKHOUSE_DATABASE
  value: {{ .Values.clickhouse.database | quote }}
- name: PORTAL_REPORT_TIMEZONE
  value: {{ .Values.portal.reportTimezone | quote }}
- name: PORTAL_AUDIT_ANCHOR_BUCKET
  value: {{ .Values.portal.auditAnchor.bucket | quote }}
- name: PORTAL_AUDIT_ANCHOR_RETENTION_DAYS
  value: {{ .Values.portal.auditAnchor.retentionDays | quote }}
{{ include "gw.paymentEnv" . }}
{{- end -}}

{{/* 资金入口（方案 5.8）：未填 appId / mchid 的渠道不启用；私钥与 APIv3 密钥只从 Secret 取 */}}
{{- define "gw.paymentEnv" -}}
{{- $p := .Values.portal.payments -}}
{{- $s := .Values.secrets.payments -}}
- name: PORTAL_PAYMENT_NOTIFY_BASE_URL
  value: {{ $p.notifyBaseUrl | quote }}
- name: PORTAL_VOUCHER_BUCKET
  value: {{ $p.voucherBucket | quote }}
{{- if $p.alipay.appId }}
- name: PORTAL_ALIPAY_APP_ID
  value: {{ $p.alipay.appId | quote }}
- name: PORTAL_ALIPAY_PUBLIC_KEY
  value: {{ required "portal.payments.alipay.publicKey is required when appId is set" $p.alipay.publicKey | quote }}
- name: PORTAL_ALIPAY_GATEWAY_URL
  value: {{ $p.alipay.gatewayUrl | quote }}
- name: PORTAL_ALIPAY_PRIVATE_KEY
  valueFrom:
    secretKeyRef: { name: {{ $s.name }}, key: {{ $s.alipayPrivateKeyKey }} }
{{- end }}
{{- if $p.wechat.mchid }}
- name: PORTAL_WECHAT_MCHID
  value: {{ $p.wechat.mchid | quote }}
- name: PORTAL_WECHAT_APPID
  value: {{ required "portal.payments.wechat.appid is required when mchid is set" $p.wechat.appid | quote }}
- name: PORTAL_WECHAT_SERIAL_NO
  value: {{ required "portal.payments.wechat.serialNo is required when mchid is set" $p.wechat.serialNo | quote }}
- name: PORTAL_WECHAT_PLATFORM_SERIAL
  value: {{ required "portal.payments.wechat.platformSerial is required when mchid is set" $p.wechat.platformSerial | quote }}
- name: PORTAL_WECHAT_PLATFORM_PUBLIC_KEY
  value: {{ required "portal.payments.wechat.platformPublicKey is required when mchid is set" $p.wechat.platformPublicKey | quote }}
- name: PORTAL_WECHAT_BASE_URL
  value: {{ $p.wechat.baseUrl | quote }}
- name: PORTAL_WECHAT_PRIVATE_KEY
  valueFrom:
    secretKeyRef: { name: {{ $s.name }}, key: {{ $s.wechatPrivateKeyKey }} }
- name: PORTAL_WECHAT_APIV3_KEY
  valueFrom:
    secretKeyRef: { name: {{ $s.name }}, key: {{ $s.wechatApiv3KeyKey }} }
{{- end }}
{{- end -}}

{{/* worker 与 ClickHouse 迁移任务共用 */}}
{{- define "gw.workerEnv" -}}
{{ include "gw.dbCredentialEnv" .Values.secrets.dbPortal }}
{{ include "gw.valkeyPasswordEnv" . }}
- name: WORKER_VALKEY_URL
  value: {{ include "gw.valkeyUrl" (list . 0) | quote }}
- name: WORKER_CONSUMER_NAME
  valueFrom:
    fieldRef: { fieldPath: metadata.name }
- name: WORKER_CLICKHOUSE_URL
  value: {{ include "gw.clickhouseUrl" . | quote }}
- name: WORKER_CLICKHOUSE_USER
  value: gateway
- name: WORKER_CLICKHOUSE_PASSWORD
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.clickhouse.name }}, key: {{ .Values.secrets.clickhouse.passwordKey }} }
- name: WORKER_CLICKHOUSE_DATABASE
  value: {{ .Values.clickhouse.database | quote }}
- name: WORKER_CLICKHOUSE_CLUSTER
  value: {{ include "gw.clickhouseCluster" . | quote }}
{{- if and (eq .Values.clickhouse.mode "operator") (gt (int .Values.clickhouse.operator.replicas) 1) }}
- name: WORKER_CLICKHOUSE_REPLICAS
  value: {{ .Values.clickhouse.operator.replicas | quote }}
{{- end }}
- name: WORKER_REPORT_TIMEZONE
  value: {{ .Values.portal.reportTimezone | quote }}
- name: WORKER_DATABASE_URL
  value: {{ include "gw.portalDatabaseUrl" . | quote }}
- name: WORKER_CONTENT_ARCHIVE
  value: {{ .Values.portal.worker.contentArchive | quote }}
- name: WORKER_S3_ENDPOINT
  value: {{ .Values.contentStore.endpoint | quote }}
- name: WORKER_S3_BUCKET
  value: {{ .Values.contentStore.bucket | quote }}
- name: WORKER_S3_REGION
  value: {{ .Values.contentStore.region | quote }}
- name: WORKER_USAGE_ARCHIVE_BUCKET
  value: {{ .Values.contentStore.usageArchiveBucket | quote }}
- name: WORKER_USAGE_DETAIL_MONTHS
  value: {{ .Values.portal.retention.usageDetailMonths | quote }}
- name: WORKER_S3_ACCESS_KEY
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.contentS3.name }}, key: {{ .Values.secrets.contentS3.accessKeyKey }} }
- name: WORKER_S3_SECRET_KEY
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.contentS3.name }}, key: {{ .Values.secrets.contentS3.secretKeyKey }} }
- name: WORKER_CONTENT_KEK
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.contentKek.name }}, key: {{ .Values.secrets.contentKek.key }} }
{{- /* 回调丢失的预扣按 SpendLogs 补结算 */}}
- name: WORKER_LITELLM_BASE_URL
  value: {{ printf "http://%s-litellm:%v" (include "gw.fullname" .) .Values.litellm.port | quote }}
- name: WORKER_LITELLM_MASTER_KEY
  valueFrom:
    secretKeyRef: { name: {{ .Values.secrets.litellm.name }}, key: {{ .Values.secrets.litellm.masterKeyKey }} }
{{- end -}}

{{/* 等待门户库迁移到最新版本（alembic current 输出带 (head)） */}}
{{- define "gw.waitPortalSchema" -}}
- name: wait-schema
  image: {{ include "gw.image" (list .Values.images.portal .) }}
  imagePullPolicy: {{ .Values.images.portal.pullPolicy }}
  command: ["sh", "-c", "until alembic -c /app/alembic/alembic.ini current 2>/dev/null | grep -q '(head)'; do echo waiting for portal schema; sleep 3; done"]
  env:
    {{- include "gw.portalEnv" . | nindent 4 }}
  securityContext:
    {{- include "gw.containerSecurity" . | nindent 4 }}
{{- end -}}

{{- define "gw.podSecurity" -}}
runAsNonRoot: true
seccompProfile: { type: RuntimeDefault }
{{- end -}}

{{- define "gw.containerSecurity" -}}
allowPrivilegeEscalation: false
capabilities: { drop: ["ALL"] }
{{- end -}}

{{/* 前端读的 brand.json（apps/portal_web/src/brand.ts 校验字段）。logo / favicon 为空时用镜像默认 Logo */}}
{{- define "gw.brandJson" -}}
{{- $b := .Values.brand -}}
{{- $default := "/brand/logo.svg" -}}
{{- $logo := ternary (printf "/brand/%s" $b.logo) $default (ne $b.logo "") -}}
{{- $favicon := ternary (printf "/brand/%s" $b.favicon) $logo (ne $b.favicon "") -}}
{{- dict "name" $b.name "logo" $logo "favicon" $favicon "primaryColor" $b.primaryColor "footerText" $b.footerText "icp" $b.icp "links" $b.links "supportEmail" $b.supportEmail "supportPhone" $b.supportPhone | toJson -}}
{{- end }}

{{/*
门户各组件（portal-api、portal-web、portal-worker）的打散规则：先按可用区、再按节点，
都用 ScheduleAnyway 时单可用区集群（如 kind）照常调度。参数：(list . 组件名)
*/}}
{{- define "gw.portalSpread" -}}
{{- $ctx := index . 0 -}}
{{- $component := index . 1 -}}
{{- with $ctx.Values.portal.topologySpread }}
{{- if .enabled }}
topologySpreadConstraints:
  - maxSkew: 1
    topologyKey: {{ .topologyKey }}
    whenUnsatisfiable: {{ .whenUnsatisfiable }}
    labelSelector:
      matchLabels: {{- include "gw.selector" (list $ctx $component) | nindent 8 }}
  - maxSkew: 1
    topologyKey: kubernetes.io/hostname
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels: {{- include "gw.selector" (list $ctx $component) | nindent 8 }}
{{- end }}
{{- end }}
{{- end -}}

{{/*
门户组件的 PodDisruptionBudget：节点排空、集群升级时一次最多驱逐 portal.pdb.maxUnavailable 个；
单副本时不渲染（PDB 只会让排空卡住，挡不住停机）。参数：(list . 组件名 副本数)
*/}}
{{- define "gw.portalPdb" -}}
{{- $ctx := index . 0 -}}
{{- $component := index . 1 -}}
{{- $replicas := int (index . 2) -}}
{{- if and $ctx.Values.portal.pdb.enabled (gt $replicas 1) }}
---
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: {{ include "gw.fullname" $ctx }}-{{ $component }}
  labels: {{- include "gw.labels" $ctx | nindent 4 }}
spec:
  maxUnavailable: {{ $ctx.Values.portal.pdb.maxUnavailable }}
  selector:
    matchLabels: {{- include "gw.selector" (list $ctx $component) | nindent 6 }}
{{- end }}
{{- end -}}

{{- define "gw.lensEnv" -}}
{{- if .Values.lens.models }}
{{- if not (hasPrefix "https://" .Values.lens.gatewayUrl) }}
{{- fail "lens.gatewayUrl must use HTTPS for online evaluations" }}
{{- end }}
- name: PORTAL_LENS_GATEWAY_URL
  value: {{ .Values.lens.gatewayUrl | quote }}
- name: PORTAL_LENS_MODELS
  value: {{ join "," .Values.lens.models | quote }}
- name: PORTAL_LENS_DAILY_CALLS
  value: {{ .Values.lens.dailyCalls | quote }}
- name: PORTAL_LENS_GATEWAY_KEY
  valueFrom:
    secretKeyRef:
      name: {{ required "set lens.keySecretName to a budget-limited virtual key secret" .Values.lens.keySecretName }}
      key: {{ .Values.lens.keySecretKey | quote }}
{{- end }}
{{- end }}
