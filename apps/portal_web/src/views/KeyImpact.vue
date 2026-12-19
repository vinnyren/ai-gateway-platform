<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap } from '../api/client'
import { formatMicros, formatTime } from '../format'
import ActionDialog from '../staff/ActionDialog.vue'

const props = defineProps<{ token: { id: string; alias: string; status: string } }>()
const emit = defineEmits<{ done: [] }>()
const open = ref(false)
const confirm = ref('')
const params = computed(() => ({ path: { token_id: props.token.id } }))
const impact = useQuery({
  queryKey: ['token-impact', computed(() => props.token.id), computed(() => props.token.status)],
  queryFn: () => unwrap(api.GET('/api/v1/tokens/{token_id}/impact', { params: params.value })),
  enabled: open, gcTime: 0
})
const details = impact.data
const days = computed(() => details.value?.days ?? [])
const peak = computed(() => Math.max(1, ...days.value.map(d => d.calls ?? 0)))
const calls = computed(() => days.value.reduce((s, d) => s + (d.calls ?? 0), 0))
const amount = computed(() => days.value.reduce((s, d) => s + (d.amount_micros ?? 0), 0))
const last = computed(() => days.value.filter(d => d.last_at).at(-1)?.last_at)
async function revoke() {
  await unwrap(api.POST('/api/v1/tokens/{token_id}/revoke', {
    params: { ...params.value, query: { emergency_suffix: confirm.value } }
  }))
  emit('done')
  await impact.refetch()
}
</script>

<template>
  <SButton size="sm" variant="ghost" @click="open = true">监测与应急</SButton>
  <SDrawer v-model:open="open" :title="'监测与应急 · ' + token.alias" side="right" class="w-full sm:max-w-xl" :show-confirm="false">
    <div class="flex flex-col gap-3 overflow-auto text-sm">
      <p class="font-mono text-xs text-muted-foreground">{{ token.id }}</p>
      <SAlert v-if="impact.isError.value" color="destructive" :description="errorText(impact.error.value)" />
      <template v-if="details">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span>{{ details.gateway }}</span>
          <SButton size="sm" variant="outline" :loading="impact.isFetching.value" @click="impact.refetch()">重新核对</SButton>
        </div>
        <SAlert v-for="a in details.alerts" :key="a" color="warning" :description="a" />
        <p>近七天影响面 · {{ details.source }} · 北京时间</p>
        <template v-if="days.length">
          <p class="font-semibold">{{ calls }} 次调用 · {{ formatMicros(amount) }}</p>
          <p v-if="last">最近调用 {{ formatTime(last) }}</p>
          <div v-for="d in days" :key="d.day" class="flex items-center gap-2 text-xs">
            <span>{{ d.day.slice(5) }}</span>
            <div class="h-2 flex-1 overflow-hidden rounded bg-muted">
              <div class="h-full bg-primary" :style="{ width: 100 * (d.calls ?? 0) / peak + '%' }" />
            </div>
            <span>{{ d.calls }} 次 · 失败 {{ d.failed }} · {{ formatMicros(d.amount_micros ?? 0) }}</span>
          </div>
        </template>
        <p class="text-xs text-muted-foreground">在途请求 {{ details.in_flight ?? '暂无单令牌数据' }}。回执来自网关管理端，各节点的缓存状态需单独核验。</p>
        <ActionDialog
          v-if="token.status === 'active' && details.can_manage"
          label="泄露紧急吊销" color="destructive" confirm-text="立即吊销"
          description="旧令牌将永久失效。请核实令牌 ID 后四位再执行。"
          :field="null" :ready="confirm === token.id.slice(-4)" :action="revoke" @open="confirm = ''"
        >
          <label>输入令牌 ID 后四位 {{ token.id.slice(-4) }}<SInput v-model="confirm" :maxlength="4" /></label>
        </ActionDialog>
        <SAlert v-if="token.status === 'revoked'" description="旧令牌已吊销。请签发新令牌并更新应用配置，排查泄露来源后再恢复调用。" />
      </template>
    </div>
  </SDrawer>
</template>
