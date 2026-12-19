<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import { api, download, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime, formatTokens } from '../../format'
import { useStaff } from '../../staff/perms'

import TrafficPanel from './TrafficPanel.vue'

type Metrics = Schemas['InsightMetrics']
type Group = Schemas['InsightRow']

const { can } = useStaff()
const permitted = computed(() => can('observability:read'))
const dayMs = 86_400_000
const shift = (day: string, n: number) => new Date(Date.parse(day) + dayMs * n).toISOString().slice(0, 10)
function defaults() {
  const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date())
  return { start: shift(today, -6), last: today, model: '', channel_id: '' }
}
const { day, metric: initialMetric } = useRoute().query
const draft = ref(defaults())
if (typeof day === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(Date.parse(day)) &&
    day === shift(day, 0) && day >= draft.value.start && day <= draft.value.last) {
  draft.value = { ...draft.value, start: day, last: day }
}
const applied = ref({ ...draft.value })
const dirty = computed(() => JSON.stringify(draft.value) !== JSON.stringify(applied.value))
const invalid = computed(() => {
  const span = Date.parse(draft.value.last) - Date.parse(draft.value.start)
  return !(span >= 0 && span <= 30 * dayMs)
})
// 用户选择的最后一天也计入统计，接口使用左闭右开区间。
const query = computed(() => {
  const { start, last, model, channel_id } = applied.value
  return { start, end: shift(last, 1), model: model || undefined, channel_id: channel_id || undefined }
})
const report = useQuery({
  queryKey: ['model-insights', query],
  queryFn: () => unwrap(api.GET('/api/v1/insights', { params: { query: query.value } })),
  enabled: permitted,
  retry: false,
  refetchOnWindowFocus: false,
  gcTime: 0
})
const data = computed(() => permitted.value && !report.isError.value ? report.data.value : undefined)
const total = computed(() => data.value?.total)
const models = computed(() => new Set(data.value?.rows.map(r => r.model)))
const channels = computed(() => new Set(data.value?.rows.map(r => r.channel_id)))
const page = ref(1)
const pageSize = 10
const visibleRows = computed(() => data.value?.rows.slice((page.value - 1) * pageSize, page.value * pageSize))
const detail = ref<HTMLElement>()
const exporting = ref(false)
const exportError = ref('')

function search() {
  if (!permitted.value || invalid.value) return
  page.value = 1
  exportError.value = ''
  if (dirty.value) applied.value = { ...draft.value }
  else void report.refetch()
}
function reset() {
  draft.value = defaults()
  search()
}
let focusDetails = false
function drill(row: Group) {
  focusDetails = true
  draft.value = { ...applied.value, model: row.model, channel_id: row.channel_id }
  search()
}
watch(report.isFetching, pending => {
  if (!pending && focusDetails) {
    detail.value?.focus()
    focusDetails = false
  }
}, { flush: 'post' })
async function exportCsv() {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query.value)) if (value != null) params.set(key, value)
  exporting.value = true
  exportError.value = ''
  try {
    await download(`/api/v1/insights.csv?${params}`, `insights-${applied.value.start}-${applied.value.last}.csv`)
  } catch (e) {
    exportError.value = errorText(e)
  } finally {
    exporting.value = false
  }
}

