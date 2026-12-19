import { createRouter, createWebHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'

import { loadSite, site } from './site'
import WorkspaceLayout from './WorkspaceLayout.vue'

// 后台页面路径与服务端菜单目录（console_menu.py）一致；菜单显隐与接口权限都以服务端为准（ADR-0022）
const page = (path: string, load: () => Promise<unknown>): RouteRecordRaw => ({
  path,
  component: load as () => Promise<{ default: object }>
})

const adminPages: RouteRecordRaw[] = [
  page('overview', () => import('./views/ops/OverviewPage.vue')),
  page('approvals', () => import('./views/ops/ApprovalsPage.vue')),
  page('insights', () => import('./views/ops/InsightsPage.vue')),
  page('intelligence', () => import('./views/ops/IntelligencePage.vue')),
  page('lens', () => import('./views/ops/LensPage.vue')),
  page('integrations', () => import('./views/ops/IntegrationsPage.vue')),
  page('gateway', () => import('./views/ops/GatewayPage.vue')),
  page('key-policies', () => import('./views/ops/KeyPoliciesPage.vue')),
  page('runtime', () => import('./views/ops/RuntimePage.vue')),
  page('downstream', () => import('./views/ops/DownstreamPage.vue')),
  page('customer-management', () => import('./views/ops/CustomerManagementPage.vue')),
  page('customer-orgs', () => import('./views/ops/CustomerOrgsPage.vue')),
  page('kyc', () => import('./views/ops/KycPage.vue')),
  page('compliance', () => import('./views/ops/CompliancePage.vue')),
  page('price-books', () => import('./views/ops/PriceBooksPage.vue')),
  page('catalog', () => import('./views/ops/CatalogPage.vue')),
  page('plans', () => import('./views/ops/PlansPage.vue')),
  page('payments', () => import('./views/ops/PaymentsPage.vue')),
  page('refunds', () => import('./views/ops/RefundsPage.vue')),
  page('redeem', () => import('./views/ops/RedeemPage.vue')),
  page('statements', () => import('./views/ops/StatementsPage.vue')),
  page('moderation', () => import('./views/ops/ModerationPage.vue')),
  page('routing', () => import('./views/ops/RoutingPage.vue')),
  page('channels', () => import('./views/ops/ChannelsPage.vue')),
  page('sms', () => import('./views/ops/SmsPage.vue')),
  page('system/accounts', () => import('./views/system/AccountsPage.vue')),
  page('system/roles', () => import('./views/system/RolesPage.vue')),
  page('system/audit', () => import('./views/system/AuditPage.vue'))
]

const controlPages: RouteRecordRaw[] = [
  page('governance', () => import('./views/control/GovernancePage.vue')),
  page('departments', () => import('./views/control/DepartmentsPage.vue')),
  page('employees', () => import('./views/control/EmployeesPage.vue')),
  page('cost-report', () => import('./views/control/CostReportPage.vue')),
  page('lens-insights', () => import('./views/ops/LensInsightsPage.vue')),
  page('content-access', () => import('./views/control/ContentAccessPage.vue'))
]

const routes: RouteRecordRaw[] = [
  { path: '/', redirect: '/models' },
  { path: '/status', name: 'status', component: () => import('./views/ServiceStatus.vue') },
  { path: '/models', name: 'marketplace', component: () => import('./views/MarketplacePage.vue') },
  { path: '/auth/callback', name: 'auth-callback', component: () => import('./views/AuthCallback.vue') },
  { path: '/about/licenses', name: 'licenses', component: () => import('./views/AboutLicensesPage.vue') },
  {
    path: '/admin',
    component: WorkspaceLayout,
    children: [
      ...adminPages,
      ...controlPages.map(route => ({ ...route, meta: { internalControl: true } })),
      page('my/overview', () => import('./views/customer/OverviewPage.vue')),
      page('my/models', () => import('./views/customer/ModelsPage.vue')),
      page('my/tokens', () => import('./views/customer/TokensPage.vue')),
      page('my/usage', () => import('./views/customer/UsagePage.vue')),
      page('my/notifications', () => import('./views/customer/NotificationsPage.vue')),
      page('my/billing', () => import('./views/customer/BillingPage.vue')),
      page('my/members', () => import('./views/customer/MembersPage.vue')),
      page('my/kyc', () => import('./views/customer/KycPage.vue'))
    ]
  },
  // 旧书签仅用于重定向，仍须通过当前账户的菜单与后端授权。
  { path: '/ops/:rest(.*)*', redirect: to => to.path.replace(/^\/ops/, '/admin') },
  {
    path: '/control/:rest(.*)*',
    redirect: to => to.path.replace(/^\/control/, '/admin')
  },
  {
    path: '/console/:rest(.*)*',
    redirect: to => to.path.replace(/^\/console\/?$/, '/admin/my/overview').replace(/^\/console\//, '/admin/my/')
  },
  { path: '/:pathMatch(.*)*', redirect: '/models' }
]

export const router = createRouter({ history: createWebHistory(), routes })

// 路由全部注册；内控后台是否可进由运行时开关决定（白牌实例关闭，ADR-0003）
router.beforeEach(async to => {
  if (!to.matched.some(r => r.meta.internalControl)) return true
  await loadSite()
  return site.internalControl ? true : { path: '/models' }
})
