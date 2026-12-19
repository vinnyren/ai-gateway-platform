<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, download, errorText, unwrap } from '../../api/client'
import { formatMicros } from '../../format'

const props = defineProps<{ orgId: string }>()
const month = ref(new Date(Date.now() + 28800000).toISOString().slice(0, 7))
const usage = useQuery({
  queryKey: ['customer-management-usage', () => props.orgId, month],
  queryFn: () => unwrap(api.GET('/api/v1/customer-management/{org_id}/usage', {
    params: { path: { org_id: props.orgId }, query: { month: month.value } }
  })),
  enabled: () => Boolean(month.value), retry: false
})
const rows = computed(() => usage.data.value ?? [])
const bill = computed(() => rows.value.reduce((n, v) => n + v.bill_micros, 0))
const failure = ref('')
const pending = ref(false)
async function exportData() {
  failure.value = ''
  pending.value = true
  try {
    await download(`/api/v1/customer-management/${props.orgId}/usage.csv?month=${month.value}`,
      `客户用量-${month.value}.csv`)
  } catch (e) {
    failure.value = errorText(e)
  } finally { pending.value = false }
}
</script>

<template>
  <div class="ds-toolbar">
    <label>账单月份<input type="month" v-model="month" required/></label>
    <strong v-if="usage.isSuccess.value">合计费用 {{ formatMicros(bill) }}</strong>
    <SButton variant="outline" :loading="pending" :disabled="!usage.isSuccess.value || !month" @click="exportData">导出 CSV</SButton>
  </div>
  <p class="ds-tip">按北京时间和原预扣时刻分组，展示门户保留的结算明细（通常近 90 天）。版本 0 表示尚未配置预算。</p>
  <SAlert v-if="failure || usage.error.value" color="destructive" :description="failure || errorText(usage.error.value)" />
  <div v-if="rows.length" class="ds-scroll">
    <table>
      <thead><tr><th>成员</th><th>模型 ID</th><th>请求</th><th>输入及输出 Token</th><th>费用</th><th>已知成本</th><th>组织 / 成员预算版本</th><th>价目版本</th></tr></thead>
      <tbody><tr v-for="(v, i) in rows" :key="i">
        <td>{{ v.name }}</td><td><code>{{ v.model }}</code></td><td>{{ v.calls }}</td><td>{{ v.tokens }}</td>
        <td>{{ formatMicros(v.bill_micros) }}</td><td>{{ v.cost_micros == null ? '未上报' : formatMicros(v.cost_micros) }}
          <small v-if="v.missing_cost">（{{ v.missing_cost }} 笔缺失）</small></td>
        <td>V{{ v.org_version }} / V{{ v.member_version }}</td><td>{{ v.price_version ?? '未定价' }}</td>
      </tr></tbody>
    </table>
  </div>
  <p v-else-if="!usage.error.value" class="ds-empty">{{ usage.isFetching.value ? '正在查询结算明细…' : '所选月份没有保留的结算记录，请切换月份。' }}</p>
</template>
