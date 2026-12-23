<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { Icon } from '@iconify/vue'
import { api, errorText, unwrap } from '../../api/client'
import { formatMicros, formatTokens, formatTime } from '../../format'
import BusinessBoard from "./BusinessBoard.vue"
import { useMenus } from '../../staff/perms'
import { approvalType } from '../../staff/labels'
import { groupMenus } from '../../workspace'

const menus = useMenus()
const pages = computed(() => groupMenus(menus.data.value ?? []).flatMap(g => g.items))
const canOpen = (path: string) => pages.value.some(item => item.path === '/admin/' + path)
const tools = computed(() => ['routing','customer-management','intelligence','price-books','runtime','channels']
  .flatMap(path => pages.value.filter(item => item.path === '/admin/' + path)))
function windowDays() {
  const date = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' })
  const now = Date.now()
  return { start: date.format(now - 6 * 86400000), end: date.format(now + 86400000) }
}
const interval = ref(windowDays())
const report = useQuery({
  queryKey: ['model-insights', interval],
  queryFn: () => unwrap(api.GET('/api/v1/insights', { params: { query: interval.value } })),
  gcTime: 0, retry: false, refetchOnWindowFocus: false
})
const approvals = useQuery({
  queryKey: ['approvals', 'pending'],
  queryFn: () => unwrap(api.GET('/api/v1/approvals', { params: { query: { status: 'pending' } } })),
  enabled: computed(() => canOpen('approvals')), retry: false
})
const pending = computed(() => approvals.data.value ?? [])
const total = computed(() => report.data.value?.total)
const days = computed(() => report.data.value?.series ?? [])
const peak = computed(() => Math.max(1, ...days.value.map(d => d.calls)))
const metrics = computed(() => {
  const t = total.value
  if (!t) return []
  return [
    ['calls','计量调用', t.calls.toLocaleString(), 'lucide:activity'],
    ['tokens','Token 用量',formatTokens(t.input_tokens+t.output_tokens+t.cache_read_tokens+t.cache_write_tokens+t.reasoning_tokens),'lucide:layers'],
    ['cost','渠道成本', t.cost_samples ? formatMicros(t.cost_micros) : '暂无样本','lucide:wallet'],
    ['failed','失败次数',t.failed_calls.toLocaleString(),'lucide:circle-alert']
  ] as const
})
function refresh() {
  const next = windowDays()
  if (next.start === interval.value.start) void report.refetch()
  else interval.value = next
  if (canOpen('approvals')) void approvals.refetch()
}
</script>
<template>
  <section class="overview flex flex-col gap-5">
    <header class="flex items-center flex-wrap gap-3">
      <div class="mr-auto">
        <h1>工作概览</h1>
        <p class="text-muted-foreground text-sm">近 7 天 · 北京时间 · 含今天已上报的调用</p>
      </div>
      <SButton size="sm" variant="outline" :loading="report.isFetching.value || approvals.isFetching.value" @click="refresh">
        <Icon icon="lucide:refresh-cw" /> 刷新概览
      </SButton>
    </header>
    <SAlert v-if="report.isError.value" color="destructive" :description="errorText(report.error.value)" />
    <SSpinner v-else-if="report.isPending.value" />
    <div v-else class="kpis work-panel">
      <RouterLink v-for="[key,title,value,icon] in metrics" :key="key" :to="{path:'/admin/insights',query:{metric:key}}">
        <span><Icon :icon="icon" />{{ title }}<Icon class="ml-auto" icon="lucide:arrow-up-right" /></span>
        <strong :class="{'text-destructive': key==='failed' && total?.failed_calls}">{{ value }}</strong>
        <small v-if="key==='cost'">已计成本 {{ total?.cost_samples }} 次</small>
        <small v-if="key==='tokens'">含估算 {{ total?.estimated_calls }} 次</small>
        <small v-if="key==='calls'">查看模型和渠道分布</small>
        <small v-if="key==='failed'">查看失败趋势</small>
      </RouterLink>
    </div>
    <div class="details" :class="{ single: !canOpen('approvals') }">
      <article class="work-panel">
        <h2>调用趋势 <RouterLink to="/admin/insights">用量分析 →</RouterLink></h2>
        <p v-if="report.isError.value" role="status">暂时无法读取趋势</p>
        <div v-else-if="days.length && total?.calls" class="bars">
          <RouterLink v-for="d in days" :key="d.day" :to="{path:'/admin/insights',query:{day:d.day}}"
            :aria-description="d.day+' 调用 '+d.calls+' 次，失败 '+d.failed_calls+' 次'">
            <b>{{ d.calls.toLocaleString() }}</b>
            <i :style="{height:Math.max(1,d.calls/peak*126)+'px'}">
              <em v-if="d.failed_calls && d.calls" :style="{height:100*d.failed_calls/d.calls+'%'}" />
            </i>
            {{ d.day.slice(5).replace('-', '/') }}
          </RouterLink>
        </div>
        <p v-else class="blank">{{ report.isPending.value ? '正在读取调用记录' : '近 7 天没有计量调用' }}</p>
        <small v-if="total?.failed_calls">柱底红色部分为失败调用，点击日期查看当日明细。</small>
      </article>
      <article v-if="canOpen('approvals')" class="work-panel">
        <h2>待审批 <RouterLink to="/admin/approvals">审批中心 · {{ approvals.isError.value || approvals.isPending.value ? '—' : pending.length }} →</RouterLink></h2>
        <SAlert v-if="approvals.isError.value" color="destructive" :description="errorText(approvals.error.value)" />
        <ul v-else-if="pending.length">
          <li v-for="item in pending.slice(0,4)" :key="item.id">
            <div>{{ approvalType(item.type) }}<small>{{ formatTime(item.created_at) }}</small></div>
            <span :class="{'text-warning':item.can_decide}">{{ item.can_decide ? '可复核' : '待处理' }}</span>
          </li>
        </ul>
        <p v-else class="blank">{{ approvals.isPending.value ? '正在读取审批单' : '暂无待审批单' }}</p>
      </article>
    </div>
    <BusinessBoard class="work-panel p-5" />
    <article v-if="tools.length" class="work-panel">
      <h2>常用操作</h2>
      <div class="shortcuts">
        <RouterLink v-for="item in tools" :key="item.key" :to="item.path">{{ item.label }} <Icon icon="lucide:arrow-up-right" /></RouterLink>
      </div>
    </article>
  </section>
