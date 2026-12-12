import { createApp } from 'vue'
import { VueQueryPlugin } from '@tanstack/vue-query'
import { registerLocale } from '@vean/aria/locale'
import zhCN from '@vean/aria/locale/zh-CN'
import '@unocss/reset/tailwind.css'
import 'uno.css'

import App from './App.vue'
import { router } from './router'

registerLocale(zhCN)

createApp(App).use(router).use(VueQueryPlugin).mount('#app')
