<script setup lang="ts">
import { useRoute } from 'vue-router'
import {session} from '../../auth'
import { ref, computed, watch, nextTick } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, unwrap, errorText, download } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import {usePlans,paths} from './personal/usePlans'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'
import type { Schemas } from '../../api/client'

const {records}=usePlans()
const linked=computed(()=>new Map(records.value.filter(r=>r.link).map(r=>[r.link,r])))
const props = defineProps<{
  filters: { start: string; end: string; model?: string; channel_id?: string;personal_only?:boolean }
  revision: number
  dirty: boolean
}>()
const route = useRoute()
const chain = ref('')
const slot = computed(() => session.user?.profile.sub ? 'traffic-view:' + session.realm + ':' + session.user.profile.sub : '')
const saved = ref('')
function loadSaved(){
  try {saved.value=slot.value && sessionStorage.getItem(slot.value) || ''} catch {saved.value=''}
}
watch(slot,loadSaved,{immediate:true})
function remember(ref:string) {
  if(!slot.value)return
  try {
    if(ref) sessionStorage.setItem(slot.value,ref)
    else sessionStorage.removeItem(slot.value)
    loadSaved()
  } catch { failure.value='无法使用浏览器会话存储。' }
}
const scope = ref<'' | 'department' | 'customer_org'>('')
const { can } = useStaff()
const draft = ref({ request: '', error: '', version: '', tenant: '' })
const criteria = ref({ ...draft.value })
const query = computed(() => ({ ...props.filters, chain_ref:chain.value || undefined, scope: scope.value || undefined,
  request_id: criteria.value.request || undefined,
  error_code: criteria.value.error || undefined, upstream_version: criteria.value.version || undefined,
  tenant_ref: criteria.value.tenant || undefined
}))
function jump(ref:string,tenant=''){
  clear()
  if(!/^[a-f0-9]{32}$/.test(ref)) return
  chain.value=ref
  draft.value.tenant=tenant
  criteria.value={...draft.value}
  open.value=true
}
function tenantOnly(id:string) {
  clear()
  draft.value.tenant=id
  criteria.value={...draft.value}
}
function clear() {
  chain.value=''
  draft.value = { request: '', error: '', version: '', tenant: '' }
  criteria.value = { ...draft.value }
  scope.value = ''
}
async function incident(chain: Schemas['Chain'], note: string) {
  try {
    await unwrap(api.POST('/api/v1/insights/traffic/{ref}/incident', {
      params: { path: { ref: chain.ref } },
      body: { note, revision: chain.revision, at_ms: chain.at_ms }
    }))
  } finally { await traces.refetch() }
}
const traces = useQuery({
  queryKey: ['request-traffic', query],
  queryFn: () => unwrap(api.GET('/api/v1/insights/traffic', { params: { query: query.value } })),
  retry: false, gcTime: 0
})
const data = computed(() => traces.data.value)
const open = ref(false)
const active = ref('')
const saving = ref(false)
const failure = ref('')
const copied = ref('')
async function copyRequest(id: string) {
  try {
    await navigator.clipboard.writeText(id)
    copied.value = id
  } catch { failure.value = '无法访问剪贴板，请手动复制请求号。' }
}
function hint(code: string) {
  if (/429|rate_limit/.test(code)) return '请按 Retry-After 等待，检查令牌和渠道限额'
  if (/timeout|http_5/.test(code)) return '请检查超时预算、渠道健康和后续重试结果'
  if (/content|guard/.test(code)) return '请核对模型护栏和内容审核记录'
  return '请核对请求参数、令牌权限和入口策略'
}
function waterfall(steps:Schemas['Chain']['steps'],sequence:number,ms:number){
  const total=Math.max(1,steps.reduce((n,s)=>n+(s.duration||0),0))
  const before=steps.reduce((n,s)=>n+(s.sequence<sequence?s.duration||0:0),0)
  return {marginLeft:before*100/total+'%',width:ms*100/total+'%'}
}
const percent = (a: number, b: number) => b ? (a * 100 / b).toFixed(2) + '%' : '—'
const profiles = { economy:'省钱', quality:'质量优先', balanced:'均衡' }
const exclusions = { cost_cap:'超出单次成本', rule:'规则排除', quality: '低于质量底线', failed: '本次已失败', unpriced: '缺少报价', '': '候选' }
const stage: Record<string, string> = {
  complete: '完成', access: '访问策略', source_ip: '来源限制', experiment: '实验授权', routing: '路由',
  input: '输入审核', billing: '预扣', upstream: '上游', output: '输出审核',
  stream: '流式响应', retry: '重试', fallback: '回退'
}
watch(query, () => { active.value = ''; failure.value = '' })
watch(()=>route.query.chain,v=>{if(typeof v==='string') jump(v)}, {immediate:true})
watch([chain,data],async ([id,report])=>{
  if(!id || !report?.recent.some(r=>r.ref===id)) return
  open.value=true
  active.value=id
  await nextTick()
  document.getElementById('request-path')?.focus()
},{immediate:true,flush:'post'})
watch(() => props.revision, (now, prev) => { if (now && prev) void traces.refetch() })
async function exportCsv() {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query.value)) if (value) params.set(key, String(value))
  saving.value = true
  failure.value = ''
  try { await download(`/api/v1/insights/traffic.csv?${params}`, 'traffic.csv') }
  catch (e) { failure.value = errorText(e) }
  finally { saving.value = false }
}
</script>

