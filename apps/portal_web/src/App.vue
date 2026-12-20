<script setup lang="ts">
import { RouterLink, RouterView } from 'vue-router'

import { Icon } from '@iconify/vue'

import { logout, session } from './auth'
import HumanCheck from './HumanCheck.vue'
import { pendingCheck } from './verification'
import SessionPanel from './views/SessionPanel.vue'
import RecoveryGate from './views/RecoveryGate.vue'
import { site } from './site'

const year = new Date().getFullYear()
</script>

<template>
  <SConfigProvider locale="zh-CN">
    <HumanCheck v-if="pendingCheck" />
    <div class="min-h-screen flex flex-col">
      <header class="app-header">
        <RouterLink to="/models" class="wordmark">
          <img v-if="site.brand.logo" :src="site.brand.logo" alt="" />
          <span>{{ site.brand.name }}</span>
        </RouterLink>
        <div class="site-links">
          <RouterLink to="/models">模型广场</RouterLink>
          <RouterLink to="/admin">管理工作台</RouterLink>
        </div>
        <div class="account">
          <template v-if="session.user">
            <span class="user-id">{{ session.user.profile.email ?? session.user.profile.preferred_username }}</span>
            <SessionPanel v-if="session.realm !== 'recovery'" />
            <button @click="logout()"><Icon icon="lucide:log-out" />退出</button>
          </template>
        </div>
      </header>
      <main class="app-main">
        <RecoveryGate v-if="session.realm === 'recovery' && session.user"><RouterView /></RecoveryGate>
        <RouterView v-else />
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
