import { createRouter, createWebHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'

import ConsolePage from './views/ConsolePage.vue'
import { enabledConsoles } from './consoles'

// TODO(P1)：从品牌配置读取功能开关
export const consoles = enabledConsoles(true)

const routes: RouteRecordRaw[] = [
  ...consoles.map(c => ({
    path: `${c.path}/:rest(.*)*`,
    name: c.key,
    component: ConsolePage,
    props: { title: c.title }
  })),
  { path: '/:pathMatch(.*)*', redirect: consoles[0].path }
]

export const router = createRouter({ history: createWebHistory(), routes })
