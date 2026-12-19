<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap } from '../api/client'
import { formatMicros, formatTime, statusLabel } from '../format'

const props = defineProps<{ orgId?: string }>()
const open = ref(false)
const month = ref('live')
const filter = ref('')
const review = useQuery({
  queryKey: ['grant-review', month, computed(() => props.orgId)],
  queryFn: () => unwrap(api.GET('/api/v1/access-review', {
    params: { query: { org_id: props.orgId, month: month.value === 'live' ? undefined : month.value } }
  })),
  enabled: open,
  gcTime: 0
})
const periods = computed(() => [
  { label: '当前授权', value: 'live' },
  ...(review.data.value?.snapshots ?? []).map(date => ({ label: date.slice(0, 7), value: date }))
])
const rows = computed(() => (review.data.value?.rows ?? []).filter(row =>
  [row.subject, row.subject_id, row.payer, row.payer_id, row.project, row.alias, row.token_id, ...row.models]
    .join(' ').toLowerCase().includes(filter.value.toLowerCase().trim())
))
function save() {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([JSON.stringify({
    captured_at: review.data.value?.captured_at, rows: rows.value
  }, null, 2)], { type: 'application/json' }))
  link.download = '权限复核-' + month.value + '.json'
  link.click()
  URL.revokeObjectURL(link.href)
}
</script>

<template>
  <SButton variant="outline" @click="open = true">权限复核</SButton>
  <SDrawer v-model:open="open" title="权限复核" side="right" class="w-full sm:max-w-4xl" :show-confirm="false">
    <div class="flex flex-col gap-3 overflow-auto text-sm">
      <p>每月首次对账保存授权快照。下列模型仍受组织及网关策略限制。</p>
      <div class="flex flex-wrap gap-2">
        <SSelect v-model="month" :items="periods" aria-label="快照月份" class="w-32" />
        <SInput v-model="filter" placeholder="搜索持有人、费用归属、项目、模型或令牌" class="w-80" />
        <SButton variant="outline" :loading="review.isFetching.value" @click="review.refetch()">刷新复核</SButton>
        <SButton :disabled="!rows.length" @click="save">导出复核结果</SButton>
      </div>
      <SAlert v-if="review.isError.value" color="destructive" :description="errorText(review.error.value)" />
      <template v-if="review.data.value">
        <p class="text-muted-foreground">{{ formatTime(review.data.value.captured_at) }} · {{ rows.length }} 条授权记录</p>
        <article v-for="r in rows" :key="r.token_id" class="grid gap-2 rounded border p-3 md:grid-cols-2">
          <div>
            <b>{{ r.subject }}</b> · {{ statusLabel(r.subject_status) }}
            <p class="text-muted-foreground">费用归属 {{ r.scope }} · {{ r.payer }} · {{ statusLabel(r.payer_status) }}</p>
            <p v-if="r.project">项目 {{ r.project }}</p>
          </div>
          <div>
            <b>{{ r.alias }}</b> · {{ statusLabel(r.status) }}
            <p class="text-xs text-muted-foreground">{{ r.token_id }}</p>
            <p v-if="r.revoked_at">吊销于 {{ formatTime(r.revoked_at) }}</p>
            <p v-else-if="r.expires_at">有效至 {{ formatTime(r.expires_at) }}</p>
          </div>
          <p class="break-words md:col-span-2">模型范围 {{ r.models.join('、') || '继承所属单位的模型范围' }}</p>
          <p v-if="r.daily_micros || r.monthly_micros || r.total_micros" class="md:col-span-2">
            令牌限额
            <span v-if="r.daily_micros">每日 {{ formatMicros(r.daily_micros) }} </span>
            <span v-if="r.monthly_micros">每月 {{ formatMicros(r.monthly_micros) }} </span>
            <span v-if="r.total_micros">累计 {{ formatMicros(r.total_micros) }}</span>
          </p>
        </article>
      </template>
    </div>
  </SDrawer>
</template>
