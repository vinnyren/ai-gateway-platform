<script setup lang="ts">
defineProps<{ title: string }>()
</script>

<template>
  <section class="py-16 text-center">
    <h1 class="text-2xl font-semibold">{{ title }}</h1>
  </section>
</template>