const number = (n: number) => n.toLocaleString('zh-CN')
const latency = (ms?: number | null) => ms == null ? '无样本' : `${number(ms)} ms`
const cost = (m: Metrics) => m.cost_samples ? formatMicros(m.cost_micros) : '未上报'
const successRate = (m: Metrics) => m.calls ? `${((1 - m.failed_calls / m.calls) * 100).toFixed(2)}%` : '—'
const tokens = (m: Metrics) => m.input_tokens + m.output_tokens + m.cache_read_tokens + m.cache_write_tokens + m.reasoning_tokens
const parts = computed(() => {
  const t = total.value
  return t ? [
    ['普通输入', t.input_tokens], ['缓存读取', t.cache_read_tokens], ['缓存写入', t.cache_write_tokens],
    ['可见输出', t.output_tokens], ['推理', t.reasoning_tokens]
  ] as const : []
})
const metrics = { calls: '调用次数', failed_calls: '失败次数', tokens: 'Token 用量', cost: '渠道成本', duration: '耗时 P95', first: '流式首包 P95' }
const metric = ref<keyof typeof metrics>('calls')
if (typeof initialMetric === 'string' && Object.hasOwn(metrics, initialMetric)) {
  metric.value = initialMetric as keyof typeof metrics
}
const points = computed(() => data.value?.series.map(d => {
  const value = {
    calls: d.calls, failed_calls: d.failed_calls, tokens: tokens(d), cost: d.cost_samples ? d.cost_micros : null,
    duration: d.duration_p95_ms, first: d.first_byte_p95_ms
  }[metric.value]
  const label = value == null ? '无样本' : metric.value === 'cost' ? formatMicros(value) :
    metric.value === 'duration' || metric.value === 'first' ? latency(value) : number(value)
  return { day: d.day, value, label, calls: d.calls }
}) ?? [])
const peak = computed(() => Math.max(1, ...points.value.map(p => p.value ?? 0)))
function selectDay(day: string) {
  draft.value = { ...applied.value, start: day, last: day }
  search()
}
</script>

