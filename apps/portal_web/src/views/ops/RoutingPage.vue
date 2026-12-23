<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import ActionDialog from '../../staff/ActionDialog.vue'
import HierarchyLimits from './HierarchyLimits.vue'
import RouteBindings from './personal/RouteBindings.vue'
import RoutingSimulation from './RoutingSimulation.vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import { RouterLink } from 'vue-router'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { useStaff } from '../../staff/perms'
import { formatTime } from '../../format'
import SemanticConsent from './SemanticConsent.vue'
type Policy = Required<Schemas['RoutingPolicy']>
type Version = Schemas['RoutingVersion']
const strategies: Record<Policy['strategy'], string> = {
  'simple-shuffle': '加权随机', 'least-busy': '最少并发', 'latency-based-routing': '最低延迟',
  'cost-based-routing': '最低成本', 'usage-based-routing': '剩余用量 v1', 'usage-based-routing-v2': '剩余用量 v2'
}
const profiles = { economy: '省钱', quality: '质量优先', balanced: '均衡' }
const errors: Record<Schemas['RouteRetry']['error'], string> = {
  TimeoutErrorRetries: '请求超时', RateLimitErrorRetries: '请求限流', ServiceUnavailableErrorRetries: '服务不可用',
  InternalServerErrorRetries: '上游内部错误', ContentPolicyViolationErrorRetries: '内容策略违规',
  BadRequestErrorRetries: '请求参数错误', AuthenticationErrorRetries: '上游鉴权失败',
  NotFoundErrorRetries: '资源不存在', DefaultRetries: '其他错误'
}
const terminal = ['BadRequestErrorRetries', 'NotFoundErrorRetries', 'AuthenticationErrorRetries', 'ContentPolicyViolationErrorRetries']
const reasons = { fallbacks: '常规错误', context_window_fallbacks: '上下文超限', content_policy_fallbacks: '内容策略违规' }
const borrowerTypes = { team: '团队', key: '令牌', customer_organization: '客户组织' }
const backends = {
  none: ['无变更计划', ''],
  s3: ['S3 对象存储', '配置独立存储桶、区域、服务身份、加密和生命周期规则。'],
  gcs: ['GCS 对象存储', '配置独立存储桶、工作负载身份、加密和生命周期规则。'],
  'redis-semantic': ['Redis 语义缓存', '部署支持向量检索的 Redis、专用索引及已批准的嵌入模型。'],
  'valkey-semantic': ['Valkey 语义缓存', '部署支持向量检索的 Valkey、专用索引及已批准的嵌入模型。'],
  'qdrant-semantic': ['Qdrant 语义缓存', '准备隔离的向量集合、服务身份和匹配维度的嵌入模型。']
}
const labels = { new: '尚未接管', matched: '回读一致', drift: '配置有差异', unavailable: '核验未通过' }
const fieldNames: Record<string,string> = {
  semantic_opt_ins: '语义缓存授权', global_limit: '全局并发', dynamic_loaded: '动态限流回调', dynamic_settings: '动态限流规则',
  routing_strategy: '默认策略', routing_strategy_args: '策略参数', routing_groups: '路由分组',
  allowed_fails: '失败阈值', cooldown_time: '冷却时长', num_retries: '重试次数', timeout: '超时',
  retry_after: '重试间隔', retry_policy: '全局重试', model_group_retry_policy: '模型重试',
  enable_weighted_failover: '加权切换', optional_pre_call_checks: '调用前检查',
  provider_budget_config: '供应商预算', providers: '预算供应商', cache_settings: '响应缓存',
  session_affinity: '会话亲和', enforce_model_rate_limits: '部署限流', cache: '缓存参数', cache_enabled: '缓存开关', ...reasons
}
function describe(key: string) {
  const runtime = key.startsWith('runtime.')
  const name = key.replace(/^runtime\./, '')
  return (runtime ? '进程 · ' : '配置 · ') + (fieldNames[name] ?? name)
}
const { can, me } = useStaff()
const circuitStates = { closed:'正常', open:'熔断', manual:'熔断（需人工）', half_open:'半开待探测', probing:'半开探测中' }
const healthLabels = { healthy: '健康', unhealthy: '异常', partial: '部分异常' }
const client = useQueryClient()
const endpoints: Schemas['EndpointVersion']['endpoint'][] = ['chat/completions', 'completions', 'messages', 'responses', 'embeddings', 'rerank', 'images/generations', 'audio/transcriptions']
function addVersion(p: Policy) {
  const rows = p.admission.endpoints ??= []
  const endpoint = endpoints.find(path => !rows.some(r => r.endpoint === path))
  if (endpoint) rows.push({endpoint, v2:'off', tenants:[], sunset:null, retire:false})
}
function setSunset(rule: Schemas['EndpointVersion'], event: Event) {
  rule.sunset = (event.target as HTMLInputElement).value || null
}
const dimensions = {tenant:'租户或部门', key:'令牌', ip:'来源 IP', model:'入口模型'}
const scopeNames = Object.keys(dimensions) as (keyof typeof dimensions)[]
const projects = useQuery({
  queryKey: ['routing-projects'],
  queryFn: () => unwrap(api.GET('/api/v1/gateway/keys', {params:{query:{offset:0}}})),
  retry: false
})
const projectChoices = computed(() => projects.data.value?.projects ?? {})
function addScope(p: Policy) {
  const rows = p.admission.scopes ??= []
  const next = scopeNames.find(name => !rows.some(r => r.scope === name))
  if (next) rows.push({scope:next, rpm:0, tpm:0, parallel:0})
}
function addProject(p: Policy) {
  const rows = p.admission.projects ??= []
  const next = Object.keys(projectChoices.value).find(id => !rows.some(r => r.project === id))
  if (next) rows.push({project:next, daily_micros:1000000})
}
const draft = ref<Policy>()
const queryKey = ['routing']
const query = useQuery({
  queryKey, queryFn: () => unwrap(api.GET('/api/v1/routing')),
  refetchInterval: q => q.state.data?.policy.admission?.breaker_percent && !draft.value ? 5000 : false,
  retry: false, refetchOnWindowFocus: false, refetchOnReconnect: false
})
const board = computed(() => query.data.value)
const policy = computed(() => draft.value ?? board.value?.policy as Policy | undefined)
const ineligibleModels = computed(() => {
  const plan = policy.value?.cost_plan
  if (!plan?.floor) return []
  const scores = new Map(plan.channels?.map(row => [row.channel, row.quality]))
  const ready = board.value?.deployments.filter(row => row.ready) ?? []
  const eligible = new Set(ready.filter(row => (scores.get(row.name) ?? 0) >= plan.floor!).map(row => row.model))
  return [...new Set(ready.map(row => row.model))].filter(model => !eligible.has(model))
})
const note = ref('')
const restoring = ref<number>()
const previous = ref(0)
const observed = ref('')
const editable = computed(() => !!draft.value && restoring.value === undefined)
const published = ref(false)
const notice = ref('')
const report = ref<Schemas['RoutingSimulation']>()
const heading = ref<HTMLElement>()
const form = ref<HTMLElement>()
const options = computed(() => {
  const rows = board.value?.deployments ?? []
  const blocked = new Set(rows.filter(d => !d.ready).map(d => d.model))
  const ready = rows.filter(d => !blocked.has(d.model))
  return {
    models: [...new Set(ready.map(d => d.model))],
    chat: [...new Set(ready.filter(d => d.kind.endsWith('_chat')).map(d => d.model))],
    providers: [...new Set(ready.map(d => d.provider))]
  }
})
function edit(version?: Version) {
  const current = board.value!
  previous.value = current.revision
  observed.value = current.observed
  restoring.value = version?.revision
  draft.value = JSON.parse(JSON.stringify(version?.policy ?? current.policy))
  note.value = ''
  published.value = false
  notice.value = ''
  save.reset()
  form.value?.scrollIntoView({ block: 'start' })
}
function cancel() {
  draft.value = undefined
  restoring.value = undefined
  save.reset()
}
const preview = useMutation({
  mutationFn: () => unwrap(api.POST('/api/v1/routing/simulate', { body: {
    previous: previous.value, observed: observed.value, note: note.value.trim(),
    ...(restoring.value ? { restore: restoring.value } : { policy: draft.value! })
  } })),
  onSuccess(value) { report.value = value }
})
function update(value: Schemas['RoutingBoard']) {
  client.setQueryData(queryKey, value)
  heading.value?.scrollIntoView({ block: 'start' })
}
const save = useMutation({
  mutationFn: () => unwrap(api.POST('/api/v1/routing/submit', {
    body: { simulation_id: report.value!.simulation_id }
  })),
  onSuccess(value) {
    notice.value = '已提交审批。请另一名网关管理员在此页复核后发布。'
    draft.value = undefined
    restoring.value = undefined
    update(value)
  }
})
const busy = computed(() => preview.isPending.value || save.isPending.value)
watch([draft, note], () => {
  report.value = undefined
  preview.reset()
  save.reset()
}, { deep: true, flush: 'sync' })
async function decide(item: Schemas['RoutingSimulation'], approve: boolean, reason: string) {
  const body = { simulation_id: item.simulation_id, note: reason }
  const value = approve
    ? await unwrap(api.PUT('/api/v1/routing', { body }))
    : await unwrap(api.POST('/api/v1/routing/reject', { body }))
  published.value = approve
  notice.value = approve ? '' : item.actor === me.data.value?.subject ? '已撤回变更。' : '已驳回变更。'
  update(value)
}
function switchStrategy(p: Policy) {
  if (p.strategy !== 'simple-shuffle') p.weighted = false
  if (p.strategy !== 'latency-based-routing') p.latency_percent = 0
}
function addRating(p: Policy) {
  const ratings = p.cost_plan.channels ??= []
  const next = board.value?.deployments.find(d => d.ready && !ratings.some(r => r.channel === d.name))
  if (next) ratings.push({channel: next.name, quality: 0, retry_percent: 0})
}
function addCostRule(p: Policy) {
  const rules = p.cost_plan.rules ??= []
  const model = options.value.models[0]
  let priority = 100
  while (rules.some(r => r.priority === priority)) priority--
  if (model) rules.push({priority, model, remaining_below:0, min_inputs:0, action:'prefer', targets:[], rollout:0, profile:null, tags:[], max_cost_micros:0})
}
function expose(p: Policy, name: string, first?: string) {
  const routes=p.admission.chat_aliases??={}
  if(first) routes[name]=first
  else delete routes[name]
}
function newGroup(p: Policy) {
  p.groups.push({ name: '', strategy: 'priority', members: [] })
}
function newFallback(p: Policy) {
  p.fallback.push({ kind: 'fallbacks', source: options.value.chat[0]!, targets: [] })
}
function newBudget(p: Policy) {
  p.budgets.push({ provider: options.value.providers.find(v => !p.budgets.some(b => b.provider === v))!, daily: 100 })
}
</script>

