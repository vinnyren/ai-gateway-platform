<script setup lang="ts">
defineProps<{ value: unknown; label?: string }>()
</script>

<template>
  <div>
    <div v-if="label" class="mb-1 text-sm text-muted-foreground">{{ label }}</div>
    <pre class="max-h-96 overflow-auto rounded bg-muted p-2 text-xs">{{ value == null ? '—' : JSON.stringify(value, null, 2) }}</pre>
  </div>
</template>
