<script setup lang="ts">
/** 渠道：上游供应商账号与路由权重（ADR-0018）。名称、模型、合规等级、供应商建后不可改。 */
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { staffStatus, statusColor } from '../../staff/labels'
import { customBase, exampleRequest, kindLabels, limits, modelPath, providers } from '../../modelKinds'
import ChannelLimits from './ChannelLimits.vue'
import SupplyGuard from './SupplyGuard.vue'
import ReleasePanel from './ReleasePanel.vue'
import Connections from './personal/Connections.vue'
import { when, type Receipt } from './personal/api'
import { usePlans,paths } from './personal/usePlans'
import { useStaff } from '../../staff/perms'

type Channel = Schemas['ChannelOut']
type Provider = Schemas['Provider']
type Level = Schemas['ComplianceLevel']

type Kind = Schemas['ModelKind']
const kinds = Object.entries(kindLabels).map(([value, label]) => ({ value, label }))
const kind = ref<Kind | ''>('')
const sample = ref<Channel | null>(null)
const copied = ref('')
async function copyRequest(c: Channel) {
  try {
    await navigator.clipboard.writeText(exampleRequest(c))
    copied.value = '已复制'
  } catch {
    copied.value = '请手动复制命令'
  }
}
const LEVELS: Record<Level, string> = { official: '官方 API', domestic_subscription: '国内订阅', internal_experiment: '内部实验' }

const queryClient = useQueryClient()
const { can } = useStaff()
const channels = useQuery({ queryKey: ['channels'], queryFn: () => unwrap(api.GET('/api/v1/channels')) })
const releases = useQuery({ queryKey: ['model-releases'], queryFn: () => unwrap(api.GET('/api/v1/model-releases')) })
const guardId = ref('')
const guarded = computed(() => channels.data.value?.find(c => c.id === guardId.value && c.status !== 'archived'))
const guardPanel = ref<HTMLElement>()
const route = useRoute()
watch(() => channels.data.value?.find(c => c.name === route.query.guard && c.status !== 'archived')?.id,
  id => { if (id) void showGuard(id) }, { immediate: true })
async function showGuard(id: string) {
  guardId.value = id
  await nextTick()
  guardPanel.value?.focus()
  guardPanel.value?.scrollIntoView({block: 'nearest'})
}
const releaseId = ref('')
const selected = computed(() => channels.data.value?.find(c => c.id === releaseId.value))
const managed = (c: Channel) => releases.data.value?.bindings.find(b => b.channel_id === c.id)
const refresh = () => Promise.all(['channels', 'marketplace', 'model-releases'].map(key =>
  queryClient.invalidateQueries({ queryKey: [key] })
))
const filter = ref('')
const {config,state:planState,manage,invoke,usable,busy,save,run,error,message}=usePlans()
const editPlan=ref('')
const form=reactive({revision:0,enabled:true,timeout:60,rpm:5})
const lastProbe=ref<Receipt>()
const personalOnly=ref(false)
function editProvider(alias:string) {
  const c=config.value!
  const {enabled,timeout,rpm}=c.channels[alias]
  Object.assign(form,{revision:c.revision,enabled,timeout,rpm})
  message.value=''
  editPlan.value=alias
}
async function applyProvider(){
 const {revision,...data}=form
 if(await save({target:editPlan.value,...data},revision))editPlan.value=''
}
async function testPlan(alias:string){
 const result=await run('test',alias,'只输出 Python 表达式 sum([2, 3, 4]) 的结果，不运行命令。')
 lastProbe.value=result?.row
}
const rows = computed(() => (channels.data.value??[])
  .map(c=>{
    const alias=c.model.startsWith('exp/') ? c.model.slice(4) : ''
    const personal=config.value?.channels[alias]?.id===c.id
    return {...c,alias:personal?alias:'',checked:personal?config.value?.models[alias]?.checked:null}
  })
  .filter(c=>!personalOnly.value||c.alias)
  .filter(c => !kind.value || c.model_kind===kind.value)
  .filter(c=>[c.name,c.model,c.upstream_model,c.id,c.alias?config.value!.models[c.alias].provider:''].some(v=>v?.toLowerCase().includes(filter.value.trim().toLowerCase())))
)

