# 门户 API 与浏览器测试矩阵

OpenAPI 共 245 个操作，245 个在本机测试中观察到 2xx。共 66 条 Playwright 跟踪记录，含 1675 次已完成的点击。

统计仅保留方法、路径模板与响应次数。静态引用是入口线索，浏览器请求可能来自页面加载、刷新或操作后的查询。仅统计浏览器帧的网络记录，排除测试脚本单独发出的 API 请求。负状态值表示未取得 HTTP 响应。点击次数包含重复控件、登录及确认步骤，不能当作唯一按钮数量或所有组合覆盖率。拒绝分支、输入值、业务结果与角色边界以用例断言为准。

| 操作 | 前端入口 | 2xx 次数 | 其他状态及次数 |
| --- | --- | ---: | --- |
| `GET /api/v1/approvals` | [OverviewPage](../../apps/portal_web/src/views/ops/OverviewPage.vue)、[ApprovalsPage](../../apps/portal_web/src/views/ops/ApprovalsPage.vue)、[ContentAccessPage](../../apps/portal_web/src/views/control/ContentAccessPage.vue) | 150 | -1 × 1 |
| `GET /api/v1/approvals/{approval_id}` | [ApprovalsPage](../../apps/portal_web/src/views/ops/ApprovalsPage.vue) | 12 | — |
| `POST /api/v1/approvals/{approval_id}/approve` | [ApprovalsPage](../../apps/portal_web/src/views/ops/ApprovalsPage.vue) | 19 | — |
| `POST /api/v1/approvals/{approval_id}/cancel` | [ApprovalsPage](../../apps/portal_web/src/views/ops/ApprovalsPage.vue) | 4 | — |
| `POST /api/v1/approvals/{approval_id}/reject` | [ApprovalsPage](../../apps/portal_web/src/views/ops/ApprovalsPage.vue) | 4 | — |
| `GET /api/v1/audit/events` | [AuditPage](../../apps/portal_web/src/views/system/AuditPage.vue) | 9 | — |
| `GET /api/v1/audit/verify` | [AuditPage](../../apps/portal_web/src/views/system/AuditPage.vue) | 1 | — |
| `GET /api/v1/billing-settings/overdue-grace-days` | [StatementsPage](../../apps/portal_web/src/views/ops/StatementsPage.vue) | 6 | — |
| `PUT /api/v1/billing-settings/overdue-grace-days` | [StatementsPage](../../apps/portal_web/src/views/ops/StatementsPage.vue) | 1 | — |
| `GET /api/v1/billing-settings/payment-limits` | [PaymentsPage](../../apps/portal_web/src/views/ops/PaymentsPage.vue) | 9 | — |
| `PUT /api/v1/billing-settings/payment-limits` | [PaymentsPage](../../apps/portal_web/src/views/ops/PaymentsPage.vue) | 2 | — |
| `GET /api/v1/channels` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue)、[ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 60 | -1 × 1 |
| `POST /api/v1/channels` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 6 | — |
| `GET /api/v1/channels/{channel_id}` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 6 | — |
| `PATCH /api/v1/channels/{channel_id}` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 13 | — |
| `GET /api/v1/channels/{channel_id}/health` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 6 | — |
| `PUT /api/v1/channels/{channel_id}/secret` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 2 | — |
| `GET /api/v1/compliance/checklist` | [CompliancePage](../../apps/portal_web/src/views/ops/CompliancePage.vue) | 12 | — |
| `PUT /api/v1/compliance/checklist/{item}` | [CompliancePage](../../apps/portal_web/src/views/ops/CompliancePage.vue) | 2 | — |
| `POST /api/v1/compliance/checklist/{item}/revoke` | [CompliancePage](../../apps/portal_web/src/views/ops/CompliancePage.vue) | 1 | — |
| `GET /api/v1/console/catalog` | [RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 5 | — |
| `GET /api/v1/console/menus` | [perms](../../apps/portal_web/src/staff/perms.ts) | 221 | -1 × 2 |
| `POST /api/v1/content-access-requests` | [ContentAccessPage](../../apps/portal_web/src/views/control/ContentAccessPage.vue) | 1 | — |
| `GET /api/v1/content-access/{approval_id}` | [ContentAccessPage](../../apps/portal_web/src/views/control/ContentAccessPage.vue) | 1 | — |
| `GET /api/v1/customer-management` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 19 | — |
| `POST /api/v1/customer-management` | [CustomerEditor](../../apps/portal_web/src/views/ops/CustomerEditor.vue) | 2 | — |
| `GET /api/v1/customer-management/events` | [CustomerManagementEvents](../../apps/portal_web/src/views/ops/CustomerManagementEvents.vue) | 4 | — |
| `GET /api/v1/customer-management/{org_id}` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 30 | — |
| `PUT /api/v1/customer-management/{org_id}` | [CustomerEditor](../../apps/portal_web/src/views/ops/CustomerEditor.vue) | 2 | — |
| `PUT /api/v1/customer-management/{org_id}/budgets/{subject_id}` | [CustomerBudgetDialog](../../apps/portal_web/src/views/ops/CustomerBudgetDialog.vue) | 6 | — |
| `POST /api/v1/customer-management/{org_id}/close` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 2 | — |
| `POST /api/v1/customer-management/{org_id}/members` | [CustomerEditor](../../apps/portal_web/src/views/ops/CustomerEditor.vue) | 2 | — |
| `PUT /api/v1/customer-management/{org_id}/members/{member_id}` | [CustomerEditor](../../apps/portal_web/src/views/ops/CustomerEditor.vue) | 1 | — |
| `POST /api/v1/customer-management/{org_id}/members/{member_id}/disable` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 2 | — |
| `POST /api/v1/customer-management/{org_id}/teams` | [CustomerEditor](../../apps/portal_web/src/views/ops/CustomerEditor.vue) | 2 | — |
| `POST /api/v1/customer-management/{org_id}/teams/{team_id}/remove` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 2 | — |
| `GET /api/v1/customer-management/{org_id}/usage` | [CustomerUsageReport](../../apps/portal_web/src/views/ops/CustomerUsageReport.vue) | 4 | — |
| `GET /api/v1/customer-management/{org_id}/usage.csv` | [CustomerUsageReport](../../apps/portal_web/src/views/ops/CustomerUsageReport.vue) | 2 | — |
| `GET /api/v1/customer-orgs` | [CustomerOrgsPage](../../apps/portal_web/src/views/ops/CustomerOrgsPage.vue) | 20 | — |
| `POST /api/v1/customer-orgs` | [WorkspaceLayout](../../apps/portal_web/src/WorkspaceLayout.vue) | 2 | — |
| `GET /api/v1/customer-orgs/{org_id}` | [org](../../apps/portal_web/src/composables/org.ts)、[CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 95 | — |
| `GET /api/v1/customer-orgs/{org_id}/balance` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[OverviewPage](../../apps/portal_web/src/views/customer/OverviewPage.vue) | 31 | — |
| `POST /api/v1/customer-orgs/{org_id}/bank-transfers` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 1 | — |
| `PUT /api/v1/customer-orgs/{org_id}/contact-phone` | [ContactPhoneCard](../../apps/portal_web/src/views/customer/ContactPhoneCard.vue) | 2 | 422 × 2 |
| `POST /api/v1/customer-orgs/{org_id}/contact-phone/code` | [ContactPhoneCard](../../apps/portal_web/src/views/customer/ContactPhoneCard.vue) | 2 | 422 × 1 |
| `POST /api/v1/customer-orgs/{org_id}/credit-requests` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 1 | — |
| `GET /api/v1/customer-orgs/{org_id}/email-messages` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 1 | — |
| `POST /api/v1/customer-orgs/{org_id}/freeze` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 3 | — |
| `GET /api/v1/customer-orgs/{org_id}/kyc` | [KycPage](../../apps/portal_web/src/views/customer/KycPage.vue) | 8 | — |
| `POST /api/v1/customer-orgs/{org_id}/kyc` | [KycPage](../../apps/portal_web/src/views/customer/KycPage.vue) | 3 | 422 × 1 |
| `GET /api/v1/customer-orgs/{org_id}/ledger` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 8 | — |
| `POST /api/v1/customer-orgs/{org_id}/ledger-adjustments` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 1 | — |
| `GET /api/v1/customer-orgs/{org_id}/marketplace` | [MarketplacePage](../../apps/portal_web/src/views/MarketplacePage.vue)、[OverviewPage](../../apps/portal_web/src/views/customer/OverviewPage.vue) | 22 | — |
| `GET /api/v1/customer-orgs/{org_id}/members` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[MembersPage](../../apps/portal_web/src/views/customer/MembersPage.vue) | 9 | — |
| `POST /api/v1/customer-orgs/{org_id}/members` | [MembersPage](../../apps/portal_web/src/views/customer/MembersPage.vue) | 2 | 409 × 1 |
| `POST /api/v1/customer-orgs/{org_id}/members/{member_id}/disable` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[MembersPage](../../apps/portal_web/src/views/customer/MembersPage.vue) | 2 | — |
| `GET /api/v1/customer-orgs/{org_id}/moderation-events` | [UsagePage](../../apps/portal_web/src/views/customer/UsagePage.vue) | 1 | — |
| `GET /api/v1/customer-orgs/{org_id}/notification-settings` | [AlertSettingsCard](../../apps/portal_web/src/views/customer/AlertSettingsCard.vue) | 6 | — |
| `PUT /api/v1/customer-orgs/{org_id}/notification-settings` | [AlertSettingsCard](../../apps/portal_web/src/views/customer/AlertSettingsCard.vue) | 4 | — |
| `GET /api/v1/customer-orgs/{org_id}/notifications` | [notifications](../../apps/portal_web/src/composables/notifications.ts) | 31 | — |
| `POST /api/v1/customer-orgs/{org_id}/notifications/read` | [notifications](../../apps/portal_web/src/composables/notifications.ts) | 2 | — |
| `POST /api/v1/customer-orgs/{org_id}/open` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 4 | — |
| `GET /api/v1/customer-orgs/{org_id}/payment-limits` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 23 | — |
| `GET /api/v1/customer-orgs/{org_id}/payment-orders` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 24 | — |
| `POST /api/v1/customer-orgs/{org_id}/payment-orders` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 2 | — |
| `GET /api/v1/customer-orgs/{org_id}/plan-subscriptions` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 24 | — |
| `POST /api/v1/customer-orgs/{org_id}/plan-subscriptions` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 2 | -1 × 1、402 × 1 |
| `PUT /api/v1/customer-orgs/{org_id}/price-tier` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 1 | — |
| `POST /api/v1/customer-orgs/{org_id}/redemptions` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 1 | 404 × 1 |
| `GET /api/v1/customer-orgs/{org_id}/refund-orders` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[RefundCard](../../apps/portal_web/src/views/customer/RefundCard.vue) | 14 | — |
| `POST /api/v1/customer-orgs/{org_id}/refund-requests` | [RefundCard](../../apps/portal_web/src/views/customer/RefundCard.vue) | 3 | 402 × 1 |
| `GET /api/v1/customer-orgs/{org_id}/sms-messages` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 1 | — |
| `GET /api/v1/customer-orgs/{org_id}/statements` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 2 | — |
| `GET /api/v1/customer-orgs/{org_id}/tokens` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[TokensPage](../../apps/portal_web/src/views/customer/TokensPage.vue) | 23 | — |
| `POST /api/v1/customer-orgs/{org_id}/tokens` | [TokensPage](../../apps/portal_web/src/views/customer/TokensPage.vue) | 3 | 422 × 1 |
| `PUT /api/v1/customer-orgs/{org_id}/tokens/{token_id}/limits` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[TokensPage](../../apps/portal_web/src/views/customer/TokensPage.vue) | 4 | — |
| `POST /api/v1/customer-orgs/{org_id}/unfreeze-requests` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 1 | — |
| `GET /api/v1/customer-orgs/{org_id}/usage-records` | [OverviewPage](../../apps/portal_web/src/views/customer/OverviewPage.vue)、[UsagePage](../../apps/portal_web/src/views/customer/UsagePage.vue) | 29 | -1 × 1 |
| `GET /api/v1/departments` | [DepartmentsPage](../../apps/portal_web/src/views/control/DepartmentsPage.vue)、[EmployeesPage](../../apps/portal_web/src/views/control/EmployeesPage.vue)、[ContentAccessPage](../../apps/portal_web/src/views/control/ContentAccessPage.vue) | 33 | — |
| `POST /api/v1/departments` | [DepartmentsPage](../../apps/portal_web/src/views/control/DepartmentsPage.vue) | 4 | — |
| `PATCH /api/v1/departments/{department_id}` | [DepartmentsPage](../../apps/portal_web/src/views/control/DepartmentsPage.vue)、[DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 4 | — |
| `POST /api/v1/departments/{department_id}/budget-requests` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 2 | — |
| `POST /api/v1/departments/{department_id}/content-retention-requests` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 2 | — |
| `GET /api/v1/departments/{department_id}/employees` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 20 | — |
| `POST /api/v1/departments/{department_id}/employees` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 2 | — |
| `PUT /api/v1/departments/{department_id}/experiment-access` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 2 | — |
| `GET /api/v1/departments/{department_id}/projects` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 24 | — |
| `POST /api/v1/departments/{department_id}/projects` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 1 | — |
| `GET /api/v1/departments/{department_id}/role-bindings` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 3 | — |
| `POST /api/v1/departments/{department_id}/role-bindings` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 1 | — |
| `DELETE /api/v1/departments/{department_id}/role-bindings/{binding_id}` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 1 | — |
| `GET /api/v1/departments/{department_id}/tokens` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 6 | — |
| `POST /api/v1/departments/{department_id}/tokens` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 2 | — |
| `GET /api/v1/downstream` | [DownstreamPage](../../apps/portal_web/src/views/ops/DownstreamPage.vue) | 28 | — |
| `POST /api/v1/downstream/charges` | [DownstreamCall](../../apps/portal_web/src/views/ops/DownstreamCall.vue) | 4 | — |
| `GET /api/v1/downstream/connection` | [DownstreamConnection](../../apps/portal_web/src/views/ops/DownstreamConnection.vue) | 3 | — |
| `PUT /api/v1/downstream/connection` | [DownstreamConnection](../../apps/portal_web/src/views/ops/DownstreamConnection.vue) | 2 | — |
| `POST /api/v1/downstream/entities` | [DownstreamPage](../../apps/portal_web/src/views/ops/DownstreamPage.vue)、[DownstreamEditor](../../apps/portal_web/src/views/ops/DownstreamEditor.vue) | 16 | — |
| `GET /api/v1/downstream/increases` | [DownstreamPage](../../apps/portal_web/src/views/ops/DownstreamPage.vue) | 4 | — |
| `POST /api/v1/downstream/increases` | [DownstreamPage](../../apps/portal_web/src/views/ops/DownstreamPage.vue) | 4 | — |
| `GET /api/v1/downstream/legacy` | [DownstreamPage](../../apps/portal_web/src/views/ops/DownstreamPage.vue) | 8 | — |
| `PUT /api/v1/downstream/templates` | [DownstreamTemplates](../../apps/portal_web/src/views/ops/DownstreamTemplates.vue) | 3 | — |
| `GET /api/v1/downstream/usage` | [DownstreamUsage](../../apps/portal_web/src/views/ops/DownstreamUsage.vue) | 8 | — |
| `GET /api/v1/email-messages` | [SmsPage](../../apps/portal_web/src/views/ops/SmsPage.vue) | 2 | — |
| `GET /api/v1/employees` | [EmployeesPage](../../apps/portal_web/src/views/control/EmployeesPage.vue) | 21 | — |
| `PATCH /api/v1/employees/{employee_id}` | [EmployeesPage](../../apps/portal_web/src/views/control/EmployeesPage.vue) | 1 | — |
| `POST /api/v1/employees/{employee_id}/disable` | [EmployeesPage](../../apps/portal_web/src/views/control/EmployeesPage.vue) | 1 | — |
| `POST /api/v1/employees/{employee_id}/enable` | [EmployeesPage](../../apps/portal_web/src/views/control/EmployeesPage.vue) | 1 | — |
| `POST /api/v1/gateway/guard-test` | [GatewayPage](../../apps/portal_web/src/views/ops/GatewayPage.vue) | 1 | — |
| `GET /api/v1/gateway/inventory` | [GatewayPage](../../apps/portal_web/src/views/ops/GatewayPage.vue) | 5 | — |
| `GET /api/v1/gateway/keys` | [KeyPoliciesPage](../../apps/portal_web/src/views/ops/KeyPoliciesPage.vue) | 8 | — |
| `POST /api/v1/gateway/keys/service` | [KeyPoliciesPage](../../apps/portal_web/src/views/ops/KeyPoliciesPage.vue) | 1 | — |
| `GET /api/v1/gateway/keys/{uid}` | [KeyPoliciesPage](../../apps/portal_web/src/views/ops/KeyPoliciesPage.vue) | 2 | — |
| `PUT /api/v1/gateway/keys/{uid}` | [KeyPoliciesPage](../../apps/portal_web/src/views/ops/KeyPoliciesPage.vue) | 2 | — |
| `GET /api/v1/gateway/resources` | [GatewayPage](../../apps/portal_web/src/views/ops/GatewayPage.vue) | 15 | — |
| `PUT /api/v1/gateway/resources` | [GatewayPage](../../apps/portal_web/src/views/ops/GatewayPage.vue) | 10 | — |
| `GET /api/v1/governance/months/{month}` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 27 | — |
| `GET /api/v1/governance/months/{month}/allocation.csv` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `POST /api/v1/governance/months/{month}/decision` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 3 | — |
| `POST /api/v1/governance/months/{month}/invoice` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 3 | — |
| `POST /api/v1/governance/months/{month}/receipt` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 2 | — |
| `POST /api/v1/governance/months/{month}/tolerance` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `GET /api/v1/governance/retention` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 12 | — |
| `GET /api/v1/governance/retention/evidence.json` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `POST /api/v1/governance/retention/holds` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `POST /api/v1/governance/retention/holds/{hold_id}/capture` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `POST /api/v1/governance/retention/holds/{hold_id}/release` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `POST /api/v1/governance/retention/inspect` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `POST /api/v1/governance/retention/review` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `GET /api/v1/insights` | [InsightsPage](../../apps/portal_web/src/views/ops/InsightsPage.vue)、[OverviewPage](../../apps/portal_web/src/views/ops/OverviewPage.vue) | 22 | -1 × 4 |
| `GET /api/v1/insights.csv` | [InsightsPage](../../apps/portal_web/src/views/ops/InsightsPage.vue) | 1 | — |
| `GET /api/v1/insights/traffic` | [TrafficPanel](../../apps/portal_web/src/views/ops/TrafficPanel.vue) | 20 | -1 × 1 |
| `GET /api/v1/insights/traffic.csv` | [TrafficPanel](../../apps/portal_web/src/views/ops/TrafficPanel.vue) | 1 | — |
| `POST /api/v1/insights/traffic/{ref}/incident` | [TrafficPanel](../../apps/portal_web/src/views/ops/TrafficPanel.vue) | 4 | — |
| `GET /api/v1/integrations` | [IntegrationsPage](../../apps/portal_web/src/views/ops/IntegrationsPage.vue) | 10 | — |
| `PUT /api/v1/integrations/channel-health` | [IntegrationsPage](../../apps/portal_web/src/views/ops/IntegrationsPage.vue) | 2 | — |
| `GET /api/v1/integrations/checks` | [IntegrationsPage](../../apps/portal_web/src/views/ops/IntegrationsPage.vue) | 8 | — |
| `GET /api/v1/integrations/probes/evidence/{event_id}` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 1 | — |
| `GET /api/v1/integrations/probes/{channel_id}` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 19 | — |
| `GET /api/v1/integrations/probes/{channel_id}/dataset` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 2 | — |
| `POST /api/v1/integrations/probes/{channel_id}/profiles` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 2 | — |
| `POST /api/v1/integrations/probes/{channel_id}/reviews` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 2 | — |
| `POST /api/v1/integrations/probes/{channel_id}/runs` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 6 | — |
| `GET /api/v1/kyc-submissions` | [KycPage](../../apps/portal_web/src/views/ops/KycPage.vue) | 12 | — |
| `POST /api/v1/kyc-submissions/{submission_id}/decision` | [KycPage](../../apps/portal_web/src/views/ops/KycPage.vue) | 2 | — |
| `POST /api/v1/kyc-submissions/{submission_id}/reveal` | [KycPage](../../apps/portal_web/src/views/ops/KycPage.vue) | 1 | — |
| `POST /api/v1/lens/cases` | [LensLabPanel](../../apps/portal_web/src/views/ops/LensLabPanel.vue) | 1 | — |
| `POST /api/v1/lens/evaluations` | [LensLabPanel](../../apps/portal_web/src/views/ops/LensLabPanel.vue) | 1 | — |
| `GET /api/v1/lens/gates/{sha}` | [LensLabPanel](../../apps/portal_web/src/views/ops/LensLabPanel.vue) | 1 | — |
| `GET /api/v1/lens/intelligence` | [IntelligencePage](../../apps/portal_web/src/views/ops/IntelligencePage.vue) | 10 | — |
| `POST /api/v1/lens/intelligence/decisions` | [IntelligencePage](../../apps/portal_web/src/views/ops/IntelligencePage.vue) | 2 | — |
| `POST /api/v1/lens/intelligence/rollbacks` | [IntelligencePage](../../apps/portal_web/src/views/ops/IntelligencePage.vue) | 1 | — |
| `GET /api/v1/lens/internal-view` | [LensInsightsPage](../../apps/portal_web/src/views/ops/LensInsightsPage.vue) | 3 | — |
| `GET /api/v1/lens/internal-view/findings` | [LensInsightsPage](../../apps/portal_web/src/views/ops/LensInsightsPage.vue) | 4 | — |
| `GET /api/v1/lens/internal-view/skills/{fingerprint}` | [LensInsightsPage](../../apps/portal_web/src/views/ops/LensInsightsPage.vue) | 1 | — |
| `GET /api/v1/lens/investigations` | [LensReviewPanel](../../apps/portal_web/src/views/ops/LensReviewPanel.vue) | 8 | — |
| `POST /api/v1/lens/investigations` | [LensReviewPanel](../../apps/portal_web/src/views/ops/LensReviewPanel.vue) | 1 | — |
| `GET /api/v1/lens/lab` | [LensLabPanel](../../apps/portal_web/src/views/ops/LensLabPanel.vue) | 12 | — |
| `POST /api/v1/lens/prompts` | [LensLabPanel](../../apps/portal_web/src/views/ops/LensLabPanel.vue) | 2 | — |
| `GET /api/v1/lens/prompts/{name}/live` | [LensLabPanel](../../apps/portal_web/src/views/ops/LensLabPanel.vue) | 1 | — |
| `POST /api/v1/lens/releases` | [LensLabPanel](../../apps/portal_web/src/views/ops/LensLabPanel.vue) | 3 | — |
| `POST /api/v1/lens/schedules` | [LensReviewPanel](../../apps/portal_web/src/views/ops/LensReviewPanel.vue) | 1 | — |
| `PATCH /api/v1/lens/schedules/{job_id}` | [LensReviewPanel](../../apps/portal_web/src/views/ops/LensReviewPanel.vue) | 2 | — |
| `GET /api/v1/lens/signals` | [LensReviewPanel](../../apps/portal_web/src/views/ops/LensReviewPanel.vue) | 8 | — |
| `POST /api/v1/lens/signals` | [LensPage](../../apps/portal_web/src/views/ops/LensPage.vue) | 1 | — |
| `GET /api/v1/lens/traces` | [LensPage](../../apps/portal_web/src/views/ops/LensPage.vue) | 11 | — |
| `GET /api/v1/lens/traces/{trace_id}` | [LensPage](../../apps/portal_web/src/views/ops/LensPage.vue) | 5 | — |
| `POST /api/v1/lens/v1/traces` | [LensPage](../../apps/portal_web/src/views/ops/LensPage.vue) | 2 | — |
| `GET /api/v1/marketplace` | [MarketplacePage](../../apps/portal_web/src/views/MarketplacePage.vue) | 8 | — |
| `GET /api/v1/me` | [org](../../apps/portal_web/src/composables/org.ts)、[perms](../../apps/portal_web/src/staff/perms.ts) | 577 | -1 × 8 |
| `GET /api/v1/model-listings` | [CatalogPage](../../apps/portal_web/src/views/ops/CatalogPage.vue) | 12 | — |
| `PUT /api/v1/model-listings/{model}` | [CatalogPage](../../apps/portal_web/src/views/ops/CatalogPage.vue) | 4 | — |
| `GET /api/v1/model-releases` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 26 | -1 × 1 |
| `POST /api/v1/model-releases/bindings` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 1 | — |
| `POST /api/v1/model-releases/bindings/{channel_id}/stage` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 7 | — |
| `POST /api/v1/model-releases/bindings/{channel_id}/trial` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 2 | — |
| `POST /api/v1/model-releases/connections` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 1 | — |
| `PUT /api/v1/model-releases/connections/{connection_id}` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 1 | — |
| `POST /api/v1/model-releases/pools` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 1 | — |
| `GET /api/v1/moderation/events` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[ModerationPage](../../apps/portal_web/src/views/ops/ModerationPage.vue) | 7 | — |
| `GET /api/v1/moderation/settings` | [ModerationPage](../../apps/portal_web/src/views/ops/ModerationPage.vue) | 4 | — |
| `PUT /api/v1/moderation/settings` | [ModerationPage](../../apps/portal_web/src/views/ops/ModerationPage.vue) | 1 | — |
| `GET /api/v1/moderation/terms` | [ModerationPage](../../apps/portal_web/src/views/ops/ModerationPage.vue) | 3 | — |
| `POST /api/v1/moderation/terms` | [ModerationPage](../../apps/portal_web/src/views/ops/ModerationPage.vue) | 1 | — |
| `DELETE /api/v1/moderation/terms/{term_id}` | [ModerationPage](../../apps/portal_web/src/views/ops/ModerationPage.vue) | 1 | — |
| `GET /api/v1/onboarding` | [CompliancePage](../../apps/portal_web/src/views/ops/CompliancePage.vue) | 12 | — |
| `PUT /api/v1/onboarding` | [CompliancePage](../../apps/portal_web/src/views/ops/CompliancePage.vue) | 3 | — |
| `GET /api/v1/operations/services` | [RuntimePage](../../apps/portal_web/src/views/ops/RuntimePage.vue)、[IntegrationsPage](../../apps/portal_web/src/views/ops/IntegrationsPage.vue) | 20 | -1 × 1 |
| `GET /api/v1/operations/tasks` | [RuntimePage](../../apps/portal_web/src/views/ops/RuntimePage.vue) | 15 | — |
| `GET /api/v1/operations/tasks/{task}/history` | [RuntimePage](../../apps/portal_web/src/views/ops/RuntimePage.vue) | 1 | — |
| `POST /api/v1/operations/tasks/{task}/retry` | [RuntimePage](../../apps/portal_web/src/views/ops/RuntimePage.vue) | 1 | — |
| `GET /api/v1/payment-orders` | [PaymentsPage](../../apps/portal_web/src/views/ops/PaymentsPage.vue) | 8 | — |
| `POST /api/v1/payment-orders/{order_id}/credit-requests` | [PaymentsPage](../../apps/portal_web/src/views/ops/PaymentsPage.vue) | 1 | — |
| `POST /api/v1/payment-orders/{order_id}/reject` | [PaymentsPage](../../apps/portal_web/src/views/ops/PaymentsPage.vue) | 1 | — |
| `GET /api/v1/payment-orders/{order_id}/voucher` | [PaymentsPage](../../apps/portal_web/src/views/ops/PaymentsPage.vue) | 1 | — |
| `POST /api/v1/payments/sandbox/orders/{out_trade_no}/pay` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 2 | — |
| `GET /api/v1/plans` | [PlansPage](../../apps/portal_web/src/views/ops/PlansPage.vue)、[BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 30 | — |
| `POST /api/v1/plans/publish-requests` | [PlansPage](../../apps/portal_web/src/views/ops/PlansPage.vue) | 10 | — |
| `POST /api/v1/plans/{code}/retire` | [PlansPage](../../apps/portal_web/src/views/ops/PlansPage.vue) | 2 | — |
| `GET /api/v1/price-books` | [perms](../../apps/portal_web/src/staff/perms.ts) | 20 | — |
| `POST /api/v1/price-books/publish-requests` | [PriceBooksPage](../../apps/portal_web/src/views/ops/PriceBooksPage.vue) | 2 | — |
| `GET /api/v1/price-books/{version}` | [perms](../../apps/portal_web/src/staff/perms.ts)、[PriceBooksPage](../../apps/portal_web/src/views/ops/PriceBooksPage.vue) | 24 | — |
| `GET /api/v1/price-books/{version}/calibration` | [CalibrationCard](../../apps/portal_web/src/views/ops/CalibrationCard.vue) | 10 | — |
| `POST /api/v1/price-books/{version}/calibration` | [CalibrationCard](../../apps/portal_web/src/views/ops/CalibrationCard.vue) | 2 | — |
| `GET /api/v1/price-books/{version}/points-replay` | [PointReplay](../../apps/portal_web/src/views/ops/PointReplay.vue) | 2 | — |
| `POST /api/v1/price-books/{version}/quote` | [PriceBooksPage](../../apps/portal_web/src/views/ops/PriceBooksPage.vue) | 4 | — |
| `GET /api/v1/redeem-batches` | [RedeemPage](../../apps/portal_web/src/views/ops/RedeemPage.vue) | 7 | — |
| `POST /api/v1/redeem-batches/requests` | [RedeemPage](../../apps/portal_web/src/views/ops/RedeemPage.vue) | 1 | — |
| `POST /api/v1/redeem-batches/{batch_id}/export` | [RedeemPage](../../apps/portal_web/src/views/ops/RedeemPage.vue) | 1 | — |
| `GET /api/v1/refund-orders` | [RefundsPage](../../apps/portal_web/src/views/ops/RefundsPage.vue) | 7 | — |
| `POST /api/v1/refund-orders/{refund_id}/approval-requests` | [RefundsPage](../../apps/portal_web/src/views/ops/RefundsPage.vue) | 1 | — |
| `GET /api/v1/refund-orders/{refund_id}/bank-account` | [RefundsPage](../../apps/portal_web/src/views/ops/RefundsPage.vue) | 1 | — |
| `POST /api/v1/refund-orders/{refund_id}/complete` | [RefundsPage](../../apps/portal_web/src/views/ops/RefundsPage.vue) | 1 | — |
| `POST /api/v1/refund-orders/{refund_id}/reject` | [RefundsPage](../../apps/portal_web/src/views/ops/RefundsPage.vue) | 1 | — |
| `GET /api/v1/reports/budget-checks` | [BudgetChecks](../../apps/portal_web/src/views/control/BudgetChecks.vue) | 18 | — |
| `POST /api/v1/reports/budget-checks/{check_id}/verify` | [BudgetChecks](../../apps/portal_web/src/views/control/BudgetChecks.vue) | 1 | — |
| `GET /api/v1/reports/department-costs` | [CostReportPage](../../apps/portal_web/src/views/control/CostReportPage.vue) | 14 | -1 × 1 |
| `GET /api/v1/reports/department-costs.csv` | [CostReportPage](../../apps/portal_web/src/views/control/CostReportPage.vue) | 1 | — |
| `GET /api/v1/reports/departments` | [CostReportPage](../../apps/portal_web/src/views/control/CostReportPage.vue) | 4 | — |
| `GET /api/v1/routing` | [RoutingPage](../../apps/portal_web/src/views/ops/RoutingPage.vue) | 28 | — |
| `PUT /api/v1/routing` | [RoutingPage](../../apps/portal_web/src/views/ops/RoutingPage.vue) | 9 | — |
| `POST /api/v1/routing/reject` | [RoutingPage](../../apps/portal_web/src/views/ops/RoutingPage.vue) | 2 | — |
| `POST /api/v1/routing/simulate` | [RoutingPage](../../apps/portal_web/src/views/ops/RoutingPage.vue) | 12 | — |
| `POST /api/v1/routing/submit` | [RoutingPage](../../apps/portal_web/src/views/ops/RoutingPage.vue) | 11 | — |
| `POST /api/v1/sms-blacklist` | [SmsPage](../../apps/portal_web/src/views/ops/SmsPage.vue) | 1 | — |
| `POST /api/v1/sms-blacklist/remove` | [SmsPage](../../apps/portal_web/src/views/ops/SmsPage.vue) | 1 | — |
| `GET /api/v1/sms-messages` | [SmsPage](../../apps/portal_web/src/views/ops/SmsPage.vue) | 9 | — |
| `GET /api/v1/staff/accounts` | [AccountsPage](../../apps/portal_web/src/views/system/AccountsPage.vue)、[RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 28 | — |
| `POST /api/v1/staff/accounts/{account_id}/disable` | [AccountsPage](../../apps/portal_web/src/views/system/AccountsPage.vue) | 1 | — |
| `POST /api/v1/staff/accounts/{account_id}/enable` | [AccountsPage](../../apps/portal_web/src/views/system/AccountsPage.vue) | 1 | — |
| `GET /api/v1/staff/builtin-roles` | [RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 5 | — |
| `GET /api/v1/staff/roles` | [AccountsPage](../../apps/portal_web/src/views/system/AccountsPage.vue)、[RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 16 | — |
| `POST /api/v1/staff/roles` | [RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 1 | — |
| `DELETE /api/v1/staff/roles/{role_id}` | [RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 1 | — |
| `PATCH /api/v1/staff/roles/{role_id}` | [RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 1 | — |
| `POST /api/v1/staff/roles/{role_id}/members` | [AccountsPage](../../apps/portal_web/src/views/system/AccountsPage.vue)、[RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 2 | — |
| `POST /api/v1/staff/roles/{role_id}/members/remove` | [AccountsPage](../../apps/portal_web/src/views/system/AccountsPage.vue)、[RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 1 | — |
| `GET /api/v1/statements` | [StatementsPage](../../apps/portal_web/src/views/ops/StatementsPage.vue) | 5 | — |
| `GET /api/v1/statements/{statement_id}/export` | [StatementsPage](../../apps/portal_web/src/views/ops/StatementsPage.vue)、[BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 2 | — |
| `POST /api/v1/statements/{statement_id}/settle-requests` | [StatementsPage](../../apps/portal_web/src/views/ops/StatementsPage.vue) | 1 | — |
| `POST /api/v1/statements/{statement_id}/waiver-requests` | [StatementsPage](../../apps/portal_web/src/views/ops/StatementsPage.vue) | 1 | — |
| `PUT /api/v1/tokens/{token_id}/allowed-cidrs` | [TokenCidrsAction](../../apps/portal_web/src/views/TokenCidrsAction.vue) | 4 | 422 × 1 |
| `POST /api/v1/tokens/{token_id}/revoke` | [KeyPoliciesPage](../../apps/portal_web/src/views/ops/KeyPoliciesPage.vue)、[DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue)、[TokensPage](../../apps/portal_web/src/views/customer/TokensPage.vue) | 3 | — |
| `GET /api/v1/web-config` | [auth](../../apps/portal_web/src/auth.ts) | 310 | — |
| `GET /healthz` | [RuntimePage](../../apps/portal_web/src/views/ops/RuntimePage.vue) | 14 | — |

## 页面点击

按点击当时的主页面分组，含对话框。仅列出可与测试源码对应的固定名称，正则、动态名称、图标、选项及表格行操作可能只计次数。

| 页面 | 点击次数 | 部分固定名称 |
| --- | ---: | --- |
| /about/licenses | 9 | — |
| /admin | 2 | 员工登录、开源许可 |
| /admin/approvals | 196 | 员工登录、批准、提交、撤回、管理工作台目录、详情、驳回 |
| /admin/catalog | 16 | 上架、保存、清除输入、编辑 |
| /admin/channels | 109 | 保存、停用、健康、全量发布、分配并绑定渠道、创建、取消、受控试跑、启用、员工登录、回读网关、回退至 stable、复制命令、小流量发布、归档、投放测试组、按上方总量建池、提交、新建渠道、模型发布、清除输入、登记连接、编辑、设置密钥、调用示例、轮换共享密钥、重新下发 |
| /admin/compliance | 15 | 关闭开户、员工登录、开放开户、提交、撤销、更新签核、签核 |
| /admin/content-access | 7 | 提交、查看内容、申请调阅 |
| /admin/cost-report | 23 | 导出 CSV |
| /admin/customer-management | 85 | 上一页、下一页、停用成员、关闭组织、分配预算、删除团队、刷新、刷新记录、员工登录、团队、导出 CSV、开户、成员、提交、操作记录、新建团队、新建成员、新建组织、期中重置、查看详情、用量与成本、编辑成员、编辑组织、返回组织列表、隔离与通知、预算版本 |
| /admin/customer-orgs | 60 | 令牌、停用、冻结、员工登录、套餐、开户、成员、提交、支付、月结账单、清除输入、申请授信、申请解冻、申请调账、短信、管理、设置限额、调整价格等级、账本、违规记录、退款、通知邮件 |
| /admin/departments | 98 | IP 白名单、令牌、保存、关闭实验渠道、创建、刷新核查列表、取消、吊销、员工登录、开通实验渠道、提交、撤销、改名 / 调整上级、新建部门、新建项目、添加、添加员工、申请关闭内容留存、申请开启内容留存、申请调整预算、签发、签发令牌、管理工作台、设为部门管理员、退出、部门管理员、重新核查、项目 |
| /admin/downstream | 90 | 上一页、下一页、删除、刷新、取消、员工登录、团队、应用接入、成员、接入设置、提交、提额审核、撤销覆盖、新建团队、新建成员、新建模板、新建组织、新建终端用户、旧版终端用户、查询单笔费用、查询用量、用量、申请提额、组织、编辑、覆盖预算、通过、预算模板、驳回 |
| /admin/employees | 29 | 上一页、下一页、保存、停用、启用、员工登录、提交、最后一页、清除输入、第一页、编辑 / 调岗 |
| /admin/gateway | 46 | MCP 服务、上一页、下一页、修改、内容护栏、刷新网关、发布到网关、取消、员工登录、工具集、执行试检、护栏策略组、提交、撤下、新建内容护栏、新建护栏策略组、认证透传、试检 |
| /admin/governance | 56 | 冻结保全、刷新、刷新配置、员工登录、固化保全快照、复核分摊、复核留存配置、导出分摊 CSV、导出留存证据、录入供应商账单、抽检存储证据、提交、月度分摊、查看治理审计、查看运行中心、核对合规签核、核对成本报表、添加账单行、留存复核、登记关联冲正、登记容差制度、登记异议、登记过账回执、移除账单行、解除保全、重新提交对账 |
| /admin/insights | 26 | 上一页、下一页、导出 CSV、导出请求链、提交、收起请求、查看明细、查看请求链、查询、标记解决、清空追踪筛选、登记异常、筛选请求、重新打开工单、重置 |
| /admin/integrations | 14 | 保存规则、修改规则、刷新配置、取消、员工登录、重新核对、重新检测 |
| /admin/intelligence | 13 | 刷新观测、员工登录、提交、清除筛选、申请回滚、采纳送审、驳回建议 |
| /admin/key-policies | 18 | 上一批、下一批、保存策略、吊销服务令牌、员工登录、已安全保存、提交、搜索令牌、签发、签发服务令牌、读取策略、重新核对 |
| /admin/kyc | 18 | 员工登录、提交、查看证件号、清除输入、通过、驳回 |
| /admin/lens | 51 | 上一页、下一页、保存新版本、信号与调查、关联追踪、创建定时调查、刷新实验室、刷新调查、发布版本、取消、员工登录、回滚版本、在线评测、存入数据集、导入追踪、恢复任务、提交、提示词与评测、收起时间线、暂停任务、查看步骤、查看证据、查询追踪、标记信号、核对线上版本、检查 PR 门禁、模型评审、添加样例、移除关联、立即调查、载入模板、运行评测、追踪与步骤、重置 |
| /admin/lens-insights | 9 | 上页、下页、刷新洞察、恢复全公司范围 |
| /admin/moderation | 16 | 减少、删除、增加、提交、添加敏感词、清除输入、自定义敏感词、设置冻结阈值、违规事件 |
| /admin/my/billing | 39 | 令牌、兑换、关闭预览、去支付、导出 Excel、打印或存为 PDF、打印账单、提交回单、提交申请、模拟支付、申请退款、登录 / 注册、购买 |
| /admin/my/kyc | 11 | 充值与账单、提交、管理工作台目录 |
| /admin/my/members | 12 | 停用、添加、登录 / 注册 |
| /admin/my/models | 8 | 退出 |
| /admin/my/notifications | 17 | 保存、全部标为已读 |
| /admin/my/overview | 34 | 令牌、发送验证码、复制、复制示例、复制账号 ID、实名认证、更换、查看接入示例、注册、登录 / 注册、管理令牌、验证并保存 |
| /admin/my/tokens | 40 | IP 白名单、保存、充值与账单、取消、吊销、复制、登录 / 注册、签发、调用明细、限额 |
| /admin/my/usage | 9 | 加载更多、收起违规记录、查看违规记录、概览、登录 / 注册 |
| /admin/overview | 15 | 刷新概览、员工登录 |
| /admin/payments | 21 | 取消、员工登录、回单、提交、申请入账、设置单日上限、驳回 |
| /admin/plans | 44 | 上新套餐、下架、取消、提交 |
| /admin/price-books | 44 | 下载报告、导入厂商报价、提交、提交新版本、收起校准、查看、生成差异报告、试算 |
| /admin/redeem | 10 | 导出、提交、申请生成 |
| /admin/refunds | 17 | 提交、提交审批、核对收款信息、登记已转账、驳回 |
| /admin/routing | 74 | 取消、员工登录、恢复此版、批准并发布、提交、提交审批、撤回变更、添加分组、添加重试、添加降级、添加预算、确认发布、移除分组、移除重试、移除降级、移除预算、编辑策略、运行仿真、重新同步、重新核对、驳回变更 |
| /admin/runtime | 63 | 下载当月题集、下载证据、刷新、刷新验真记录、取消、员工登录、复核异常、导入复测、导入抽检、导入授权基准、手动抽检、执行复测、提交、提交采样、提交重试、清除报告、演练建档、管理工作台目录、运行历史、退出、重试 |
| /admin/sms | 16 | 加入黑名单、取消、提交、清除输入、短信、移出黑名单、通知邮件 |
| /admin/statements | 16 | 关闭预览、导出、打印或存为 PDF、打印账单、提交、申请宽限、申请核销、设置宽限天数 |
| /admin/system/accounts | 26 | 上一页、下一页、保存、停用、分配角色、启用、员工登录、提交、最后一页、清除输入、第一页 |
| /admin/system/audit | 11 | 上一页、下一页、关闭、员工登录、查询、校验哈希链、详情 |
| /admin/system/roles | 27 | 保存、删除、取消、员工登录、成员、新建角色、查看、添加、移除、编辑 |
| /models | 13 | 全部能力、对话、收起试算、测试备案号、清空筛选、站点说明、费用试算、进入控制台 |
| 登录或其他 | 102 | 登录 |
