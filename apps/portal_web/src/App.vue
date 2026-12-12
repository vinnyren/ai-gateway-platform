<script setup lang="ts">
import { RouterLink, RouterView } from 'vue-router'

import { consoles } from './router'
</script>

<template>
  <SConfigProvider locale="zh-CN">
    <div class="min-h-screen flex flex-col">
      <header class="flex items-center gap-1 border-b px-6 h-14">
        <SButton
          v-for="c in consoles"
          :key="c.key"
          :as="RouterLink"
          :to="c.path"
          variant="ghost"
          active-class="bg-primary/10"
        >
          {{ c.title }}
        </SButton>
      </header>
      <main class="flex-1 p-6">
        <RouterView />
      </main>
    </div>
  </SConfigProvider>
</template>