const health = ref<Record<string, Schemas['ChannelHealthOut'] | string>>({})
async function checkHealth(c: Channel) {
  try {
    const params = { path: { channel_id: c.id } }
    const [current, stats] = await Promise.all([
      unwrap(api.GET('/api/v1/channels/{channel_id}', { params })),
      unwrap(api.GET('/api/v1/channels/{channel_id}/health', { params }))
    ])
    // 同步此刻的投影状态和上游版本，避免把新健康数据配在旧配置上。
    queryClient.setQueryData<Channel[]>(['channels'], list => list?.map(item => item.id === c.id ? current : item))
    health.value = { ...health.value, [c.id]: stats }
  } catch (e) {
    health.value = { ...health.value, [c.id]: errorText(e) }
  }
}

const planBases=useQuery({queryKey:['subscription-bases'],queryFn:()=>unwrap(api.GET('/api/v1/supplier-endpoints'))})
const levelItems = computed(() =>
  (Object.entries(LEVELS) as [Level, string][])
    .filter(([v]) => v !== 'internal_experiment' || can('channel:manage_experiment'))
    .map(([value, label]) => ({ value, label }))
)
const create = reactive({
  name: '',
  model: '',
  model_kind: 'large_chat' as Kind,
  limits: limits(),
  provider: 'openai' as Provider,
  compliance_level: 'official' as Level,
  upstream_model: '',
  base_url: '',
  secret: '',
  weight: 1 as number | null,
  priority: 0 as number | null
})
const listener = ref('')
const hosted = computed(() => releases.data.value?.local_artifacts ?? [])
const artifact = computed(() => hosted.value.find(a=>a.base_url===listener.value) ?? hosted.value[0])
function useHosted() {
  if(!artifact.value) return
  Object.assign(create, {model_kind:artifact.value.kind ?? 'small_chat', provider:artifact.value.kind==='rerank'?'hosted_vllm':'openai_compatible',
    compliance_level:'official', upstream_model:artifact.value.model,base_url:artifact.value.base_url,secret:''})
}
const trackError=computed(()=>{
  const url=create.base_url.trim().replace(/\/+$/,'')
  const plan=planBases.data.value?.includes(url)
  if(create.compliance_level==='domestic_subscription' && !plan) return '套餐端点未登记，将走按量计费。请在 Gateway 管理登记并复核企业套餐地址。个人套餐请用新增个人渠道。'
  if(create.compliance_level==='official' && (plan || create.secret.startsWith('sk-sp-'))) return '按量渠道不能使用套餐端点或套餐凭证。'
  return ''
})
watch(() => create.model_kind, value => {
  const allowed = providers(value)
  if (!allowed.includes(create.provider)) create.provider = allowed[0]
  create.limits.dimensions = null
  create.limits.max_documents = null
})
watch(() => create.provider, provider => {
  if (!['openai', 'openai_compatible'].includes(provider)) create.limits.dimensions = null
})
async function createChannel() {
  await unwrap(
    api.POST('/api/v1/channels', {
      body: {
        name: create.name.trim(),
        model: create.model.trim(),
        model_kind: create.model_kind,
        ...create.limits,
        provider: create.provider,
        compliance_level: create.compliance_level,
        upstream_model: create.upstream_model.trim(),
        base_url: create.base_url.trim() || null,
        secret: create.secret || null,
        weight: create.weight ?? 1,
        priority: create.priority ?? 0
      }
    })
  )
  create.secret = ''
  await refresh()
}

const edit = reactive({ revision: undefined as number | undefined, limits: limits(), upstream_model: '', base_url: '', weight: 1 as number | null, priority: 0 as number | null })
function prepare(c: Channel) {
  Object.assign(edit, { revision: managed(c)?.revision, limits: limits(c), upstream_model: c.upstream_model, base_url: c.base_url ?? '', weight: c.weight, priority: c.priority })
}
async function patch(c: Channel, body: Partial<Schemas['ChannelPatch']>) {
  await unwrap(api.PATCH('/api/v1/channels/{channel_id}', { params: { path: { channel_id: c.id } }, body: { clear_base_url: false, ...body } }))
  await refresh()
}
const saveEdit = (c: Channel, note: string) =>
  patch(c, edit.revision ? { binding_revision: edit.revision, weight: edit.weight, priority: edit.priority, note } : {
    upstream_model: edit.upstream_model.trim(),
    ...edit.limits,
    weight: edit.weight,
    priority: edit.priority,
    ...(edit.base_url.trim() ? { base_url: edit.base_url.trim() } : { clear_base_url: c.base_url !== null }),
    note: note || null
  })