</template>
<style scoped>
.overview { --line:1px solid hsl(var(--border)); }
.kpis,.details,.shortcuts,.bars {display:grid}
.kpis { grid-template-columns: repeat(4,minmax(0,1fr)); overflow:hidden }
.kpis a,article { padding:clamp(16px,1.6vw,28px); min-width:0; }
.kpis a + a {border-left:var(--line)}
.kpis span, .shortcuts a,h2,li { display:flex; align-items:center; gap:8px; font-size:14px }
.kpis span,.bars,small { color:hsl(var(--muted-foreground)) }
.kpis span svg:first-child {color:var(--ink)}
.kpis strong {display:block; margin:10px 0 5px; font-size:clamp(21px,1.85vw,32px); letter-spacing:-.03em; overflow-wrap:anywhere}
small {display:block; font-size:12px; line-height:1.6}
.details {grid-template-columns:minmax(0,1.65fr) minmax(300px,1fr); gap:18px}
.details.single {grid-template-columns:minmax(0,1fr)}
h2 {font-size:16px;font-weight:600; margin-bottom:13px}
h2 a {margin-left:auto;color:var(--ink);font-size:13px;font-weight:500}
li {justify-content:space-between; padding:9px 0; border-top:var(--line)}
li span {white-space:nowrap; font-size:13px}
.blank {padding:64px 0; text-align:center; color:hsl(var(--muted-foreground)); font-size:14px}
.bars {grid-template-columns:repeat(7,minmax(0,1fr));margin:10px 0; font-size:12px; min-height:194px; background:repeating-linear-gradient(0deg, transparent 0 39px,hsl(var(--border)/.6) 39px 40px); background-position:0 -27px}
.bars a {display:flex;flex-direction:column;justify-content:flex-end;align-items:center;gap:8px; min-width:0}
.bars b {max-width:100%;overflow:hidden;text-overflow:ellipsis;color: hsl(var(--foreground));font-weight:500}
.bars i {position:relative; width:50%; max-width:38px; border-radius:5px 5px 0 0; background:hsl(var(--primary))}
.bars em {position:absolute;inset:auto 0 0; min-height:2px; background:hsl(var(--destructive))}
.shortcuts {grid-template-columns:repeat(auto-fit,minmax(134px,1fr));gap:10px}
.shortcuts a {border:var(--line); border-radius:8px; padding:12px; justify-content:space-between}
.shortcuts svg {color:var(--ink)}
a:hover {color:var(--ink);background:var(--tint)}
@media(max-width: 1040px) {
 .details {grid-template-columns:minmax(0,1fr)}
 .kpis {grid-template-columns:repeat(2,minmax(0,1fr))}
 .kpis a:nth-child(3){border-left:none}
 .kpis a:nth-child(n+3){border-top:var(--line)}
}
@media(max-width: 560px) {
 .kpis span,.bars {font-size:12px}
 .bars {font-size:10px}
 .kpis a {padding:14px 11px}
}
</style>
