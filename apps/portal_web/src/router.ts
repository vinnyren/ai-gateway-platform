import { createRouter, createWebHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'

import ConsolePage from './views/ConsolePage.vue'
import { enabledConsoles } from './consoles'

// TODO：从品牌配置读取内控模块开关（白牌实例关闭，ADR-0003）
export const consoles = enabledConsoles(true)

const staffConsoles: RouteRecordRaw[] = consoles
  .filter(c => c.key !== 'customer')
  .map(c => ({
    path: `${c.path}/:rest(.*)*`,
    name: c.key,
    component: ConsolePage,
    props: { title: c.title }
  }))

const routes: RouteRecordRaw[] = [
  { path: '/', redirect: '/models' },
  { path: '/models', name: 'marketplace', component: () => import('./views/MarketplacePage.vue') },
  { path: '/auth/callback', name: 'auth-callback', component: () => import('./views/AuthCallback.vue') },
  {
    path: '/console',
    component: () => import('./views/customer/ConsoleLayout.vue'),
    children: [
      { path: '', name: 'customer', component: () => import('./views/customer/OverviewPage.vue') },
      { path: 'models', component: () => import('./views/customer/ModelsPage.vue') },
      { path: 'tokens', component: () => import('./views/customer/TokensPage.vue') },
      { path: 'usage', component: () => import('./views/customer/UsagePage.vue') },
      { path: 'billing', component: () => import('./views/customer/BillingPage.vue') },
      { path: 'members', component: () => import('./views/customer/MembersPage.vue') },
      { path: 'kyc', component: () => import('./views/customer/KycPage.vue') }
    ]
  },
  ...staffConsoles,
  { path: '/:pathMatch(.*)*', redirect: '/models' }
]

export const router = createRouter({ history: createWebHistory(), routes })
