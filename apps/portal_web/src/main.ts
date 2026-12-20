import './localOwner'
import { createApp } from 'vue'
import { VueQueryPlugin } from '@tanstack/vue-query'
import { addCollection } from '@iconify/vue'
import type { IconifyJSON } from '@iconify/vue'
import { registerLocale } from '@vean/aria/locale'
import zhCN from '@vean/aria/locale/zh-CN'
import '@unocss/reset/tailwind.css'
import 'uno.css'
import './workspace.css'
import './views/ops/downstream.css'

import App from './App.vue'
import icons from './ui/icons.generated.json'
import { router } from './router'
import { restore } from './auth'
import { loadSite } from './site'

registerLocale(zhCN)
// 图标随包发布，不在运行时访问 iconify 公网 API（scripts/icons.mjs）
for (const collection of icons as unknown as IconifyJSON[]) addCollection(collection)

void restore()
void loadSite()
createApp(App).use(router).use(VueQueryPlugin).mount('#app')