const secretEnd = ref('')
const secret = ref('')
async function setSecret(c: Channel) {
  await unwrap(api.PUT('/api/v1/channels/{channel_id}/secret', { params: { path: { channel_id: c.id } }, body: { secret: secret.value, expires_at: secretEnd.value ? secretEnd.value + '+08:00' : null } }))
  secret.value = ''
  await refresh()
}
const manageable = (c: Channel) => can('channel:manage') && (c.compliance_level !== 'internal_experiment' || can('channel:manage_experiment'))

const columns = [
  { accessorKey: 'name', header: '渠道' },
  { accessorKey: 'provider', header: '上游' },
  { accessorKey: 'weight', header: '权重 / 优先级' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'projected_at', header: '投影' },
  { accessorKey: 'id', header: '操作' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">渠道</h1>
        <p class="text-sm text-muted-foreground">密钥只写不读。「内部实验」渠道只对开通实验权限的部门可用，客户不可见。</p>
      </div>
      <ActionDialog
        v-if="can('channel:manage')"
        label="新建渠道"
        variant="solid"
        :field="null"
        confirm-text="创建"
        description="名称、对外模型名、模型类型、供应商和合规等级创建后不可修改。"
        :ready="!trackError && create.name.trim().length >= 2 && create.model.trim() !== '' && create.upstream_model.trim() !== '' && (!customBase(create.provider) || !!create.base_url.trim())"
        @open="create.secret = ''"
        :action="createChannel"
      >
        <div class="grid grid-cols-2 gap-3">
          <section v-if="artifact" class="col-span-2 border p-3 rounded grid gap-2 min-w-0">
            <strong>本机自托管服务</strong>
            <label v-if="hosted.length > 1" class="grid gap-1 min-w-0">已核验的推理节点
              <select class="w-full min-w-0 rounded border p-2 bg-card" :value="artifact.base_url" @change="listener=($event.target as HTMLSelectElement).value">
                <option v-for="item in hosted" :key="item.base_url" :value="item.base_url">{{kindLabels[item.kind ?? "small_chat"]}} · {{item.model}} · {{item.base_url}}</option>
              </select>
            </label>
            <span class="break-all">{{artifact.model}} · 部署文件 SHA-256 {{artifact.digest}}</span>
            <span>选择后填写渠道名和对外别名。在模型发布中登记共享凭证、试跑并复核。仅供已登录的本地体验组织使用。</span>
            <SButton type="button" variant="outline" @click="useHosted">使用自托管地址</SButton>
          </section>
          <label class="flex flex-col gap-1 text-sm">名称<SInput v-model="create.name" :maxlength="63" /></label>
          <label class="flex flex-col gap-1 text-sm">对外模型名<SInput v-model="create.model" :maxlength="128" /></label>
          <label class="flex flex-col gap-1 text-sm">模型类型<SSelect v-model="create.model_kind" :items="kinds" /></label>
          <div class="self-center text-sm">
            <span>请求接口</span>
            <code class="block">{{ modelPath(create.model_kind) }}</code>
          </div>
          <label class="flex flex-col gap-1 text-sm">供应商<SSelect v-model="create.provider" :items="providers(create.model_kind).map(p => ({ label: p, value: p }))" /></label>
          <label class="flex flex-col gap-1 text-sm">合规等级<SSelect v-model="create.compliance_level" :items="levelItems" /></label>
          <label class="flex flex-col gap-1 text-sm">上游模型名<SInput v-model="create.upstream_model" :maxlength="200" /></label>
          <label class="flex flex-col gap-1 text-sm">Base URL（{{ customBase(create.provider) ? '必填' : '选填' }}）<SInput v-model="create.base_url" :maxlength="500" /></label>
          <label class="flex flex-col gap-1 text-sm">权重<SInputNumber v-model="create.weight" :min="1" :max="1000" /></label>
          <label class="flex flex-col gap-1 text-sm">优先级<SInputNumber v-model="create.priority" :min="0" :max="100" /></label>
        </div>
        <label v-if="create.compliance_level==='domestic_subscription'" class="flex flex-col gap-1 text-sm">
          套餐专用端点
          <select v-model="create.base_url" class="border p-2 rounded max-w-full">
            <option value="">请选择</option>
            <option v-for="base in planBases.data.value" :key="base">{{base}}</option>
          </select>
        </label>
        <p v-if="trackError" role="alert" class="text-sm text-destructive">{{trackError}}</p>
        <ChannelLimits v-model="create.limits" :kind="create.model_kind" :provider="create.provider" />
        <label class="flex flex-col gap-1 text-sm">API 密钥（选填，可稍后设置）<SInput v-model="create.secret" type="password" autocomplete="off" /></label>
      </ActionDialog>
    </div>
    <div class="flex flex-wrap gap-2">
      <SInput v-model="filter" placeholder="按名称或模型筛选" class="w-64" aria-label="筛选" clearable />
      <SSelect v-model="kind" aria-label="模型类型" :items="[{ label: '全部类型', value: '' }, ...kinds]" class="w-40" />
      <label v-if="config" class="flex gap-2 items-center text-sm"><input type="checkbox" v-model="personalOnly">仅个人套餐</label>
    </div>
    <Connections v-if="config" />
    <p v-if="!editPlan && (busy||error||message)" role="status" :class="error?'text-destructive':'text-primary'">
      {{busy?'正在执行，请勿重复提交':error||message}}
      <RouterLink v-if="lastProbe && !busy" :to="paths.usage(lastProbe.channel,lastProbe.id)">查看本次用量与链路 ↗</RouterLink>
    </p>
    <SDialog :open="!!editPlan" title="编辑渠道" @update:open="(v:boolean)=>{if(!v)editPlan=''}">
      <form v-if="editPlan&&config" class="grid gap-4 text-sm" @submit.prevent="applyProvider">
        <b>{{config.models[editPlan].provider}} · 仅内部使用</b>
        <code class="break-all">{{config.channels[editPlan].endpoint}}</code>
        <p>凭证由共享连接加密保存，轮换请到内部渠道连接。设置仅影响此行对应的模型，停用后相关请求将被拦截。</p>
        <label>每分钟请求上限<input class="border rounded p-2 block w-full" type="number" v-model.number="form.rpm" min="1" max="6" required></label>
        <label>超时秒数<input class="border rounded p-2 block w-full" type="number" v-model.number="form.timeout" min="10" max="120" required></label>
        <label class="flex gap-2"><input type="checkbox" v-model="form.enabled">启用渠道</label>
        <p v-if="error" role="alert">{{error}}</p><SButton type="submit" :loading="busy">保存渠道</SButton>
      </form>
    </SDialog>
    <div v-if="guarded" ref="guardPanel" tabindex="-1">
      <SupplyGuard :key="guarded.id" :channel="guarded" :manage="manageable(guarded)" @close="guardId = ''" />
    </div>
    <SDialog :open="!!sample" title="调用示例" @update:open="(v: boolean) => { if (!v) sample = null }">
      <div v-if="sample" class="flex flex-col gap-3 text-sm">
        <p>{{ kindLabels[sample.model_kind] }} · {{ sample.model }}</p>
        <p>将 GATEWAY_URL 设为网关根地址（不含 /v1），GATEWAY_TOKEN 设为授权令牌。执行命令会产生真实调用，渠道按权重选择。</p>
        <p v-if="sample.model_kind === 'rerank'">重排也支持 /v1/rank。仅提交文本数组。</p>
        <pre class="max-w-2xl whitespace-pre-wrap break-all">{{ exampleRequest(sample) }}</pre>
        <SButton size="sm" @click="copyRequest(sample)">{{ copied || '复制命令' }}</SButton>
      </div>
    </SDialog>
    <SAlert v-if="releases.isError.value" color="destructive" :description="errorText(releases.error.value)" />
    <SDialog :open="!!releaseId" title="模型发布" @update:open="(open: boolean) => { if (!open) releaseId = '' }">
      <ReleasePanel v-if="selected && releases.data.value && channels.data.value" :key="selected.id" :channel="selected" :all="channels.data.value" :catalog="releases.data.value" />
    </SDialog>
    <SAlert v-if="channels.isError.value" color="destructive" :description="errorText(channels.error.value)" />
    <STable :columns="columns" :data="rows" :row-key="(row: {id:string}) => row.id" :multiple="false">
      <template #name="{ row }">
        <div class="flex flex-col">
          <span>{{ row.name }} <STag size="xs" variant="outline" :content="LEVELS[row.compliance_level as Level] ?? row.compliance_level" /></span>
          <span class="text-xs text-muted-foreground">{{row.alias ? "内部" : "对外"}} {{ row.model }}</span>
          <span class="text-xs">{{ kindLabels[row.model_kind as Kind] }} · {{ row.alias ? "仅员工使用" : modelPath(row.model_kind) }}</span>
          <span v-if="row.dimensions" class="text-xs">{{ row.dimensions }} 维</span>
          <span v-if="row.max_documents" class="text-xs">最多 {{ row.max_documents }} 篇文档</span>
        </div>
      </template>
      <template #provider="{ row }">
        <div class="flex flex-col text-sm">
          <span>{{ row.alias && config ? config.models[row.alias].provider : row.provider }} · {{ row.upstream_model }}</span>
          <span v-if="row.base_url" class="text-xs text-muted-foreground block max-w-60 whitespace-normal break-all">{{ row.base_url }}</span>
          <span v-if="!row.has_secret && !row.alias" class="text-xs text-warning">未设置密钥</span>
          <span v-else-if="row.secret_version" class="block text-xs">凭据 v{{ row.secret_version }}</span>
          <div v-if="row.secret_expires_at" class="text-xs" :class="Date.parse(row.secret_expires_at) < Date.now() + 604800000 ? 'text-warning' : ''">{{ Date.parse(row.secret_expires_at) <= Date.now() ? '凭据已到期' : '轮换期限' }} · {{ new Date(row.secret_expires_at).toLocaleString() }}</div>
        </div>
      </template>
      <template #weight="{ row }">
        {{row.alias ? "内部绑定" : row.weight+" / "+row.priority}}
        <div v-if="row.rpm || row.tpm" class="text-xs text-muted-foreground">{{ row.rpm ?? '默认' }} RPM · {{ row.tpm ?? '默认' }} TPM</div>
        <div v-if="row.timeout_seconds || row.max_retries != null" class="text-xs text-muted-foreground">超时 {{ row.timeout_seconds ? row.timeout_seconds + ' 秒' : '默认' }} · 重试 {{ row.max_retries ?? '默认' }}</div>
        <div v-if="row.context_tokens" class="text-xs text-muted-foreground">{{ row.model_kind === 'image_generation' ? '单次上限 ' + row.context_tokens + ' 张' : row.model_kind === 'transcription' ? '单次上限 ' + row.context_tokens + ' 秒' : '上下文 ' + row.context_tokens + ' token' }}</div>
      </template>
      <template #status="{ row }">
        <STag size="sm" variant="soft" :color="statusColor(row.status)" :content="staffStatus(row.status)" />
        <div v-if="health[row.id]" class="text-xs">
          <template v-if="typeof health[row.id] === 'string'">{{ health[row.id] }}</template>
          <template v-else>
            {{ staffStatus((health[row.id] as Schemas['ChannelHealthOut']).status) }}：近 {{ (health[row.id] as Schemas['ChannelHealthOut']).window_minutes }} 分钟
            {{ (health[row.id] as Schemas['ChannelHealthOut']).calls }} 次，失败 {{ (health[row.id] as Schemas['ChannelHealthOut']).failed }} 次
            <div class="text-muted-foreground">{{ (health[row.id] as Schemas['ChannelHealthOut']).source === 'attempts' ? '上游尝试' : '仅计量样本' }} · 至少 {{ (health[row.id] as Schemas['ChannelHealthOut']).min_calls }} 次</div>
          </template>
        </div>
      </template>
      <template #projected_at="{ row }">
        <p v-if="row.alias" class="text-xs">{{row.checked ? "已验证 "+when(row.checked) : "待试调"}}</p>
        <p v-else-if="managed(row)" class="text-xs">{{ ['group','canary'].includes(managed(row)?.stage ?? '') ? '灰度中，完成或回退后可调整路由。' : '' }}配置 v{{ managed(row)?.revision }} · 回读 {{ managed(row)?.observed?.revision ?? '未确认' }}</p>
        <span v-if="row.alias" class="block text-xs text-muted-foreground">连接密钥 v{{ config?.channels[row.alias]?.credentialVersion }}</span>
        <span v-if="row.projection_error" class="text-xs text-destructive">{{ row.projection_error }}</span>
        <span v-else-if="!row.alias" class="text-xs">{{ formatTime(row.projected_at) }}</span>
      </template>
      <template #id="{ row }">
        <div v-if="row.alias" class="flex flex-wrap gap-2 text-sm items-center max-w-64">
          <SButton size="sm" variant="ghost" @click="checkHealth(row)">健康</SButton>
          <SButton v-if="manage && config?.channels[row.alias]?.mine && manageable(row)" size="sm" variant="outline" @click="editProvider(row.alias)">编辑</SButton>
          <SButton v-if="invoke" size="sm" variant="outline" :disabled="!config?.channels[row.alias]?.mine||!usable||!planState?.scope.models.includes(row.model)||!config?.channels[row.alias]?.ready||!config?.models[row.alias]?.priced" @click="testPlan(row.alias)">真实试调</SButton>
          <RouterLink v-if="can('catalog:read')" class="text-primary" :to="paths.catalog(row.alias)">模型上架</RouterLink>
          <RouterLink v-if="can('observability:read')" class="text-primary" :to="paths.usage(row.name)">用量</RouterLink>
        </div>
        <div v-else class="flex flex-wrap gap-1">
          <SButton size="sm" variant="ghost" @click="checkHealth(row)">健康</SButton>
          <SButton v-if="row.status !== 'archived'" size="sm" variant="ghost" @click="showGuard(row.id)">渠道预案</SButton>
          <SButton v-if="row.status === 'active'" size="sm" variant="ghost" @click="sample = row; copied = ''">调用示例</SButton>
          <template v-if="manageable(row) && row.status !== 'archived'">
            <SButton v-if="row.status === 'active' && releases.data.value" size="sm" variant="ghost" @click="releaseId = row.id">模型发布</SButton>
            <ActionDialog
              v-if="!['group', 'canary'].includes(managed(row)?.stage ?? '')"
              :label="managed(row) ? '路由设置' : '编辑'"
              variant="ghost"
              field="备注"
              :optional="!managed(row)"
              :ready="edit.weight != null && edit.priority != null && edit.upstream_model.trim() !== '' && (!customBase(row.provider) || !!edit.base_url.trim())"
              :action="(n: string) => saveEdit(row, n)"
              @open="prepare(row)"
            >
              <p class="text-sm">{{ row.model }} · {{ kindLabels[row.model_kind as Kind] }} · {{ row.provider }}。优先级数字越小越先使用，同级权重越大分配越多。提交后请在模型发布中核对回读结果。<strong v-if="managed(row)" class="block mt-2 text-warning">若此渠道用于组合模型，调整权重或优先级会使原绑定失效。请先安排变更窗口，提交后在模型上架页重新检查并交另一人复核。</strong></p>
              <label v-if="!managed(row)" class="flex flex-col gap-1 text-sm">上游模型名<SInput v-model="edit.upstream_model" :maxlength="200" /></label>
              <label v-if="!managed(row)" class="flex flex-col gap-1 text-sm">Base URL（{{ customBase(row.provider) ? '必填' : '留空则清除' }}）<SInput v-model="edit.base_url" :maxlength="500" /></label>
              <label class="flex flex-col gap-1 text-sm">权重<SInputNumber v-model="edit.weight" :min="1" :max="1000" /></label>
              <label class="flex flex-col gap-1 text-sm">优先级<SInputNumber v-model="edit.priority" :min="0" :max="100" /></label>
              <ChannelLimits v-if="!managed(row)" v-model="edit.limits" :kind="row.model_kind" :provider="row.provider" />
            </ActionDialog>
            <ActionDialog
              v-if="!managed(row)"
              label="设置密钥"
              variant="ghost"
              :field="null"
              confirm-text="保存"
              description="新密钥会覆盖旧密钥，且之后无法查看。"
              :ready="secret.length > 0"
              :action="() => setSecret(row)"
              @open="secret = ''; secretEnd = ''"
            >
              <label class="flex flex-col text-sm">到期时间（北京时间，选填）<input type="datetime-local" v-model="secretEnd"/></label>
              <SInput v-model="secret" type="password" autocomplete="off" aria-label="API 密钥" />
            </ActionDialog>
            <ActionDialog
              v-if="row.status === 'active'"
              label="停用"
              variant="ghost"
              color="warning"
              field="备注"
              :action="(n: string) => patch(row, { status: 'disabled', note: n })"
            />
            <ActionDialog
              v-else
              label="启用"
              variant="ghost"
              field="备注"
              :action="(n: string) => patch(row, { status: 'active', note: n })"
            />
            <ActionDialog
              label="归档"
              variant="ghost"
              color="destructive"
              field="备注"
              description="归档是永久下线，不可恢复。"
              :action="(n: string) => patch(row, { status: 'archived', note: n })"
            />
          </template>
        </div>
      </template>
    </STable>
  </section>
</template>
