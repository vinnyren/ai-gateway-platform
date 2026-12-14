<script setup lang="ts">
import { RouterLink, RouterView } from 'vue-router'

import { logout, session } from './auth'
import { consoles } from './router'
</script>

<template>
  <SConfigProvider locale="zh-CN">
    <div class="min-h-screen flex flex-col">
      <header class="flex items-center gap-1 border-b px-6 h-14">
        <SButton :as="RouterLink" to="/models" variant="ghost" active-class="bg-primary/10">模型广场</SButton>
        <SButton :as="RouterLink" to="/console" variant="ghost" active-class="bg-primary/10">控制台</SButton>
        <template v-if="session.realm === 'staff'">
          <SButton
            v-for="c in consoles.filter(c => c.key !== 'customer')"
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
    </div>
  </SConfigProvider>
</template>
