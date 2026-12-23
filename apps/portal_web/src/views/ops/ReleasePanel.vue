<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { formatTime } from '../../format'
import { kindLabels } from '../../modelKinds'

type Channel = Schemas['ChannelOut']
type Action = Schemas['StageIn']['action']
const props = defineProps<{ channel: Channel; all: Channel[]; catalog: Schemas['ReleaseCatalog'] }>()
const cache = useQueryClient()
const binding = computed(() => props.catalog.bindings.find(b => b.channel_id === props.channel.id))
const stages: Record<string, string> = { stable: '原版本', group: '测试组', canary: '小流量', live: '已全量', rollback: '已回退' }
const available = computed(() => props.catalog.connections.filter(c =>
  c.provider === props.channel.provider && c.base_url === props.channel.base_url && c.compliance_level === props.channel.compliance_level
))
const connectionId = ref(binding.value?.connection_id ?? available.value[0]?.id ?? '')
const connection = computed(() => available.value.find(c => c.id === connectionId.value))
const pools = computed(() => props.catalog.pools.filter(p => p.connection_id === connectionId.value))
const poolId = ref(binding.value?.pool_id ?? pools.value[0]?.id ?? '')
const pool = computed(() => pools.value.find(p => p.id === poolId.value))
const linked = computed(() => props.all.filter(c => c.status !== 'archived' && props.catalog.bindings.some(b => b.connection_id === connectionId.value && b.channel_id === c.id)))
const issued = computed(() => linked.value.filter(c => props.catalog.bindings.some(b => b.pool_id === poolId.value && b.channel_id === c.id)))
const name = ref('')
const secret = ref('')
const validUntil=ref('')
const poolName = ref('')
const rpm = ref(props.channel.rpm ?? 60)
const tpm = ref(props.channel.tpm ?? 100000)
const contract = ref(binding.value?.contract ?? props.channel.model_kind)
const media = props.channel.model_kind === 'image_generation' ? 'image' : props.channel.model_kind === 'transcription' ? 'second' : null
const unit = ref<'tokens' | 'request' | 'image' | 'second'>(media ?? (props.channel.model_kind === 'rerank' ? 'request' : 'tokens'))
const candidate = ref(binding.value?.candidate || props.channel.upstream_model)
const group = ref('')
const percent = ref(5)
const busy = ref(false)
const error = ref('')
const result = ref('')
const verified = computed(() => !!binding.value?.observed && !binding.value.observed.mismatch.length &&
  binding.value.observed.revision === binding.value.revision && !props.channel.projection_error)
const canAdvance = computed(() => verified.value && !!binding.value?.trial?.ok && candidate.value.trim() === binding.value.candidate)
const staged = computed(() => ['group','canary'].includes(binding.value?.stage ?? ''))
const params = computed(() => ({ path: { channel_id: props.channel.id } }))

async function perform(action: () => Promise<string | Schemas['ProjectionOut']>) {
  if (busy.value) return
  busy.value = true
  result.value = error.value = ''
  try {
    const response = await action()
    if (typeof response === 'string') result.value = response
    else if (Object.keys(response.failures).length) {
      error.value = Object.entries(response.failures).map(([key, value]) => key + ' · ' + value).join('，')
    } else result.value = '已核对渠道 ' + response.channels.join('、')
    await Promise.all(['model-releases','channels','marketplace'].map(key => cache.invalidateQueries({ queryKey: [key] })))
  } catch (e) {
    error.value = errorText(e)
  } finally {
    secret.value = ''
    busy.value = false
  }
}
async function connect() {
  const row = await unwrap(api.POST('/api/v1/model-releases/connections', {
    body: { name: name.value.trim(), channel_id: props.channel.id, secret: secret.value, expires_at: validUntil.value ? validUntil.value + '+08:00' : null }
  }))
  connectionId.value = row.id
  poolId.value = ''
  name.value = ''
  return '连接已登记'
}
async function addPool() {
  const row = await unwrap(api.POST('/api/v1/model-releases/pools', {
    body: { name: poolName.value.trim(), connection_id: connectionId.value, rpm: rpm.value, tpm: tpm.value }
  }))
  poolId.value = row.id
  poolName.value = ''
  return '配额池已登记，请分配本渠道的额度'
}
const bind = () => unwrap(api.POST('/api/v1/model-releases/bindings', {
  body: { channel_id: props.channel.id, pool_id: poolId.value, rpm: rpm.value, tpm: tpm.value, contract: contract.value.trim(), unit: unit.value }
}))
const correct = () => unwrap(api.PUT('/api/v1/model-releases/bindings/{channel_id}/contract', {
  params: params.value, body: {revision:binding.value!.revision,contract:contract.value.trim(),unit:unit.value}
}))
const rotate = () => unwrap(api.PUT('/api/v1/model-releases/connections/{connection_id}', {
  params: { path: { connection_id: connectionId.value } }, body: { revision: connection.value!.revision, secret: secret.value, expires_at: validUntil.value ? validUntil.value + '+08:00' : null }
}))
async function trial() {
  const sample = await unwrap(api.POST('/api/v1/model-releases/bindings/{channel_id}/trial', {
    params: params.value, body: { revision: binding.value!.revision, candidate: candidate.value.trim() }
  }))
  return sample.ok ? '试跑通过，30 分钟内可发布' : '未通过试跑，不能继续放量'
}
const stage = (action: Action) => perform(() => unwrap(api.POST('/api/v1/model-releases/bindings/{channel_id}/stage', {
  params: params.value, body: {
    revision: binding.value!.revision, action, candidate: binding.value!.candidate,
    percent: percent.value || 5, group_id: action === 'group' ? group.value.trim() : null
  }
})))
</script>

