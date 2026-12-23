# 门户 API 与浏览器测试矩阵

OpenAPI 共 378 个操作，377 个在常规跟踪中观察到 2xx。共 138 条 Playwright 跟踪记录，含 2873 次已完成的点击。

计入[实机专项](shuheng-external-10.md)后共 378 个操作有成功响应。专项断言 HTTP 200 并回读配置。实机流量单列。

本表合并本轮最新构建的 121 条和前段的 17 条。仅最新构建见[独立统计](shuheng-role-api-latest.md)。统计仅保留方法、路径模板与响应次数。静态引用是入口线索，浏览器请求可能来自页面加载、刷新或操作后的查询。仅统计浏览器帧的网络记录，排除测试脚本单独发出的 API 请求。负状态值表示未取得 HTTP 响应。点击次数包含重复控件、登录及确认步骤，不能当作唯一按钮数量或所有组合覆盖率。拒绝分支、输入值、业务结果与角色边界以用例断言为准。

| 操作 | 前端入口 | 2xx 次数 | 其他状态及次数 |
| --- | --- | ---: | --- |
| `GET /api/v1/access-review` | [AccessReview](../../apps/portal_web/src/views/AccessReview.vue) | 2 | -1 × 1 |
| `GET /api/v1/approval-flows` | [ApprovalsPage](../../apps/portal_web/src/views/ops/ApprovalsPage.vue) | 30 | — |
| `PUT /api/v1/approval-flows` | [ApprovalsPage](../../apps/portal_web/src/views/ops/ApprovalsPage.vue) | 2 | — |
| `GET /api/v1/approvals` | [OverviewPage](../../apps/portal_web/src/views/ops/OverviewPage.vue)、[ApprovalsPage](../../apps/portal_web/src/views/ops/ApprovalsPage.vue)、[ContentAccessPage](../../apps/portal_web/src/views/control/ContentAccessPage.vue) | 160 | -1 × 4 |
| `GET /api/v1/approvals/{approval_id}` | [ApprovalsPage](../../apps/portal_web/src/views/ops/ApprovalsPage.vue) | 13 | — |
| `POST /api/v1/approvals/{approval_id}/approve` | [ApprovalsPage](../../apps/portal_web/src/views/ops/ApprovalsPage.vue) | 29 | — |
| `POST /api/v1/approvals/{approval_id}/cancel` | [ApprovalsPage](../../apps/portal_web/src/views/ops/ApprovalsPage.vue) | 4 | — |
| `POST /api/v1/approvals/{approval_id}/reject` | [ApprovalsPage](../../apps/portal_web/src/views/ops/ApprovalsPage.vue) | 2 | — |
| `GET /api/v1/audit/events` | [AuditPage](../../apps/portal_web/src/views/system/AuditPage.vue) | 11 | — |
| `GET /api/v1/audit/verify` | [AuditPage](../../apps/portal_web/src/views/system/AuditPage.vue) | 1 | — |
| `GET /api/v1/billing-settings/overdue-grace-days` | [StatementsPage](../../apps/portal_web/src/views/ops/StatementsPage.vue) | 7 | — |
| `PUT /api/v1/billing-settings/overdue-grace-days` | [StatementsPage](../../apps/portal_web/src/views/ops/StatementsPage.vue) | 1 | — |
| `GET /api/v1/billing-settings/payment-limits` | [PaymentsPage](../../apps/portal_web/src/views/ops/PaymentsPage.vue) | 23 | -1 × 1 |
| `PUT /api/v1/billing-settings/payment-limits` | [PaymentsPage](../../apps/portal_web/src/views/ops/PaymentsPage.vue) | 2 | — |
| `POST /api/v1/catalog/bundle-quote` | [BundleReport](../../apps/portal_web/src/views/ops/BundleReport.vue) | 1 | — |
| `GET /api/v1/catalog/bundle-report` | [BundleReport](../../apps/portal_web/src/views/ops/BundleReport.vue) | 19 | -1 × 1 |
| `GET /api/v1/catalog/products` | [useCommands](../../apps/portal_web/src/useCommands.ts)、[CatalogPage](../../apps/portal_web/src/views/ops/CatalogPage.vue) | 20 | -1 × 1 |
| `POST /api/v1/catalog/products` | [ProductEditor](../../apps/portal_web/src/views/ops/ProductEditor.vue) | 16 | — |
| `GET /api/v1/channels` | [ScreeningPanel](../../apps/portal_web/src/views/ops/ScreeningPanel.vue)、[ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue)、[ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue)、[ServiceEndpoints](../../apps/portal_web/src/views/ops/ServiceEndpoints.vue) | 129 | -1 × 2 |
| `POST /api/v1/channels` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 12 | — |
| `GET /api/v1/channels/{channel_id}` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 3 | — |
| `PATCH /api/v1/channels/{channel_id}` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 14 | — |
| `GET /api/v1/channels/{channel_id}/guard` | [SupplyGuard](../../apps/portal_web/src/views/ops/SupplyGuard.vue) | 21 | — |
| `PUT /api/v1/channels/{channel_id}/guard` | [SupplyGuard](../../apps/portal_web/src/views/ops/SupplyGuard.vue) | 1 | — |
| `POST /api/v1/channels/{channel_id}/guard/check` | [SupplyGuard](../../apps/portal_web/src/views/ops/SupplyGuard.vue) | 1 | — |
| `POST /api/v1/channels/{channel_id}/guard/orders/{order_id}/resolve` | [SupplyGuard](../../apps/portal_web/src/views/ops/SupplyGuard.vue) | 1 | — |
| `POST /api/v1/channels/{channel_id}/guard/resume` | [SupplyGuard](../../apps/portal_web/src/views/ops/SupplyGuard.vue) | 1 | — |
| `GET /api/v1/channels/{channel_id}/health` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 3 | — |
| `PUT /api/v1/channels/{channel_id}/secret` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 1 | — |
| `GET /api/v1/channels/{channel_id}/supplier` | [SupplierControl](../../apps/portal_web/src/views/ops/SupplierControl.vue) | 17 | — |
| `POST /api/v1/channels/{channel_id}/supplier` | [SupplierControl](../../apps/portal_web/src/views/ops/SupplierControl.vue) | 12 | — |
| `GET /api/v1/commerce` | [CommercePanel](../../apps/portal_web/src/views/CommercePanel.vue) | 90 | -1 × 2 |
| `GET /api/v1/compliance/checklist` | [CompliancePage](../../apps/portal_web/src/views/ops/CompliancePage.vue) | 11 | — |
| `PUT /api/v1/compliance/checklist/{item}` | [CompliancePage](../../apps/portal_web/src/views/ops/CompliancePage.vue) | 2 | — |
| `POST /api/v1/compliance/checklist/{item}/revoke` | [CompliancePage](../../apps/portal_web/src/views/ops/CompliancePage.vue) | 1 | — |
| `GET /api/v1/console/catalog` | [RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 4 | — |
| `GET /api/v1/console/menus` | [perms](../../apps/portal_web/src/staff/perms.ts) | 385 | -1 × 8、401 × 1 |
| `POST /api/v1/content-access-requests` | [ContentAccessPage](../../apps/portal_web/src/views/control/ContentAccessPage.vue) | 1 | — |
| `GET /api/v1/content-access/{approval_id}` | [ContentAccessPage](../../apps/portal_web/src/views/control/ContentAccessPage.vue) | 1 | — |
| `GET /api/v1/content-archive/custody` | [ContentAccessPage](../../apps/portal_web/src/views/control/ContentAccessPage.vue) | 4 | — |
| `GET /api/v1/customer-management` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 10 | — |
| `POST /api/v1/customer-management` | [CustomerEditor](../../apps/portal_web/src/views/ops/CustomerEditor.vue) | 1 | — |
| `GET /api/v1/customer-management/events` | [CustomerManagementEvents](../../apps/portal_web/src/views/ops/CustomerManagementEvents.vue) | 2 | — |
| `GET /api/v1/customer-management/{org_id}` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 21 | — |
| `PUT /api/v1/customer-management/{org_id}` | [CustomerEditor](../../apps/portal_web/src/views/ops/CustomerEditor.vue) | 1 | — |
| `PUT /api/v1/customer-management/{org_id}/budgets/{subject_id}` | [CustomerBudgetDialog](../../apps/portal_web/src/views/ops/CustomerBudgetDialog.vue) | 6 | — |
| `POST /api/v1/customer-management/{org_id}/close` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 1 | — |
| `POST /api/v1/customer-management/{org_id}/follow` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 1 | — |
| `POST /api/v1/customer-management/{org_id}/members` | [CustomerEditor](../../apps/portal_web/src/views/ops/CustomerEditor.vue) | 1 | — |
| `PUT /api/v1/customer-management/{org_id}/members/{member_id}` | [CustomerEditor](../../apps/portal_web/src/views/ops/CustomerEditor.vue) | 1 | — |
| `POST /api/v1/customer-management/{org_id}/members/{member_id}/disable` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 1 | — |
| `POST /api/v1/customer-management/{org_id}/teams` | [CustomerEditor](../../apps/portal_web/src/views/ops/CustomerEditor.vue) | 1 | — |
| `GET /api/v1/customer-management/{org_id}/teams/{team_id}/observations.csv` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 1 | — |
| `POST /api/v1/customer-management/{org_id}/teams/{team_id}/remove` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 1 | — |
| `GET /api/v1/customer-management/{org_id}/usage` | [CustomerUsageReport](../../apps/portal_web/src/views/ops/CustomerUsageReport.vue) | 6 | — |
| `GET /api/v1/customer-management/{org_id}/usage.csv` | [CustomerUsageReport](../../apps/portal_web/src/views/ops/CustomerUsageReport.vue) | 1 | — |
| `GET /api/v1/customer-orgs` | [PartnerPanel](../../apps/portal_web/src/views/PartnerPanel.vue)、[CustomerOrgsPage](../../apps/portal_web/src/views/ops/CustomerOrgsPage.vue)、[PriceWindowFields](../../apps/portal_web/src/views/ops/PriceWindowFields.vue)、[ScreeningPanel](../../apps/portal_web/src/views/ops/ScreeningPanel.vue)、[PointWalletPanel](../../apps/portal_web/src/views/ops/PointWalletPanel.vue) | 42 | -1 × 1 |
| `POST /api/v1/customer-orgs` | [WorkspaceLayout](../../apps/portal_web/src/WorkspaceLayout.vue) | 2 | — |
| `GET /api/v1/customer-orgs/{org_id}` | [org](../../apps/portal_web/src/composables/org.ts)、[CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 173 | -1 × 1 |
| `GET /api/v1/customer-orgs/{org_id}/balance` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[OverviewPage](../../apps/portal_web/src/views/customer/OverviewPage.vue) | 39 | — |
| `POST /api/v1/customer-orgs/{org_id}/bank-transfers` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 1 | — |
| `GET /api/v1/customer-orgs/{org_id}/billing-digest` | [BillingDigest](../../apps/portal_web/src/views/customer/BillingDigest.vue) | 42 | -1 × 2 |
| `PUT /api/v1/customer-orgs/{org_id}/billing-digest` | [BillingDigest](../../apps/portal_web/src/views/customer/BillingDigest.vue) | 1 | — |
| `POST /api/v1/customer-orgs/{org_id}/billing-digest/exports` | [BillingDigest](../../apps/portal_web/src/views/customer/BillingDigest.vue) | 1 | — |
| `GET /api/v1/customer-orgs/{org_id}/billing-digest/exports/{job_id}` | [BillingDigest](../../apps/portal_web/src/views/customer/BillingDigest.vue) | 1 | — |
| `PUT /api/v1/customer-orgs/{org_id}/contact-phone` | [ContactPhoneCard](../../apps/portal_web/src/views/customer/ContactPhoneCard.vue) | 2 | 422 × 2 |
| `POST /api/v1/customer-orgs/{org_id}/contact-phone/code` | [ContactPhoneCard](../../apps/portal_web/src/views/customer/ContactPhoneCard.vue) | 2 | 422 × 1 |
| `POST /api/v1/customer-orgs/{org_id}/credit-requests` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 1 | — |
| `GET /api/v1/customer-orgs/{org_id}/email-messages` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 1 | — |
| `POST /api/v1/customer-orgs/{org_id}/freeze` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 3 | — |
| `POST /api/v1/customer-orgs/{org_id}/invoices` | [CommercePanel](../../apps/portal_web/src/views/CommercePanel.vue) | 3 | — |
| `POST /api/v1/customer-orgs/{org_id}/invoices/{invoice_id}` | [CommercePanel](../../apps/portal_web/src/views/CommercePanel.vue) | 7 | — |
| `GET /api/v1/customer-orgs/{org_id}/kyc` | [KycPage](../../apps/portal_web/src/views/customer/KycPage.vue) | 7 | — |
| `POST /api/v1/customer-orgs/{org_id}/kyc` | [KycPage](../../apps/portal_web/src/views/customer/KycPage.vue) | 3 | 422 × 1 |
| `GET /api/v1/customer-orgs/{org_id}/ledger` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 8 | — |
| `POST /api/v1/customer-orgs/{org_id}/ledger-adjustments` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 1 | — |
| `GET /api/v1/customer-orgs/{org_id}/marketplace` | [ModelScope](../../apps/portal_web/src/views/ModelScope.vue)、[MarketplacePage](../../apps/portal_web/src/views/MarketplacePage.vue)、[OverviewPage](../../apps/portal_web/src/views/customer/OverviewPage.vue) | 56 | -1 × 1 |
| `GET /api/v1/customer-orgs/{org_id}/member-metrics` | [MembersPage](../../apps/portal_web/src/views/customer/MembersPage.vue) | 7 | — |
| `GET /api/v1/customer-orgs/{org_id}/members` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[MembersPage](../../apps/portal_web/src/views/customer/MembersPage.vue) | 11 | — |
| `POST /api/v1/customer-orgs/{org_id}/members` | [MembersPage](../../apps/portal_web/src/views/customer/MembersPage.vue) | 2 | 409 × 1 |
| `POST /api/v1/customer-orgs/{org_id}/members/{member_id}/disable` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[MembersPage](../../apps/portal_web/src/views/customer/MembersPage.vue) | 3 | 503 × 1 |
| `GET /api/v1/customer-orgs/{org_id}/moderation-events` | [UsagePage](../../apps/portal_web/src/views/customer/UsagePage.vue) | 6 | — |
| `POST /api/v1/customer-orgs/{org_id}/moderation-events/{event_id}/appeal` | [UsagePage](../../apps/portal_web/src/views/customer/UsagePage.vue) | 2 | — |
| `GET /api/v1/customer-orgs/{org_id}/notification-settings` | [AlertSettingsCard](../../apps/portal_web/src/views/customer/AlertSettingsCard.vue) | 7 | — |
| `PUT /api/v1/customer-orgs/{org_id}/notification-settings` | [AlertSettingsCard](../../apps/portal_web/src/views/customer/AlertSettingsCard.vue) | 4 | — |
| `GET /api/v1/customer-orgs/{org_id}/notifications` | [notifications](../../apps/portal_web/src/composables/notifications.ts) | 101 | -1 × 1 |
| `POST /api/v1/customer-orgs/{org_id}/notifications/read` | [notifications](../../apps/portal_web/src/composables/notifications.ts) | 3 | — |
| `POST /api/v1/customer-orgs/{org_id}/open` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 3 | — |
| `GET /api/v1/customer-orgs/{org_id}/payment-limits` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 63 | — |
| `GET /api/v1/customer-orgs/{org_id}/payment-orders` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 64 | — |
| `POST /api/v1/customer-orgs/{org_id}/payment-orders` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 7 | — |
| `GET /api/v1/customer-orgs/{org_id}/plan-subscriptions` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 64 | — |
| `POST /api/v1/customer-orgs/{org_id}/plan-subscriptions` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 2 | -1 × 1、402 × 1 |
| `POST /api/v1/customer-orgs/{org_id}/point-subscriptions` | [PointOffers](../../apps/portal_web/src/views/PointOffers.vue) | 13 | — |
| `GET /api/v1/customer-orgs/{org_id}/point-wallet` | [PointWalletPanel](../../apps/portal_web/src/views/ops/PointWalletPanel.vue) | 70 | -1 × 2 |
| `POST /api/v1/customer-orgs/{org_id}/point-wallet/orders` | [PointWalletPanel](../../apps/portal_web/src/views/ops/PointWalletPanel.vue) | 9 | — |
| `PUT /api/v1/customer-orgs/{org_id}/point-wallet/policy` | [PointWalletPanel](../../apps/portal_web/src/views/ops/PointWalletPanel.vue) | 1 | — |
| `POST /api/v1/customer-orgs/{org_id}/point-wallet/reconcile` | [PointWalletPanel](../../apps/portal_web/src/views/ops/PointWalletPanel.vue) | 2 | — |
| `GET /api/v1/customer-orgs/{org_id}/point-wallet/refill` | [PointRefill](../../apps/portal_web/src/views/customer/PointRefill.vue) | 58 | — |
| `PUT /api/v1/customer-orgs/{org_id}/point-wallet/refill` | [PointRefill](../../apps/portal_web/src/views/customer/PointRefill.vue) | 6 | — |
| `PUT /api/v1/customer-orgs/{org_id}/price-tier` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 1 | — |
| `POST /api/v1/customer-orgs/{org_id}/redemptions` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 1 | 404 × 1 |
| `GET /api/v1/customer-orgs/{org_id}/refund-orders` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[RefundCard](../../apps/portal_web/src/views/customer/RefundCard.vue) | 44 | -1 × 1 |
| `POST /api/v1/customer-orgs/{org_id}/refund-requests` | [RefundCard](../../apps/portal_web/src/views/customer/RefundCard.vue) | 5 | 402 × 1 |
| `GET /api/v1/customer-orgs/{org_id}/risk-alerts` | [RiskAlerts](../../apps/portal_web/src/views/customer/RiskAlerts.vue) | 15 | — |
| `PUT /api/v1/customer-orgs/{org_id}/risk-alerts` | [RiskAlerts](../../apps/portal_web/src/views/customer/RiskAlerts.vue) | 1 | — |
| `POST /api/v1/customer-orgs/{org_id}/risk-alerts/drill` | [RiskAlerts](../../apps/portal_web/src/views/customer/RiskAlerts.vue) | 1 | — |
| `POST /api/v1/customer-orgs/{org_id}/risk-alerts/scan` | [RiskAlerts](../../apps/portal_web/src/views/customer/RiskAlerts.vue) | 1 | — |
| `POST /api/v1/customer-orgs/{org_id}/sampling` | [CustomerManagementPage](../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | 1 | — |
| `GET /api/v1/customer-orgs/{org_id}/sms-messages` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 1 | — |
| `GET /api/v1/customer-orgs/{org_id}/statements` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 8 | — |
| `GET /api/v1/customer-orgs/{org_id}/statements/current/export` | 待核对 | 1 | — |
| `POST /api/v1/customer-orgs/{org_id}/tickets` | [CommercePanel](../../apps/portal_web/src/views/CommercePanel.vue) | 2 | — |
| `POST /api/v1/customer-orgs/{org_id}/tickets/{ticket_id}` | [CommercePanel](../../apps/portal_web/src/views/CommercePanel.vue)、[TicketImpact](../../apps/portal_web/src/views/ops/TicketImpact.vue) | 9 | — |
| `GET /api/v1/customer-orgs/{org_id}/tickets/{ticket_id}/impact` | [TicketImpact](../../apps/portal_web/src/views/ops/TicketImpact.vue) | 3 | — |
| `GET /api/v1/customer-orgs/{org_id}/tokens` | [useCommands](../../apps/portal_web/src/useCommands.ts)、[CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[ScreeningPanel](../../apps/portal_web/src/views/ops/ScreeningPanel.vue)、[DeveloperGuide](../../apps/portal_web/src/views/customer/DeveloperGuide.vue)、[UsagePage](../../apps/portal_web/src/views/customer/UsagePage.vue)、[TokensPage](../../apps/portal_web/src/views/customer/TokensPage.vue) | 108 | -1 × 2 |
| `POST /api/v1/customer-orgs/{org_id}/tokens` | [TokensPage](../../apps/portal_web/src/views/customer/TokensPage.vue)、[TrialKey](../../apps/portal_web/src/views/customer/TrialKey.vue) | 17 | 422 × 1 |
| `GET /api/v1/customer-orgs/{org_id}/tokens/{token_id}/activity` | [UsagePage](../../apps/portal_web/src/views/customer/UsagePage.vue) | 1 | — |
| `PUT /api/v1/customer-orgs/{org_id}/tokens/{token_id}/limits` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[TokensPage](../../apps/portal_web/src/views/customer/TokensPage.vue) | 4 | — |
| `POST /api/v1/customer-orgs/{org_id}/unfreeze-requests` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue) | 1 | — |
| `GET /api/v1/customer-orgs/{org_id}/usage-records` | [OverviewPage](../../apps/portal_web/src/views/customer/OverviewPage.vue)、[UsagePage](../../apps/portal_web/src/views/customer/UsagePage.vue) | 47 | -1 × 2 |
| `GET /api/v1/daily-closing` | [DailyClosing](../../apps/portal_web/src/views/ops/DailyClosing.vue) | 2 | — |
| `GET /api/v1/daily-closing.csv` | [DailyClosing](../../apps/portal_web/src/views/ops/DailyClosing.vue) | 1 | — |
| `GET /api/v1/departments` | [DepartmentsPage](../../apps/portal_web/src/views/control/DepartmentsPage.vue)、[EmployeesPage](../../apps/portal_web/src/views/control/EmployeesPage.vue)、[ContentAccessPage](../../apps/portal_web/src/views/control/ContentAccessPage.vue) | 41 | — |
| `POST /api/v1/departments` | [DepartmentsPage](../../apps/portal_web/src/views/control/DepartmentsPage.vue) | 9 | — |
| `PATCH /api/v1/departments/{department_id}` | [DepartmentsPage](../../apps/portal_web/src/views/control/DepartmentsPage.vue)、[DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 7 | — |
| `POST /api/v1/departments/{department_id}/budget-requests` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 2 | — |
| `POST /api/v1/departments/{department_id}/content-retention-requests` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 3 | — |
| `GET /api/v1/departments/{department_id}/employees` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 33 | — |
| `POST /api/v1/departments/{department_id}/employees` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 5 | — |
| `PUT /api/v1/departments/{department_id}/experiment-access` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 2 | — |
| `GET /api/v1/departments/{department_id}/projects` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 35 | — |
| `POST /api/v1/departments/{department_id}/projects` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 3 | — |
| `GET /api/v1/departments/{department_id}/role-bindings` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 7 | — |
| `POST /api/v1/departments/{department_id}/role-bindings` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 3 | — |
| `DELETE /api/v1/departments/{department_id}/role-bindings/{binding_id}` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 1 | — |
| `GET /api/v1/departments/{department_id}/tokens` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 18 | — |
| `POST /api/v1/departments/{department_id}/tokens` | [DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue) | 5 | — |
| `GET /api/v1/departments/{uid}/issue-policy` | [IssuePolicy](../../apps/portal_web/src/views/control/IssuePolicy.vue) | 1 | — |
| `PUT /api/v1/departments/{uid}/issue-policy` | [IssuePolicy](../../apps/portal_web/src/views/control/IssuePolicy.vue) | 1 | — |
| `POST /api/v1/departments/{uid}/issue-policy/simulate` | [IssuePolicy](../../apps/portal_web/src/views/control/IssuePolicy.vue) | 2 | — |
| `GET /api/v1/downstream` | [DownstreamPage](../../apps/portal_web/src/views/ops/DownstreamPage.vue) | 27 | — |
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
| `GET /api/v1/employees` | [EmployeesPage](../../apps/portal_web/src/views/control/EmployeesPage.vue) | 27 | — |
| `GET /api/v1/employees/directory/record` | [DirectorySync](../../apps/portal_web/src/views/control/DirectorySync.vue) | 2 | — |
| `POST /api/v1/employees/directory/sync` | [DirectorySync](../../apps/portal_web/src/views/control/DirectorySync.vue) | 6 | — |
| `PATCH /api/v1/employees/{employee_id}` | [EmployeesPage](../../apps/portal_web/src/views/control/EmployeesPage.vue) | 1 | — |
| `POST /api/v1/employees/{employee_id}/disable` | [EmployeesPage](../../apps/portal_web/src/views/control/EmployeesPage.vue) | 1 | — |
| `POST /api/v1/employees/{employee_id}/enable` | [EmployeesPage](../../apps/portal_web/src/views/control/EmployeesPage.vue) | 1 | — |
| `GET /api/v1/gateway/endpoints` | [ServiceEndpoints](../../apps/portal_web/src/views/ops/ServiceEndpoints.vue) | 18 | — |
| `POST /api/v1/gateway/endpoints` | [ServiceEndpoints](../../apps/portal_web/src/views/ops/ServiceEndpoints.vue) | 5 | — |
| `POST /api/v1/gateway/endpoints/{key}/decision` | [ServiceEndpoints](../../apps/portal_web/src/views/ops/ServiceEndpoints.vue) | 6 | — |
| `POST /api/v1/gateway/guard-test` | [GatewayPage](../../apps/portal_web/src/views/ops/GatewayPage.vue) | 1 | — |
| `GET /api/v1/gateway/inventory` | [GatewayPage](../../apps/portal_web/src/views/ops/GatewayPage.vue) | 8 | — |
| `GET /api/v1/gateway/keys` | [useCommands](../../apps/portal_web/src/useCommands.ts)、[RoutingPage](../../apps/portal_web/src/views/ops/RoutingPage.vue)、[KeyPoliciesPage](../../apps/portal_web/src/views/ops/KeyPoliciesPage.vue) | 41 | — |
| `POST /api/v1/gateway/keys/service` | [KeyPoliciesPage](../../apps/portal_web/src/views/ops/KeyPoliciesPage.vue) | 1 | — |
| `GET /api/v1/gateway/keys/{uid}` | [KeyPoliciesPage](../../apps/portal_web/src/views/ops/KeyPoliciesPage.vue) | 2 | — |
| `PUT /api/v1/gateway/keys/{uid}` | [KeyPoliciesPage](../../apps/portal_web/src/views/ops/KeyPoliciesPage.vue) | 2 | — |
| `GET /api/v1/gateway/management` | [ManagementApi](../../apps/portal_web/src/views/ops/ManagementApi.vue) | 2 | — |
| `GET /api/v1/gateway/management/openapi` | [ManagementApi](../../apps/portal_web/src/views/ops/ManagementApi.vue) | 1 | — |
| `GET /api/v1/gateway/management/schema` | [ManagementApi](../../apps/portal_web/src/views/ops/ManagementApi.vue) | 1 | — |
| `GET /api/v1/gateway/resources` | [GatewayPage](../../apps/portal_web/src/views/ops/GatewayPage.vue) | 30 | — |
| `PUT /api/v1/gateway/resources` | [GatewayPage](../../apps/portal_web/src/views/ops/GatewayPage.vue) | 11 | — |
| `GET /api/v1/gateway/resources/history/{family}/{name}` | [GatewayPage](../../apps/portal_web/src/views/ops/GatewayPage.vue) | 2 | — |
| `GET /api/v1/governance/months/{month}` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 25 | -1 × 2 |
| `GET /api/v1/governance/months/{month}/allocation.csv` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 2 | — |
| `POST /api/v1/governance/months/{month}/decision` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 3 | — |
| `POST /api/v1/governance/months/{month}/fee-preview` | [FeePreview](../../apps/portal_web/src/views/control/FeePreview.vue) | 3 | — |
| `POST /api/v1/governance/months/{month}/invoice` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 3 | — |
| `POST /api/v1/governance/months/{month}/receipt` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 2 | — |
| `POST /api/v1/governance/months/{month}/tolerance` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `GET /api/v1/governance/retention` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 13 | — |
| `GET /api/v1/governance/retention/evidence.csv` | [RetentionMatrix](../../apps/portal_web/src/views/control/RetentionMatrix.vue) | 3 | — |
| `GET /api/v1/governance/retention/evidence.json` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `POST /api/v1/governance/retention/holds` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `POST /api/v1/governance/retention/holds/{hold_id}/capture` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `POST /api/v1/governance/retention/holds/{hold_id}/release` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `POST /api/v1/governance/retention/inspect` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `GET /api/v1/governance/retention/matrix` | [RetentionMatrix](../../apps/portal_web/src/views/control/RetentionMatrix.vue) | 15 | — |
| `POST /api/v1/governance/retention/matrix` | [RetentionMatrix](../../apps/portal_web/src/views/control/RetentionMatrix.vue) | 4 | — |
| `POST /api/v1/governance/retention/review` | [GovernancePage](../../apps/portal_web/src/views/control/GovernancePage.vue) | 1 | — |
| `POST /api/v1/human-check/{action}` | [verification](../../apps/portal_web/src/verification.ts) | 13 | — |
| `GET /api/v1/insights` | [InsightsPage](../../apps/portal_web/src/views/ops/InsightsPage.vue)、[OverviewPage](../../apps/portal_web/src/views/ops/OverviewPage.vue) | 22 | -1 × 4 |
| `GET /api/v1/insights.csv` | [InsightsPage](../../apps/portal_web/src/views/ops/InsightsPage.vue) | 1 | — |
| `GET /api/v1/insights/traffic` | [TrafficPanel](../../apps/portal_web/src/views/ops/TrafficPanel.vue) | 19 | -1 × 1 |
| `GET /api/v1/insights/traffic.csv` | [TrafficPanel](../../apps/portal_web/src/views/ops/TrafficPanel.vue) | 1 | — |
| `POST /api/v1/insights/traffic/{ref}/incident` | [TrafficPanel](../../apps/portal_web/src/views/ops/TrafficPanel.vue) | 4 | — |
| `GET /api/v1/integrations` | [IntegrationsPage](../../apps/portal_web/src/views/ops/IntegrationsPage.vue) | 9 | — |
| `PUT /api/v1/integrations/channel-health` | [IntegrationsPage](../../apps/portal_web/src/views/ops/IntegrationsPage.vue) | 2 | — |
| `GET /api/v1/integrations/checks` | [IntegrationsPage](../../apps/portal_web/src/views/ops/IntegrationsPage.vue) | 7 | — |
| `GET /api/v1/integrations/probes/evidence/{event_id}` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 1 | — |
| `GET /api/v1/integrations/probes/receipts/current` | [PlanReceipts](../../apps/portal_web/src/views/ops/PlanReceipts.vue) | 27 | -1 × 1 |
| `GET /api/v1/integrations/probes/{channel_id}` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 28 | — |
| `GET /api/v1/integrations/probes/{channel_id}/dataset` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 2 | — |
| `POST /api/v1/integrations/probes/{channel_id}/dispatch` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 1 | — |
| `GET /api/v1/integrations/probes/{channel_id}/items` | [ProbeEditor](../../apps/portal_web/src/views/ops/ProbeEditor.vue) | 8 | — |
| `POST /api/v1/integrations/probes/{channel_id}/items` | [ProbeEditor](../../apps/portal_web/src/views/ops/ProbeEditor.vue) | 2 | — |
| `POST /api/v1/integrations/probes/{channel_id}/items/{edit_id}/review` | [ProbeEditor](../../apps/portal_web/src/views/ops/ProbeEditor.vue) | 2 | — |
| `POST /api/v1/integrations/probes/{channel_id}/profiles` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 3 | — |
| `POST /api/v1/integrations/probes/{channel_id}/reviews` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 2 | — |
| `POST /api/v1/integrations/probes/{channel_id}/runs` | [ProbeVerification](../../apps/portal_web/src/views/ops/ProbeVerification.vue) | 6 | — |
| `GET /api/v1/kyc-submissions` | [KycPage](../../apps/portal_web/src/views/ops/KycPage.vue) | 11 | — |
| `POST /api/v1/kyc-submissions/{submission_id}/decision` | [KycPage](../../apps/portal_web/src/views/ops/KycPage.vue) | 2 | — |
| `POST /api/v1/kyc-submissions/{submission_id}/reveal` | [KycPage](../../apps/portal_web/src/views/ops/KycPage.vue) | 1 | — |
| `POST /api/v1/lens/cases` | [LensLabPanel](../../apps/portal_web/src/views/ops/LensLabPanel.vue) | 1 | — |
| `POST /api/v1/lens/evaluations` | [LensLabPanel](../../apps/portal_web/src/views/ops/LensLabPanel.vue) | 1 | — |
| `GET /api/v1/lens/gates/{sha}` | [LensLabPanel](../../apps/portal_web/src/views/ops/LensLabPanel.vue) | 1 | — |
| `GET /api/v1/lens/intelligence` | [IntelligencePage](../../apps/portal_web/src/views/ops/IntelligencePage.vue) | 13 | — |
| `POST /api/v1/lens/intelligence/decisions` | [IntelligencePage](../../apps/portal_web/src/views/ops/IntelligencePage.vue) | 2 | — |
| `GET /api/v1/lens/intelligence/effects/{approval_id}` | [LensEffect](../../apps/portal_web/src/views/ops/LensEffect.vue) | 3 | — |
| `POST /api/v1/lens/intelligence/effects/{approval_id}` | [LensEffect](../../apps/portal_web/src/views/ops/LensEffect.vue) | 1 | — |
| `GET /api/v1/lens/intelligence/pricing` | [IntelligencePage](../../apps/portal_web/src/views/ops/IntelligencePage.vue) | 2 | -1 × 2 |
| `POST /api/v1/lens/intelligence/pricing` | [LensPricing](../../apps/portal_web/src/views/ops/LensPricing.vue) | 1 | — |
| `POST /api/v1/lens/intelligence/pricing/preview` | [LensPricing](../../apps/portal_web/src/views/ops/LensPricing.vue) | 1 | — |
| `GET /api/v1/lens/intelligence/quality` | [LensQuality](../../apps/portal_web/src/views/ops/LensQuality.vue) | 5 | — |
| `POST /api/v1/lens/intelligence/quality` | [LensQuality](../../apps/portal_web/src/views/ops/LensQuality.vue) | 1 | — |
| `POST /api/v1/lens/intelligence/ratings` | [LensQuality](../../apps/portal_web/src/views/ops/LensQuality.vue) | 1 | — |
| `POST /api/v1/lens/intelligence/ratings/{simulation_id}/submit` | [LensQuality](../../apps/portal_web/src/views/ops/LensQuality.vue) | 1 | — |
| `POST /api/v1/lens/intelligence/rollbacks` | [IntelligencePage](../../apps/portal_web/src/views/ops/IntelligencePage.vue) | 1 | — |
| `GET /api/v1/lens/internal-view` | [LensInsightsPage](../../apps/portal_web/src/views/ops/LensInsightsPage.vue) | 3 | — |
| `GET /api/v1/lens/internal-view/findings` | [LensInsightsPage](../../apps/portal_web/src/views/ops/LensInsightsPage.vue) | 3 | — |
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
| `GET /api/v1/lens/traces` | [LensPage](../../apps/portal_web/src/views/ops/LensPage.vue) | 10 | -1 × 1 |
| `GET /api/v1/lens/traces/{trace_id}` | [LensPage](../../apps/portal_web/src/views/ops/LensPage.vue) | 6 | — |
| `GET /api/v1/lens/traces/{trace_id}/replay` | [LensReplay](../../apps/portal_web/src/views/ops/LensReplay.vue) | 4 | — |
| `POST /api/v1/lens/traces/{trace_id}/replay` | [LensReplay](../../apps/portal_web/src/views/ops/LensReplay.vue) | 1 | — |
| `POST /api/v1/lens/traces/{trace_id}/replay/{approval_id}` | [LensReplay](../../apps/portal_web/src/views/ops/LensReplay.vue) | 1 | — |
| `POST /api/v1/lens/v1/traces` | [LensPage](../../apps/portal_web/src/views/ops/LensPage.vue) | 2 | — |
| `GET /api/v1/marketplace` | [ModelScope](../../apps/portal_web/src/views/ModelScope.vue)、[MarketplacePage](../../apps/portal_web/src/views/MarketplacePage.vue)、[DownstreamBudget](../../apps/portal_web/src/views/ops/DownstreamBudget.vue) | 11 | -1 × 4 |
| `GET /api/v1/me` | [org](../../apps/portal_web/src/composables/org.ts)、[perms](../../apps/portal_web/src/staff/perms.ts) | 918 | -1 × 26、401 × 1 |
| `GET /api/v1/me/sessions` | [SessionPanel](../../apps/portal_web/src/views/SessionPanel.vue) | 565 | -1 × 20、401 × 1、403 × 4 |
| `POST /api/v1/me/sessions/{uid}/{action}` | [SessionPanel](../../apps/portal_web/src/views/SessionPanel.vue) | 3 | — |
| `GET /api/v1/model-listings` | [CatalogPage](../../apps/portal_web/src/views/ops/CatalogPage.vue) | 19 | — |
| `PUT /api/v1/model-listings/{model}` | [CatalogPage](../../apps/portal_web/src/views/ops/CatalogPage.vue) | 2 | — |
| `GET /api/v1/model-releases` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 66 | -1 × 2 |
| `POST /api/v1/model-releases/bindings` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 2 | — |
| `PUT /api/v1/model-releases/bindings/{channel_id}/contract` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 1 | — |
| `POST /api/v1/model-releases/bindings/{channel_id}/stage` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 8 | — |
| `POST /api/v1/model-releases/bindings/{channel_id}/trial` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 2 | — |
| `POST /api/v1/model-releases/connections` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 2 | — |
| `PUT /api/v1/model-releases/connections/{connection_id}` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 1 | — |
| `POST /api/v1/model-releases/pools` | [ReleasePanel](../../apps/portal_web/src/views/ops/ReleasePanel.vue) | 2 | — |
| `GET /api/v1/moderation/behavior` | [BehaviorPanel](../../apps/portal_web/src/views/ops/BehaviorPanel.vue) | 11 | — |
| `PUT /api/v1/moderation/behavior` | [BehaviorPanel](../../apps/portal_web/src/views/ops/BehaviorPanel.vue) | 2 | — |
| `GET /api/v1/moderation/events` | [CustomerOrgDetail](../../apps/portal_web/src/views/ops/CustomerOrgDetail.vue)、[ModerationPage](../../apps/portal_web/src/views/ops/ModerationPage.vue) | 13 | — |
| `GET /api/v1/moderation/policy` | [ScreeningPanel](../../apps/portal_web/src/views/ops/ScreeningPanel.vue) | 16 | — |
| `PUT /api/v1/moderation/policy` | [ScreeningPanel](../../apps/portal_web/src/views/ops/ScreeningPanel.vue) | 6 | — |
| `POST /api/v1/moderation/policy/trial` | [ScreeningPanel](../../apps/portal_web/src/views/ops/ScreeningPanel.vue) | 6 | — |
| `GET /api/v1/moderation/settings` | [ModerationPage](../../apps/portal_web/src/views/ops/ModerationPage.vue) | 9 | — |
| `PUT /api/v1/moderation/settings` | [ModerationPage](../../apps/portal_web/src/views/ops/ModerationPage.vue) | 1 | — |
| `GET /api/v1/moderation/terms` | [ModerationPage](../../apps/portal_web/src/views/ops/ModerationPage.vue) | 3 | — |
| `POST /api/v1/moderation/terms` | [ModerationPage](../../apps/portal_web/src/views/ops/ModerationPage.vue) | 1 | — |
| `DELETE /api/v1/moderation/terms/{term_id}` | [ModerationPage](../../apps/portal_web/src/views/ops/ModerationPage.vue) | 1 | — |
| `GET /api/v1/onboarding` | [CompliancePage](../../apps/portal_web/src/views/ops/CompliancePage.vue) | 11 | — |
| `PUT /api/v1/onboarding` | [CompliancePage](../../apps/portal_web/src/views/ops/CompliancePage.vue) | 3 | — |
| `GET /api/v1/operations/duty` | [DutyDesk](../../apps/portal_web/src/views/ops/DutyDesk.vue) | 35 | -1 × 1 |
| `POST /api/v1/operations/duty/drill` | [DutyDesk](../../apps/portal_web/src/views/ops/DutyDesk.vue) | 1 | — |
| `POST /api/v1/operations/duty/receipts/{receipt_id}/confirm` | [DutyDesk](../../apps/portal_web/src/views/ops/DutyDesk.vue) | 1 | — |
| `POST /api/v1/operations/duty/receipts/{receipt_id}/retry` | [DutyDesk](../../apps/portal_web/src/views/ops/DutyDesk.vue) | 1 | — |
| `POST /api/v1/operations/duty/shifts` | [DutyDesk](../../apps/portal_web/src/views/ops/DutyDesk.vue) | 1 | — |
| `POST /api/v1/operations/duty/shifts/{shift_id}/cancel` | [DutyDesk](../../apps/portal_web/src/views/ops/DutyDesk.vue) | 1 | — |
| `GET /api/v1/operations/incidents` | [IncidentDesk](../../apps/portal_web/src/views/ops/IncidentDesk.vue) | 31 | -1 × 1 |
| `POST /api/v1/operations/incidents/{incident_id}` | [IncidentDesk](../../apps/portal_web/src/views/ops/IncidentDesk.vue) | 4 | — |
| `GET /api/v1/operations/ledger-drill` | [RuntimePage](../../apps/portal_web/src/views/ops/RuntimePage.vue) | 29 | -1 × 1 |
| `GET /api/v1/operations/local-lab` | [LocalLab](../../apps/portal_web/src/views/ops/LocalLab.vue) | 38 | -1 × 1 |
| `POST /api/v1/operations/local-lab` | [LocalLab](../../apps/portal_web/src/views/ops/LocalLab.vue) | 17 | — |
| `POST /api/v1/operations/local-lab/export` | [LocalLab](../../apps/portal_web/src/views/ops/LocalLab.vue) | 5 | — |
| `GET /api/v1/operations/offline-lab` | [OfflineLab](../../apps/portal_web/src/views/ops/OfflineLab.vue) | 2 | — |
| `POST /api/v1/operations/offline-lab` | [OfflineLab](../../apps/portal_web/src/views/ops/OfflineLab.vue) | 19 | — |
| `GET /api/v1/operations/scaling` | [RuntimePage](../../apps/portal_web/src/views/ops/RuntimePage.vue) | 28 | — |
| `GET /api/v1/operations/services` | [RuntimePage](../../apps/portal_web/src/views/ops/RuntimePage.vue)、[IntegrationsPage](../../apps/portal_web/src/views/ops/IntegrationsPage.vue) | 34 | -1 × 1 |
| `GET /api/v1/operations/tasks` | [RuntimePage](../../apps/portal_web/src/views/ops/RuntimePage.vue) | 29 | -1 × 1 |
| `GET /api/v1/operations/tasks/{task}/history` | [RuntimePage](../../apps/portal_web/src/views/ops/RuntimePage.vue) | 1 | — |
| `POST /api/v1/operations/tasks/{task}/retry` | [RuntimePage](../../apps/portal_web/src/views/ops/RuntimePage.vue) | 1 | — |
| `GET /api/v1/partners` | [PartnerPanel](../../apps/portal_web/src/views/PartnerPanel.vue) | 27 | — |
| `GET /api/v1/partners/business` | [BusinessBoard](../../apps/portal_web/src/views/ops/BusinessBoard.vue) | 23 | -1 × 2 |
| `POST /api/v1/partners/invites` | [PartnerPanel](../../apps/portal_web/src/views/PartnerPanel.vue) | 2 | — |
| `POST /api/v1/partners/operating-expense` | [BusinessBoard](../../apps/portal_web/src/views/ops/BusinessBoard.vue) | 1 | — |
| `POST /api/v1/partners/{app_id}/review` | [PartnerPanel](../../apps/portal_web/src/views/PartnerPanel.vue) | 5 | — |
| `POST /api/v1/partners/{org_id}/apply` | [PartnerPanel](../../apps/portal_web/src/views/PartnerPanel.vue) | 3 | — |
| `POST /api/v1/partners/{org_id}/invites/{code}` | [PartnerPanel](../../apps/portal_web/src/views/PartnerPanel.vue) | 2 | — |
| `GET /api/v1/payment-orders` | [PaymentsPage](../../apps/portal_web/src/views/ops/PaymentsPage.vue) | 27 | — |
| `POST /api/v1/payment-orders/{order_id}/credit-requests` | [PaymentsPage](../../apps/portal_web/src/views/ops/PaymentsPage.vue) | 1 | — |
| `POST /api/v1/payment-orders/{order_id}/reject` | [PaymentsPage](../../apps/portal_web/src/views/ops/PaymentsPage.vue) | 1 | — |
| `GET /api/v1/payment-orders/{order_id}/voucher` | [PaymentsPage](../../apps/portal_web/src/views/ops/PaymentsPage.vue) | 1 | — |
| `POST /api/v1/payments/sandbox/execute-refunds` | [SandboxReceipts](../../apps/portal_web/src/views/ops/SandboxReceipts.vue) | 2 | — |
| `POST /api/v1/payments/sandbox/orders/{out_trade_no}/delay` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 2 | — |
| `POST /api/v1/payments/sandbox/orders/{out_trade_no}/pay` | [BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 6 | — |
| `POST /api/v1/payments/sandbox/orders/{out_trade_no}/recover` | [SandboxReceipts](../../apps/portal_web/src/views/ops/SandboxReceipts.vue) | 2 | — |
| `GET /api/v1/payments/sandbox/reconciliation` | [SandboxReceipts](../../apps/portal_web/src/views/ops/SandboxReceipts.vue) | 10 | -1 × 1 |
| `GET /api/v1/plans` | [PlansPage](../../apps/portal_web/src/views/ops/PlansPage.vue)、[BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 50 | — |
| `POST /api/v1/plans/publish-requests` | [PlansPage](../../apps/portal_web/src/views/ops/PlansPage.vue) | 5 | — |
| `POST /api/v1/plans/{code}/retire` | [PlansPage](../../apps/portal_web/src/views/ops/PlansPage.vue) | 1 | — |
| `GET /api/v1/point-offers` | [PointOffers](../../apps/portal_web/src/views/PointOffers.vue) | 88 | -1 × 2 |
| `POST /api/v1/point-offers` | [PointOffers](../../apps/portal_web/src/views/PointOffers.vue) | 5 | — |
| `POST /api/v1/point-offers/{offer_id}/retire` | [PointOffers](../../apps/portal_web/src/views/PointOffers.vue) | 1 | — |
| `GET /api/v1/price-books` | [perms](../../apps/portal_web/src/staff/perms.ts) | 34 | — |
| `POST /api/v1/price-books/publish-requests` | [PriceBooksPage](../../apps/portal_web/src/views/ops/PriceBooksPage.vue) | 4 | — |
| `GET /api/v1/price-books/release/state` | [PriceBooksPage](../../apps/portal_web/src/views/ops/PriceBooksPage.vue) | 12 | -1 × 1 |
| `GET /api/v1/price-books/{version}` | [perms](../../apps/portal_web/src/staff/perms.ts)、[PriceBooksPage](../../apps/portal_web/src/views/ops/PriceBooksPage.vue) | 33 | — |
| `GET /api/v1/price-books/{version}/calibration` | [CalibrationCard](../../apps/portal_web/src/views/ops/CalibrationCard.vue) | 12 | -1 × 1 |
| `POST /api/v1/price-books/{version}/calibration` | [CalibrationCard](../../apps/portal_web/src/views/ops/CalibrationCard.vue) | 1 | — |
| `GET /api/v1/price-books/{version}/points-replay` | [PointReplay](../../apps/portal_web/src/views/ops/PointReplay.vue) | 1 | — |
| `POST /api/v1/price-books/{version}/quote` | [PriceBooksPage](../../apps/portal_web/src/views/ops/PriceBooksPage.vue) | 2 | — |
| `GET /api/v1/recovery` | [RecoveryGate](../../apps/portal_web/src/views/RecoveryGate.vue) | 8 | -1 × 1 |
| `POST /api/v1/recovery` | [RecoveryGate](../../apps/portal_web/src/views/RecoveryGate.vue) | 1 | — |
| `POST /api/v1/recovery/{uid}/{action}` | [RecoveryGate](../../apps/portal_web/src/views/RecoveryGate.vue) | 2 | — |
| `GET /api/v1/redeem-batches` | [RedeemPage](../../apps/portal_web/src/views/ops/RedeemPage.vue) | 6 | — |
| `POST /api/v1/redeem-batches/requests` | [RedeemPage](../../apps/portal_web/src/views/ops/RedeemPage.vue) | 1 | — |
| `POST /api/v1/redeem-batches/{batch_id}/export` | [RedeemPage](../../apps/portal_web/src/views/ops/RedeemPage.vue) | 1 | — |
| `GET /api/v1/refund-orders` | [RefundsPage](../../apps/portal_web/src/views/ops/RefundsPage.vue) | 10 | — |
| `POST /api/v1/refund-orders/{refund_id}/approval-requests` | [RefundsPage](../../apps/portal_web/src/views/ops/RefundsPage.vue) | 3 | — |
| `GET /api/v1/refund-orders/{refund_id}/bank-account` | [RefundsPage](../../apps/portal_web/src/views/ops/RefundsPage.vue) | 1 | — |
| `POST /api/v1/refund-orders/{refund_id}/complete` | [RefundsPage](../../apps/portal_web/src/views/ops/RefundsPage.vue) | 1 | — |
| `POST /api/v1/refund-orders/{refund_id}/reject` | [RefundsPage](../../apps/portal_web/src/views/ops/RefundsPage.vue) | 1 | — |
| `GET /api/v1/reports/budget-checks` | [BudgetChecks](../../apps/portal_web/src/views/control/BudgetChecks.vue) | 21 | — |
| `POST /api/v1/reports/budget-checks/{check_id}/verify` | [BudgetChecks](../../apps/portal_web/src/views/control/BudgetChecks.vue) | 1 | — |
| `GET /api/v1/reports/cost-inbox/{department_id}/{cadence}` | [ShowbackPanel](../../apps/portal_web/src/views/control/ShowbackPanel.vue) | 10 | — |
| `PUT /api/v1/reports/cost-inbox/{department_id}/{cadence}` | [ShowbackPanel](../../apps/portal_web/src/views/control/ShowbackPanel.vue) | 6 | — |
| `GET /api/v1/reports/department-costs` | [CostReportPage](../../apps/portal_web/src/views/control/CostReportPage.vue) | 28 | -1 × 2 |
| `GET /api/v1/reports/department-costs.csv` | [CostReportPage](../../apps/portal_web/src/views/control/CostReportPage.vue) | 3 | — |
| `GET /api/v1/reports/departments` | [CostReportPage](../../apps/portal_web/src/views/control/CostReportPage.vue) | 5 | — |
| `GET /api/v1/reports/showback` | [ShowbackPanel](../../apps/portal_web/src/views/control/ShowbackPanel.vue) | 9 | — |
| `GET /api/v1/routing` | [RoutingPage](../../apps/portal_web/src/views/ops/RoutingPage.vue)、[ProtocolPanel](../../apps/portal_web/src/views/ops/ProtocolPanel.vue) | 33 | — |
| `PUT /api/v1/routing` | [RoutingPage](../../apps/portal_web/src/views/ops/RoutingPage.vue) | 10 | — |
| `GET /api/v1/routing/governance` | [HierarchyLimits](../../apps/portal_web/src/views/ops/HierarchyLimits.vue) | 38 | -1 × 1 |
| `PUT /api/v1/routing/internal` | [api](../../apps/portal_web/src/views/ops/personal/api.ts) | 0 + 实机通过 | — |
| `POST /api/v1/routing/preflight` | [ProtocolPanel](../../apps/portal_web/src/views/ops/ProtocolPanel.vue) | 4 | — |
| `POST /api/v1/routing/reject` | [RoutingPage](../../apps/portal_web/src/views/ops/RoutingPage.vue) | 3 | — |
| `POST /api/v1/routing/simulate` | [RoutingPage](../../apps/portal_web/src/views/ops/RoutingPage.vue) | 14 | — |
| `POST /api/v1/routing/submit` | [RoutingPage](../../apps/portal_web/src/views/ops/RoutingPage.vue) | 12 | — |
| `POST /api/v1/sms-blacklist` | [SmsPage](../../apps/portal_web/src/views/ops/SmsPage.vue) | 1 | — |
| `POST /api/v1/sms-blacklist/remove` | [SmsPage](../../apps/portal_web/src/views/ops/SmsPage.vue) | 1 | — |
| `GET /api/v1/sms-messages` | [SmsPage](../../apps/portal_web/src/views/ops/SmsPage.vue) | 7 | -1 × 1 |
| `GET /api/v1/staff/accounts` | [AccountsPage](../../apps/portal_web/src/views/system/AccountsPage.vue)、[RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 31 | — |
| `POST /api/v1/staff/accounts/{account_id}/disable` | [AccountsPage](../../apps/portal_web/src/views/system/AccountsPage.vue) | 1 | — |
| `POST /api/v1/staff/accounts/{account_id}/enable` | [AccountsPage](../../apps/portal_web/src/views/system/AccountsPage.vue) | 1 | — |
| `GET /api/v1/staff/builtin-roles` | [RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 4 | — |
| `GET /api/v1/staff/roles` | [AccountsPage](../../apps/portal_web/src/views/system/AccountsPage.vue)、[RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 16 | — |
| `POST /api/v1/staff/roles` | [RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 1 | — |
| `DELETE /api/v1/staff/roles/{role_id}` | [RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 1 | — |
| `PATCH /api/v1/staff/roles/{role_id}` | [RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 1 | — |
| `POST /api/v1/staff/roles/{role_id}/members` | [AccountsPage](../../apps/portal_web/src/views/system/AccountsPage.vue)、[RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 2 | — |
| `POST /api/v1/staff/roles/{role_id}/members/remove` | [AccountsPage](../../apps/portal_web/src/views/system/AccountsPage.vue)、[RolesPage](../../apps/portal_web/src/views/system/RolesPage.vue) | 1 | — |
| `GET /api/v1/statements` | [StatementsPage](../../apps/portal_web/src/views/ops/StatementsPage.vue) | 6 | — |
| `GET /api/v1/statements/{statement_id}/export` | [StatementsPage](../../apps/portal_web/src/views/ops/StatementsPage.vue)、[BillingPage](../../apps/portal_web/src/views/customer/BillingPage.vue) | 3 | — |
| `POST /api/v1/statements/{statement_id}/settle-requests` | [StatementsPage](../../apps/portal_web/src/views/ops/StatementsPage.vue) | 1 | — |
| `POST /api/v1/statements/{statement_id}/waiver-requests` | [StatementsPage](../../apps/portal_web/src/views/ops/StatementsPage.vue) | 1 | — |
| `GET /api/v1/status` | [ServiceStatus](../../apps/portal_web/src/views/ServiceStatus.vue) | 29 | -1 × 1 |
| `POST /api/v1/status` | [ServiceStatus](../../apps/portal_web/src/views/ServiceStatus.vue) | 1 | — |
| `GET /api/v1/status/feed.xml` | [ServiceStatus](../../apps/portal_web/src/views/ServiceStatus.vue) | 1 | — |
| `GET /api/v1/status/verification` | [ServiceStatus](../../apps/portal_web/src/views/ServiceStatus.vue) | 1 | — |
| `GET /api/v1/supplier-endpoints` | [ChannelsPage](../../apps/portal_web/src/views/ops/ChannelsPage.vue) | 22 | -1 × 1 |
| `PUT /api/v1/tokens/{token_id}/allowed-cidrs` | [TokenCidrsAction](../../apps/portal_web/src/views/TokenCidrsAction.vue) | 4 | 422 × 1 |
| `GET /api/v1/tokens/{token_id}/impact` | [KeyImpact](../../apps/portal_web/src/views/KeyImpact.vue) | 7 | — |
| `POST /api/v1/tokens/{token_id}/revoke` | [KeyImpact](../../apps/portal_web/src/views/KeyImpact.vue)、[KeyPoliciesPage](../../apps/portal_web/src/views/ops/KeyPoliciesPage.vue)、[DepartmentDetail](../../apps/portal_web/src/views/control/DepartmentDetail.vue)、[TokensPage](../../apps/portal_web/src/views/customer/TokensPage.vue) | 14 | — |
| `POST /api/v1/tokens/{token_id}/rotate` | [KeyImpact](../../apps/portal_web/src/views/KeyImpact.vue) | 2 | — |
| `GET /api/v1/web-config` | [auth](../../apps/portal_web/src/auth.ts) | 595 | — |
| `GET /healthz` | [RuntimePage](../../apps/portal_web/src/views/ops/RuntimePage.vue) | 29 | — |

## 页面点击

按点击当时的主页面分组，含对话框。仅列出可与测试源码对应的固定名称，正则、动态名称、图标、选项及表格行操作可能只计次数。

| 页面 | 点击次数 | 部分固定名称 |
| --- | ---: | --- |
| /about/licenses | 9 | — |
| /admin | 2 | 员工登录、开源许可 |
| /admin/approvals | 229 | 员工登录、批准、提交、撤回、更新审批流程、管理工作台目录、详情、驳回 |
| /admin/catalog | 71 | 下架商品、保存、保存草稿、刷新分摊、刷新目录、员工登录、填写资料、复核发布、提交、提交复核、撤回申请、查看复核、检查配置、添加试算成员、清除输入、编辑资料、计算分摊、返回目录、退回修改、配置上架 |
| /admin/channels | 180 | 人工恢复、使用自托管地址、保存、停用、健康、全量发布、分配并绑定渠道、创建、刷新采集记录、刷新预案、取消、受控试跑、启用、启用准入门禁、员工登录、回读网关、回退至 stable、处理工单、复制命令、复核放行、小流量发布、归档、录入本地样本、执行巡检、投放测试组、按上方总量建池、提交、提交调价建议、收起预案、新建渠道、模型发布、清除输入、渠道预案、登记连接、确认修正契约、立即同步余量、管理工作台目录、编辑、设置密钥、设置调速、设置预案、调用示例、路由设置、轮换共享密钥、重新下发 |
| /admin/compliance | 16 | 关闭开户、员工登录、开放开户、提交、撤销、更新签核、签核 |
| /admin/content-access | 7 | 提交、查看内容、申请调阅 |
| /admin/cost-report | 75 | 取消订阅、员工登录、导出 CSV、更新分析、查看最近送达、订阅本部门报表、返回实时分析 |
| /admin/customer-management | 60 | 上一页、下一页、停用成员、关闭组织、分配预算、删除团队、刷新、刷新记录、员工登录、团队、导出 CSV、导出观测汇总、开户、成员、提交、操作记录、新建团队、新建成员、新建组织、期中重置、查看详情、清空费用筛选、用量与成本、申请正文采样、登记跟进、编辑成员、编辑组织、返回组织列表、隔离与通知、预算版本 |
| /admin/customer-orgs | 59 | 令牌、停用、冻结、员工登录、套餐、开户、成员、提交、支付、月结账单、清除输入、申请授信、申请解冻、申请调账、短信、管理、设置限额、调整价格等级、账本、违规记录、退款、通知邮件 |
| /admin/departments | 184 | IP 白名单、令牌、保存、保存策略、关闭实验渠道、创建、刷新核查列表、双钥轮换、取消、吊销、员工登录、已安全保存、开通实验渠道、提交、撤销、改名 / 调整上级、新建部门、新建项目、无宽限换发、模拟判定、泄露紧急吊销、添加、添加员工、申请关闭内容留存、申请开启内容留存、申请调整预算、申请采样率、监测与应急、立即吊销、立即吊销并换发、签发、签发令牌、签发替换令牌、签发策略、管理工作台、设为部门管理员、退出、部门管理员、重新核对、重新核查、项目 |
| /admin/downstream | 99 | 上一页、下一页、删除、刷新、取消、员工登录、团队、应用接入、成员、接入设置、提交、提额审核、撤销覆盖、新建团队、新建成员、新建模板、新建组织、新建终端用户、旧版终端用户、查询单笔费用、查询用量、添加模型限制、添加预算周期、用量、申请提额、组织、编辑、覆盖预算、通过、预算模板、驳回 |
| /admin/employees | 45 | 上一页、下一页、保存、停用、启用、员工登录、提交、最后一页、清空并转为手工补录、清除输入、确认同步、第一页、编辑 / 调岗、读取目录资料、重新验证登录、预览变更 |
| /admin/gateway | 93 | MCP 服务、上一页、下一页、下载协议文件、修改、停用地址、关闭版本记录、内容护栏、刷新网关、刷新转发统计、协议预检与转发监控、发布到网关、取消、员工登录、工具集、执行试检、批准启用、护栏策略组、提交、提交复核、撤下、撤回申请、收起预检与监控、新建内容护栏、新建护栏策略组、核对 gRPC、版本记录、登记服务地址、确认操作、管理接口、认证透传、试检、载入此版、门户 OpenAPI、预检参数、驳回申请 |
| /admin/governance | 81 | 下载取证底表、冻结保全、刷新、刷新配置、取消、员工登录、固化保全快照、复核分摊、复核留存配置、导出 FOCUS 映射、导出分摊 CSV、导出留存证据、录入供应商账单、批准期限、抽检存储证据、提交、月度分摊、查看治理审计、查看运行中心、核对合规签核、核对成本报表、添加账单行、申请调整期限、留存复核、登记关联冲正、登记容差制度、登记异议、登记过账回执、移除账单行、解除保全、试算平台费、退回期限、重新提交对账、重读计划 |
| /admin/insights | 28 | 上一页、下一页、复制请求号、导出 CSV、导出请求链、提交、收起请求、查看明细、查看请求链、查询、标记解决、清空追踪筛选、登记异常、筛选请求、重新打开工单、重置 |
| /admin/integrations | 15 | 保存规则、修改规则、刷新配置、取消、员工登录、重新核对、重新检测 |
| /admin/intelligence | 34 | 仿真质量分、刷新抽检、刷新观测、员工登录、提交、更新对照、更新记录、标注质量、测算保本倍率、清除筛选、申请回滚、登记效果复核、评分送审、调价送审、采纳送审、驳回建议 |
| /admin/key-policies | 22 | 上一批、下一批、保存策略、吊销服务令牌、员工登录、已安全保存、提交、搜索令牌、添加别名、签发、签发服务令牌、读取策略、重新核对 |
| /admin/kyc | 19 | 员工登录、提交、查看证件号、清除输入、通过、驳回 |
| /admin/lens | 66 | 上一步、上一页、下一步、下一页、保存新版本、信号与调查、关联追踪、创建定时调查、刷新实验室、刷新调查、加密导出、发布版本、取消、员工登录、回滚版本、在线评测、存入数据集、导入追踪、恢复任务、提交、提示词与评测、收起时间线、暂停任务、本地解密、查看步骤、查看证据、查询追踪、标记信号、核对导出审批、核对线上版本、检查 PR 门禁、模型评审、添加样例、清除本地回放、申请导出证据、移除关联、立即调查、自动回放、载入模板、运行评测、追踪与步骤、重置、隐去密钥 |
| /admin/lens-insights | 10 | 上页、下页、刷新洞察、恢复全公司范围 |
| /admin/moderation | 55 | 保存行为规则、减少、删除、发布审核版本、员工登录、增加、提交、添加敏感词、清除输入、自定义敏感词、设置冻结阈值、试验本地规则、试验规则并探测外审、载入历史配置、违规事件、重读审核版本、重读风控 |
| /admin/my/billing | 168 | 下周期降级、下载导出文件、下载本月用量、令牌、余额订阅、保存订阅、兑换、关闭预览、刷新办理进度、刷新合作报表、刷新投递状态、刷新货架、去支付、取消核验、后台导出月账单、导出 Excel、开始试用、打印或存为 PDF、打印账单、接受试用邀请、提交、提交回单、提交申请、新建工单、模拟回调丢失、模拟支付、模拟订阅、申请发票、申请接入应用、申请红冲、申请退款、登录 / 注册、确认并继续、确认结案、立即升级、续订一期、设置自动补点、购买、转正式订阅、退订余额套餐、退订试运行套餐、重发沙箱回调、重新打开 |
| /admin/my/kyc | 11 | 充值与账单、提交、管理工作台目录 |
| /admin/my/members | 18 | 停用、批量停用、提交、添加、登录 / 注册、重试失败成员 |
| /admin/my/models | 9 | 退出 |
| /admin/my/notifications | 31 | 保存、全部标为已读、刷新回执、提交、查看账单和预算、测试接收、登录 / 注册、立即检查、调整分级提醒 |
| /admin/my/overview | 99 | 上一步、下一步 · 策略、下载令牌、下载本页结果、令牌、停止生成、发送工具请求、发送验证码、取消后续调用、复制、复制临时令牌、复制接入代码、复制示例、复制请求编号、复制账号 ID、完成并查看示例、实名认证、开始批量调用、打开 Playground、拦截记录与申诉、收起工具、更换、查看接入示例、查询批次、注册、生成接入代码、登录 / 注册、签发临时令牌、管理令牌、运行测试、验证并保存 |
| /admin/my/tokens | 84 | IP 白名单、保存、充值与账单、取消、吊销、增加模型、复制、登录 / 注册、签发、调用明细、限额 |
| /admin/my/usage | 19 | 加载更多、收起违规记录、查看违规记录、概览、申诉、登录 / 注册 |
| /admin/overview | 23 | 刷新概览、刷新经营数据、员工登录 |
| /admin/payments | 123 | 上架点点套餐、下架点点套餐、分派工单、刷新办理进度、刷新合作报表、刷新货架、取消、员工登录、回单、回复工单、执行已批准沙箱退款、提交、提交解决方案、查单并补账、核准合作、测算故障赔付、生成试用邀请、申请入账、申请试赔付、登记开票、登记红冲、登记运营成本、结束合作、设置单日上限、退回合作、重新对账、重新核查调用、驳回、驳回申请 |
| /admin/plans | 36 | 上新套餐、上架点点套餐、下架、取消、增加额度桶、提交 |
| /admin/price-books | 103 | 三账核对、下载报告、刷新发布状态、刷新点账、单独调整点点汇率、取消、员工登录、增加报价、复制模型定价、导入厂商报价、提交、提交新版本、收起校准、新增条件倍率、查看、核对操作、添加模型定价、添加采购成本、生成差异报告、申请回退、确认记账、设置网关预扣、试算 |
| /admin/redeem | 11 | 导出、提交、申请生成 |
| /admin/refunds | 24 | 提交、提交审批、核对收款信息、登记已转账、驳回 |
| /admin/routing | 107 | 刷新预算执行、取消、员工登录、恢复此版、批准并发布、提交、提交审批、撤回变更、添加令牌标签、添加分组、添加地域网段、添加联动额度、添加试用主体、添加选路规则、添加重试、添加降级、添加限流维度、添加项目预算、添加预算、登记接口、登记渠道评分、确认发布、移除分组、移除匹配标签、移除地域网段、移除接口登记、移除联动额度、移除评分、移除试用主体、移除选路规则、移除重试、移除降级、移除限流维度、移除项目预算、移除预算、编辑策略、运行仿真、重新同步、重新核对、驳回变更 |
| /admin/runtime | 198 | 下载合成记录、下载当月题集、下载本批记录、下载证据、事件抽检、修改题目、停止当前监听、停用实验凭据、创建合成样本、刷新、刷新回执、刷新审题队列、刷新节点与记录、刷新验真记录、升级阈值、双人应急登录、发布状态公告、取消、取消班次、员工登录、复核异常、安排值班、审题通过、导入复测、导入抽检、导入授权基准、尝试执行一次、恢复当前监听、恢复提醒、恢复虚拟节点、手动抽检、执行六项核验、执行复测、批准应急访问、批准本批导出、批准本机验证、推进虚拟轮次、提交、提交采样、提交重试、改绑另一节点、新建隔离批次、查看追踪、核验回执、核验本机链路、模拟拒绝并隔离、模拟标识失效、模拟版本不一致、模拟节点故障、清除报告、演练建档、演练投递、申请导出本批记录、申请应急访问、申请恢复额度、确认下线、确认公开、管理工作台目录、终止申请、补发邮件、认领、设备、调用本机模型、运行历史、退出、退役合成样本、退役本批次、重新试算、重试、重读实验状态、重读演练报告、静默、驳回修改、驳回本批导出 |
| /admin/sms | 17 | 加入黑名单、取消、提交、清除输入、短信、移出黑名单、通知邮件 |
| /admin/statements | 22 | 关闭预览、员工登录、导出、导出日对账、打印或存为 PDF、打印账单、提交、申请宽限、申请核销、设置宽限天数、重新核对 |
| /admin/system/accounts | 31 | 上一页、下一页、保存、停用、分配角色、启用、员工登录、提交、最后一页、清除输入、第一页 |
| /admin/system/audit | 20 | 上一页、下一页、信任当前设备、关闭、刷新复核、员工登录、导出复核结果、撤销信任、权限复核、查询、校验哈希链、设备、详情 |
| /admin/system/roles | 28 | 保存、删除、取消、员工登录、成员、新建角色、查看、添加、移除、编辑 |
| /models | 14 | 全部能力、对话、收起试算、服务状态与模型验真、测试备案号、清空筛选、站点说明、费用试算、进入控制台 |
| 登录或其他 | 218 | 登录 |
