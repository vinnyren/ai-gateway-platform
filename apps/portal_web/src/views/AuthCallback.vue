<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { completeLogin } from '../auth'

const router = useRouter()
const failure = ref<string | null>(null)

onMounted(async () => {
  try {
    await router.replace(await completeLogin())
  } catch (error) {
    failure.value = error instanceof Error ? error.message : String(error)
  }
})
</script>

<template>
  <SAlert v-if="failure" color="destructive" title="登录失败" :description="failure" />
  <div v-else class="flex justify-center py-16"><SSpinner /></div>
</template>
