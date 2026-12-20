<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { RouterLink } from 'vue-router'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { staffStatus, statusColor } from '../../staff/labels'
import { useStaff } from '../../staff/perms'
import LensEffect from './LensEffect.vue'
import LensQuality from './LensQuality.vue'
import LensPricing from './LensPricing.vue'
import { impact, metricValue, ruleText, signalNames } from './lensGuard'

const { can } = useStaff()
const queryClient = useQueryClient()
const hours = ref(24)
const model = ref('')
const kind = ref('')
const notice = ref('')
const query = useQuery({
  queryKey: ['intelligence', hours],
  queryFn: () => unwrap(api.GET('/api/v1/lens/intelligence', { params: { query: { hours: hours.value } } })),
  retry: false,
  refetchOnWindowFocus: false
})
const pricingOpen=ref(false)
const pricing=useQuery({
  queryKey:['lens-pricing'],enabled:computed(()=>pricingOpen.value && can('price_book:read')),
  queryFn:()=>unwrap(api.GET('/api/v1/lens/intelligence/pricing'))
})
const prices=computed(()=>pricing.data.value?.filter(r=>r.evidence.preview.model.includes(model.value.trim())))
const report = computed(() => query.data.value)
const analysis = computed(() => report.value?.analysis)
const sourceNames: Record<string, string> = {
  labels:'人工复核', usage: '计量明细', gateway: '网关入口', otel: 'OTel 模型调用',
  'eval-offline': '离线评测', 'eval-gateway': '在线评测'
}
const statusNames: Record<string, string> = {
  open: '待处置', dismissed: '已驳回建议', covered: '已有该护栏', awaiting: '同模型审批中',
  ok: '已读取', partial: '覆盖不全', unavailable: '读取失败', unconfigured: '未配置',
  empty: '无样本', normal: '未触发', alert: '已触发', insufficient: '样本不足'
}
const state = (s: string) => statusNames[s] ?? staffStatus(s)
const rows = computed(() => (analysis.value?.metrics ?? []).filter(r => r.model.includes(model.value.trim())))
const metrics = computed(() => rows.value.filter(r => !kind.value || r.kind === kind.value))
const proposals = computed(() => report.value?.proposals.filter(p =>
  p.signal.model.includes(model.value.trim()) && (!kind.value || p.signal.kind === kind.value)) ?? [])
const stats = computed(() => Object.entries(signalNames).map(([key, label]) => {
  const group = rows.value.filter(r => r.kind === key)
  return { key, label, alerts: group.filter(r => r.state === 'alert').length,
    measured: group.filter(r => r.state !== 'insufficient').length }
}))
const history = computed(() => (report.value?.history ?? []).filter(r => r.model.includes(model.value.trim())))
const sessions = computed(() => (analysis.value?.sessions ?? []).filter(r => r.model.includes(model.value.trim())))
const tracePath = (trace: string) => ({ path: '/admin/lens', query: { trace } })
const pending = (name: string) => history.value.some(r => r.model === name && ['pending','approved'].includes(r.status))

async function refresh() {
  await Promise.all([query.refetch(), queryClient.invalidateQueries({ queryKey: ['approvals'] })])
}
async function decide(p: Schemas['LensProposal'], action: 'adopt' | 'dismiss', reason: string) {
  const receipt = await unwrap(api.POST('/api/v1/lens/intelligence/decisions', {
    body: { action, model: p.signal.model, fingerprint: p.fingerprint, until: p.until,
      version: p.before.version, hours: p.hours, reason }
  }))
  notice.value = receipt.approval_id ? '建议已提交审批，等待另一位管理员复核。' : '建议已驳回，处置理由已记录。'
  await refresh()
}
async function rollback(item: Schemas['LensHistory'], reason: string) {
  if (item.version == null) return
  await unwrap(api.POST('/api/v1/lens/intelligence/rollbacks', { body: {
    model: item.model, version: item.version, restore_version: item.before.version, reason
  } }))
  notice.value = '回滚已提交审批，原护栏将在复核通过后恢复。'
  await refresh()
}
</script>