<template>
  <section ref="heading" class="routing flex flex-col gap-4 text-sm min-w-0">
    <header class="bar">
      <div><h1>网关配置中心</h1><p>全局策略影响所有租户。变更、同步和恢复均需先仿真，再由另一名管理员审批。</p></div>
      <div class="actions">
        <SButton variant="outline" :disabled="!!draft" :loading="query.isFetching.value" @click="published = false; notice = ''; query.refetch()">重新核对</SButton>
        <SButton v-if="can('integration:manage') && board && !draft" :disabled="query.isFetching.value" @click="edit()">编辑策略</SButton>
      </div>
    </header>
    <RouteBindings :routes="board?.internal_routes"/>
    <SAlert v-if="query.isError.value" color="destructive" :description="errorText(query.error.value)" />
    <template v-if="board && policy">
      <section class="work-panel status" aria-label="网关核验">
        <div><p>门户版本</p><strong>{{ board.revision ? '#' + board.revision : '建议初始值' }}</strong></div>
        <div><p>网关状态</p><strong :class="board.state">{{ labels[board.state] }}</strong></div>
        <div><p>上下文预检</p><strong>{{ board.preflight === null ? '未核验' : board.preflight ? '已开启' : '未开启' }}</strong></div>
        <div><p>最近核对</p><strong>{{ formatTime(board.checked_at) }}</strong></div>
      </section>
      <div class="actions related">
        <RouterLink to="/admin/gateway">护栏与策略绑定</RouterLink>
        <RouterLink to="/admin/key-policies">密钥策略与令牌限流</RouterLink>
        <RouterLink v-if="can('channel:read')" to="/admin/channels">渠道健康与部署限额</RouterLink>
        <RouterLink v-if="can('customer_org:read')" to="/admin/customer-orgs">客户与团队配额</RouterLink>
        <RouterLink v-if="can('audit:read')" to="/admin/system/audit">审计日志</RouterLink>
      </div>
      <p v-if="notice" role="status">{{ notice }}</p>
      <p v-if="published" role="status" :class="{unavailable: board.state !== 'matched'}">已保存修订 #{{ board.revision }}。{{ board.state === 'matched' ? '本次采样的网关进程已加载。' : '尚未确认生效，请查看下方提示。' }}</p>
      <SAlert v-if="board.issues.length" color="destructive" :description="board.issues.join('。')" />
      <div v-if="board.differences.length" class="warning">
        <b>待核对字段</b>
        <p>{{ board.differences.map(describe).join('、') }}</p>
        <p>等待代理同步后重新核对。若差异持续，请检查扩展版本和网关日志，确认配置归属后可从历史版本重新同步。</p>
      </div>
      <p v-if="!board.revision" class="warning">当前显示建议初始值。首次发布会覆盖全局路由规则，请先核对已有策略。</p>

      <section v-if="board.pending.length" class="work-panel block-panel">
        <h2>待审批变更 · {{ board.pending.length }}</h2>
        <article class="rule" v-for="item in board.pending" :key="item.simulation_id">
          <div class="bar">
            <strong>{{ item.note }}</strong>
            <p>{{ item.actor }} · {{ formatTime(item.at) }}</p>
          </div>
          <RoutingSimulation :report="item" />
          <p v-if="item.observed !== board.observed" class="warning">网关配置或渠道已变化，请撤回或驳回后重新仿真。</p>
          <div v-if="can('integration:manage') && !draft" class="actions">
            <ActionDialog v-if="item.actor === me.data.value?.subject" label="撤回变更"
              :description="'撤回仿真 #' + item.simulation_id + ' 的待审变更。'"
              :action="reason => decide(item, false, reason)" />
            <template v-else>
              <ActionDialog label="批准并发布" variant="solid" :disabled="item.observed !== board.observed"
                :description="'将仿真 #' + item.simulation_id + ' 的策略下发至网关，影响所有租户。请核对差异和候选渠道。'"
                field="审批意见" confirm-text="确认发布" :action="reason => decide(item, true, reason)" />
              <ActionDialog label="驳回变更" :description="'驳回仿真 #' + item.simulation_id + ' 的变更。'"
                :action="reason => decide(item, false, reason)" />
            </template>
          </div>
        </article>
      </section>
      <section class="work-panel block-panel">
        <h2>运行状态</h2>
        <div class="fields">
          <div><p>全局并发水位</p><strong>{{ board.active_limit ? (board.in_flight ?? '未上报') + ' / ' + board.active_limit : board.preflight === null ? '未上报' : '未设上限' }}</strong></div>
          <div><p>排队 / 拒绝请求</p><strong>{{ board.queued ?? '未上报' }} / {{ board.rejected ?? '未上报' }}</strong></div>
          <div><p>会话亲和</p><strong>{{ board.affinity_shared == null ? board.policy.sticky ? '未上报' : '关闭' : board.affinity_shared ? '共享存储' : '仅本进程' }}</strong><span v-if="board.affinity_ttl"> · {{ board.affinity_ttl }} 秒</span></div>
          <div><p>本进程入口等待</p><strong>{{ board.waiting ?? '未上报' }}</strong></div>
          <div><p>计费熔断</p><strong :class="{unavailable: board.billing_circuit_open}">{{ board.billing_circuit_open === null ? '未上报' : board.billing_circuit_open ? '已熔断' : '未熔断' }}</strong></div>
          <div><p>渠道冷却</p><strong>{{ board.deployments.some(d => d.cooldown === null) ? '未上报' : board.deployments.filter(d => d.cooldown).length + ' / ' + board.deployments.length }}</strong></div>
        </div>
        <template v-if="board.policy.admission?.breaker_percent">
          <h2>共享熔断状态</h2>
          <p>恢复后 10 分钟内再次熔断会暂停自动回切，并通知值班人员。排障后由渠道管理员处理工单，冷却结束后仅放行一次探测。</p>
          <p v-if="!board.circuits">尚未回读熔断状态，请核对网关策略同步及 Valkey 连接。</p>
          <p v-else-if="!Object.keys(board.circuits).length">暂无可监控的公开渠道。</p>
          <div v-else class="overflow-auto">
            <table class="w-full whitespace-nowrap text-left">
              <thead><tr>
                <th>渠道</th><th>状态</th><th>故障 / 样本</th><th>剩余秒数 / 处置</th><th>最近熔断</th><th>最近探测</th><th>最近恢复</th>
              </tr></thead>
              <tbody><tr v-for="(c, name) in board.circuits" :key="name">
                <td>{{ name }}</td><td :class="{unavailable: c.state !== 'closed'}">{{ circuitStates[c.state] }}</td>
                <td>{{ c.failures }} / {{ c.samples }}</td><td>
                  <RouterLink v-if="c.state === 'manual' && can('channel:read')" :to="{path:'/admin/channels', query:{guard:name}}">查看工单</RouterLink>
                  <template v-else>{{ c.state === 'manual' ? '等待人工处置' : c.seconds }}</template>
                </td>
                <td>{{ formatTime(c.opened) }}</td><td>{{ formatTime(c.probed) }}</td><td>{{ formatTime(c.recovered) }}</td>
              </tr></tbody>
            </table>
          </div>
        </template>
        <div v-for="usage in board.spend" :key="usage.provider" class="bar">
          <b>{{ usage.provider }} · 实际用量 {{ usage.spend }} / {{ usage.daily }} 元</b>
          <progress :max="usage.daily" :value="usage.spend" :aria-label="usage.provider + ' 日预算用量'" />
        </div>
        <p v-if="!board.spend.length">{{ board.policy.budgets?.length ? '供应商用量未上报。' : '尚未配置供应商日预算。' }}</p>
      </section>
      <form ref="form" class="flex flex-col gap-4" @submit.prevent="report ? save.mutate() : preview.mutate()">
        <div v-if="restoring" class="warning">正在预览修订 #{{ restoring }}。确认后将以此配置创建新版本。</div>
        <fieldset :disabled="!editable || busy" class="work-panel block-panel">
          <h2>负载均衡</h2>
          <div class="fields">
            <label>默认策略<select v-model="policy.strategy" @change="switchStrategy(policy)"><option v-for="(text,key) in strategies" :key="key" :value="key" :disabled="board.production && key.startsWith('usage-')">{{ text }}</option></select></label>
            <label v-if="policy.strategy === 'latency-based-routing'">延迟容差（%）<input v-model.number="policy.latency_percent" type="number" min="0" max="100" required /></label>
            <label>请求超时（秒）<input v-model.number="policy.timeout" type="number" min="1" max="600" required /></label>
            <label>允许失败次数<input v-model.number="policy.allowed_fails" type="number" min="0" max="100" required /></label>
            <label>冷却时长（秒）<input v-model.number="policy.cooldown" type="number" min="1" max="3600" required /></label>
            <label>同组重试次数<input v-model.number="policy.retries" type="number" min="0" max="5" required /></label>
            <label>最短重试间隔（秒）<input v-model.number="policy.retry_after" type="number" min="0" max="60" required /></label>
          </div>
          <div class="bar subsection"><h2>超时与故障切换</h2></div>
          <div class="fields">
            <label>跨渠道总尝试上限<input type="number" min="1" max="32" v-model.number="policy.admission.max_attempts" required /></label>
            <label>连接时限（毫秒）<input type="number" min="0" :max="policy.timeout * 1000" v-model.number="policy.admission.connect_ms" required /></label>
            <label>首包时限（毫秒）<input type="number" min="0" :max="policy.timeout * 1000" v-model.number="policy.admission.first_token_ms" required /></label>
            <label>共享熔断故障率（%）<input type="number" min="0" max="100" v-model.number="policy.admission.breaker_percent" required /></label>
            <label>熔断样本数<input type="number" min="2" max="100" v-model.number="policy.admission.breaker_samples" required /></label>
          </div>
          <p>总尝试包含首次、重试和跨模型降级。连接时限按上游 SDK 支持情况生效。首包时限从入口算至收到第一块流式响应。两项填 0 均沿用请求总时限。</p>
          <p>故障率填 0 关闭共享熔断。启用后，最近指定数量的调用中超时、限流、连接失败和服务端错误占比达到阈值，渠道进入冷却。冷却结束后仅放行一次探测，成功恢复，否则重新冷却。所有副本共用 Valkey，连接失败将拒绝调用。</p>
          <template v-if="policy.strategy === 'cost-based-routing'">
            <div class="bar subsection">
              <h2>成本与质量约束</h2>
              <SButton v-if="editable" size="sm" type="button" variant="outline"
                :disabled="!board.deployments.some(d => d.ready && !policy?.cost_plan.channels?.some(r => r.channel === d.name))"
                @click="addRating(policy)">登记渠道评分</SButton>
            </div>
            <p>按渠道已同步的合同单价估算本次输入和输出上限的费用，再乘以 1 加预期重试率。按档位比较达标渠道。无报价的渠道不参与比价。</p>
            <p>未登记的质量分和重试率按 0 处理。新渠道上架前请核对评分和按次采购费。</p>
            <p role="status" class="text-warning" v-if="ineligibleModels.length">无渠道达到质量底线，调用将被拦截。请登记渠道评分或调整供给。涉及模型 {{ ineligibleModels.join('、') }}</p>
            <div class="fields">
              <label>默认选路档位<select v-model="policy.cost_plan.profile"><option v-for="(label,key) in profiles" :key="key" :value="key">{{ label }}</option></select></label>
              <label>探索流量（%）<input type="number" v-model.number="policy.cost_plan.explore" min="0" max="10" required /></label>
              <label>探索溢价上限（%）<input type="number" v-model.number="policy.cost_plan.premium" min="0" max="100" required /></label>
              <label>质量底线（分）<input type="number" v-model.number="policy.cost_plan.floor" min="0" max="100" required /></label>
            </div>
            <p>省钱档选择预估费用最低的渠道。质量档先比评分，再比费用。均衡档将评分每低于满分 1 分的渠道比较价上调 1%，不改变结算价。</p>
            <p>探索流量填 0 可关闭。开放后，最多 10% 的首次尝试会随机选择另一个合格渠道，费用不得超过正常首选的溢价上限。请在调用明细核对选择记录。</p>
            <div class="actions switches">
              <label><input type="checkbox" v-model="policy.cost_plan.live_retry" />按近期故障调整重试率</label>
            </div>
            <p>开启后，统计本分钟和上一分钟各渠道成功及可重试故障次数（如超时、限流、服务端异常）。合计至少 10 次时，使用故障占比替代登记的重试率。样本不足或读取失败时沿用登记值。此估算仅用于选路。</p>
            <div v-for="(rating,index) in policy.cost_plan.channels" :key="index" class="fields rule">
              <label>评分渠道<select v-model="rating.channel">
                <option v-for="d in board.deployments.filter(d => d.ready)" :key="d.name" :value="d.name">{{ d.name }} · {{ d.model }}</option>
              </select></label>
              <label>质量评分<input type="number" v-model.number="rating.quality" min="0" max="100" required /></label>
              <label>预期重试率（%）<input type="number" v-model.number="rating.retry_percent" min="0" max="100" required /></label>
              <SButton v-if="editable" size="sm" type="button" variant="ghost" @click="policy.cost_plan.channels?.splice(index, 1)">移除评分</SButton>
            </div>
            <div class="bar subsection">
              <h2>条件选路</h2>
              <SButton v-if="editable" size="sm" type="button" variant="outline" :disabled="!options.models.length || (policy.cost_plan.rules?.length ?? 0) >= 64" @click="addCostRule(policy)">添加选路规则</SButton>
            </div>
            <p>按优先级从 100 到 1 判断，首条满足全部条件且已放量的规则生效。无匹配时使用默认选路档位。仅比较这个模型的健康、质量达标且已有报价的渠道。</p>
            <p>仅匹配由管理员签发的令牌标签。多个标签必须全部命中。单请求成本上限以微元计，填 0 不设上限。需要严格限制时，请同时核对降级链的策略和放量比例。</p>
            <p>输入下限按估算 Token 数计算。预算条件按内控请求命中的各层额度中最低的剩余比例判断，包含在途预留。命中放量规则或调额后恢复时，在部门页通知管理员，无法读取时跳过该条件所在规则。填 0 可关闭相应条件。</p>
            <p>优先使用目标渠道时，如均不可选则按档位选择其他合格渠道。仅限目标渠道时，如均不可选则本模型没有候选，仍可按已有降级链切换模型。</p>
            <p>放量比例为 0 时只记录模拟结果，100 时全部应用。中间值按请求随机放量，未放量时记录最高优先级的模拟结果，继续匹配已放量的规则。发布后可在调用明细中对照。</p>
            <div class="rule" v-for="(rule,index) in policy.cost_plan.rules" :key="index">
              <div class="fields">
                <label>规则优先级<input type="number" min="1" max="100" required v-model.number="rule.priority" /></label>
                <label>匹配模型<select v-model="rule.model" @change="rule.targets = []">
                  <option v-for="m in options.models" :key="m" :value="m">{{ m }}</option>
                </select></label>
                <label>输入下限（Token）<input type="number" min="0" max="100000000" required v-model.number="rule.min_inputs" /></label>
                <label>剩余预算低于（%）<input type="number" min="0" max="100" required v-model.number="rule.remaining_below" /></label>
                <label>命中档位<select v-model="rule.profile">
                  <option :value="null">使用默认档位</option>
                  <option v-for="(label,key) in profiles" :key="key" :value="key">{{ label }}</option>
                </select></label>
                <label>单请求成本上限（微元）<input v-model.number="rule.max_cost_micros" type="number" min="0" max="1000000000000" required /></label>
                <label>命中动作<select v-model="rule.action">
                  <option value="prefer">优先使用目标渠道</option><option value="restrict">仅限目标渠道</option>
                </select></label>
                <label>放量比例（%）<input type="number" min="0" max="100" required v-model.number="rule.rollout" /></label>
              </div>
              <div class="actions switches">
                <SButton v-if="editable" type="button" size="sm" variant="outline" :disabled="(rule.tags?.length ?? 0) >= 20" @click="(rule.tags ??= []).push('')">添加令牌标签</SButton>
                <div v-for="(_,i) in rule.tags" :key="i" class="actions">
                  <label>匹配标签<input v-if="rule.tags" v-model.trim="rule.tags[i]" required pattern="[a-zA-Z0-9_.\-]{1,64}" maxlength="64" placeholder="如 domestic" /></label>
                  <SButton v-if="editable" type="button" size="sm" variant="ghost" @click="rule.tags?.splice(i,1)">移除匹配标签</SButton>
                </div>
              </div>
              <div class="actions switches">
                <span>目标渠道（至少一个）</span>
                <label v-for="d in board.deployments.filter(d => d.model === rule.model && d.ready)" :key="d.name">
                  <input type="checkbox" v-model="rule.targets" :value="d.name" :aria-label="'规则渠道 ' + d.name" />{{ d.name }}
                </label>
                <SButton v-if="editable" size="sm" type="button" variant="ghost" @click="policy.cost_plan.rules?.splice(index,1)">移除选路规则</SButton>
              </div>
            </div>
          </template>
          <div class="actions switches">
            <label><input v-model="policy.sticky" type="checkbox" />会话亲和</label>
            <label><input v-model="policy.weighted" type="checkbox" :disabled="policy.strategy !== 'simple-shuffle'" />加权切换</label>
            <label><input v-model="policy.enforce_limits" type="checkbox" />预检部署 RPM / TPM</label>
          </div>
          <p>延迟容差按最快渠道的延迟计算，调高后可让更多近似渠道参与分流。失败次数超过阈值时渠道进入冷却，冷却结束后重新参与候选。预检开启后会先核对部署的请求和 Token 限额。</p>
          <p>会话请求请用同一令牌、模型和 metadata.session_id。原渠道不可用时重新选路。跨实例保持亲和需回读为共享存储。加权切换适用于加权随机策略。请求超时覆盖所有尝试和退避。参数、鉴权、资源不存在、内容拦截均不重试。</p>
          <p v-if="board.production">生产环境禁止使用按用量路由，分组同样受限。</p>
          <p v-else-if="policy.strategy.startsWith('usage-')" class="warning">按用量路由会增加共享计数开销，v1 不支持会话亲和。</p>
        </fieldset>

        <fieldset :disabled="!editable || busy" class="work-panel block-panel">
          <div class="bar"><h2>路由分组</h2>
            <SButton v-if="editable" size="sm" type="button" variant="outline" :disabled="!options.chat.length" @click="newGroup(policy)">添加分组</SButton>
          </div>
          <p>分组按勾选顺序排列。优先级组可将组名作为对话别名，须先按相同顺序配置首选模型的常规降级链。启用后仍校验原模型的令牌权限、上架范围和价格，已启用时请先关闭别名再调整分组。</p>
          <p v-if="!options.chat.length">请先在渠道页面添加并同步公开对话模型。</p>
          <div v-for="(g,i) in policy.groups" :key="i" class="rule">
            <div class="fields">
              <label>组名<input :disabled="!!policy.admission.chat_aliases?.[g.name]" v-model.trim="g.name" required minlength="2" maxlength="63" placeholder="如 chat-primary" /></label>
              <label>组内策略<select :disabled="!!policy.admission.chat_aliases?.[g.name]" v-model="g.strategy"><option value="priority">按成员优先级</option><option v-for="(text,key) in strategies" :key="key" :value="key" :disabled="board.production && key.startsWith('usage-')">{{ text }}</option></select></label>
            </div>
            <div v-if="editable" class="actions switches">
              <label v-for="model in options.chat" :key="model"><input :disabled="!!policy.admission.chat_aliases?.[g.name]" v-model="g.members" type="checkbox" :value="model" :aria-label="'组成员 ' + model" />{{ model }}</label>
            </div>
            <label v-if="g.strategy==='priority'" class="bar"><input type="checkbox" :checked="!!policy.admission.chat_aliases?.[g.name]" :disabled="!g.name||!g.members.length" @change="expose(policy,g.name,($event.target as HTMLInputElement).checked ? g.members[0] : undefined)" />允许通过组名调用对话接口</label>
            <p v-if="policy.admission.chat_aliases?.[g.name]">对话入口 {{g.name}} · 首选 {{g.members[0]}} · 支持 OpenAI 兼容 chat/completions，响应保留实际模型。</p>
            <div class="bar"><b>{{ g.members.join(' → ') || '请选择成员' }}</b><SButton v-if="editable" size="sm" type="button" variant="ghost" @click="expose(policy,g.name);policy.groups.splice(i,1)">移除分组</SButton></div>
          </div>
          <div class="bar subsection"><h2>跨模型降级</h2>
            <SButton v-if="editable" size="sm" type="button" variant="outline" :disabled="options.chat.length < 2" @click="newFallback(policy)">添加降级</SButton>
          </div>
          <p>按勾选顺序尝试目标模型。目标仍须通过令牌权限和预算检查，禁止配置环路。</p>
          <div v-for="(f,i) in policy.fallback" :key="i" class="rule">
            <div class="fields">
              <label>触发条件<select v-model="f.kind"><option v-for="(text,key) in reasons" :key="key" :value="key">{{ text }}</option></select></label>
              <label>来源模型<select v-model="f.source" @change="f.targets = []"><option v-for="m in options.chat" :key="m">{{ m }}</option></select></label>
            </div>
            <div v-if="editable" class="actions switches"><label v-for="m in options.chat.filter(item => item !== f.source)" :key="m"><input v-model="f.targets" type="checkbox" :value="m" :aria-label="'降级目标 ' + m" />{{ m }}</label></div>
            <div class="bar"><b>{{ [f.source, ...f.targets].join(' → ') }}</b><SButton v-if="editable" size="sm" type="button" variant="ghost" @click="policy.fallback.splice(i,1)">移除降级</SButton></div>
          </div>
          <label>最终兜底话术<input v-model.trim="policy.admission.fallback_text" maxlength="300" placeholder="留空时向调用方返回错误" /></label>
          <p>仅对非流式普通对话生效。上游可重试故障耗尽机会后，返回 HTTP 200、零用量和固定回复，响应头 X-Shuheng-Fallback 为 static。工具、结构化输出、参数错误、预算和审核拒绝保留错误。</p>
          <div class="bar subsection"><h2>按异常重试</h2>
            <SButton v-if="editable" size="sm" type="button" variant="outline" @click="policy.retry_rules.push({ model: null, error: 'TimeoutErrorRetries', count: 1 })">添加重试</SButton>
          </div>
          <p v-if="!policy.retry_rules.length">未设置例外规则，使用同组重试次数。</p>
          <div v-for="(r,i) in policy.retry_rules" :key="i" class="rule fields">
            <label>适用模型<select v-model="r.model"><option :value="null">全局</option><option v-for="m in options.models" :key="m">{{ m }}</option></select></label>
            <label>异常类型<select v-model="r.error" @change="terminal.includes(r.error) && (r.count = 0)"><option v-for="(text,key) in errors" :key="key" :value="key">{{ text }}</option></select></label>
            <label>异常重试次数<input v-model.number="r.count" type="number" min="0" :max="terminal.includes(r.error) ? 0 : 5" required /></label>
            <SButton v-if="editable" size="sm" type="button" variant="ghost" @click="policy.retry_rules.splice(i,1)">移除重试</SButton>
          </div>
        </fieldset>

        <fieldset :disabled="!editable || busy" class="work-panel block-panel">
          <div class="bar"><h2>密钥签发规则</h2></div>
          <p>审批后对新令牌生效。已有令牌保留原值，调整时检查上限。RPM 限制每分钟请求数，TPM 限制每分钟 Token 数，并发上限限制同时进行的请求数。填 0 表示不设该项上限。</p>
          <p>命名规范限制别名，可要求以字母开头且长度为 3 到 64 位。固定前缀也计入长度，留空表示不要求前缀。启用摘要后，上游 user 字段只接收令牌 ID 的摘要，便于按令牌区分调用。</p>
          <div class="fields">
            <label>令牌命名规范<select v-model="policy.key_rules.style">
              <option value="free">沿用各入口规则</option>
              <option value="slug">小写字母开头，可含数字和短横线，3 至 64 位</option>
              <option value="ascii">字母开头，可含数字、点、下划线和短横线，3 至 64 位</option>
            </select></label>
            <label>固定前缀<input v-model.trim="policy.key_rules.prefix" maxlength="24" placeholder="可留空" /></label>
            <label>单令牌 RPM 上限<input v-model.number="policy.key_rules.rpm" type="number" min="0" max="10000000" required /></label>
            <label>单令牌 TPM 上限<input v-model.number="policy.key_rules.tpm" type="number" min="0" max="2000000000" required /></label>
            <label>单令牌并发上限<input v-model.number="policy.key_rules.parallel" type="number" min="0" max="100000" required /></label>
            <div class="switches"><label><input v-model="policy.key_rules.pseudonym" type="checkbox" />用令牌 ID 摘要替换上游 user</label></div>
          </div>
        </fieldset>
        <HierarchyLimits v-if="can('integration:manage')" :limits="policy.admission" :editable="editable && !busy" :revision="board.revision"/>
        <fieldset :disabled="!editable || busy" class="work-panel block-panel">
          <div class="bar"><h2>接口版本与请求幂等</h2>
            <SButton v-if="editable" size="sm" type="button" variant="outline"
              :disabled="policy.admission.endpoints?.length === endpoints.length" @click="addVersion(policy)">登记接口</SButton>
          </div>
          <p>v1 默认保持开放。v2 使用相同的请求格式、权限和计费流程，默认关闭。可先为指定部门或客户组织试用，再向全部门户令牌开放。弃用公告会在 v1 响应头返回 Sunset 日期，可选择到期按 UTC 零点停用并返回 410，停用前必须全面开放 v2。</p>
          <div v-for="(version,i) in policy.admission.endpoints" :key="i" class="rule">
            <div class="fields">
              <label>接口路径<select v-model="version.endpoint" aria-label="接口路径">
                <option v-for="path in endpoints" :key="path" :value="path">/v1/{{ path }}</option>
              </select></label>
              <label>v2 开放范围<select v-model="version.v2" aria-label="v2 开放范围">
                <option value="off">关闭</option><option value="pilot">限定试用</option><option value="all">全部门户令牌</option>
              </select></label>
              <label>v1 预计弃用日期<input type="date" :value="version.sunset ?? ''" @input="setSunset(version, $event)" /></label>
            </div>
            <div class="switches"><label><input type="checkbox" v-model="version.retire" :disabled="!version.retire && (!version.sunset || version.v2 !== 'all')" />到期停用 v1</label></div>
            <template v-if="version.v2 === 'pilot'">
              <div v-for="(_,j) in version.tenants" :key="j" class="fields">
                <label>部门或客户组织 ID<input v-if="version.tenants" v-model.trim="version.tenants[j]" required maxlength="36" placeholder="填写主体 UUID" /></label>
                <SButton v-if="editable" type="button" size="sm" variant="ghost" @click="version.tenants?.splice(j,1)">移除试用主体</SButton>
              </div>
              <SButton v-if="editable" type="button" size="sm" variant="outline" @click="version.tenants?.push('')">添加试用主体</SButton>
            </template>
            <SButton v-if="editable" type="button" size="sm" variant="ghost" @click="policy.admission.endpoints?.splice(i,1)">移除接口登记</SButton>
          </div>
          <div class="fields">
            <label>默认输出上限（Token）<input type="number" v-model.number="policy.admission.default_output" min="0" max="1000000" required /></label>
            <label>幂等窗口（秒）<input type="number" v-model.number="policy.admission.idempotency_seconds" min="60" max="86400" required /></label>
          </div>
          <p>对已接管对话模型，客户端未提供上限时按此值补齐，并参加上下文窗口校验和预扣。填 0 保留原有行为。</p>
          <p>门户令牌调用时可携带 Idempotency-Key。相同密钥、幂等键、路径和正文重试将返回 409 与原请求状态，不重复执行。更换请求内容须更换幂等键。窗口从请求结束计时。</p>
          <div class="bar subsection"><h2>项目日预算</h2>
            <SButton v-if="editable" size="sm" type="button" variant="outline"
              :disabled="!Object.keys(projectChoices).some(id => !policy?.admission.projects?.some(p => p.project === id))"
              @click="addProject(policy)">添加项目预算</SButton>
          </div>
          <p>同一内控项目的全部令牌共享日预算，北京时间零点重置。每次部署按输入字节数、显式输出上限和渠道合同价预留。无报价时拒绝，未返回用量时保留预留额。</p>
          <p v-if="!Object.keys(projectChoices).length">没有可配置的内控项目，请先核对部门与项目权限。</p>
          <div v-for="(budget,i) in policy.admission.projects" :key="i" class="fields rule">
            <label>预算项目<select v-model="budget.project" required>
              <option v-if="!projectChoices[budget.project]" :value="budget.project">{{ budget.project }}</option>
              <option v-for="(name,id) in projectChoices" :value="id" :key="id">{{ name }}</option>
            </select></label>
            <label>项目日上限（微元）<input v-model.number="budget.daily_micros" type="number" min="1" max="1000000000000000" required />
              折合 {{ (budget.daily_micros / 1000000).toFixed(6) }} 元</label>
            <SButton v-if="editable" type="button" size="sm" variant="ghost" @click="policy.admission.projects?.splice(i,1)">移除项目预算</SButton>
          </div>
          <div class="bar subsection"><h2>入口限流</h2>
            <SButton v-if="editable" size="sm" type="button" variant="outline"
              :disabled="policy.admission.scopes?.length === 4" @click="addScope(policy)">添加限流维度</SButton>
          </div>
          <p>按所选维度分别对每个主体计数，同一请求须满足所有限制。每分钟 Token 计入估算输入与请求输出上限。各项填 0 表示不限。</p>
          <div v-for="(limit,i) in policy.admission.scopes" :key="i" class="fields rule">
            <label>限流维度<select aria-label="限流维度" v-model="limit.scope">
              <option v-for="(name,id) in dimensions" :value="id" :key="id">{{ name }}</option>
            </select></label>
            <label>每分钟请求上限<input type="number" min="0" max="10000000" required v-model.number="limit.rpm" /></label>
            <label>每分钟 Token 上限<input type="number" min="0" max="2000000000" required v-model.number="limit.tpm" /></label>
            <label>维度并发上限<input type="number" min="0" max="100000" required v-model.number="limit.parallel" /></label>
            <SButton v-if="editable" type="button" size="sm" variant="ghost" @click="policy.admission.scopes?.splice(i,1)">移除限流维度</SButton>
          </div>
          <div class="fields">
            <label>维度并发排队上限（毫秒）<input type="number" min="0" max="30000" v-model.number="policy.admission.wait_ms" required /></label>
          </div>
          <p>并发满时填 0 立即拒绝，正数最多等待 30 秒。排队计入总时限，频率和全局并发超限始终立即拒绝。</p>
          <div class="bar subsection"><h2>全局并发与动态限流</h2>
            <RouterLink to="/admin/key-policies" class="text-primary">设置令牌限流 →</RouterLink>
          </div>
          <div class="fields">
            <label>全局并发上限<input v-model.number="policy.global_limit" type="number" min="0" max="1000000" required /></label>
            <div class="switches"><label><input type="checkbox" v-model="policy.dynamic" />自定义动态分配</label>
              <p>v3 回调{{ board.dynamic_loaded ? '已加载' : '未加载' }}</p>
            </div>
          </div>
          <p>并发设为 0 表示无限制。启用后网关共享 Valkey 槽位，计数服务不可用时暂停接入。</p>
          <template v-if="policy.dynamic">
            <p v-if="!board.dynamic_loaded" class="warning">策略可保存。需部署 dynamic_rate_limiter_v3 回调并重新核对后才生效。</p>
            <div class="fields">
              <label>饱和阈值（%）<input v-model.number="policy.saturation" type="number" min="1" max="100" required /></label>
              <label>超借上限（倍）<input v-model.number="policy.multiple" type="number" min="1" max="20" step="0.1" required /></label>
            </div>
            <div class="actions switches"><b>可借用闲置容量</b>
              <label v-for="(label,id) in borrowerTypes" :key="id"><input v-model="policy.borrow" type="checkbox" :value="id" :aria-label="label + '超借'" />{{ label }}</label>
            </div>
            <div class="actions switches"><b>同优先级内均分</b>
              <label v-for="(label,id) in borrowerTypes" :key="id"><input v-model="policy.split" type="checkbox" :value="id" :aria-label="label + '均分'" />{{ label }}</label>
            </div>
            <p>仅适用于已设 RPM 或 TPM 的模型。未饱和时可借用空闲额度，饱和后按优先级和已配置的主体配额分配。客户组织需在原生网关具备对应身份。</p>
          </template>
          <div class="bar subsection"><h2>供应商日预算</h2>
            <SButton v-if="editable" size="sm" type="button" variant="outline" :disabled="policy.budgets.length >= options.providers.length" @click="newBudget(policy)">添加预算</SButton>
          </div>
          <p>以网关登记的成本价计量，达到上限后避开该供应商。OpenAI 兼容渠道合并计入 openai。多副本计数可能短暂滞后。</p>
          <div v-for="(b,i) in policy.budgets" :key="i" class="rule fields">
            <label>供应商<select v-model="b.provider"><option v-for="item in options.providers" :key="item">{{ item }}</option></select></label>
            <label>日预算（元）<input v-model.number="b.daily" type="number" min="0.01" step="0.01" required /></label>
            <SButton v-if="editable" type="button" variant="ghost" size="sm" @click="policy.budgets.splice(i,1)">移除预算</SButton>
          </div>
          <h2 class="subsection">响应缓存</h2>
          <p>进程后端 {{ board.cache_backend ?? '未加载' }} · {{ board.cache_enabled ? '已启动' : '未启动' }} · TTL {{ board.cache_ttl ?? '—' }} 秒 · {{ board.cache_isolated ? '已设置隔离前缀与单轮限制' : '未确认隔离参数' }}</p>
          <div class="fields">
            <label>缓存后端<select v-model="policy.cache">
              <option v-for="key in board.approved_caches" :value="key" :key="key" :disabled="key !== policy.cache_plan">{{ backends[key as keyof typeof backends]?.[0] }}{{ key === policy.cache_plan ? '' : '（先选择目标）' }}</option>
              <option value="off">关闭</option><option value="local">本地内存</option>
              <option value="redis" :disabled="!board.redis_ready">Redis / Valkey{{ board.redis_ready ? '' : '（未预置）' }}</option>
            </select></label>
            <label v-if="policy.cache !== 'off'">有效期（秒）<input v-model.number="policy.cache_ttl" type="number" min="1" max="86400" required /></label>
          </div>
          <SemanticConsent v-if="policy.cache_plan.endsWith('-semantic')" :customers="board.semantic_customers ?? {}" :editable="editable" :count="board.semantic_opt_ins" :model-value="policy.admission.semantic_customers ?? []" @update:model-value="policy.admission.semantic_customers=$event" />
          <p v-if="board.semantic_metrics">本进程累计 · 语义请求 {{ board.semantic_metrics.queries }} 次 · 命中 {{ board.semantic_metrics.hits }} 次 · 等待同题写入 {{ board.semantic_metrics.waited }} 次 · 等待超时 {{ board.semantic_metrics.timed_out }} 次</p>
          <p v-else-if="policy.cache_plan.endsWith('-semantic')">本进程尚未上报语义缓存统计。</p>
          <p v-if="policy.cache_plan.endsWith('-semantic')">同进程、同一隔离范围内的并发重复问题最多等待 2 秒，再各自查询。等待超时会正常请求上游。相似度须用同义及无关样本校准，阈值过低可能返回无关答案。有效期限制读取，存储清理须另设生命周期。</p>
          <p>仅缓存显式选择 use-cache 的单轮、非流式文本对话，按主体、令牌和模型隔离。使用下游客户身份时跳过缓存。每次发布都会切换缓存命名空间。完整响应命中时返回 X-Shuheng-Cache 为 hit，仅对输入按价目表缓存读取价计费，未填时沿用输入价，按次费照常收取。可在网关协议监控查看命中数。</p>
          <h2 class="subsection">缓存迁移计划</h2>
          <div class="fields">
            <label>目标后端<select v-model="policy.cache_plan">
              <option v-for="(item,key) in backends" :key="key" :value="key">{{ item[0] }}</option>
            </select></label>
            <label v-if="policy.cache_plan.endsWith('-semantic')">相似度阈值（%）<input v-model.number="policy.similarity" type="number" min="70" max="100" required /></label>
          </div>
          <p>先选择目标，核对隔离和留存，再在上方选择已预置的缓存后端并发布。只选目标将保存计划。语义缓存会将问题交给配置的嵌入模型。</p>
          <p v-if="policy.cache_plan !== 'none'" class="warning">
            {{ backends[policy.cache_plan][1] }} {{ policy.cache_plan.endsWith('-semantic') ? '仅评估单轮问答，禁止多轮和工具调用。' : '' }}
            {{ board.approved_caches.includes(policy.cache_plan) ? '部署已登记。发布后请核对进程回读与实际命中。' : '网关未预置此后端，当前仅保存计划。' }}
          </p>
        </fieldset>
        <div v-if="draft" class="work-panel block-panel">
          <label>变更原因<input v-model.trim="note" :disabled="busy" required maxlength="300" placeholder="记录变更目的，请勿填写凭据" /></label>
          <RoutingSimulation v-if="report" :report="report" />
          <SAlert v-if="preview.isError.value" color="destructive" :description="errorText(preview.error.value)" />
          <SAlert v-if="save.isError.value" color="destructive" :description="errorText(save.error.value)" />
          <div class="actions">
            <SButton type="submit" :disabled="!note || busy" :loading="busy">{{ report ? '提交审批' : '运行仿真' }}</SButton>
            <SButton type="button" variant="outline" :disabled="busy" @click="cancel">取消</SButton>
          </div>
        </div>
      </form>
      <section class="work-panel block-panel">
        <div class="bar"><h2>部署优先级与限流</h2><RouterLink v-if="can('channel:read')" to="/admin/channels" class="text-primary">管理渠道 →</RouterLink></div>
        <p>优先级数字越小越先尝试，同级按策略分流。列表展示门户配置及本次采样的冷却状态。</p>
        <div v-if="board.deployments.length" class="overflow-auto">
          <table class="whitespace-nowrap w-full text-left">
            <thead><tr><th>模型</th><th>渠道</th><th>供应商</th><th>优先级</th><th>权重</th><th>RPM</th><th>TPM</th><th>上下文</th><th>最近探测</th><th>冷却状态</th></tr></thead>
            <tbody><tr v-for="d in board.deployments" :key="d.name">
              <td>{{ d.model }}</td><td>{{ d.name }}</td><td>{{ d.provider }}</td><td>{{ d.order }}</td><td>{{ d.weight }}</td>
              <td>{{ d.rpm ?? '—' }}</td><td>{{ d.tpm ?? '—' }}</td><td>{{ d.context ?? '—' }}</td>
              <td>{{ d.health ? healthLabels[d.health] + ' · ' + formatTime(d.health_at) : '未上报' }}</td>
              <td>{{ !d.ready ? '待同步' : d.cooldown === null ? '未回读' : d.cooldown ? '冷却中' : '未冷却' }}</td>
            </tr></tbody>
          </table>
        </div>
        <p v-else>暂无已启用的公开渠道。</p>
      </section>
      <section class="work-panel block-panel">
        <h2>最近 20 次修订</h2>
        <p v-if="!board.history.length">首次发布后可查看和恢复历史版本。</p>
        <div v-for="item in board.history" :key="item.revision" class="bar rule">
          <div><b>#{{ item.revision }} · {{ strategies[item.policy.strategy] }} · {{ item.note }}</b><p v-if="item.applicant">申请人 {{ item.applicant }} · 仿真 #{{ item.simulation_id }} · 审批人 {{ item.actor }} · {{ item.approval_note }}</p>
            <p>{{ item.actor }} · {{ formatTime(item.at) }}</p></div>
          <SButton v-if="can('integration:manage') && !draft" variant="outline" size="sm" @click="edit(item)">{{ item.revision === board.revision ? '重新同步' : '恢复此版' }}</SButton>
        </div>
      </section>
    </template>
  </section>
</template>

<style scoped>
@import "./routing-fields.css";
.routing, form { min-width: 0; scroll-margin-top: 90px; overflow-wrap: anywhere }
.related a { color:hsl(var(--primary)); margin-right:10px }
.related a:hover { text-decoration:underline }
.matched, [role=status] { color: #047857 }
.drift, .unavailable { color:hsl(var(--destructive)) }
.warning { background:#fffaeb; color:#854d0e; border:1px solid #fde6b2; border-radius:8px; padding:12px }
.warning p { color:inherit }
td, th { padding:10px 18px 10px 0; border-bottom:1px solid hsl(var(--border)); font-size:13px }
@media (max-width: 600px) {
  .block-panel, .status { padding:14px }
  .status { grid-template-columns:repeat(2,minmax(0,1fr)) }
  strong { font-size: 13px }
}
</style>
