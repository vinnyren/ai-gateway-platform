<script setup lang="ts">
/** 成本分摊报表（方案 P1-8）：按部门、项目、令牌、员工、模型、渠道或日期汇总，可导出 CSV。 */
import ShowbackPanel from './ShowbackPanel.vue'
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import { api, download, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime, formatTokens } from '../../format'
import { useStaff } from '../../staff/perms'

type Dimension = Schemas['Dimension']

const DIMENSIONS: Record<Dimension, string> = {
  department: '部门',
  project: '项目',
  token: '令牌',
  employee: '员工',
  model: '模型',
  channel: '渠道',
  day: '日期'
}

const { can, me } = useStaff()
const globalRead = computed(() => me.data.value?.global_permissions?.includes('cost_report:read') ?? false)
const departments = useQuery({
  queryKey: ['cost-departments'],
  queryFn: () => unwrap(api.GET('/api/v1/reports/departments')),
  enabled: computed(() => can('cost_report:read'))
})
const deptItems = computed(() => [
  ...(globalRead.value ? [{ label: '全公司', value: 'all' }] : []),
  ...(departments.data.value ?? []).map(dept => ({ label: dept.name, value: dept.id }))
])

const now = new Date()
const selectedMonth = useRoute().query.month
const month = ref(typeof selectedMonth === 'string' && /^20\d\d-(0[1-9]|1[0-2])$/.test(selectedMonth) ? selectedMonth : `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`)
const selected = ref('')
const departmentId = computed({
  get: () => deptItems.value.find(item => item.value === selected.value)?.value ?? deptItems.value[0]?.value ?? '',
  set: (value: string) => { selected.value = value }
})
const ready = computed(() => !!departmentId.value && /^20\d\d-(0[1-9]|1[0-2])$/.test(month.value))
const groupBy = ref<Dimension>('department')

const query = computed(() => ({
  month: month.value,
  group_by: groupBy.value,
  department_id: departmentId.value === 'all' ? undefined : departmentId.value
}))
const report = useQuery({
  queryKey: ['cost-report', query],
  queryFn: () => unwrap(api.GET('/api/v1/reports/department-costs', { params: { query: query.value } })),
  enabled: ready
})

const incomplete = computed(() => {
  const total = report.data.value?.total
  return total && (total.cost_missing_calls || total.cost_unknown_calls)
    ? `成本缺报 ${total.cost_missing_calls} 次，成本状态未知 ${total.cost_unknown_calls} 次。金额仅汇总已有记录，请先核实明细。`
    : ''
})

function cost(row: Schemas['CostRowOut']) {
  return !row.cost_micros && (row.cost_missing_calls || row.cost_unknown_calls) ? '待核实' : formatMicros(row.cost_micros)
}

const exportError = ref<string | null>(null)
async function exportCsv() {
  exportError.value = null
  const params = new URLSearchParams({ month: month.value, group_by: groupBy.value })
  if (departmentId.value !== 'all') params.set('department_id', departmentId.value)
  try {
    await download(`/api/v1/reports/department-costs.csv?${params}`, `cost-${month.value}-${groupBy.value}.csv`)
  } catch (e) {
    exportError.value = errorText(e)
  }
}

const columns = computed(() => [
  { accessorKey: 'label', header: DIMENSIONS[groupBy.value] },
  { accessorKey: 'calls', header: '调用' },
  { accessorKey: 'failed_calls', header: '失败' },
  { accessorKey: 'input_tokens', header: '输入 token' },
  { accessorKey: 'output_tokens', header: '输出 token' },
  { accessorKey: 'cost_micros', header: '估算成本' }
])
</script>

<template>
  <section class="flex flex-col gap-4">
    <div>
      <h1 class="text-xl font-semibold">成本报表</h1>
      <p class="text-sm text-muted-foreground">按报表时区自然月统计。部门成本按调用时的渠道价计算，未定价时采用上游回报。不选部门时为全公司（需全局查看权限）。</p>
    </div>
    <div class="flex flex-wrap items-end gap-2">
      <label class="flex flex-col gap-1 text-xs">月份<input v-model="month" type="month" class="h-9 rounded border bg-card px-2 text-sm" /></label>
      <SSelect v-model="departmentId" :items="deptItems" class="w-52" aria-label="部门" />
      <SSelect v-model="groupBy" :items="Object.entries(DIMENSIONS).map(([value, label]) => ({ value, label }))" class="w-28" aria-label="分组" />
      <SButton variant="outline" :disabled="!ready" @click="exportCsv">导出 CSV</SButton>
      <RouterLink v-if="can('governance:read')" class="text-sm text-primary underline" :to="{ path: '/admin/governance', query: { month } }">全公司月度分摊</RouterLink>
    </div>
    <SAlert v-if="departments.isError.value" color="destructive" :description="errorText(departments.error.value)" />
    <SAlert v-else-if="departments.isSuccess.value && !deptItems.length" color="warning" description="当前没有获授权的成本报表部门。" />
    <SAlert v-if="report.isError.value" color="destructive" :description="errorText(report.error.value)" />
    <SAlert v-if="exportError" color="destructive" :description="exportError" />
    <ShowbackPanel v-if="ready" :key="departmentId+month" :month="month" :department-id="query.department_id" />
    <template v-if="report.data.value">
      <SAlert v-if="incomplete" color="warning" :description="incomplete" />
      <div class="grid grid-cols-2 gap-3 md:grid-cols-4">
        <SCard>
          <div class="text-xs text-muted-foreground">估算总成本</div>
          <div class="text-lg font-semibold">{{ cost(report.data.value.total) }}</div>
        </SCard>
        <SCard>
          <div class="text-xs text-muted-foreground">调用次数</div>
          <div class="text-lg font-semibold">{{ report.data.value.total.calls.toLocaleString('zh-CN') }}</div>
        </SCard>
        <SCard>
          <div class="text-xs text-muted-foreground">输入 / 输出 token</div>
          <div class="text-lg font-semibold">
            {{ formatTokens(report.data.value.total.input_tokens) }} / {{ formatTokens(report.data.value.total.output_tokens) }}
          </div>
        </SCard>
        <SCard>
          <div class="text-xs text-muted-foreground">数据更新于</div>
          <div class="text-sm">{{ formatTime(report.data.value.computed_at) }}</div>
        </SCard>
      </div>
      <STable :columns="columns" :data="report.data.value.rows" :row-key="(r: Schemas['CostRowOut']) => r.key" :multiple="false">
        <template #calls="{ value }">{{ Number(value).toLocaleString('zh-CN') }}</template>
        <template #failed_calls="{ value }">{{ Number(value).toLocaleString('zh-CN') }}</template>
        <template #input_tokens="{ value }">{{ formatTokens(Number(value)) }}</template>
        <template #output_tokens="{ value }">{{ formatTokens(Number(value)) }}</template>
        <template #cost_micros="{ row }">{{ cost(row) }}</template>
      </STable>
    </template>
  </section>
</template>