<template>
  <section class="gate flex flex-col gap-4 text-sm">
    <header class="spread">
      <div>
        <h1>智能观测</h1>
        <p>按模型和数据来源独立对比。建议经另一位管理员批准后下发。</p>
      </div>
      <div class="flex items-center gap-4">
        <RouterLink v-if="can('approval:read')" to="/admin/approvals">审批中心 →</RouterLink>
        <RouterLink to="/admin/lens">Lens 开发者 →</RouterLink>
      </div>
    </header>
    <div class="controls">
      <select v-model.number="hours" aria-label="观测窗口" @change="notice = ''">
        <option v-for="n in [6, 24, 72, 168]" :key="n" :value="n">{{ n }} 小时</option>
      </select>
      <input v-model="model" placeholder="筛选模型 ID" aria-label="筛选模型 ID" type="search" />
      <SButton variant="outline" :loading="query.isFetching.value" @click="refresh">刷新观测</SButton>
    </div>
    <SAlert v-if="query.isError.value" color="destructive" :description="errorText(query.error.value)" />
    <SAlert v-if="notice" color="success" :description="notice" />
    <template v-if="analysis && report">
      <div class="stats">
        <article v-for="s in stats" :key="s.key" :class="{selected: kind === s.key}">
          <button type="button" class="w-full text-left" :aria-pressed="kind === s.key"
            @click="kind = kind === s.key ? '' : s.key">
            <span class="spread">
              {{ s.label }}
              <strong :class="{alert: s.alerts > 0}">{{ s.measured ? s.alerts : '—' }}</strong>
            </span>
            <p>{{ s.measured ? s.measured + ' 组可评估' : '样本不足' }}</p>
          </button>
        </article>
      </div>
      <div class="spread">
        <p>截至 {{ formatTime(analysis.until) }}<span class="comparison"> · 对照前 {{ analysis.hours }} 小时，配对评测使用同批基线</span></p>
        <SButton v-if="kind || model" size="sm" variant="ghost" @click="kind = ''; model = ''">清除筛选</SButton>
      </div>
      <SCard title="调整建议" description="护栏、成本调价与质量评分各自走审批流程。未经批准维持原策略。">
        <p v-if="report.more" class="alert">只列出前 50 条异常建议，请缩短观测窗口。</p>
        <p v-if="!proposals.length">当前范围无建议。请查看数据覆盖或在 Lens 开发者中接入追踪与评测。</p>
        <article v-for="p in proposals" :key="p.fingerprint" class="line advice">
          <div class="grow">
            <strong>{{ p.signal.model }} · {{ signalNames[p.signal.kind] }}</strong>
            <span class="ml-2">{{ state(p.status) }}</span>
            <p>{{ sourceNames[p.signal.source] ?? p.signal.source }} · {{ p.signal.detail }}
              · {{ metricValue(p.signal, p.signal.baseline) }} → {{ metricValue(p.signal, p.signal.value) }}
              · 本期 {{ p.signal.samples }} 条，缺报 {{ p.signal.missing }} 条</p>
            <div>{{ p.advice }}</div>
          </div>
          <div class="flex flex-wrap items-center gap-3">
            <template v-if="can('integration:manage') && p.status === 'open'">
              <ActionDialog label="采纳送审" variant="solid" :description="impact(p.signal.model, p.before.rules, p.rules)"
                :action="(t: string) => decide(p, 'adopt', t)" />
              <ActionDialog label="驳回建议" color="destructive" :description="p.signal.model + ' 的本批证据会标记为已驳回，护栏保持不变。'"
                :action="(t: string) => decide(p, 'dismiss', t)" />
            </template>
            <RouterLink v-if="p.signal.trace" :to="tracePath(p.signal.trace)">追踪证据</RouterLink>
            <RouterLink v-if="p.signal.kind === 'cost' && can('price_book:read')" to="/admin/price-books">查看价目表</RouterLink>
            <RouterLink v-if="['failure','latency'].includes(p.signal.kind) && can('integration:read')" to="/admin/routing">查看路由</RouterLink>
          </div>
          <LensPricing v-if="p.signal.kind==='cost'&&p.signal.source==='usage'&&can('integration:manage')&&can('price_book:read')&&can('price_book:request')"
            :key="p.until+p.fingerprint" :proposal="p" />
        </article>
      </SCard>
      <LensQuality :model="model" @updated="refresh" />
      <details v-if="can('price_book:read')" class="alert-controls rounded-lg border bg-card" @toggle="pricingOpen=($event.target as HTMLDetailsElement).open">
        <summary>调价建议与审批记录</summary>
        <div v-if="pricingOpen" class="content">
          <div class="bar">
            <p>近 30 条申请，按模型筛选。测算使用出现成本异常的同一时间段。</p>
            <SButton size="sm" variant="outline" @click="pricing.refetch()">更新记录</SButton>
          </div>
          <SAlert v-if="pricing.error.value" color="destructive" :description="errorText(pricing.error.value)" />
          <SSpinner v-else-if="pricing.isPending.value" />
          <p v-else-if="!prices?.length">暂无调价申请</p>
          <article v-for="r in prices" :key="r.approval_id">
            <div>
              <strong>{{r.evidence.preview.model}} · 价目 V{{r.evidence.preview.version}} · 倍率 {{(r.evidence.preview.current??0)/1e6}} → {{(r.evidence.preview.suggested??0)/1e6}} · {{state(r.status)}}</strong>
              <p>{{formatTime(r.created_at)}} · {{r.evidence.preview.samples}} 条 · {{r.evidence.reason}}</p>
              <small>审批编号 {{r.approval_id}}</small>
            </div>
          </article>
        </div>
      </details>
      <SCard title="护栏版本与审批" description="展示当前版本、在途变更及最近 100 张审批单。回读状态来自网关使用的 Valkey，回滚会生成新版本。">
        <p v-if="!history.length">没有匹配的审批记录。</p>
        <article v-for="item in history" :key="item.approval_id" class="line history">
          <div>
            <strong>{{ item.model }} · {{ item.version ? 'V' + item.version : '基于 V' + item.before.version }}</strong>
            <STag class="ml-2" size="sm" variant="soft" :color="statusColor(item.status)" :content="state(item.status)" />
            <span v-if="item.latest" class="ml-2" :class="{alert: !item.deployed}">
              {{ item.deployed === true ? '回读一致' : item.deployed === false ? '回读不一致' : '回读失败' }}
            </span>
            <div>{{ ruleText(item.before.rules) }} → {{ ruleText(item.change.rules) }}</div>
            <p>{{ formatTime(item.created_at) }} · {{ item.change.summary }}</p>
            <code class="text-xs">{{ item.approval_id }}</code>
          </div>
          <ActionDialog v-if="item.latest && item.status === 'applied' && !pending(item.model) && can('integration:manage')"
            label="申请回滚" color="destructive" :description="impact(item.model, item.change.rules, item.before.rules)"
            :action="(t: string) => rollback(item, t)" />
          <LensEffect v-if="item.status==='applied'" :id="item.approval_id" :manage="can('integration:manage')" />
        </article>
      </SCard>
      <SCard title="数据覆盖">
        <div class="coverage">
          <div v-for="item in analysis.sources" :key="item.source">
            <strong>{{ sourceNames[item.source] ?? item.source }}</strong>
            <span class="ml-2" :class="{alert: ['unavailable', 'partial'].includes(item.state)}">{{ state(item.state) }}</span>
            <p>{{ item.detail }}</p>
          </div>
        </div>
      </SCard>
      <SCard title="信号明细" description="入口、计量与 OTel 可能记录同一调用，各组独立分析。样本数和缺报数按本期 / 基线显示。">
        <details>
          <summary>查看触发条件</summary>
          <p>成本和时延各期至少 3 条，次均成本上涨至少 50%，或 P95 上涨至少 50% 且增加至少 100 ms。</p>
          <p>失败至少 3 次且占比达 20%。配对评测或 Langfuse 质量分下降至少 10 个百分点，后者每期至少 3 条。</p>
        </details>
        <p v-if="!metrics.length" class="py-4">没有匹配的指标，请检查数据源或扩大窗口。</p>
        <div v-else class="scroll">
          <table aria-label="信号明细">
            <thead><tr><th>模型与来源</th><th>信号</th><th>本期</th><th>基线</th><th>样本</th><th>缺报</th><th>判定</th></tr></thead>
            <tbody><tr v-for="(r,i) in metrics" :key="i">
              <td><code>{{ r.model }}</code><p>{{ sourceNames[r.source] ?? r.source }}</p></td>
              <td>{{ signalNames[r.kind] }}<p>{{ r.detail }}</p></td>
              <td>{{ metricValue(r, r.value) }}</td><td>{{ metricValue(r, r.baseline) }}</td>
              <td>{{ r.samples }} / {{ r.previous }}</td><td>{{ r.missing }} / {{ r.previous_missing }}</td>
              <td :class="{alert: r.state === 'alert'}">{{ state(r.state) }}</td>
            </tr></tbody>
          </table>
        </div>
      </SCard>
      <SCard title="会话诊断" description="按 OTel 会话摘要聚合。耗时覆盖首步开始到末步结束，成本仅汇总有上报的模型调用。">
        <p v-if="!sessions.length">未找到会话。可在 Lens 开发者导入带 session.id 的追踪。</p>
        <div v-else class="scroll">
          <table aria-label="会话诊断">
            <thead><tr><th>会话与最近模型</th><th>追踪</th><th>步骤</th><th>工具</th><th>失败</th><th>耗时</th><th>已知成本</th><th>证据</th></tr></thead>
            <tbody><tr v-for="r in sessions" :key="r.session_ref">
              <td><code>{{ r.session_ref }}</code><p>{{ r.model || '未标注' }}</p></td>
              <td>{{ r.traces }}</td><td>{{ r.steps }}</td><td>{{ r.tools }}</td><td :class="{alert:r.failed > 0}">{{ r.failed }}</td>
              <td>{{ r.duration_ms.toLocaleString() }} ms</td>
              <td>{{ r.cost_micros == null ? '未上报' : formatMicros(r.cost_micros) }}<p v-if="r.missing">缺报 {{ r.missing }} 次</p></td>
              <td><RouterLink :to="tracePath(r.trace)">查看追踪</RouterLink></td>
            </tr></tbody>
          </table>
        </div>
      </SCard>
    </template>
  </section>
