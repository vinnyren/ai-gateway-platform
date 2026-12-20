<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Icon } from '@iconify/vue'

defineProps<{ title: string }>()
const emit = defineEmits<{ reset: [] }>()
const trigger = ref<HTMLButtonElement>()
const route = useRoute()
const expanded = ref(false)
function close() {
  emit('reset')
  if (expanded.value) {
    expanded.value = false
    trigger.value?.focus()
  }
}
function openSearch() {
  if (trigger.value?.offsetWidth) expanded.value = true
}
defineExpose({ openSearch, close })
watch(() => route.fullPath, close)
const id = computed(() => 'nav-' + route.path.split('/')[1])
</script>

<template>
  <aside class="workspace-side" @keydown.esc="close">
    <button
      ref="trigger"
      class="nav-trigger"
      :aria-expanded="expanded"
      :aria-controls="id"
      @click="expanded ? close() : (expanded = true)"
    >
      <Icon icon="lucide:menu" />{{ title }}目录
      <Icon :icon="expanded ? 'lucide:chevron-up' : 'lucide:chevron-down'" class="ml-auto" />
    </button>
    <nav :id="id" :class="{ expanded }" :aria-label="title">
      <slot />
    </nav>
  </aside>
</template>