<template>
  <section class="release flex flex-col gap-4 text-sm" aria-label="模型发布工作区">
    <div class="break-all">
      <strong>{{ channel.model }}</strong> · {{ channel.name }} · {{ kindLabels[channel.model_kind] }}
      <p class="text-xs text-muted-foreground">{{ channel.provider }} · {{ channel.base_url || '请先在渠道编辑中填写兼容接口地址' }}</p>
    </div>
    <fieldset v-if="!binding" :disabled="busy" class="flex flex-col gap-3">
      <legend>1　共享连接</legend>
      <label v-if="available.length">已有连接
        <SSelect v-model="connectionId" :items="available.map(c => ({ label: c.name, value: c.id }))" @update:model-value="poolId = ''" />
      </label>
      <div class="grid grid-cols-2 gap-2">
        <label>新连接名称<SInput v-model="name" :maxlength="64" /></label>
        <label>连接有效期（北京时间，选填）<input type="datetime-local" v-model="validUntil" /></label>
        <label>供应商密钥<SInput v-model="secret" type="password" autocomplete="new-password" /></label>
      </div>
      <SButton class="self-start" variant="outline" :disabled="busy || !channel.base_url || !name.trim() || !secret" @click="perform(connect)">登记连接</SButton>
    </fieldset>
    <fieldset v-if="!binding && connection" class="flex flex-col gap-3" :disabled="busy">
      <legend>2　配额池与契约</legend>
      <label v-if="pools.length">已有配额池
        <SSelect v-model="poolId" :items="pools.map(p => ({ label: p.name, value: p.id }))" />
      </label>
      <p v-if="pool" class="text-xs">可分配 {{ pool.rpm - issued.reduce((sum,c) => sum + (c.rpm ?? 0),0) }} RPM · {{ pool.tpm - issued.reduce((sum,c) => sum + (c.tpm ?? 0),0) }} TPM</p>
      <div class="grid grid-cols-2 gap-2">
        <label>每分钟请求数<SInputNumber v-model="rpm" :min="1" :max="10000000" /></label>
        <label>每分钟 Token<SInputNumber v-model="tpm" :min="1" :max="2000000000" /></label>
      </div>
      <div class="flex items-end gap-2">
        <label class="grow">新配额池名称<SInput v-model="poolName" /></label>
        <SButton variant="outline" :disabled="busy || !poolName.trim() || !rpm || !tpm" @click="perform(addPool)">按上方总量建池</SButton>
      </div>
      <div v-if="pool" class="grid grid-cols-2 gap-2">
        <label>契约名（同名复用）<SInput v-model="contract" /></label>
        <label>计费单位
          <p v-if="media">{{ media === 'image' ? '每张图片' : '每个音频秒' }}记 1 个输入单位，单独计价，按次费用填 0。</p>
          <SSelect v-else v-model="unit" :items="[{ label: '按 Token',value: 'tokens' },{ label: '含按次费用',value: 'request' }]" />
        </label>
      </div>
      <p v-if="catalog.contracts.length" class="text-xs text-muted-foreground">已有契约　{{ catalog.contracts.map(c => c.name).join('、') }}</p>
      <p v-if="pool" class="text-xs">绑定会替换渠道密钥和限额。分配给该渠道的额度可在上方调低，绑定后由共享连接管理。</p>
      <SButton v-if="pool" class="self-start" :disabled="busy || !contract.trim() || !rpm || !tpm" @click="perform(bind)">分配并绑定渠道</SButton>
    </fieldset>
    <template v-if="binding && connection">
      <details v-if="binding.stage==='stable' && !binding.trial?.ok">
        <summary class="cursor-pointer">修正试跑契约</summary>
        <p class="text-xs">仅限尚未通过初次试跑的渠道。当前契约 {{binding.contract}}。更换后保留连接和配额，清空旧试跑和回读结果。请重新试跑并核对网关。</p>
        <div class="grid gap-2">
          <label>新契约名<SInput v-model="contract" /></label>
          <label v-if="!media">计费单位<select aria-label="修正计费单位" v-model="unit">
            <option value="tokens">按 Token</option><option value="request">含按次费用</option>
          </select></label>
          <SButton variant="outline" :disabled="busy||!contract.trim()||contract.trim()===binding.contract" @click="perform(correct)">确认修正契约</SButton>
        </div>
      </details>
      <fieldset class="flex flex-col gap-2">
        <legend>{{ connection.name }} · 密钥版本 {{ connection.revision }}</legend>
        <p v-if="connection.expires_at" class="text-xs">当前有效期至 {{formatTime(connection.expires_at)}}</p>
        <p class="break-all text-xs">轮换将同步 {{ linked.map(c => c.name).join('、') }}，并使原试跑结果失效。</p>
        <div class="flex flex-wrap items-end gap-2">
          <label class="grow">共享凭证截止（北京时间，选填）<input type="datetime-local" v-model="validUntil" /></label>
          <label class="grow">新密钥<SInput v-model="secret" type="password" autocomplete="new-password" /></label>
          <SButton variant="outline" :disabled="busy || !secret" @click="perform(rotate)">轮换共享密钥</SButton>
        </div>
      </fieldset>
      <div class="flex flex-col gap-2">
        <div class="flex flex-wrap items-center gap-2">
          <strong>{{ verified ? '' : '目标 · ' }}{{ stages[binding.stage] }}{{ binding.percent ? ' · ' + binding.percent + '%' : '' }}</strong>
          <span>配置 v{{ binding.revision }} · 回读 {{ binding.observed?.revision ? 'v' + binding.observed.revision : '未确认' }}</span>
          <STag :color="verified ? 'success' : 'warning'" :content="verified ? '回读一致' : '待核查'" />
        </div>
        <p class="text-xs text-muted-foreground">{{ pool?.name }} · {{ channel.rpm }} RPM · {{ channel.tpm }} TPM · 契约 {{ binding.contract }} · {{ formatTime(binding.read_at) }}</p>
        <p v-if="binding.test_group" class="break-all text-xs">测试组 {{ binding.test_group }}</p>
        <SAlert v-if="channel.projection_error" color="destructive" :description="channel.projection_error" />
        <div class="flex flex-wrap gap-2">
          <SButton variant="outline" size="sm" :disabled="busy" @click="stage('verify')">回读网关</SButton>
          <SButton variant="outline" size="sm" :disabled="busy" @click="stage('retry')">重新下发</SButton>
          <SButton v-if="staged || binding.stage === 'live'" color="warning" size="sm" :disabled="busy" @click="stage('rollback')">回退至 {{ binding.previous_model }}</SButton>
        </div>
      </div>
      <fieldset class="flex flex-col gap-2">
        <legend>版本差异与试跑</legend>
        <div class="flex items-end gap-2">
          <label class="min-w-0 grow">候选上游版本<SInput v-model="candidate" :disabled="busy || staged" /></label>
          <SButton variant="outline" :disabled="busy || !candidate.trim()" @click="perform(trial)">受控试跑</SButton>
        </div>
        <p class="break-all">{{ channel.upstream_model }} → {{ candidate.trim() || '待填写' }}</p>
        <p class="text-xs text-muted-foreground">仅更换上游型号。固定样本会向获准地址发出一次真实请求，可能产生费用。对话核对上游型号、流式工具和用量。检索核对条数与结构。按 Token 计价时缺少用量或总数不符会阻止放量。</p>
        <p class="text-xs text-muted-foreground">已开启准入门禁时，先试跑当前版本交独立管理员复核。切换版本前，请用同一连接、模型和契约建立独立渠道并通过候选版本准入。</p>
        <div v-if="binding.trial" class="rounded border p-2 text-xs">
          <strong>{{ binding.candidate }} · {{ binding.trial.ok ? '通过' : '失败' }}</strong> · {{ binding.trial.summary }}
          <p>{{ formatTime(binding.trial.checked_at) }} · {{ binding.trial.duration_ms }} ms · 价目 v{{ binding.price_version }} · 样本预估（优先标准售价，无售价时按渠道成本） {{ binding.trial.estimated_micros == null ? '不可用' : binding.trial.estimated_micros + ' 微元' }}</p>
        </div>
        <div v-if="!staged && candidate.trim() !== channel.upstream_model" class="flex items-end gap-2">
          <label class="min-w-0 grow">测试部门或客户组织 ID<SInput v-model="group" /></label>
          <SButton :disabled="busy || !canAdvance || !group.trim()" @click="stage('group')">投放测试组</SButton>
        </div>
        <div v-if="binding.stage === 'group'" class="flex items-end gap-2">
          <label>测试组外流量（1–10%）<SInputNumber v-model="percent" :min="1" :max="10" /></label>
          <SButton :disabled="busy || !canAdvance || !percent" @click="stage('canary')">小流量发布</SButton>
        </div>
        <SButton v-if="binding.stage === 'canary'" :disabled="busy || !canAdvance" @click="stage('live')">全量发布</SButton>
      </fieldset>
    </template>
    <SAlert v-if="error" color="destructive" :description="error" />
    <p v-else class="text-xs" role="status">{{ busy ? '正在处理…' : result }}</p>
  </section>
</template>

<style scoped>
.release { max-height: 70vh; overflow-y: auto; padding: 0 0.3rem; }
.release fieldset { min-width: 0; border-top: 1px solid var(--s-border); padding-top: 0.5rem; }
.release legend { font-weight: 600; }
.release label { display: flex; flex-direction: column; gap: 0.25rem; }
</style>
