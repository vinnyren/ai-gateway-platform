<script setup lang="ts">
/** 套餐：上新经审批；下架后不再售卖，已购的到期为止。 */
import { computed, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { parseJsonObject } from '../../staff/json'
import { staffStatus, statusColor } from '../../staff/labels'
import { useStaff } from '../../staff/perms'

type Plan = Schemas['PlanOut']

const queryClient = useQueryClient()
const { can } = useStaff()
const includeRetired = ref(false)
const plans = useQuery({
  queryKey: ['plans', includeRetired],
  queryFn: () => unwrap(api.GET('/api/v1/plans', { params: { query: { include_retired: includeRetired.value } } }))
})

const TEMPLATE = {
  code: 'pro-month',
  name: '专业版月包',
  price_micros: 30_000_000,
  duration_days: 30,
  buckets: [
    { models: ['*'], unit: 'tokens', limit: 1_000_000, window: 'rolling_5h' },
    { models: ['*'], unit: 'requests', limit: 1000, window: 'daily' }
  ]
}
const draft = ref('')
const parsed = computed(() => parseJsonObject(draft.value))
async function requestPublish(reason: string) {
  await unwrap(api.POST('/api/v1/plans/publish-requests', { body: { plan: parsed.value as Record<string, unknown>, reason } }))
}
async function retire(p: Plan, note: string) {
  await unwrap(api.POST('/api/v1/plans/{code}/retire', { params: { path: { code: p.code } }, body: { note } }))
  await queryClient.invalidateQueries({ queryKey: ['plans'] })
}

const UNITS: Record<string, string> = { micros: '金额', tokens: 'token', requests: '次' }
const WINDOWS: Record<string, string> = { rolling_5h: '滚动 5 小时', daily: '每天', weekly_7d: '滚动 7 天', monthly: '每月', lifetime: '有效期内' }
const bucketText = (b: Record<string, unknown>) =>
  `${(b.models as string[]).join(',')}：${WINDOWS[String(b.window)] ?? b.window} ${
    b.unit === 'micros' ? formatMicros(Number(b.limit)) : `${Number(b.limit).toLocaleString('zh-CN')} ${UNITS[String(b.unit)] ?? b.unit}`
  }`

const columns = [
  { accessorKey: 'name', header: '套餐' },
  { accessorKey: 'price_micros', header: '价格' },
  { accessorKey: 'duration_days', header: '时长' },
  { accessorKey: 'buckets', header: '额度' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'code', header: '' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">套餐</h1>
        <p class="text-sm text-muted-foreground">额度窗口：滚动 5 小时、每天、滚动 7 天、每月、有效期内；单位：金额（微元）、token、次。</p>
      </div>
      <ActionDialog
        v-if="can('plan:request')"
        label="上新套餐"
        variant="solid"
        description="以 JSON 描述套餐；提交后需另一位有审批权限的同事批准。"
        :ready="parsed !== null"
        :action="requestPublish"
        @open="draft = JSON.stringify(TEMPLATE, null, 2)"
      >
        <STextarea v-model="draft" class="font-mono" :autosize="{ minRows: 12, maxRows: 24 }" aria-label="套餐 JSON" />
        <span v-if="parsed === null" class="text-xs text-destructive">不是合法的 JSON 对象</span>
      </ActionDialog>
    </div>
    <label class="flex items-center gap-2 text-sm"><SSwitch v-model="includeRetired" />显示已下架</label>
    <SAlert v-if="plans.isError.value" color="destructive" :description="errorText(plans.error.value)" />
    <STable :columns="columns" :data="plans.data.value ?? []" :row-key="(row: Plan) => row.code" :multiple="false">
      <template #name="{ row }">
        <div class="flex flex-col">
          <span>{{ row.name }}</span>
          <span class="font-mono text-xs text-muted-foreground">{{ row.code }} · {{ formatTime(row.created_at) }}</span>
        </div>
      </template>
      <template #price_micros="{ value }">{{ formatMicros(Number(value)) }}</template>
      <template #duration_days="{ value }">{{ value }} 天</template>
      <template #buckets="{ value }">
        <ul class="text-xs">
          <li v-for="(b, i) in value as Record<string, unknown>[]" :key="i">{{ bucketText(b) }}</li>
        </ul>
      </template>
      <template #status="{ value }">
        <STag size="sm" variant="soft" :color="statusColor(String(value))" :content="staffStatus(String(value))" />
      </template>
      <template #code="{ row }">
        <ActionDialog
          v-if="can('plan:retire') && row.status === 'active'"
          label="下架"
          variant="ghost"
          color="destructive"
          field="下架说明"
          description="下架后不再售卖，已购客户的额度保留到期。"
          :action="(n: string) => retire(row, n)"
        />
      </template>
    </STable>
  </section>
</template>
