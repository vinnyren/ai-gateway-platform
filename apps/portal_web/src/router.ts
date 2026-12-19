import { createRouter, createWebHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'

import { loadSite, site } from './site'
import StaffLayout from './staff/StaffLayout.vue'

// 后台页面路径与服务端菜单目录（console_menu.py）一致；菜单显隐与接口权限都以服务端为准（ADR-0022）
const page = (path: string, load: () => Promise<unknown>): RouteRecordRaw => ({
  path,
  component: load as () => Promise<{ default: object }>
})

const approvals = () => import('./views/ops/ApprovalsPage.vue')

const opsPages: RouteRecordRaw[] = [
  page('approvals', approvals),
  page('runtime', () => import('./views/ops/RuntimePage.vue')),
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
  page('channels', () => import('./views/ops/ChannelsPage.vue')),
  page('sms', () => import('./views/ops/SmsPage.vue')),
  page('system/accounts', () => import('./views/system/AccountsPage.vue')),
  page('system/roles', () => import('./views/system/RolesPage.vue')),
  page('system/audit', () => import('./views/system/AuditPage.vue'))
]

const controlPages: RouteRecordRaw[] = [
  page('approvals', approvals),
  page('departments', () => import('./views/control/DepartmentsPage.vue')),
  page('employees', () => import('./views/control/EmployeesPage.vue')),
  page('cost-report', () => import('./views/control/CostReportPage.vue')),
  page('content-access', () => import('./views/control/ContentAccessPage.vue'))
]

const routes: RouteRecordRaw[] = [
  { path: '/', redirect: '/models' },
  { path: '/models', name: 'marketplace', component: () => import('./views/MarketplacePage.vue') },
  { path: '/auth/callback', name: 'auth-callback', component: () => import('./views/AuthCallback.vue') },
  { path: '/about/licenses', name: 'licenses', component: () => import('./views/AboutLicensesPage.vue') },
  {
    path: '/console',
    component: () => import('./views/customer/ConsoleLayout.vue'),
    children: [
      { path: '', name: 'customer', component: () => import('./views/customer/OverviewPage.vue') },
      { path: 'models', component: () => import('./views/customer/ModelsPage.vue') },
      { path: 'tokens', component: () => import('./views/customer/TokensPage.vue') },
      { path: 'usage', component: () => import('./views/customer/UsagePage.vue') },
      { path: 'notifications', component: () => import('./views/customer/NotificationsPage.vue') },
      { path: 'billing', component: () => import('./views/customer/BillingPage.vue') },
      { path: 'members', component: () => import('./views/customer/MembersPage.vue') },
      { path: 'kyc', component: () => import('./views/customer/KycPage.vue') }
    ]
  },
  {
    path: '/ops',
    name: 'operations',
    component: StaffLayout,
    props: { console: 'ops', title: '运营后台' },
    children: opsPages
  },
  {
    path: '/control',
    name: 'internal-control',
    component: StaffLayout,
    props: { console: 'control', title: '内控后台' },
    meta: { internalControl: true },
    children: controlPages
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