<template>
  <section aria-label="请求与尝试" class="work-panel p-4 traffic">
    <header class="flex flex-wrap items-center gap-3">
      <h2 class="font-semibold">请求与尝试</h2>
      <select v-model="scope" aria-label="追踪范围">
        <option value="">全部来源</option><option value="department">内部部门</option><option value="customer_org">客户组织</option>
      </select>
      <span class="text-xs text-muted-foreground grow">{{ data?.updated_ms ? '最近入库 ' + formatTime(new Date(data.updated_ms).toISOString()) : '等待追踪事件' }}</span>
      <SButton size="sm" variant="outline" :disabled="!data?.recent.length || dirty" :loading="saving" @click="exportCsv">导出请求链</SButton>
      <SButton size="sm" :disabled="!open && !data?.recent.length" :aria-expanded="open" @click="open = !open">{{ open ? '收起请求' : '查看请求链' }}</SButton>
    </header>
    <form v-if="open" class="flex flex-wrap items-end gap-3 my-3" @submit.prevent="chain='';criteria = { ...draft }">
      <label>请求号<input v-model.trim="draft.request" pattern="[a-f0-9]{32}|[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}" placeholder="x-request-id" maxlength="36" /></label>
      <label>错误码<input v-model.trim="draft.error" placeholder="例如 http_429" maxlength="64" /></label>
      <label>上游版本<input v-model.trim="draft.version" placeholder="精确匹配" maxlength="256" /></label>
      <label>租户摘要<input v-model.trim="draft.tenant" pattern="[a-f0-9]{16}" placeholder="16 位摘要" maxlength="16" /></label>
      <SButton size="sm" type="submit" :disabled="dirty">筛选请求</SButton>
      <SButton size="sm" type="button" variant="outline" @click="clear">清空追踪筛选</SButton>
    </form>
    <div v-if="saved" class="flex gap-2 items-center flex-wrap py-2">
      <span>本人本次会话 · 在当前报表日期内查询</span>
      <SButton size="sm" variant="outline" @click="jump(saved)">恢复保存的请求</SButton>
      <SButton size="sm" variant="ghost" @click="remember('')">删除保存的请求</SButton>
    </div>
    <p v-if="failure" role="alert" class="text-destructive">{{ failure }}</p>
    <p v-if="traces.error.value" role="alert" class="text-destructive">{{ errorText(traces.error.value) }}</p>
    <p v-else-if="!data" role="status">正在读取入口和上游记录…</p>
    <p v-else-if="!data.recent.length" class="text-muted-foreground text-xs mt-2">暂无追踪记录。历史用量仅在计量概览显示。</p>
    <template v-else>
      <dl>
        <div><dt>业务成功率</dt><dd>{{ percent(data.request_ok, data.requests) }} <small>{{ data.request_ok }} / {{ data.requests }}</small></dd></div>
        <div><dt>上游成功率</dt><dd>{{ percent(data.attempt_ok, data.attempts) }} <small>{{ data.attempt_ok }} / {{ data.attempts }}</small></dd></div>
        <div><dt>上游调用前拒绝</dt><dd>{{ data.rejected }} <small>次</small></dd></div>
        <div><dt>重试或回退后成功</dt><dd>{{ data.recovered }} <small>次</small></dd></div>
      </dl>
      <p class="text-xs text-muted-foreground mb-2">入口耗时 · {{ data.duration_samples }} 个样本
        <span v-if="data.duration_samples">　P50 {{ data.p50 }} ms　P95 {{ data.p95 }} ms　P99 {{ data.p99 }} ms</span>
      </p>
      <template v-if="open">
        <p class="text-xs text-muted-foreground">最近 20 条请求，按窗口内匹配的请求展示关联尝试。范围仅作用于追踪和请求链导出。</p>
        <div class="overflow-x-auto mt-2">
          <table>
            <thead><tr><th>请求摘要</th><th>时间</th><th>模型</th><th>来源</th><th>结果</th><th>核对成本</th><th>异常工单</th><th>尝试</th></tr></thead>
            <tbody>
              <template v-for="r in data.recent" :key="r.ref">
                <tr>
                  <td><code>{{ r.ref.slice(0, 12) }}</code>
                    <div v-if="linked.has(r.ref)" class="grid text-primary">
                      <RouterLink :to="'/admin/lens?trace='+linked.get(r.ref)!.id">完整链路</RouterLink>
                      <RouterLink :to="paths.usage(linked.get(r.ref)!.channel,linked.get(r.ref)!.id)">计费明细</RouterLink>
                    </div>
                  </td><td>{{ formatTime(new Date(r.at_ms).toISOString()) }}</td>
                  <td>{{ r.model || '未匹配' }}</td><td>{{ r.scope === 'department' ? '部门' : r.scope === 'customer_org' ? '客户' : '未归属' }}</td>
                  <td :class="{ 'text-destructive': r.ok === false }">{{ r.ok == null ? '未收到最终结果' : r.ok ? '成功' : '失败' }} {{ stage[r.stage] || r.stage }} {{ r.error }}</td>
                  <td>{{ r.cost_micros == null ? '未唯一匹配' : formatMicros(r.cost_micros) }}</td>
                  <td>{{ r.incident ? (r.incident === 'open' ? '处理中' : '已解决') + ' #' + r.revision : '—' }}</td>
                  <td><SButton variant="ghost" size="sm" :aria-expanded="active === r.ref" @click="active = active === r.ref ? '' : r.ref">{{ active === r.ref ? '收起' : '展开' }} {{ r.steps.length }} 次</SButton></td>
                </tr>
                <tr v-if="active === r.ref">
                  <td colspan="8" class="bg-muted/40">
                    <nav tabindex="-1" id="request-path" aria-label="调用层级" class="flex flex-wrap items-center gap-3 py-2">
                      <SButton size="sm" variant="ghost" @click="clear">全部请求</SButton> /
                      <SButton size="sm" variant="ghost" @click="tenantOnly(r.tenant_ref)">同一租户</SButton> /
                      <strong aria-current="page">单次调用瀑布</strong>
                      <SButton size="sm" variant="outline" @click="remember(r.ref)">保存当前请求</SButton>
                    </nav>
                    <div class="flex items-center gap-2">
                      <span>租户摘要 <code>{{ r.tenant_ref }}</code></span>
                      <template v-if="r.request_id">
                        <span>请求号 <code>{{ r.request_id }}</code></span>
                        <SButton size="sm" variant="ghost" @click="copyRequest(r.request_id)">{{ copied === r.request_id ? '已复制' : '复制请求号' }}</SButton>
                      </template>
                      <span v-if="r.first_byte_ms != null">首字节 {{ r.first_byte_ms }} ms</span>
                      <ActionDialog v-if="can('channel:manage') && (r.ok === false || r.steps.some(s => !s.ok))"
                        :label="r.incident === 'open' ? '标记解决' : r.incident ? '重新打开工单' : '登记异常'"
                        :action="note => incident(r, note)" field="处置说明" size="sm"
                        description="仅记录处置过程，不修改路由。请勿填写密钥或调用内容。" />
                    </div>
                    <div v-if="r.cost_decision" class="py-2">
                      <strong>最近选路 · {{ r.cost_decision.model }} · {{ profiles[r.cost_decision.profile] }}{{ r.cost_decision.exploring ? ' · 探索流量' : '' }}</strong>
                      <p v-if="r.cost_decision.max_cost_micros">单请求成本上限 {{ r.cost_decision.max_cost_micros }} 微元</p>
                      <p>质量底线 {{ r.cost_decision.floor }} 分 · 输入估算 {{ r.cost_decision.input_tokens }} Token · 输出估算 {{ r.cost_decision.output_tokens }} Token</p>
                      <p v-if="r.cost_decision.rule_priority">
                        命中优先级 {{ r.cost_decision.rule_priority }} · {{ r.cost_decision.rule_mode === 'shadow' ? '仅模拟' : '已应用' }}
                        · 按规则选择 {{ r.cost_decision.projected ?? '无可用渠道' }} · 实际选择 {{ r.cost_decision.chosen ?? '无可用渠道' }}
                      </p>
                      <p v-if="r.cost_decision.rule_mode==='shadow'" class="my-2 rounded border p-2">
                        影子对照 · {{r.cost_decision.projected===r.cost_decision.chosen?'选路一致':'选路不同'}}。
                        只发送实际请求，瀑布图展示实测时延。影子渠道的费用按输入、输出和重试率估算，质量采用登记评分，不计入账单。
                      </p>
                      <p v-for="candidate in r.cost_decision.candidates" :key="candidate.channel">
                        <b>{{ candidate.channel }} · {{ candidate.channel === r.cost_decision.chosen ? '选中' : exclusions[candidate.excluded] }}</b>
                        · 质量 {{ candidate.quality ?? '未登记' }} · 输入 {{ candidate.input_rate ?? '—' }} 元/Token · 输出 {{ candidate.output_rate ?? '—' }} 元/Token
                        · 重试率 {{ candidate.retry_percent }}%（{{ candidate.live_samples ? '近期 ' + candidate.live_samples + ' 次' : '登记值或默认值' }}） · 预估 {{ candidate.score_micros?.toFixed(3) ?? '—' }} 微元
                      </p>
                    </div>
                    <p v-if="r.error">{{ r.error }} · {{ hint(r.error) }}</p>
                    <p v-if="!r.steps.length">未收到上游尝试，先检查入口拒绝阶段及采集状态。</p>
                    <p v-if="r.steps.length">按尝试顺序归一化显示各段耗时，不含排队间隔。</p>
                    <ol><li v-for="s in r.steps" :key="s.sequence" class="py-1">
                      {{ s.sequence }} · {{ stage[s.stage] || s.stage }} · {{ s.channel || '未知渠道' }} → {{ s.target || r.model }} · {{ s.version || '未报版本' }} · {{ s.duration == null ? '无耗时' : s.duration + ' ms' }}
                      <div v-if="s.duration!=null" class="my-1 h-2 rounded bg-primary" :style="waterfall(r.steps,s.sequence,s.duration)" />
                      <strong :class="s.ok ? 'text-success' : 'text-destructive'">{{ s.ok ? '成功' : s.error || '失败' }}</strong> <span v-if="!s.ok">{{ hint(s.error) }}</span>
                    </li></ol>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </template>
    </template>
  </section>
</template>

<style scoped>
.traffic { min-width: 0 }
label { display: grid; gap: .25rem; font-size: 12px }
input,select { border: 1px solid hsl(var(--border)); padding: .3rem .5rem; border-radius: 6px; background: white; min-width: 0 }
input { width: 175px }
dl { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin: 14px 0 4px }
dt,small { color: hsl(var(--muted-foreground)); font-size: 12px; font-weight: 400 }
dd { font-size: 20px; font-weight: 600; font-variant-numeric: tabular-nums; margin: 3px 0 }
table { width: 100%; text-align: left; font-size: 13px; white-space: nowrap }
td,th { border-bottom: 1px solid hsl(var(--border)); padding: 7px 10px }
@media(max-width: 920px) { dl { grid-template-columns: repeat(2,minmax(0,1fr)) } small { display:block } }
</style>
