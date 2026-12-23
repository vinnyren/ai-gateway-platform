<script setup lang="ts">
import ScopeEditor from './personal/ScopeEditor.vue'
import { computed, ref, watch } from 'vue'
import { useRoute, RouterLink } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'
import { api, unwrap, errorText, type Schemas } from '../../api/client'
import { formatTime } from '../../format'
import { useStaff } from '../../staff/perms'
import PlaygroundPanel from '../customer/PlaygroundPanel.vue'
import {usePlans} from './personal/usePlans'
import ManagementApi from './ManagementApi.vue'
import ProtocolPanel from './ProtocolPanel.vue'
import ServiceEndpoints from './ServiceEndpoints.vue'
import ActionDialog from '../../staff/ActionDialog.vue'

type Spec = Schemas['ResourceSpec']
type Entry = Schemas['ResourceOut']
type Kind = Spec['family']
const { can } = useStaff()
const route = useRoute()
const {config:personalPlans,state:planState,options:planTargets,invoke:canRun,error:planError}=usePlans()
const play=ref('')
watch([planTargets, () => route.query.play], ([list, target], [, previous]) => {
  if (target === previous && list.some(o => o.id === play.value)) return
  if (typeof target === 'string') play.value = list.some(o => o.id === target) ? target : ''
  else play.value = list[0]?.id ?? ''
}, { immediate: true })
const canWrite = computed(() => can('integration:manage'))
const groups: Record<Kind, string> = {
  guard: '内容护栏',
  policy: '护栏策略组',
  mcp: 'MCP 服务',
  toolset: '工具集',
  agent: 'A2A 智能体',
  pass: '认证透传'
}
const engines: Record<Spec['provider'], string> = {
  litellm_content_filter: '关键词',
  presidio: 'Presidio · 个人信息',
  generic_guardrail_api: '外部护栏 API',
  llm_as_a_judge: '模型评审'
}
const modes = { pre_call: '调用前', post_call: '调用后', during_call: '并行', logging_only: '仅记录' }
const checks: Record<string, string> = {
  ...groups,
  tools: '工具发现',
  agent_usage: '智能体用量',
  servers: '服务健康',
  health: '代理就绪',
  backlog: '请求队列',
  guard_usage: '护栏用量',
  models: '模型健康'
}
const kind = ref<Kind>('guard')
const signal = computed(() => Number(route.query.signal) || undefined)
const search = ref('')
const activeTag = ref('')
const verb = ref('')
const page = ref(0)
const expanded = ref(false)
const protocols = ref(false)
const management = ref(false)
const pending = ref(false)
const notice = ref('')
const error = ref('')
const version = ref('')
const historyOf = ref<Entry>()
const revisions = ref<Schemas['ResourceRevision'][]>([])
async function history(row: Entry) {
  if (!row.spec) return
  const target = row.spec
  revisions.value = []
  historyOf.value = row
  editing.value = undefined
  error.value = ''
  try {
    const entries = await unwrap(api.GET('/api/v1/gateway/resources/history/{family}/{name}', {
      params: { path: { family: target.family, name: target.name } }
    }))
    if (historyOf.value?.identifier === row.identifier) revisions.value = entries
  } catch (e) {
    error.value = errorText(e)
  }
}
function restore(item: Schemas['ResourceRevision']) {
  const row = historyOf.value
  if (!row || !canWrite.value) return
  edit({ ...row, spec: item.spec })
  notice.value = '已载入第 ' + item.serial + ' 版。请核对旧参数，填写变更原因并发布后才会生效。'
}
const editing = ref<Spec>()
const test = ref<Entry>()
const input = ref('')
const direction = ref<'request' | 'response'>('request')
const report = useQuery({
  queryKey: ['gw-resources'],
  queryFn: () => unwrap(api.GET('/api/v1/gateway/resources')),
  retry: false,
  refetchOnWindowFocus: false
})
const board = computed(() => report.data.value)
const inventory = useQuery({
  queryKey: ['gw-inventory'],
  queryFn: () => unwrap(api.GET('/api/v1/gateway/inventory')),
  retry: false,
  staleTime: 60000
})
const ops = computed(() => inventory.data.value?.items ?? [])
const filtered = computed(() =>
  ops.value.filter(
    (o) =>
      (!activeTag.value || o.group === activeTag.value) &&
      (!verb.value || o.verb === verb.value) &&
      [o.summary, o.path, ...o.fields].join(' ').toLowerCase().includes(search.value.trim().toLowerCase())
  )
)
watch([search, activeTag, verb], () => {
  page.value = 0
})
const targets = computed(() => (board.value?.targets ?? []).filter((t) => t.startsWith(kind.value + '.')))
const servers = computed(
  () => board.value?.objects.filter((o) => o.family === 'mcp' && o.managed && !o.drift) ?? []
)
const rows = computed(() => board.value?.objects.filter((o) => o.family === kind.value) ?? [])
const metrics = computed(() => board.value?.metrics ?? {})
function choose(k: Kind) {
  kind.value = k
  historyOf.value = undefined
  editing.value = undefined
  test.value = undefined
  error.value = ''
  notice.value = ''
}
function edit(row?: Entry) {
  historyOf.value = undefined
  version.value = row?.revision || ''
  editing.value = row?.spec
    ? structuredClone(JSON.parse(JSON.stringify(row.spec)))
    : {
        family: kind.value,
        name: '',
        description: '',
        target: '',
        active: false,
        rpm: 60,
        tpm: 200000,
        parallel: 5,
        timeout: 30,
        group: 'internal',
        tools: [],
        transport: 'http',
        method: 'POST',
        unit_cost: 0,
        provider: 'litellm_content_filter',
        mode: 'pre_call',
        scope: 'both',
        action: 'BLOCK',
        guards: [],
        skip_system: false,
        skip_tool: false,
        threshold: 0.8,
        terms: [],
        judge: '',
        anonymizer: '',
        signal: kind.value === 'guard' ? signal.value : null
      }
  if (editing.value?.signal && !row) {
    editing.value.provider = 'llm_as_a_judge'
    editing.value.name = 'signal_' + editing.value.signal
    editing.value.description = String(route.query.rule || '').slice(0, 300)
    editing.value.judge = String(route.query.model || '').slice(0, 100)
  }
  test.value = undefined
  notice.value = ''
  error.value = ''
}
watch(
  [signal, canWrite],
  () => {
    if (signal.value && canWrite.value) {
      choose('guard')
      edit()
    }
  },
  { immediate: true }
)
const tokens = computed({
  get: () => ((kind.value === 'guard' ? editing.value?.terms : editing.value?.tools) || []).join(', '),
  set: (v: string) => {
    if (editing.value)
      editing.value[kind.value === 'guard' ? 'terms' : 'tools'] = v
        .split(/[,，\n]/)
        .map((t) => t.trim())
        .filter(Boolean)
  }
})
async function publish(note: string, remove?: Entry) {
  const spec = remove?.spec ?? editing.value
  if (!spec) return
  const result = await unwrap(
    api.PUT('/api/v1/gateway/resources', {
      params: { query: { retire: !!remove } },
      body: { spec, revision: remove?.revision ?? version.value, note }
    })
  )
  await report.refetch()
  if (result.state === 'uncertain') throw new Error(result.text)
  editing.value = undefined
  test.value = undefined
  notice.value = result.text
  error.value = ''
}
async function verify() {
  if (!test.value) return
  pending.value = true
  notice.value = ''
  error.value = ''
  try {
    const result = await unwrap(
      api.POST('/api/v1/gateway/guard-test', {
        body: { name: test.value.name, direction: direction.value, sample: input.value }
      })
    )
    notice.value = '检查结果 · ' + result.verdict
    input.value = ''
  } catch (e) {
    error.value = errorText(e)
  } finally {
    pending.value = false
  }
}
</script>
<template>
  <section class="gate flex flex-col gap-5 text-sm">
    <div class="spread">
      <div>
        <h1>Gateway 管理</h1>
        <p>
          LiteLLM {{ inventory.data.value?.version || '—' }} ·
          {{ board?.sample ? (personalPlans ? '演示资源 · 个人套餐调用实连' : '隔离演示，使用模拟资源') : (board ? '实际代理' : '等待网关回读') }}
        </p>
      </div>
      <SButton
        variant="outline"
        :loading="report.isFetching.value"
        @click="report.refetch(); inventory.refetch()"
        >刷新网关</SButton
      >
    </div>
    <ServiceEndpoints v-if="can('integration:read')" />
    <section v-if="board && !board.sample" class="work-panel p-4 grid gap-2 min-w-0" aria-label="部署核对">
      <b>LiteLLM 部署核对</b>
      <template v-if="board.proxies && board.missing">
        <p>普通渠道已匹配 {{board.proxies.length}} 个 · 未匹配 {{board.missing.length}} 个。个人套餐不下发到客户网关。</p>
        <p v-if="board.proxies.length" class="break-all">已回读　{{board.proxies.join('、')}}</p>
        <p v-if="board.missing.length" role="status" class="break-all">待检查　{{board.missing.join('、')}}。请核对渠道状态与发布记录。</p>
        <p>真实调用使用当前网关签发的令牌。旧演示令牌无法复用，请在令牌管理中重新签发。</p>
        <RouterLink class="text-primary" to="/admin/channels">渠道管理 ↗</RouterLink>
      </template>
      <p v-else role="alert">无法读取部署。请检查代理连接与管理权限。</p>
    </section>
    <section v-if="personalPlans && canRun" class="work-panel p-4 grid gap-3 min-w-0" aria-label="Playground">
      <div class="spread"><h2 class="text-lg font-semibold">Playground</h2>
        <RouterLink class="text-primary" to="/admin/routing">路由设置 ↗</RouterLink>
      </div>
      <p>个人套餐 · 仅限本人编程使用。通过本机 OpenCode 发起真实请求，消耗个人额度。模型回复只在当前页面显示。</p>
      <ScopeEditor/>
      <p v-if="planState?.scope.department" class="flex flex-wrap gap-2 items-center text-sm">
        <RouterLink v-if="can('department:read')" class="text-primary" :to="{path:'/admin/departments',query:{department:planState.scope.department}}">使用范围 · {{planState.scope.name}} ↗</RouterLink>
        <span v-else>使用范围 · {{planState.scope.name}}</span>
        <span>{{planState.scope.project}} / {{planState.scope.employee}} / {{planState.scope.token}} · {{planState.scope.environment}}</span>
        <RouterLink v-if="can('staff_role:read')" class="text-primary" to="/admin/system/roles">角色权限 ↗</RouterLink>
      </p>
      <PlaygroundPanel personal v-model="play" :models="[]" :gateway="null" :initial="{temperature:0,max_tokens:1024}"/>
    </section>
    <p v-if="planError" role="alert">{{planError}}</p>
    <div class="stats">
      <article
        v-for="[label, k] in [
          ['执行中', 'in_flight_requests'],
          ['排队中', 'queued_requests'],
          ['已拒绝', 'rejected_requests'],
          ['近 7 日护栏检查', 'totalRequests'],
          ['近 7 日护栏拦截', 'totalBlocked']
        ]"
        :key="label"
      >
        <p>{{ label }}</p>
        <strong>{{ metrics[k!] ?? '—' }}</strong>
      </article>
    </div>
    <div class="spread">
      <div class="flex gap-3 flex-wrap">
        <RouterLink to="/admin/routing">路由与缓存 →</RouterLink>
        <RouterLink to="/admin/key-policies">密钥与限流 →</RouterLink
        ><RouterLink to="/admin/integrations">集成回读 →</RouterLink>
      </div>
      <SButton variant="outline" :aria-expanded="management" @click="management = !management">{{ management ? '收起管理接口' : '管理接口' }}</SButton>
      <SButton variant="outline" :aria-expanded="protocols" @click="protocols = !protocols">{{ protocols ? '收起预检与监控' : '协议预检与转发监控' }}</SButton>
      <SButton variant="ghost" @click="expanded = !expanded"
        >{{ expanded ? '收起接口' : '接口目录' }} · {{ ops.length }}</SButton
      >
    </div>
    <SAlert
      v-if="report.isError.value || inventory.isError.value"
      color="destructive"
      :description="errorText(report.error.value || inventory.error.value)"
    />
    <ManagementApi v-if="management" />
    <ProtocolPanel v-if="protocols" />
    <SCard
      v-if="expanded"
      title="代理接口目录"
      description="由当前代理声明，包含需单独授权的接口。接口可见不代表已经开通。"
    >
      <div class="grid gap-3 md:grid-cols-3">
        <input v-model="search" aria-label="搜索接口" placeholder="按路径、说明或字段搜索" />
        <select v-model="activeTag" aria-label="接口分类">
          <option value="">全部分类</option>
          <option v-for="t in [...new Set(ops.map((o) => o.group))].sort()" :key="t">{{ t }}</option>
        </select>
        <select v-model="verb" aria-label="请求方式">
          <option value="">全部方法</option>
          <option v-for="t in ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS', 'HEAD']" :key="t">
            {{ t }}
          </option>
        </select>
      </div>
      <div v-for="op in filtered.slice(page * 10, page * 10 + 10)" :key="op.verb + op.path" class="line">
        <div>
          <code>{{ op.verb }} {{ op.path }}</code>
          <p>{{ op.group }} · {{ op.summary }}</p>
          <details v-if="op.fields.length">
            <summary>参数 · {{ op.fields.length }}</summary>
            <code>{{ op.fields.join(' · ') }}</code>
          </details>
        </div>
      </div>
      <div class="spread mt-3">
        <span>{{ filtered.length }} 个操作</span>
        <div class="flex gap-2">
          <SButton size="sm" variant="outline" :disabled="!page" @click="page--">上一页</SButton>
          <SButton size="sm" variant="outline" :disabled="(page + 1) * 10 >= filtered.length" @click="page++"
            >下一页</SButton
          >
        </div>
      </div>
    </SCard>
    <div class="flex flex-wrap gap-2">
      <SButton
        v-for="(title, k) in groups"
        :key="k"
        :variant="kind === k ? 'solid' : 'outline'"
        @click="choose(k)"
        >{{ title }}</SButton
      >
    </div>
    <SAlert v-if="error" color="destructive" :description="error" />
    <SAlert v-if="notice" :description="notice" />
    <SCard v-if="board" :title="groups[kind] + ' · ' + rows.length">
      <div class="spread">
        <p>
          {{
            kind === 'guard'
              ? '可先按需挂载并试检，确认后再默认启用。'
              : kind === 'policy' ? '策略组发布即定版。通过策略名引用，变更时新建一组并迁移调用。'
              : '只允许管理员预先批准的服务。变更前请核对调用权限。'
          }}
        </p>
        <SButton v-if="canWrite && !editing" size="sm" :disabled="board.checks[kind] !== 'ok'" @click="edit()"
          >新建{{ groups[kind] }}</SButton
        >
      </div>
      <SAlert
        v-if="board.checks[kind] !== 'ok'"
        color="destructive"
        description="此资源读取失败，请检查网关权限和运行状态。"
      />
      <p v-else-if="!rows.length && !editing" class="py-7 text-center">网关尚未登记此类资源</p>
      <div v-if="kind === 'agent'" class="line">
        近 7 日合计 · 请求 {{ metrics.agent_total_api_requests ?? '—' }} · 失败 {{ metrics.agent_total_failed_requests ?? '—' }} · Token {{ metrics.agent_total_tokens ?? '—' }} · 网关成本 {{ metrics.agent_total_spend ?? '—' }}
      </div>
      <article v-for="r in rows" :key="r.identifier" class="line spread">
        <div>
          <strong>{{ r.name }}</strong>
          <p>
            {{ r.summary }} · {{ !r.managed ? '外部管理' : r.drift ? '远端有变化' : '平台管理' }} ·
            {{ r.revision.slice(0, 8) }}
          </p>
          <p v-if="kind === 'policy'">{{ r.references?.join(' · ') }}</p>
          <p v-if="kind === 'mcp'">{{ r.status === 'healthy' ? '运行正常' : r.status === 'unhealthy' ? '连接异常' : '健康状态未知' }}</p>
          <p v-if="r.counters?.requestsEvaluated !== undefined">近 7 日检查 {{r.counters.requestsEvaluated}} 次 · 平均耗时 {{r.counters.avgLatency ?? '—'}} ms · 成本 {{r.counters.cost ?? '—'}}</p>
          <p v-if="r.spec?.signal">来源信号 #{{ r.spec.signal }}</p>
        </div>
        <SButton v-if="r.managed" size="sm" variant="ghost" @click="history(r)">版本记录</SButton>
        <div v-if="canWrite && r.managed" class="flex flex-wrap gap-2">
          <SButton
            v-if="kind === 'guard'"
            size="sm"
            variant="ghost"
            :disabled="r.drift"
            @click="test = r; editing = undefined; notice = ''; input = ''"
            >试检</SButton
          >
          <SButton v-if="kind!=='policy'" size="sm" variant="outline" @click="edit(r)">{{
            r.drift ? '核对并重发' : '修改'
          }}</SButton>
          <ActionDialog
            label="撤下"
            color="destructive"
            :title="'撤下 ' + r.name"
            description="将移除网关中的登记，关联调用可能失败。请先确认引用已迁移。"
            :action="(note) => publish(note, r)"
          />
        </div>
      </article>
      <div v-if="historyOf" class="edit" role="region" aria-label="资源版本记录">
        <div class="spread"><strong>{{ historyOf.name }} · 最近 20 个已核验版本</strong>
          <SButton size="sm" variant="ghost" @click="historyOf = undefined">关闭版本记录</SButton></div>
        <p>载入旧版会填回表单。重新发布前会检查引用、资源权限和当前版本。护栏策略组发布后只能新建替代组。</p>
        <p v-if="!revisions.length">尚无已核验记录</p>
        <div v-for="item in revisions" :key="item.serial" class="line spread">
          <span>第 {{ item.serial }} 版 · {{ formatTime(item.published) }} · {{ item.digest.slice(0,8) }}</span>
          <span>{{ item.spec.description || groups[item.spec.family] }} · {{ item.digest === historyOf.revision ? '当前配置' : '历史配置' }}</span>
          <SButton v-if="canWrite && kind !== 'policy' && item.digest !== historyOf.revision" size="sm" variant="outline" @click="restore(item)">载入此版</SButton>
        </div>
      </div>
      <div v-if="test" class="edit">
        <strong>{{ test.name }} · 试检</strong>
        <p>只填合成样本。外部服务或评审模型可能计费。结果不返回样本正文。</p>
        <select v-model="direction" aria-label="试检方向">
          <option value="request">输入</option>
          <option value="response">输出</option>
        </select>
        <input v-model="input" aria-label="试检样本" placeholder="输入测试样本" maxlength="1000" />
        <SButton :disabled="!input.trim()" :loading="pending" @click="verify">执行试检</SButton>
      </div>
      <div v-if="editing" class="edit">
        <h2 class="font-semibold">{{ version ? '修改' : '登记' }}{{ groups[kind] }}</h2>
        <p v-if="editing.signal">
          已关联 Lens 信号 #{{ editing.signal }}。核对准则后再发布，评审流量可能产生费用。
        </p>
        <div class="fields">
          <label
            >资源名称<input
              v-model.trim="editing.name"
              :disabled="!!version"
              placeholder="字母开头，允许字母数字和下划线"
          /></label>
          <label
            >{{ kind === 'guard' ? '评审准则或说明' : '用途说明'
            }}<input v-model="editing.description" maxlength="300"
          /></label>
          <fieldset v-if="kind==='policy'">
            <legend>选择已核对的护栏</legend>
            <label v-for="g in board.objects.filter(r=>r.family==='guard' && r.managed && !r.drift)" :key="g.identifier" class="tick"><input type="checkbox" v-model="editing.guards" :value="g.name"/>{{g.name}}</label>
            <p v-if="!editing.guards?.length">至少选择一条由平台管理的内容护栏。</p>
          </fieldset>
          <template v-if="kind === 'guard'">
            <label
              >护栏类型<select v-model="editing.provider">
                <option v-for="(label, p) in engines" :value="p" :key="p">{{ label }}</option>
              </select></label
            >
            <label
              >执行时机<select v-model="editing.mode">
                <option v-for="(label, p) in modes" :value="p" :key="p">{{ label }}</option>
              </select></label
            >
            <label
              >请求范围<select v-model="editing.scope">
                <option value="both">全部</option>
                <option value="streaming">流式</option>
                <option value="non_streaming">非流式</option>
              </select></label
            >
            <template v-if="['litellm_content_filter', 'presidio'].includes(editing.provider)">
              <label
                >{{ editing.provider === 'presidio' ? 'PII 实体' : '匹配关键词'
                }}<input v-model.lazy="tokens" placeholder="多个值以逗号分隔"
              /></label>
              <label
                >处置<select v-model="editing.action">
                  <option value="BLOCK">拦截</option>
                  <option value="MASK">遮盖</option>
                </select></label
              >
            </template>
            <label v-if="editing.provider === 'llm_as_a_judge'"
              >评审模型<input v-model="editing.judge" placeholder="已启用的网关模型别名"
            /></label>
            <label v-if="['llm_as_a_judge', 'presidio'].includes(editing.provider)"
              >阈值 0–1<input v-model.number="editing.threshold" type="number" min="0" max="1" step=".01"
            /></label>
            <label class="tick"><input v-model="editing.skip_system" type="checkbox" />跳过系统消息</label>
            <label class="tick"><input v-model="editing.skip_tool" type="checkbox" />跳过工具消息</label>
          </template>
          <template
            v-if="
              ['pass', 'mcp', 'agent'].includes(kind) ||
              (kind === 'guard' && ['presidio', 'generic_guardrail_api'].includes(editing.provider))
            "
          >
            <label
              >服务地址引用<select v-model="editing.target">
                <option value="">请选择预设服务</option>
                <option v-for="t in targets" :key="t">{{ t }}</option>
              </select></label
            >
            <label v-if="kind === 'guard' && editing.provider === 'presidio'"
              >匿名化服务<select v-model="editing.anonymizer">
                <option v-for="t in targets" :key="t">{{ t }}</option>
              </select></label
            >
            <p v-if="!targets.length">尚未配置同类服务。请在上方「受信服务地址」登记并复核。</p>
          </template>
          <template v-if="kind === 'pass'">
            <label
              >方法<select v-model="editing.method">
                <option v-for="m in ['GET', 'POST', 'PUT', 'PATCH']" :key="m">{{ m }}</option>
              </select></label
            >
            <label
              >每次成本（美元）<input v-model.number="editing.unit_cost" type="number" min="0" step=".0001"
            /></label>
            <p>入口 /portal-proxy/{{ editing.name }} · 强制鉴权，仅限非流式，不透传子路径。</p>
            <p>在令牌策略中添加授权标签 pass.{{ editing.name || '资源名' }}，若限定接口则同时开放认证透传。客户需为 pass/{{ editing.name || '资源名' }} 发布售价。每个成功请求记 1 个输入单位，失败释放预扣。</p>
          </template>
          <label v-if="kind === 'toolset'"
            >所属 MCP 服务<select v-model="editing.target">
              <option v-for="s in servers" :value="s.identifier" :key="s.identifier">{{ s.name }}</option>
            </select></label
          >
          <label v-if="kind === 'toolset' || kind === 'mcp'"
            >允许工具<input v-model.lazy="tokens" placeholder="明确工具名，逗号分隔"
          /></label>
          <template v-if="kind === 'mcp'">
            <label
              >传输协议<select v-model="editing.transport">
                <option value="http">HTTP</option>
                <option value="sse">SSE</option>
              </select></label
            >
            <label>访问组<input v-model="editing.group" /></label>
            <label>最大并发<input v-model.number="editing.parallel" type="number" /></label>
          </template>
          <label v-if="kind === 'agent' || kind === 'mcp'"
            >每分钟请求<input v-model.number="editing.rpm" type="number"
          /></label>
          <label v-if="kind === 'agent'"
            >每分钟 Token<input v-model.number="editing.tpm" type="number"
          /></label>
          <label v-if="kind === 'pass' || kind === 'mcp'"
            >超时秒数<input v-model.number="editing.timeout" type="number"
          /></label>
          <label v-if="kind === 'agent' || kind === 'guard'" class="tick"
            ><input v-model="editing.active" type="checkbox" />{{
              kind === 'guard' ? '默认启用' : '允许调用'
            }}</label
          >
        </div>
        <div class="flex gap-2">
          <ActionDialog
            label="发布到网关"
            variant="solid"
            :ready="!!editing.name"
            :action="(note) => publish(note)"
            description="下发到当前网关并重新读取资源。请核对生效范围。"
          />
          <SButton variant="ghost" size="sm" @click="editing = undefined">取消</SButton>
        </div>
      </div>
      <p v-if="kind === 'mcp'" class="mt-4">
        健康服务 {{ metrics.live_servers ?? '—' }} · 已发现工具 {{ board.tools.join('、') || '—' }}
      </p>
    </SCard>
    <div v-if="board" class="flex flex-wrap gap-3 text-xs">
      <span
        v-for="(v, k) in board.checks"
        :key="k"
        :class="v === 'unavailable' ? 'text-destructive' : 'text-muted-foreground'"
        >{{ checks[k] }} · {{ v === 'ok' ? '可读' : v === 'unavailable' ? '读取失败' : v }}</span
      >
    </div>
  </section>
</template>
<style scoped src="./gateway.css"></style>
