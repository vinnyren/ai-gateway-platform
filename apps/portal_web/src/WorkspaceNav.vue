<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Icon } from '@iconify/vue'

defineProps<{ title: string }>()
const route = useRoute()
const expanded = ref(false)
watch(
  () => route.path,
  () => {
    expanded.value = false
  }
)
const id = computed(() => 'nav-' + route.path.split('/')[1])
</script>

<template>
  <aside class="workspace-side">
    <button class="nav-trigger" :aria-expanded="expanded" :aria-controls="id" @click="expanded = !expanded">
      <Icon icon="lucide:menu" />{{ title }}目录
      <Icon :icon="expanded ? 'lucide:chevron-up' : 'lucide:chevron-down'" class="ml-auto" />
    </button>
    <nav :id="id" :class="{ expanded }" :aria-label="title" @keydown.esc="expanded = false">
      <slot />
    </nav>
  </aside>
</template>
