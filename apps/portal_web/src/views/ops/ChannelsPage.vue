<script setup lang="ts">
/** 渠道：上游供应商账号与路由权重（ADR-0018）。名称、模型、合规等级、供应商建后不可改。 */
import { computed, reactive, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { staffStatus, statusColor } from '../../staff/labels'
import { plans } from './probe'
import { useStaff } from '../../staff/perms'

type Channel = Schemas['ChannelOut']
type Provider = Schemas['Provider']
type Level = Schemas['ComplianceLevel']

const PROVIDERS: Provider[] = ['openai', 'anthropic', 'gemini', 'vertex_ai', 'bedrock', 'deepseek', 'dashscope', 'volcengine', 'zai', 'moonshot', 'openai_compatible']
const LEVELS: Record<Level, string> = { official: '官方 API', domestic_subscription: '国内订阅', internal_experiment: '内部实验' }

const queryClient = useQueryClient()
const { can } = useStaff()
const channels = useQuery({ queryKey: ['channels'], queryFn: () => unwrap(api.GET('/api/v1/channels')) })
const refresh = () => queryClient.invalidateQueries({ queryKey: ['channels'] })
const filter = ref('')
const rows = computed(() =>
  (channels.data.value ?? []).filter(c => !filter.value.trim() || c.name.includes(filter.value.trim()) || c.model.includes(filter.value.trim()))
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

const levelItems = computed(() =>
  (Object.entries(LEVELS) as [Level, string][])
    .filter(([v]) => v !== 'internal_experiment' || can('channel:manage_experiment'))
    .map(([value, label]) => ({ value, label }))
)
const create = reactive({
  name: '',
  model: '',
  provider: 'openai' as Provider,
  compliance_level: 'official' as Level,
  upstream_model: '',
  base_url: '',
  secret: '',
  weight: 1 as number | null,
  priority: 0 as number | null
})
function preset(plan: typeof plans[number]) {
  Object.assign(create, {
    name: plan.name, model: 'exp/' + plan.name, provider: 'openai_compatible', secret: '',
    compliance_level: 'internal_experiment', upstream_model: plan.model,
    base_url: plan.platform === 'ARK'
      ? 'https://ark.cn-beijing.volces.com/api/coding/v3'
      : 'https://qianfan.baidubce.com/v2/tokenplan/personal'
  })
}
async function createChannel() {
  await unwrap(
    api.POST('/api/v1/channels', {
      body: {
        name: create.name.trim(),
        model: create.model.trim(),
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

const edit = reactive({ upstream_model: '', base_url: '', weight: 1 as number | null, priority: 0 as number | null })
function prepare(c: Channel) {
  Object.assign(edit, { upstream_model: c.upstream_model, base_url: c.base_url ?? '', weight: c.weight, priority: c.priority })
}
async function patch(c: Channel, body: Partial<Schemas['ChannelPatch']>) {
  await unwrap(api.PATCH('/api/v1/channels/{channel_id}', { params: { path: { channel_id: c.id } }, body: { clear_base_url: false, ...body } }))
  await refresh()
}
const saveEdit = (c: Channel, note: string) =>
  patch(c, {
    upstream_model: edit.upstream_model.trim(),
    weight: edit.weight,
    priority: edit.priority,
    ...(edit.base_url.trim() ? { base_url: edit.base_url.trim() } : { clear_base_url: c.base_url !== null }),
    note: note || null
  })
const secret = ref('')
async function setSecret(c: Channel) {
  await unwrap(api.PUT('/api/v1/channels/{channel_id}/secret', { params: { path: { channel_id: c.id } }, body: { secret: secret.value } }))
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
        description="名称、对外模型名、供应商、合规等级创建后不可修改。"
        :ready="create.name.trim().length >= 2 && create.model.trim() !== '' && create.upstream_model.trim() !== ''"
        @open="create.secret = ''"
        :action="createChannel"
      >
        <div v-if="can('channel:manage_experiment')" class="flex flex-wrap gap-1">
          <p class="w-full text-xs text-muted-foreground">填入内部实验参数。实际版本以接入测试的上游响应为准。</p>
          <SButton v-for="p in plans" :key="p.name" type="button" size="xs" variant="outline" @click="preset(p)">{{ p.title }}</SButton>
        </div>
        <div class="grid grid-cols-2 gap-3">
          <label class="flex flex-col gap-1 text-sm">名称<SInput v-model="create.name" :maxlength="63" /></label>
          <label class="flex flex-col gap-1 text-sm">对外模型名<SInput v-model="create.model" :maxlength="128" /></label>
          <label class="flex flex-col gap-1 text-sm">供应商<SSelect v-model="create.provider" :items="PROVIDERS.map(p => ({ label: p, value: p }))" /></label>
          <label class="flex flex-col gap-1 text-sm">合规等级<SSelect v-model="create.compliance_level" :items="levelItems" /></label>
          <label class="flex flex-col gap-1 text-sm">上游模型名<SInput v-model="create.upstream_model" :maxlength="200" /></label>
          <label class="flex flex-col gap-1 text-sm">Base URL（选填）<SInput v-model="create.base_url" :maxlength="500" /></label>
          <label class="flex flex-col gap-1 text-sm">权重<SInputNumber v-model="create.weight" :min="1" :max="1000" /></label>
          <label class="flex flex-col gap-1 text-sm">优先级<SInputNumber v-model="create.priority" :min="0" :max="100" /></label>
        </div>
        <label class="flex flex-col gap-1 text-sm">API 密钥（选填，可稍后设置）<SInput v-model="create.secret" type="password" autocomplete="off" /></label>
      </ActionDialog>
    </div>
    <SInput v-model="filter" placeholder="按名称或模型筛选" class="w-64" aria-label="筛选" clearable />
    <SAlert v-if="channels.isError.value" color="destructive" :description="errorText(channels.error.value)" />
    <STable :columns="columns" :data="rows" :row-key="(row: Channel) => row.id" :multiple="false">
      <template #name="{ row }">
        <div class="flex flex-col">
          <span>{{ row.name }} <STag size="xs" variant="outline" :content="LEVELS[row.compliance_level as Level] ?? row.compliance_level" /></span>
          <span class="text-xs text-muted-foreground">对外 {{ row.model }}</span>
        </div>
      </template>
      <template #provider="{ row }">
        <div class="flex flex-col text-sm">
          <span>{{ row.provider }} · {{ row.upstream_model }}</span>
          <span v-if="row.base_url" class="text-xs text-muted-foreground">{{ row.base_url }}</span>
          <span v-if="!row.has_secret" class="text-xs text-warning">未设置密钥</span>
        </div>
      </template>
      <template #weight="{ row }">{{ row.weight }} / {{ row.priority }}</template>
      <template #status="{ row }">
        <STag size="sm" variant="soft" :color="statusColor(row.status)" :content="staffStatus(row.status)" />
        <div v-if="health[row.id]" class="text-xs">
          <template v-if="typeof health[row.id] === 'string'">{{ health[row.id] }}</template>
          <template v-else>
            {{ staffStatus((health[row.id] as Schemas['ChannelHealthOut']).status) }}：近 {{ (health[row.id] as Schemas['ChannelHealthOut']).window_minutes }} 分钟
            {{ (health[row.id] as Schemas['ChannelHealthOut']).calls }} 次，失败 {{ (health[row.id] as Schemas['ChannelHealthOut']).failed }}
          </template>
        </div>
      </template>
      <template #projected_at="{ row }">
        <span v-if="row.projection_error" class="text-xs text-destructive">{{ row.projection_error }}</span>
        <span v-else class="text-xs">{{ formatTime(row.projected_at) }}</span>
      </template>
      <template #id="{ row }">
        <div class="flex flex-wrap gap-1">
          <SButton size="sm" variant="ghost" @click="checkHealth(row)">健康</SButton>
          <template v-if="manageable(row) && row.status !== 'archived'">
            <ActionDialog
              label="编辑"
              variant="ghost"
              field="备注"
              optional
              :ready="edit.upstream_model.trim() !== ''"
              :action="(n: string) => saveEdit(row, n)"
              @open="prepare(row)"
            >
              <label class="flex flex-col gap-1 text-sm">上游模型名<SInput v-model="edit.upstream_model" :maxlength="200" /></label>
              <label class="flex flex-col gap-1 text-sm">Base URL（留空则清除）<SInput v-model="edit.base_url" :maxlength="500" /></label>
              <label class="flex flex-col gap-1 text-sm">权重<SInputNumber v-model="edit.weight" :min="1" :max="1000" /></label>
              <label class="flex flex-col gap-1 text-sm">优先级<SInputNumber v-model="edit.priority" :min="0" :max="100" /></label>
            </ActionDialog>
            <ActionDialog
              label="设置密钥"
              variant="ghost"
              :field="null"
              confirm-text="保存"
              description="新密钥会覆盖旧密钥，且之后无法查看。"
              :ready="secret.length > 0"
              :action="() => setSecret(row)"
              @open="secret = ''"
            >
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