</template>

<style scoped src="./gateway.css"></style>
<style scoped>
.controls { display: grid; grid-template-columns: 145px minmax(0, 320px) auto; justify-content: start; gap: 10px }
.stats article.selected { border-color: hsl(var(--primary)); background: var(--tint) }
.alert { color: hsl(var(--destructive)) }
.coverage { display: grid; gap: 15px; grid-template-columns: repeat(auto-fit, minmax(min(100%,220px), 1fr)) }
.advice .grow { flex-basis: 350px }
.scroll { overflow: auto; max-height: 420px; margin-top: 12px }
table { border-collapse: collapse; width: 100%; text-align: left; white-space: nowrap }
th { position: sticky; top: 0; background: hsl(var(--muted)); font-weight: 550 }
td, th { padding: 10px 13px; border-bottom: 1px solid hsl(var(--border)) }
td:first-child, td:nth-child(2) { min-width: 170px; max-width: 265px; white-space: normal }
@media (max-width: 620px) {
  .gate { gap: 12px }
  header p, .comparison { display: none }
  .controls { grid-template-columns: 108px minmax(0, 1fr) auto; gap: 6px }
  .gate .stats article { padding: 7px 11px }
  .gate .stats strong { line-height: 1.4 }
}
@media (max-width: 355px) {
  .controls { grid-template-columns: minmax(0, 1fr) auto }
  .controls input { grid-area: 2 / 1 / 3 / 3 }
}
</style>
