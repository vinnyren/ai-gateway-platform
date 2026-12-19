<script setup lang="ts">
import { RouterLink, RouterView } from 'vue-router'

import { computed } from 'vue'
import { Icon } from '@iconify/vue'

import { logout, session } from './auth'
import { enabledConsoles } from './consoles'
import { site } from './site'

const staffConsoles = computed(() => enabledConsoles(site.internalControl).filter((c) => c.key !== 'customer'))
const year = new Date().getFullYear()
</script>

<template>
  <SConfigProvider locale="zh-CN">
    <div class="min-h-screen flex flex-col">
      <header class="app-header">
        <RouterLink to="/models" class="wordmark">
          <img v-if="site.brand.logo" :src="site.brand.logo" alt="" />
          <span>{{ site.brand.name }}</span>
        </RouterLink>
        <div class="site-links">
          <RouterLink to="/models">模型广场</RouterLink>
          <RouterLink v-if="session.realm !== 'staff'" to="/console">控制台</RouterLink>
          <template v-else>
            <RouterLink v-for="c in staffConsoles" :key="c.key" :to="c.path">{{ c.title }}</RouterLink>
          </template>
        </div>
        <div class="account">
          <template v-if="session.user">
            <span class="user-id">{{ session.user.profile.email ?? session.user.profile.preferred_username }}</span>
            <button @click="logout()"><Icon icon="lucide:log-out" />退出</button>
          </template>
          <RouterLink v-else to="/ops"><Icon icon="lucide:briefcase-business" />员工入口</RouterLink>
        </div>
      </header>
      <main class="app-main">
        <RouterView />
      </main>
      <footer class="border-t px-6 py-4 text-xs text-muted-foreground flex flex-wrap items-center gap-x-4 gap-y-1">
        <span>{{ site.brand.footerText || `© ${year} ${site.brand.name}` }}</span>
        <a
          v-for="l in site.brand.links"
          :key="l.url"
          :href="l.url"
          target="_blank"
          rel="noopener noreferrer"
          class="hover:underline"
          >{{ l.label }}</a
        >
        <RouterLink to="/about/licenses" class="hover:underline">开源许可</RouterLink>
        <span v-if="site.brand.supportEmail">客服邮箱 {{ site.brand.supportEmail }}</span>
        <span v-if="site.brand.supportPhone">客服电话 {{ site.brand.supportPhone }}</span>
        <a
          v-if="site.brand.icp"
          href="https://beian.miit.gov.cn/"
          target="_blank"
          rel="noopener noreferrer"
          class="hover:underline"
          >{{ site.brand.icp }}</a
        >
      </footer>
    </div>
  </SConfigProvider>
</template>
