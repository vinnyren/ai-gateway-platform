<script setup lang="ts">
import { computed, ref } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import { RouterLink } from 'vue-router'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { useStaff } from '../../staff/perms'
import { formatTime } from '../../format'

type Policy = Required<Schemas['RoutingPolicy']>
type Version = Schemas['RoutingVersion']
const strategies: Record<Policy['strategy'], string> = {
  'simple-shuffle': '加权随机', 'least-busy': '最少并发', 'latency-based-routing': '最低延迟',
  'cost-based-routing': '最低成本', 'usage-based-routing': '剩余用量 v1', 'usage-based-routing-v2': '剩余用量 v2'
}
const errors: Record<Schemas['RouteRetry']['error'], string> = {
  TimeoutErrorRetries: '请求超时', RateLimitErrorRetries: '请求限流', ServiceUnavailableErrorRetries: '服务不可用',
  InternalServerErrorRetries: '上游内部错误', ContentPolicyViolationErrorRetries: '内容策略违规',
  BadRequestErrorRetries: '请求参数错误', AuthenticationErrorRetries: '上游鉴权失败',
  NotFoundErrorRetries: '资源不存在', DefaultRetries: '其他错误'
}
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
  global_limit: '全局并发', dynamic_loaded: '动态限流回调', dynamic_settings: '动态限流规则',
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
const { can } = useStaff()
const client = useQueryClient()
const queryKey = ['routing']
const query = useQuery({
  queryKey, queryFn: () => unwrap(api.GET('/api/v1/routing')),
  retry: false, refetchOnWindowFocus: false, refetchOnReconnect: false
})
const board = computed(() => query.data.value)
const draft = ref<Policy>()
const policy = computed(() => draft.value ?? board.value?.policy as Policy | undefined)
const note = ref('')
const restoring = ref<number>()
const previous = ref(0)
const observed = ref('')
const editable = computed(() => !!draft.value && restoring.value === undefined)
const published = ref(false)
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
  save.reset()
  form.value?.scrollIntoView({ block: 'start' })
}
function cancel() {
  draft.value = undefined
  restoring.value = undefined
  save.reset()
}
const save = useMutation({
  mutationFn: () => unwrap(api.PUT('/api/v1/routing', { body: {
    previous: previous.value, observed: observed.value, note: note.value.trim(),
    ...(restoring.value ? { restore: restoring.value } : { policy: draft.value! })
  } })),
  onSuccess(value) {
    client.setQueryData(queryKey, value)
    draft.value = undefined
    restoring.value = undefined
    published.value = true
    heading.value?.scrollIntoView({ block: 'start' })
  }
})
function switchStrategy(p: Policy) {
  if (p.strategy !== 'simple-shuffle') p.weighted = false
  if (p.strategy !== 'latency-based-routing') p.latency_percent = 0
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
      <div><h1>路由与容错</h1><p>全局策略影响所有租户。分组和降级仅可引用已同步的公开对话模型。</p></div>
      <div class="actions">
        <SButton variant="outline" :disabled="!!draft" :loading="query.isFetching.value" @click="published = false; query.refetch()">重新核对</SButton>
        <SButton v-if="can('integration:manage') && board && !draft" :disabled="query.isFetching.value" @click="edit()">编辑策略</SButton>
      </div>
    </header>
    <SAlert v-if="query.isError.value" color="destructive" :description="errorText(query.error.value)" />
    <template v-if="board && policy">
      <section class="work-panel status" aria-label="网关核验">
        <div><p>门户版本</p><strong>{{ board.revision ? '#' + board.revision : '建议初始值' }}</strong></div>
        <div><p>网关状态</p><strong :class="board.state">{{ labels[board.state] }}</strong></div>
        <div><p>上下文预检</p><strong>{{ board.preflight === null ? '未核验' : board.preflight ? '已开启' : '未开启' }}</strong></div>
        <div><p>最近核对</p><strong>{{ formatTime(board.checked_at) }}</strong></div>
      </section>
      <p v-if="published" role="status">已保存修订 #{{ board.revision }}。{{ board.state === 'matched' ? '本次采样的网关进程已加载。' : '尚未确认生效，请查看下方提示。' }}</p>
      <SAlert v-if="board.issues.length" color="destructive" :description="board.issues.join('。')" />
      <div v-if="board.differences.length" class="warning">
        <b>待核对字段</b>
        <p>{{ board.differences.map(describe).join('、') }}</p>
        <p>等待代理同步后重新核对。若差异持续，请检查扩展版本和网关日志，确认配置归属后可从历史版本重新同步。</p>
      </div>
      <p v-if="!board.revision" class="warning">当前显示建议初始值。首次发布会覆盖全局路由规则，请先核对已有策略。</p>

      <form ref="form" class="flex flex-col gap-4" @submit.prevent="save.mutate()">
        <div v-if="restoring" class="warning">正在预览修订 #{{ restoring }}。确认后将以此配置创建新版本。</div>
        <fieldset :disabled="!editable || save.isPending.value" class="work-panel block-panel">
          <h2>负载均衡</h2>
          <div class="fields">
            <label>默认策略<select v-model="policy.strategy" @change="switchStrategy(policy)"><option v-for="(text,key) in strategies" :key="key" :value="key">{{ text }}</option></select></label>
            <label v-if="policy.strategy === 'latency-based-routing'">延迟容差（%）<input v-model.number="policy.latency_percent" type="number" min="0" max="100" required /></label>
            <label>请求超时（秒）<input v-model.number="policy.timeout" type="number" min="1" max="600" required /></label>
            <label>允许失败次数<input v-model.number="policy.allowed_fails" type="number" min="0" max="100" required /></label>
            <label>冷却时长（秒）<input v-model.number="policy.cooldown" type="number" min="1" max="3600" required /></label>
            <label>同组重试次数<input v-model.number="policy.retries" type="number" min="0" max="5" required /></label>
            <label>最短重试间隔（秒）<input v-model.number="policy.retry_after" type="number" min="0" max="60" required /></label>
          </div>
          <div class="actions switches">
            <label><input v-model="policy.sticky" type="checkbox" />会话亲和</label>
            <label><input v-model="policy.weighted" type="checkbox" :disabled="policy.strategy !== 'simple-shuffle'" />加权切换</label>
            <label><input v-model="policy.enforce_limits" type="checkbox" />预检部署 RPM / TPM</label>
          </div>
          <p>会话亲和依赖异步请求中的 session_id。加权切换适用于加权随机策略。重试设为 0 后，仍可按优先级切换或跨模型降级。</p>
          <p v-if="policy.strategy.startsWith('usage-')" class="warning">按用量路由会增加共享计数开销，v1 不支持会话亲和。</p>
        </fieldset>

        <fieldset :disabled="!editable || save.isPending.value" class="work-panel block-panel">
          <div class="bar"><h2>路由分组</h2>
            <SButton v-if="editable" size="sm" type="button" variant="outline" :disabled="!options.chat.length" @click="newGroup(policy)">添加分组</SButton>
          </div>
          <p>分组按勾选顺序排列成员。优先级策略先尝试排在前面的模型。调用组名还需单独配置授权与计费。</p>
          <p v-if="!options.chat.length">请先在渠道页面添加并同步公开对话模型。</p>
          <div v-for="(g,i) in policy.groups" :key="i" class="rule">
            <div class="fields">
              <label>组名<input v-model.trim="g.name" required minlength="2" maxlength="63" placeholder="如 chat-primary" /></label>
              <label>组内策略<select v-model="g.strategy"><option value="priority">按成员优先级</option><option v-for="(text,key) in strategies" :key="key" :value="key">{{ text }}</option></select></label>
            </div>
            <div v-if="editable" class="actions switches">
              <label v-for="model in options.chat" :key="model"><input v-model="g.members" type="checkbox" :value="model" :aria-label="'组成员 ' + model" />{{ model }}</label>
            </div>
            <div class="bar"><b>{{ g.members.join(' → ') || '请选择成员' }}</b><SButton v-if="editable" size="sm" type="button" variant="ghost" @click="policy.groups.splice(i,1)">移除分组</SButton></div>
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
          <div class="bar subsection"><h2>按异常重试</h2>
            <SButton v-if="editable" size="sm" type="button" variant="outline" @click="policy.retry_rules.push({ model: null, error: 'TimeoutErrorRetries', count: 1 })">添加重试</SButton>
          </div>
          <p v-if="!policy.retry_rules.length">未设置例外规则，使用同组重试次数。</p>
          <div v-for="(r,i) in policy.retry_rules" :key="i" class="rule fields">
            <label>适用模型<select v-model="r.model"><option :value="null">全局</option><option v-for="m in options.models" :key="m">{{ m }}</option></select></label>
            <label>异常类型<select v-model="r.error"><option v-for="(text,key) in errors" :key="key" :value="key">{{ text }}</option></select></label>
            <label>异常重试次数<input v-model.number="r.count" type="number" min="0" max="5" required /></label>
            <SButton v-if="editable" size="sm" type="button" variant="ghost" @click="policy.retry_rules.splice(i,1)">移除重试</SButton>
          </div>
        </fieldset>

        <fieldset :disabled="!editable || save.isPending.value" class="work-panel block-panel">
          <div class="bar"><h2>全局并发与动态限流</h2>
            <span>当前并发 {{ board.active_limit ? (board.in_flight ?? '读取失败') + ' / ' + board.active_limit : '未设上限' }}</span>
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
          <div v-for="usage in board.spend" :key="usage.provider" class="bar">
            <b>{{ usage.provider }} · 实际用量 {{ usage.spend }} / {{ usage.daily }} 元</b>
            <progress :max="usage.daily" :value="usage.spend" :aria-label="usage.provider + ' 日预算用量'" />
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
          <p>仅缓存显式选择 use-cache 的单轮、非流式文本对话，按主体、令牌和模型隔离。使用下游客户身份时跳过缓存。每次发布都会切换缓存命名空间。缓存命中与供应商提示词缓存分开统计。</p>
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
          <label>变更原因<input v-model.trim="note" required maxlength="300" placeholder="记录变更目的，请勿填写凭据" /></label>
          <SAlert v-if="save.isError.value" color="destructive" :description="errorText(save.error.value)" />
          <div class="actions">
            <SButton type="submit" :disabled="!note" :loading="save.isPending.value">{{ restoring ? '确认同步' : '发布策略' }}</SButton>
            <SButton type="button" variant="outline" :disabled="save.isPending.value" @click="cancel">取消</SButton>
          </div>
        </div>
      </form>
      <section class="work-panel block-panel">
        <div class="bar"><h2>部署优先级与限流</h2><RouterLink v-if="can('channel:read')" to="/admin/channels" class="text-primary">管理渠道 →</RouterLink></div>
        <p>优先级数字越小越先尝试，同级按策略分流。列表展示门户配置及本次采样的冷却状态。</p>
        <div v-if="board.deployments.length" class="overflow-auto">
          <table class="whitespace-nowrap w-full text-left">
            <thead><tr><th>模型</th><th>渠道</th><th>供应商</th><th>优先级</th><th>权重</th><th>RPM</th><th>TPM</th><th>上下文</th><th>状态</th></tr></thead>
            <tbody><tr v-for="d in board.deployments" :key="d.name">
              <td>{{ d.model }}</td><td>{{ d.name }}</td><td>{{ d.provider }}</td><td>{{ d.order }}</td><td>{{ d.weight }}</td>
              <td>{{ d.rpm ?? '—' }}</td><td>{{ d.tpm ?? '—' }}</td><td>{{ d.context ?? '—' }}</td>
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
          <div><b>#{{ item.revision }} · {{ strategies[item.policy.strategy] }} · {{ item.note }}</b><p>{{ item.actor }} · {{ formatTime(item.at) }}</p></div>
          <SButton v-if="can('integration:manage') && !draft" variant="outline" size="sm" @click="edit(item)">{{ item.revision === board.revision ? '重新同步' : '恢复此版' }}</SButton>
        </div>
      </section>
    </template>
  </section>
</template>

<style scoped>
.routing, form { min-width: 0; scroll-margin-top: 90px; overflow-wrap: anywhere }
h2, strong { color: var(--ink); font-weight: 600; font-size: 15px }
p { color: hsl(var(--muted-foreground)); line-height: 1.6 }
.bar, .actions { display:flex; flex-wrap: wrap; align-items:center; gap: 10px }
.bar { justify-content: space-between }
.bar > *, .fields > * { min-width: 0; max-width: 100% }
.status, .fields { display:grid; grid-template-columns: repeat(auto-fit, minmax(min(180px,100%),1fr)); gap:14px; align-items:end }
.status, .block-panel { padding: 18px; min-width: 0 }
.block-panel, .rule { display: grid; grid-template-columns:minmax(0,1fr); gap: 13px }
.rule { border-radius:8px; padding:12px; background:hsl(var(--muted) / .48) }
.rule.fields, .rule.bar { display:flex; flex-wrap:wrap; align-items:end }
.rule.fields label { flex: 1 1 160px }
.subsection { border-top:1px solid hsl(var(--border)); padding-top:18px; margin-top:6px }
label { display:grid; gap:6px; font-size:13px; min-width:0 }
input:not([type=checkbox]), select { border:1px solid hsl(var(--border)); border-radius:7px; background:white; padding:8px 10px; min-width:0; width:100%; height:38px }
input:disabled, select:disabled { opacity: 1; background: hsl(var(--muted) / .4); color:var(--ink) }
.switches label { display:flex; align-items:center; margin-right:10px }
input[type=checkbox], progress { accent-color: hsl(var(--primary)) }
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
