<script setup lang="ts">
import { formatTime } from '../../format'

defineProps<{
  channel:string
  status:string
  attempts:number|null
  retry?:string|null
  http?:number|null
}>()
const states:Record<string,string> = {
  sent:'服务商已受理', delivered:'接收端已确认', pending:'等待投递',
  failed:'投递失败', skipped:'已跳过', expired:'已过期', simulated:'本地模拟接收'
}
</script>

<template>
  <span :class="{ 'text-destructive': status === 'failed' || status === 'expired' }">
    {{ channel }}{{ states[status] ?? status }}
    <template v-if="attempts">（尝试 {{attempts}} 次）</template>
    <template v-if="retry && attempts">，下次重试 {{ formatTime(retry) }}</template>
    <template v-if="http">，HTTP {{ http }}</template>
  </span>
</template>
