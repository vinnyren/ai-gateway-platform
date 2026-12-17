<script setup lang="ts">
/** 成本分摊报表（方案 P1-8）：按部门、项目、令牌、员工、模型、渠道或日期汇总，可导出 CSV。 */
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { api, download, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime, formatTokens } from '../../format'
import { flattenTree } from '../../staff/departments'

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

const departments = useQuery({ queryKey: ['departments'], queryFn: () => unwrap(api.GET('/api/v1/departments')) })
const deptItems = computed(() => flattenTree(departments.data.value ?? []).map(n => ({ label: `${'　'.repeat(n.depth)}${n.dept.name}`, value: n.dept.id })))

const now = new Date()
const month = ref(`${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`)
const departmentId = ref('all')
const groupBy = ref<Dimension>('department')

const query = computed(() => ({
  month: month.value,
  group_by: groupBy.value,
  department_id: departmentId.value === 'all' ? undefined : departmentId.value
}))
const report = useQuery({
  queryKey: ['cost-report', query],
  queryFn: () => unwrap(api.GET('/api/v1/reports/department-costs', { params: { query: query.value } })),
  enabled: computed(() => /^\d{4}-\d{2}$/.test(month.value))
})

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
  { accessorKey: 'cost_micros', header: '成本' }
])
</script>

<template>
  <section class="flex flex-col gap-4">
    <div>
      <h1 class="text-xl font-semibold">成本报表</h1>
      <p class="text-sm text-muted-foreground">按北京时间自然月统计。不选部门时为全公司（需全局查看权限）。</p>
    </div>
    <div class="flex flex-wrap items-end gap-2">
      <label class="flex flex-col gap-1 text-xs">月份<input v-model="month" type="month" class="h-9 rounded border bg-card px-2 text-sm" /></label>
      <SSelect v-model="departmentId" :items="[{ label: '全公司', value: 'all' }, ...deptItems]" class="w-52" aria-label="部门" />
      <SSelect v-model="groupBy" :items="Object.entries(DIMENSIONS).map(([value, label]) => ({ value, label }))" class="w-28" aria-label="分组" />
      <SButton variant="outline" @click="exportCsv">导出 CSV</SButton>
    </div>
    <SAlert v-if="report.isError.value" color="destructive" :description="errorText(report.error.value)" />
    <SAlert v-if="exportError" color="destructive" :description="exportError" />
    <template v-if="report.data.value">
      <div class="grid grid-cols-2 gap-3 md:grid-cols-4">
        <SCard>
          <div class="text-xs text-muted-foreground">总成本</div>
          <div class="text-lg font-semibold">{{ formatMicros(report.data.value.total.cost_micros) }}</div>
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
        <template #cost_micros="{ value }">{{ formatMicros(Number(value)) }}</template>
      </STable>
    </template>
  </section>
</template>
