<script setup lang="ts">
/** 提醒设置：余额不足提醒阈值（组织管理员可改），以及授信、套餐到期提醒的说明。 */
import { computed, ref, watch } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import { useOrg } from '../../composables/org'
import { formatMicros, parseYuan } from '../../format'

type Mode = 'default' | 'custom' | 'off'

const queryClient = useQueryClient()
const { orgId, isAdmin } = useOrg()
const path = computed(() => ({ path: { org_id: orgId.value as string } }))

const settings = useQuery({
  queryKey: ['notification-settings', orgId],
  queryFn: () =>
    unwrap(api.GET('/api/v1/customer-orgs/{org_id}/notification-settings', { params: path.value })),
  enabled: computed(() => orgId.value !== null)
})

const mode = ref<Mode>('default')
const amount = ref('')
watch(
  () => settings.data.value,
  (value) => {
    if (!value) return
    const own = value.low_balance_threshold_micros
    mode.value = own === null || own === undefined ? 'default' : own === 0 ? 'off' : 'custom'
    amount.value = own ? String(own / 1_000_000) : ''
  },
  { immediate: true }
)

const modes = computed(() => [
  {
    label: `平台默认（${formatMicros(settings.data.value?.default_low_balance_threshold_micros ?? 0)}）`,
    value: 'default'
  },
  { label: '自定义', value: 'custom' },
  { label: '不提醒', value: 'off' }
])

const invalid = computed(() => mode.value === 'custom' && parseYuan(amount.value) === null)

const save = useMutation({
  mutationFn: () => {
    const threshold = mode.value === 'default' ? null : mode.value === 'off' ? 0 : parseYuan(amount.value)
    return unwrap(
      api.PUT('/api/v1/customer-orgs/{org_id}/notification-settings', {
        params: path.value,
        body: { low_balance_threshold_micros: threshold }
      })
    )
  },
  onSuccess: (value) => queryClient.setQueryData(['notification-settings', orgId], value)
})

const summary = computed(() => {
  const value = settings.data.value
  if (!value) return ''
  const credit = `有授信的组织在授信用到额度的 ${Math.round(value.credit_alert_ratio * 100)}% 时提醒`
  const plan = `套餐到期前 ${value.plan_expiry_notice_days} 天提醒`
  if (!value.low_balance_applies) return `${credit}；${plan}。`
  const threshold = value.effective_low_balance_threshold_micros
  const low = threshold ? `可用余额低于 ${formatMicros(threshold)} 时提醒` : '不发余额不足提醒'
  return `${low}；${plan}。`
})
</script>

<template>
  <SCard title="提醒设置" description="余额不足、授信将用尽、套餐将到期时各提醒一次，恢复后再跌破会再次提醒。">
    <div v-if="settings.isPending.value" class="flex justify-center py-4"><SSpinner /></div>
    <SAlert v-else-if="settings.isError.value" color="destructive" :description="errorText(settings.error.value)" />
    <template v-else>
      <p class="text-sm" data-testid="alert-summary">{{ summary }}</p>
      <form
        v-if="isAdmin && settings.data.value?.low_balance_applies"
        class="mt-3 flex flex-wrap items-end gap-2"
        @submit.prevent="save.mutate()"
      >
        <label class="flex flex-col gap-1 text-sm">
          余额不足提醒
          <SSelect v-model="mode" :items="modes" class="w-48" aria-label="余额不足提醒" />
        </label>
        <label v-if="mode === 'custom'" class="flex flex-col gap-1 text-sm">
          阈值（元）
          <SInput v-model="amount" inputmode="decimal" class="w-32" aria-label="提醒阈值" />
        </label>
        <SButton type="submit" :loading="save.isPending.value" :disabled="invalid">保存</SButton>
      </form>
      <SAlert v-if="save.isError.value" class="mt-2" color="destructive" :description="errorText(save.error.value)" />
    </template>
  </SCard>
</template>
