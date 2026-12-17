<script setup lang="ts">
import { RouterLink, RouterView } from 'vue-router'

import { computed } from 'vue'

import { logout, session } from './auth'
import { enabledConsoles } from './consoles'
import { site } from './site'

const staffConsoles = computed(() =>
  enabledConsoles(site.internalControl).filter(c => c.key !== 'customer')
)
const year = new Date().getFullYear()
</script>

<template>
  <SConfigProvider locale="zh-CN">
    <div class="min-h-screen flex flex-col">
      <header class="flex items-center gap-1 border-b px-6 h-14">
        <RouterLink to="/models" class="flex items-center gap-2 mr-4 font-semibold">
          <img v-if="site.brand.logo" :src="site.brand.logo" alt="" class="h-7 w-auto" />
          <span>{{ site.brand.name }}</span>
        </RouterLink>
        <SButton :as="RouterLink" to="/models" variant="ghost" active-class="bg-primary/10">模型广场</SButton>
        <SButton :as="RouterLink" to="/console" variant="ghost" active-class="bg-primary/10">控制台</SButton>
        <template v-if="session.realm === 'staff'">
          <SButton
            v-for="c in staffConsoles"
            :key="c.key"
            :as="RouterLink"
            :to="c.path"
            variant="ghost"
            active-class="bg-primary/10"
          >
            {{ c.title }}
          </SButton>
        </template>
        <div class="flex-1" />
        <template v-if="session.user">
          <span class="text-sm text-muted-foreground">{{ session.user.profile.email ?? session.user.profile.preferred_username }}</span>
          <SButton variant="ghost" @click="logout()">退出</SButton>
        </template>
      </header>
      <main class="flex-1 p-6">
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
        >{{ l.label }}</a>
        <RouterLink to="/about/licenses" class="hover:underline">开源许可</RouterLink>
        <span v-if="site.brand.supportEmail">客服邮箱 {{ site.brand.supportEmail }}</span>
        <span v-if="site.brand.supportPhone">客服电话 {{ site.brand.supportPhone }}</span>
        <a
          v-if="site.brand.icp"
          href="https://beian.miit.gov.cn/"
          target="_blank"
          rel="noopener noreferrer"
          class="hover:underline"
        >{{ site.brand.icp }}</a>
      </footer>
    </div>
  </SConfigProvider>
</template>
