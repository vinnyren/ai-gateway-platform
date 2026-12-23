<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { api, unwrap, errorText, type Schemas } from '../../api/client'
import { formatTime } from '../../format'
import { useStaff } from '../../staff/perms'

type Entry = Schemas['EndpointRecord']
type Kind = Entry['kind']
type Action = Schemas['EndpointDecision']['action']
const kinds: Record<Kind, string> = {
  trial: '渠道试跑与健康探测',
  supplier: '余额、报价与容量采集',
  probe: '验真题面采集',
  subscription: '企业订阅渠道地址',
  mcp: 'MCP 服务',
  agent: 'A2A 智能体',
  guard: '审核护栏',
  pass: '认证透传'
}
const labels: Record<Entry['state'], string> = {
  pending: '待复核',
  active: '已启用',
  rejected: '已驳回',
  revoked: '已停用'
}
const verbs: Record<Action, string> = { activate: '批准启用', reject: '驳回申请', revoke: '停用地址' }
const { can } = useStaff()
const write = computed(() => can('integration:manage'))
const byChannel = (kind: Kind) => ['trial', 'probe', 'supplier'].includes(kind)
const shown = ref(false)
const client = useQueryClient()
const records = useQuery({
  queryKey: ['service-endpoints'],
  queryFn: () => unwrap(api.GET('/api/v1/gateway/endpoints'))
})
const channels = useQuery({
  queryKey: ['endpoint-channels'],
  queryFn: () => unwrap(api.GET('/api/v1/channels')),
  enabled: computed(() => shown.value && can('channel:read'))
})
const candidates = computed(() =>
  (channels.data.value ?? []).filter(
    (c) => c.compliance_level !== 'internal_experiment' && c.status !== 'archived'
  )
)
const empty = () => ({ kind: 'trial' as Kind, channel_id: '', name: '', url: '', note: '' })
const draft = reactive(empty())
const target = computed(() => candidates.value.find((c) => c.id === draft.channel_id))
const endpoint = computed(() => (draft.kind === 'trial' ? (target.value?.base_url ?? '') : draft.url))
const review = ref<{ item: Entry; action: Action }>()
const busy = ref(false)
const error = ref('')
const result = ref('')
const activeOnly = ref(true)
const visible = computed(() =>
  (records.data.value ?? []).filter((r) => !activeOnly.value || ['pending', 'active'].includes(r.state))
)
function resetDestination() {
  draft.url=''
  draft.channel_id=''
}
function open(item?: Entry, action?: Action) {
  Object.assign(draft, empty())
  review.value = item && action ? { item, action } : undefined
  shown.value = true
  error.value = result.value = ''
}
async function save() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const decision = review.value
    const saved = decision
      ? await unwrap(
          api.POST('/api/v1/gateway/endpoints/{key}/decision', {
            params: { path: { key: decision.item.id } },
            body: { action: decision.action, note: draft.note }
          })
        )
      : await unwrap(
          api.POST('/api/v1/gateway/endpoints', {
            body: {
              kind: draft.kind,
              channel_id: byChannel(draft.kind) ? draft.channel_id : null,
              name: byChannel(draft.kind) ? '' : draft.name,
              url: endpoint.value,
              note: draft.note
            }
          })
        )
    result.value =
      saved.state === 'pending'
        ? '申请已登记，请另一位管理员核对地址及用途。'
        : saved.name + ' · ' + labels[saved.state]
    shown.value = false
    await Promise.all(
      ['service-endpoints', 'gw-resources', 'supplier-endpoints', 'supplier'].map((key) =>
        client.invalidateQueries({ queryKey: [key] })
      )
    )
  } catch (e) {
    error.value = errorText(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <details class="work-panel p-4 text-sm min-w-0" id="services">
    <summary class="font-semibold cursor-pointer">
      受信服务地址 · {{ records.data.value?.filter((r) => r.state === 'active').length ?? 0 }} 项启用
    </summary>
    <p class="mt-3 text-muted-foreground">
      为普通渠道和网关登记服务。经另一位管理员复核后，地址可用于实际请求。密钥在渠道中单独管理，个人套餐在渠道页配置。
    </p>
    <div class="flex gap-3 items-center flex-wrap my-3">
      <SButton size="sm" v-if="write" @click="open()">登记服务地址</SButton>
      <label class="flex gap-2"><input type="checkbox" v-model="activeOnly" />仅显示待复核和已启用</label>
    </div>
    <p role="status" v-if="result">{{ result }}</p>
    <p role="alert" v-if="records.error.value">{{ errorText(records.error.value) }}</p>
    <p v-else-if="!visible.length" class="text-muted-foreground">
      暂无相应登记。这里仅列出通过后台申请的地址。
    </p>
    <div v-else class="overflow-x-auto">
      <table class="text-left w-full">
        <thead>
          <tr>
            <th>用途与引用</th>
            <th>地址及说明</th>
            <th>状态</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in visible" :key="item.id">
            <td>
              {{ kinds[item.kind] }}<br /><code>{{
                item.channel_id || item.kind === 'subscription' ? item.name : item.kind + '.' + item.name
              }}</code>
            </td>
            <td class="break-all max-w-80">
              {{ item.url }}<br />{{ item.note
              }}<small v-if="item.decision_note"> · {{ item.decision_note }}</small>
            </td>
            <td>
              {{ labels[item.state] }}<br /><small>{{
                formatTime(item.reviewed_at ?? item.created_at)
              }}</small>
            </td>
            <td>
              <div v-if="write" class="flex gap-2 flex-wrap">
                <template v-if="item.state === 'pending'">
                  <SButton v-if="!item.mine" size="sm" @click="open(item, 'activate')">批准启用</SButton>
                  <span v-else>等待他人复核</span>
                  <SButton size="sm" variant="outline" @click="open(item, 'reject')">{{
                    item.mine ? '撤回申请' : '驳回申请'
                  }}</SButton>
                </template>
                <SButton
                  v-if="item.state === 'active'"
                  size="sm"
                  variant="outline"
                  @click="open(item, 'revoke')"
                  >停用地址</SButton
                >
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </details>
  <SDialog
    :open="shown"
    :title="review ? verbs[review.action] : '登记服务地址'"
    @update:open="(v: boolean) => (shown = v)"
  >
    <form class="personal-fields" @submit.prevent="save">
      <template v-if="!review">
        <label
          >地址用途<select
            v-model="draft.kind"
            @change="resetDestination"
          >
            <option v-for="(title, kind) in kinds" :key="kind" :value="kind">{{ title }}</option>
          </select></label
        >
        <template v-if="byChannel(draft.kind)">
          <label
            >适用渠道<select required v-model="draft.channel_id">
              <option value="" disabled>选择普通渠道</option>
              <option v-for="c in candidates" :key="c.id" :value="c.id">{{ c.name }} · {{ c.model }}</option>
            </select></label
          >
          <p v-if="!candidates.length">
            <RouterLink to="/admin/channels" class="text-primary">先创建普通渠道</RouterLink
            >，并确认具有渠道管理权限。
          </p>
        </template>
        <label v-else
          >引用名称<input
            v-model.trim="draft.name"
            required
            maxlength="60"
            pattern="[A-Za-z][A-Za-z0-9_\.\-]*"
            placeholder="例如 billing"
        /></label>
        <template v-if="draft.kind === 'trial'"
          ><p class="break-all">渠道地址 · {{ endpoint || '请在渠道中填写 HTTPS 根地址' }}</p>
          <p>试跑和主动健康探测会使用渠道密钥，可能产生供应商费用。</p></template
        >
        <label v-else
          >HTTPS 地址<input
            type="url"
            maxlength="500"
            required
            v-model.trim="draft.url"
            placeholder="https://service.example.com/api"
        /></label>
        <p v-if="draft.kind === 'supplier'">使用 GET 采集供应商快照或监控指标，生效后停止接收手填样本。</p>
        <p v-if="draft.kind === 'probe'">验真任务会向该地址提交题目和模型版本，请确认已获授权。</p>
        <p>仅允许公网 HTTPS 域名。请勿在地址或说明中填入凭据。</p>
      </template>
      <template v-else>
        <b>{{ kinds[review.item.kind] }} · {{ review.item.name }}</b>
        <p class="break-all">{{ review.item.url }}</p>
        <p>{{ review.item.note }}</p>
        <p v-if="review.action === 'activate'">
          请核对服务归属与传输范围。启用后，相关操作可向此地址发送真实请求。
        </p>
        <p v-if="review.action === 'revoke'">
          停止后续引用。已发布的资源、渠道和部署配置须在对应页面单独停用。
        </p>
      </template>
      <label>操作说明<input required minlength="2" maxlength="200" v-model.trim="draft.note" /></label>
      <p v-if="error" role="alert">{{ error }}</p>
      <SButton type="submit" :loading="busy" :disabled="!review && !endpoint">{{
        review ? '确认操作' : '提交复核'
      }}</SButton>
    </form>
  </SDialog>
</template>
<style scoped src="./personal/fields.css"></style>
<style scoped>
th,
td {
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
  min-width: 110px;
}
</style>