<template>
  <section class="flex flex-col text-sm">
    <header class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1>模型用量观测</h1>
        <p class="text-muted-foreground">
          入口请求按最终结果统计，每次上游重试单列。下方费用和趋势仅含已计量调用。
        </p>
      </div>
      <SButton variant="outline" :loading="exporting" :disabled="!total?.calls || dirty || report.isFetching.value" @click="exportCsv">导出 CSV</SButton>
    </header>

    <form class="filters" @submit.prevent="search">
      <label>开始日期<input v-model="draft.start" required type="date" /></label>
      <label>结束日期<input v-model="draft.last" required type="date" /></label>
      <label>模型<input v-model.trim="draft.model" list="usage-models" maxlength="256" placeholder="全部模型" /></label>
      <datalist id="usage-models"><option v-for="name in models" :key="name" :value="name" /></datalist>
      <label>渠道 ID<input v-model.trim="draft.channel_id" list="usage-channels" maxlength="256" placeholder="全部渠道" /></label>
      <datalist id="usage-channels"><option v-for="id in channels" :key="id" :value="id" /></datalist>
      <div class="flex gap-2">
        <SButton type="submit" :loading="report.isFetching.value" :disabled="invalid || !permitted">查询</SButton>
        <SButton type="button" variant="outline" @click="reset">重置</SButton>
      </div>
    </form>
    <p v-if="invalid" role="alert" class="text-destructive">请选择连续 1 至 31 天，起止日期均计入。</p>
    <p v-else-if="dirty" role="status" class="text-warning">筛选条件已修改，点击查询后更新结果。</p>
    <TrafficPanel v-if="permitted" :filters="query" :dirty="dirty" :revision="report.dataUpdatedAt.value" />
    <SAlert v-if="exportError" color="destructive" :description="exportError" />
    <SAlert v-if="report.isError.value" color="destructive" :description="errorText(report.error.value)" />
    <p v-else-if="report.isLoading.value" role="status">正在汇总用量…</p>
    <SCard v-else-if="data && !total?.calls" title="没有符合条件的计量记录">
      <p class="text-muted-foreground">请调整日期或清空模型和渠道筛选。已归档的记录不在此处显示。</p>
    </SCard>

    <template v-else-if="data && total">
      <dl aria-label="计量概览" class="summary work-panel">
        <div>
          <dt>计量调用</dt><dd>{{ number(total.calls) }}</dd>
          <small :class="{ 'text-destructive': total.failed_calls }">失败 {{ number(total.failed_calls) }} · 成功率 {{ successRate(total) }}</small>
        </div>
        <div>
          <dt>Token 用量</dt><dd>{{ number(tokens(total)) }}</dd>
          <small>含 {{ number(total.estimated_calls) }} 次估算用量</small>
        </div>
        <div>
          <dt>已知渠道成本</dt><dd>{{ cost(total) }}</dd>
          <small :class="{ 'text-warning': total.cost_samples < total.calls }">已计成本 {{ number(total.cost_samples) }} / {{ number(total.calls) }} 次</small>
        </div>
        <div>
          <dt>耗时 P95</dt><dd>{{ latency(total.duration_p95_ms) }}</dd>
          <small>{{ number(total.duration_samples) }} 个样本</small>
        </div>
        <div>
          <dt>流式首包 P95</dt><dd>{{ latency(total.first_byte_p95_ms) }}</dd>
          <small>{{ number(total.first_byte_samples) }} 个样本</small>
          <small title="成功且含首包时间的调用，按出首包后总输出与总生成时长计算，排除首个 Token">生成速度 {{ total.output_per_second ?? '—' }} Token/s · {{ total.speed_samples ?? 0 }} 次</small>
        </div>
      </dl>

      <div class="breakdown">
        <section class="work-panel p-4">
          <div class="flex flex-wrap justify-between gap-2 items-center">
            <h2>每日趋势</h2>
            <select v-model="metric" aria-label="趋势指标">
              <option v-for="(label, key) in metrics" :key="key" :value="key">{{ label }}</option>
            </select>
          </div>
          <div class="chart" :class="{ failed: metric === 'failed_calls' }" :aria-label="metrics[metric]">
            <button
              v-for="p in points" :key="p.day" type="button" :disabled="!p.calls || dirty"
              :aria-label="`${p.day} ${metrics[metric]} ${p.label}`" @click="selectDay(p.day)"
            >
              <span>{{ p.label }}</span>
              <i :style="{ height: ((p.value ?? 0) / peak * 90) + 'px' }"></i>
              <time :datetime="p.day">{{ p.day.slice(5) }}</time>
            </button>
          </div>
          <p class="text-xs text-muted-foreground">按 {{ data.timezone }} 自然日汇总。点击有记录的日期查看当天数据。</p>
        </section>
        <section class="work-panel p-4">
          <h2>Token 构成</h2>
          <dl class="mt-3">
            <div v-for="[label, count] in parts" :key="label" class="part">
              <dt>{{ label }}</dt>
              <div aria-hidden="true"><i :style="{ width: (count / Math.max(tokens(total), 1) * 100) + '%' }"></i></div>
              <dd>{{ number(count) }}</dd>
            </div>
          </dl>
        </section>
      </div>

      <section aria-labelledby="usage-groups" class="min-w-0">
        <div class="flex items-center justify-between gap-2 mb-2">
          <h2 id="usage-groups">模型与渠道</h2>
          <span class="text-xs text-muted-foreground">共 {{ number(data.rows.length) }} 组，按调用次数排序</span>
        </div>
        <div class="work-table overflow-x-auto">
          <table>
            <thead><tr>
              <th>模型 / 渠道 ID</th><th>调用 / 失败</th><th>成功率</th>
              <th>Token 用量</th><th>已知成本</th><th>耗时 P95</th><th>首包 P95</th><th>操作</th>
            </tr></thead>
            <tbody>
              <tr v-for="r in visibleRows" :key="JSON.stringify([r.model, r.channel_id])">
                <td><strong>{{ r.model || '未上报模型' }}</strong><code>{{ r.channel_id || '未上报渠道' }}</code></td>
                <td>{{ number(r.calls) }} / <span :class="{ 'text-destructive': r.failed_calls }">{{ number(r.failed_calls) }}</span></td>
                <td>{{ successRate(r) }}</td>
                <td>{{ formatTokens(tokens(r)) }}</td>
                <td>{{ cost(r) }}<small v-if="r.cost_samples < r.calls">缺 {{ number(r.calls - r.cost_samples) }} 次</small></td>
                <td>{{ latency(r.duration_p95_ms) }}<small>{{ number(r.duration_samples) }} 个样本</small></td>
                <td>{{ latency(r.first_byte_p95_ms) }}<small>{{ number(r.first_byte_samples) }} 个样本</small></td>
                <td><SButton size="sm" variant="ghost" :disabled="dirty || !r.model || !r.channel_id" @click="drill(r)">查看明细</SButton></td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="data.rows.length > pageSize" class="mt-2 flex items-center justify-end gap-2">
          <SButton size="sm" variant="outline" :disabled="page === 1" @click="page--">上一页</SButton>
          {{ page }} / {{ Math.ceil(data.rows.length / pageSize) }}
          <SButton size="sm" variant="outline" :disabled="page * pageSize >= data.rows.length" @click="page++">下一页</SButton>
        </div>
      </section>

      <section aria-labelledby="usage-calls" class="min-w-0">
        <h2 id="usage-calls" ref="detail" tabindex="-1">最近调用明细</h2>
        <p class="my-2 text-xs text-muted-foreground">仅展示最近 20 条记录，时间为北京时间。调用号以摘要显示，导出文件仅含分组统计与合计。</p>
        <div class="work-table overflow-x-auto">
          <table>
            <thead><tr>
              <th>完成时间 / 调用摘要</th><th>模型 / 渠道 ID</th><th>状态</th>
              <th>Token 用量</th><th>成本</th><th>耗时</th><th>流式首包</th>
            </tr></thead>
            <tbody>
              <tr v-for="(call, index) in data.recent" :key="index">
                <td>{{ formatTime(call.occurred_at) }}<code>{{ call.call_ref }}</code></td>
                <td><strong>{{ call.model || '未上报模型' }}</strong><code>{{ call.channel_id || '未上报渠道' }}</code></td>
                <td :class="call.succeeded ? 'text-success' : 'text-destructive'">{{ call.succeeded ? '成功' : '失败' }}</td>
                <td>{{ number(call.total_tokens) }}</td>
                <td>{{ call.cost_micros == null ? '未上报' : formatMicros(call.cost_micros) }}</td>
                <td>{{ latency(call.duration_ms) }}</td><td>{{ latency(call.first_byte_ms) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>
  </section>
</template>

<style scoped>
h2 { font-size: 16px; font-weight: 600; scroll-margin-top: calc(var(--bar) + 18px); }
.filters { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)) auto; gap: 12px; align-items: end; }
.filters label { display: grid; gap: 6px; font-size: 13px; }
.filters input, select { background: white; border: 1px solid hsl(var(--input)); border-radius: 7px; padding: 0 9px; height: 36px; min-width: 0; font-size: 14px; }
.summary { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); padding: 18px; gap: 16px; }
.summary dt, small, code { font-size: 12px; color: hsl(var(--muted-foreground)); }
small, code { display: block; margin-top: 3px; }
.summary dd { font-size: clamp(18px, 1.5vw, 24px); font-weight: 600; margin: 5px 0; overflow-wrap: anywhere; }
.breakdown { display: grid; gap: 16px; grid-template-columns: minmax(0, 2fr) minmax(270px, 1fr); }
.chart { display: flex; gap: 4px; align-items: end; overflow-x: auto; min-height: 156px; margin: 8px 0; padding: 4px; }
.chart button { flex: 1 0 52px; min-width: max-content; display: grid; gap: 5px; padding: 4px; place-items: center; font-size: 12px; }
.chart time { border-top: 1px solid hsl(var(--border)); width: 100%; color: hsl(var(--muted-foreground)); padding-top: 5px; }
.chart button:hover:not(:disabled) { background: var(--tint); }
i { display: block; background: hsl(var(--primary)); border-radius: 4px; }
.chart i { width: min(32px, 75%); border-radius: 4px 4px 0 0; }
.chart.failed i { background: hsl(var(--destructive)); }
.part { display: grid; grid-template-columns: 4.5em 1fr auto; gap: 10px; align-items: center; padding: 8px 0; font-size: 13px; }
.part div, .part i { height: 7px; }
.part div { border-radius: 4px; background: hsl(var(--muted)); }
.part dd { text-align: right; min-width: 48px; }
table { width: 100%; border-spacing: 0; }
td { white-space: nowrap; }
code, strong { display: block; min-width: 120px; max-width: 270px; white-space: normal; overflow-wrap: anywhere; }
@media (max-width: 1150px) {
  .summary { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .filters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 960px) {
  .breakdown { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 620px) {
  .summary { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .filters { gap: 10px; }
}
</style>
