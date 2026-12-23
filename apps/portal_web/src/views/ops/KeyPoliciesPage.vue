<script setup lang="ts">
import { useRoute } from 'vue-router'
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, unwrap, errorText, type Schemas } from '../../api/client'
import { useStaff } from '../../staff/perms'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
const { can } = useStaff()
const manage = computed(() => can('integration:manage'))
const keywords = ref(''),
  q = ref(''),
  offset = ref(0)
const index = useQuery({
  queryKey: ['key-index', q, offset],
  queryFn: () =>
    unwrap(api.GET('/api/v1/gateway/keys', { params: { query: { q: q.value, offset: offset.value } } })),
  retry: false
})
const route=useRoute()
const directory = computed(() => {
  const raw=index.data.value
  const token=route.query.token
  return !raw||!token||q.value ? raw : {...raw,tokens:raw.tokens.filter(t=>t.id===token)}
})
const choice = ref<Schemas['KeyChoice']>()
const info = ref<Schemas['GatewayKeyInfo']>()
const values = ref<Schemas['PolicyValues']>()
const endpoints = {chat:'对话', text:'文本补全', messages:'Anthropic 消息', responses:'Responses', embedding:'向量', rerank:'重排', image_generation:'图片生成', audio_transcription:'音频转写', passthrough:'认证透传', google_text:'Google 原生文本'}
const blockedNets = ref('')
const regions = ref('')
const tags = ref(''),
  aliases = ref<{ alias: string; model: string }[]>([]),
  error = ref(''),
  notice = ref(''),
  busy = ref(false)
const project = ref(''),
  name = ref(''),
  duration = ref(30),
  cidrs = ref(''),
  models = ref<string[]>([])
const issued = ref('')
const services = computed(
  () => Object.keys(directory.value?.projects ?? {}).length > 0 && can('token:manage') && manage.value
)
function reset() {
  choice.value = undefined
  info.value = undefined
  values.value = undefined
  notice.value = ''
  error.value = ''
}
watch([q, offset], reset)
function fill(data: Schemas['GatewayKeyInfo']) {
  info.value = data
  values.value = JSON.parse(JSON.stringify(data.values))
  blockedNets.value = (data.values.access?.denied_cidrs ?? []).join(', ')
  regions.value = (data.values.access?.regions ?? []).join(', ')
  tags.value = (data.values.tags ?? []).join(', ')
  aliases.value = Object.entries(data.values.aliases ?? {}).map(([alias, model]) => ({ alias, model }))

}
async function inspect(row: Schemas['KeyChoice']) {
  reset()
  choice.value = row
  busy.value = true
  try {
    const data = await unwrap(api.GET('/api/v1/gateway/keys/{uid}', { params: { path: { uid: row.id } } }))
    if (choice.value?.id === row.id) fill(data)
  } catch (e) {
    error.value = errorText(e)
  } finally {
    busy.value = false
  }
}
async function save(note: string) {
  if (!choice.value || !values.value || !info.value) return
  const selected = choice.value.id
  const pairs = aliases.value.map(v => [v.alias.trim(), v.model])
  const names = pairs.map(([alias]) => alias)
  if (new Set(names).size !== names.length) throw new Error('同一令牌的模型别名不能重复')
  if (pairs.some(([alias, model]) => !/^[a-zA-Z0-9_.-]{1,64}$/.test(alias) || !choice.value?.models.includes(model))) {
    throw new Error('每行都须填写有效别名并选择已授权模型')
  }
  const body = {
    revision: info.value.revision,
    note,
    values: {
      ...values.value,
      aliases: Object.fromEntries(pairs),
      access: {
        ...values.value.access,
        denied_cidrs: blockedNets.value.split(/[,，]/).map(v => v.trim()).filter(Boolean),
        regions: regions.value.toUpperCase().split(/[,，]/).map(v => v.trim()).filter(Boolean),
        start: values.value.access?.start || null,
        end: values.value.access?.end || null
      },
      tags: tags.value
        .split(/[,，]/)
        .map((t) => t.trim())
        .filter(Boolean)
    }
  }
  const result = await unwrap(
    api.PUT('/api/v1/gateway/keys/{uid}', { params: { path: { uid: selected } }, body })
  )
  if (choice.value?.id === selected) {
    fill(result)
    notice.value = '网关已确认新策略'
  }
}
async function create() {
  const result = await unwrap(
    api.POST('/api/v1/gateway/keys/service', {
      body: {
        project_id: project.value,
        models: models.value,
        alias: name.value,
        expires_at: new Date(Date.now() + duration.value * 86400000).toISOString(),
        allowed_cidrs: cidrs.value
          .split(/[,，]/)
          .map((t) => t.trim())
          .filter(Boolean)
      }
    })
  )
  issued.value = result.key
  offset.value = 0
  q.value = ''
  keywords.value = ''
  reset()
  await index.refetch()
}
async function revoke() {
  if (!choice.value) return
  await unwrap(
    api.POST('/api/v1/tokens/{token_id}/revoke', { params: { path: { token_id: choice.value.id } } })
  )
  reset()
  notice.value = '服务令牌已吊销'
  await index.refetch()
}
</script>
<template>
  <section class="gate flex flex-col gap-5 text-sm">
    <div class="spread">
      <div>
        <h1>虚拟密钥策略</h1>
        <p>按令牌别名或完整标签查询网关策略。服务账号跟随项目，不随个人离职失效。</p>
      </div>
      <ActionDialog
        v-if="services"
        label="签发服务令牌"
        :field="null"
        variant="solid"
        confirm-text="签发"
        :ready="!!project && !!name && models.length > 0 && duration >= 1 && duration <= 366"
        :action="create"
        @open="name = ''; project = ''; duration = 30; models = []; cidrs = ''; issued = ''"
      >
        <div class="gate flex flex-col gap-3">
          <label
            >所属项目<select v-model="project">
              <option value="">选择部门和项目</option>
              <option v-for="(p, id) in directory?.projects" :key="id" :value="id">{{ p }}</option>
            </select></label
          >
          <p>项目决定费用归属。服务令牌没有个人持有人，人员离职时不会自动回收，请指定维护人。</p>
          <label>服务名<input v-model.trim="name" placeholder="例如 search-api" /></label>
          <p>服务名用于检索和审计，须在项目内唯一。用英文字母开头，可含数字、点、短横线和下划线，共 3 至 64 个字符。</p>
          <label>有效天数<input type="number" v-model.number="duration" min="1" max="366" /></label>
          <label>来源网段<input v-model="cidrs" placeholder="多个网段用逗号分隔，留空不限" /></label>
          <p>自签发起 1 至 366 天有效。填写部署出口地址或网段可限制调用来源，例如 192.0.2.0/24。留空允许任意来源，部门策略仍会校验。</p>
          <p>只勾选服务需要的模型，至少一个。新凭据仅显示一次。</p>
          <div class="max-h-44 overflow-y-auto">
            <label v-for="m in directory?.models" :key="m" class="tick"
              ><input type="checkbox" v-model="models" :value="m" />{{ m }}</label
            >
            <p v-if="!directory?.models.length">请先登记可用的非实验渠道。</p>
          </div>
        </div>
      </ActionDialog>
    </div>
    <article v-if="issued" class="edit">
      <strong>请立即保存新凭据，只展示一次</strong><code class="select-all">{{ issued }}</code
      ><SButton size="sm" @click="issued = ''">已安全保存</SButton>
    </article>
    <SAlert
      v-if="index.isError.value || error"
      color="destructive"
      :description="error || errorText(index.error.value)"
    />
    <SAlert v-if="notice" :description="notice" />
    <div class="grid gap-4 lg:grid-cols-[minmax(300px,0.85fr)_minmax(0,1.6fr)]">
      <SCard title="已签发令牌" description="仅展示未吊销的记录，到期时间以网关鉴权为准。">
        <form
          class="flex gap-2"
          @submit.prevent="q = keywords.trim(); offset = 0; index.refetch()"
        >
          <input v-model="keywords" placeholder="令牌别名或标签" aria-label="令牌别名" /><SButton
            type="submit"
            size="sm"
            variant="outline"
            >搜索令牌</SButton
          >
        </form>
        <RouterLink v-if="route.query.token" class="underline" to="/admin/key-policies">返回全部令牌</RouterLink>
        <p v-if="!directory?.tokens.length" class="py-5">没有匹配的令牌</p>
        <div class="max-h-[60vh] overflow-y-auto">
          <article v-for="k in directory?.tokens" :key="k.id" class="line">
            <div>
              <strong>{{ k.title }}</strong>
              <p>{{ k.scope }} · {{ k.id.slice(0, 8) }}</p>
            </div>
            <SButton
              :disabled="busy"
              size="sm"
              :variant="choice?.id === k.id ? 'solid' : 'ghost'"
              @click="inspect(k)"
              >读取策略</SButton
            >
          </article>
        </div>
        <div v-if="directory?.more || offset" class="spread">
          <SButton :disabled="!offset" size="sm" @click="offset -= 100">上一批</SButton>
          <SButton :disabled="!directory?.more" size="sm" @click="offset += 100">下一批</SButton>
        </div>
      </SCard>
      <SCard
        :title="choice?.title || '令牌策略'"
        description="门户账务和网关限流分别校验。启用令牌不会解除所属主体的停用状态。"
      >
        <template v-if="choice && info && values">
          <div class="line">
            <div>
              <strong>{{ info.values.blocked ? '网关已停用' : '网关未封禁' }}</strong>
              <p>生效截止与策略版本</p>
              <p>
                {{ choice.expires_at ? formatTime(choice.expires_at) : '长期' }} ·
                {{ info.revision.slice(0, 8) }}
              </p>
              <p>
                已用 {{ info.spend }} / {{ info.ceiling ?? '不限' }} · {{ info.duration || '未设置周期' }} ·
                网关计价单位
              </p>
              <p v-if="info.temp_amount">临时增额 {{ info.temp_amount }} · {{ formatTime(info.temp_until!) }} 到期，到期后暂停调用直至对账恢复原额度。</p>
            </div>
            <SButton size="sm" variant="outline" @click="inspect(choice)">重新核对</SButton>
          </div>
          <p>模型范围 · {{ choice.models.join('、') || '继承团队授权' }}</p>
          <details class="mt-3 rounded border p-3 text-sm" open>
            <summary class="cursor-pointer font-medium">限额与标签说明</summary>
            <ul class="mt-2 flex list-disc flex-col gap-2 pl-5">
              <li>每分钟请求数限制调用频率，每分钟 Token 数限制处理量，最大并发限制同时执行的请求数。任一上限触发都可能拒绝新请求。已有上限不能靠清空字段解除。</li>
              <li v-if="choice.scope !== '客户'">日预算按网关成本累计。临时增额会提高日预算，须同时填写增额和 1 至 168 小时的有效期。到期后由对账任务恢复原上限，恢复前不接受新调用。</li>
              <li v-else>客户令牌的消费限额在客户组织中设置。这里的累计值和周期按网关统计，不能用于核对钱包余额。</li>
              <li>用量标签随令牌策略下发，便于筛选令牌和归集后续用量。最多 20 个，每个限 1 至 64 个英文字母、数字、点、短横线或下划线。请勿填写密钥或个人资料。</li>
              <li>暂停后保留令牌记录，取消勾选并保存可恢复。发生泄露时应吊销，吊销后无法恢复。</li>
            </ul>
          </details>
          <fieldset :disabled="!manage" class="fields mt-4">
            <label
              >每分钟请求数<input type="number" min="0" v-model.number="values.rpm" placeholder="未设置"
            /></label>
            <label
              >每分钟 Token 数<input type="number" min="0" v-model.number="values.tpm" placeholder="未设置"
            /></label>
            <label
              >最大并发<input type="number" min="0" v-model.number="values.parallel" placeholder="未设置"
            /></label>
            <template v-if="choice.scope !== '客户' && (!info.duration || info.duration === '1d')">
              <label
                >日预算<input
                  v-model.number="values.daily"
                  type="number"
                  min="0.000001"
                  step="any"
                  placeholder="网关成本单位"
              /></label>
              <label
                >临时增额<input
                  v-model.number="values.temp"
                  type="number"
                  step="any"
                  placeholder="需设置日预算"
              /></label>
              <label
                >临时额度有效小时<input
                  v-model.number="values.hours"
                  type="number"
                  min="1"
                  max="168"
                  placeholder="1 到 168 小时"
              /></label>
            </template>
            <label>用量标签<input v-model="tags" placeholder="用逗号分隔" /></label>
            <p class="text-xs text-muted-foreground">以 pass. 开头的标签会授权同名认证透传资源。若限定了接口，还需勾选认证透传。</p>
            <div v-if="choice.scope !== '客户' && choice.models.length" class="col-span-full flex flex-col gap-2">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <strong>模型别名</strong>
                <SButton v-if="manage" size="sm" variant="outline" :disabled="aliases.length >= 50"
                  @click="aliases.push({ alias: '', model: '' })">添加别名</SButton>
              </div>
              <p>应用用别名请求时，网关转发到选中的授权模型。最多 50 条，每个别名限 1 至 64 个英文字母、数字、点、短横线或下划线。移除后，依赖该别名的应用须更新模型名。</p>
              <div v-for="(a, i) in aliases" :key="i" class="flex flex-wrap items-end gap-2">
                <label class="min-w-32 flex-1">模型别名<input v-model.trim="a.alias" :maxlength="64" placeholder="例如 lookup" /></label>
                <label class="min-w-32 flex-1">授权模型<select v-model="a.model">
                  <option disabled value="">请选择</option>
                  <option v-for="m in choice.models" :key="m" :value="m">{{ m }}</option>
                </select></label>
                <SButton v-if="manage" size="sm" variant="ghost" color="destructive" @click="aliases.splice(i, 1)">移除别名</SButton>
              </div>
            </div>
            <label class="tick"><input type="checkbox" v-model="values.blocked" />暂停令牌</label>
          </fieldset>
          <fieldset v-if="values.access" :disabled="!manage" class="fields mt-4">
            <legend>来源与访问时段</legend>
            <label>禁止网段<input v-model="blockedNets" placeholder="多个 IP 或网段用逗号分隔" /></label>
            <label>允许地区<input v-model="regions" placeholder="如 CN, SG" /></label>
            <label>开放时间（北京时间）<input type="time" v-model="values.access.start" /></label>
            <label>结束时间（北京时间）<input type="time" v-model="values.access.end" /></label>
          </fieldset>
          <p>禁止网段优先于签发时的白名单。地区代码取自网关部署的网段表，开启地区限制后，无法识别的来源会被拒绝。时间可跨日，结束时刻不包含在内。</p>
          <fieldset v-if="values.access" :disabled="!manage" class="flex flex-wrap gap-3 mt-4">
            <legend>允许接口（不勾选表示不限）</legend>
            <label v-for="(label,id) in endpoints" :key="id" class="tick">
              <input type="checkbox" :value="id" v-model="values.access.endpoints" />{{ label }}
            </label>
          </fieldset>
          <p class="mt-4">令牌限额预览 · 每分钟请求 {{ info.values.rpm ?? '未设' }} → {{ values.rpm ?? '未设' }} · Token {{ info.values.tpm ?? '未设' }} → {{ values.tpm ?? '未设' }} · 并发 {{ info.values.parallel ?? '未设' }} → {{ values.parallel ?? '未设' }}</p>
          <div class="flex flex-wrap gap-3 mt-5">
            <ActionDialog
              v-if="manage"
              variant="solid"
              label="保存策略"
              description="立即更新网关并核对实际值。调整不会修改预付余额或企业授信。"
              :action="save"
            />
            <ActionDialog
              v-if="services && choice.scope === '项目服务账号'"
              color="destructive"
              label="吊销服务令牌"
              :field="null"
              description="服务将无法继续使用此凭据。确认已切换调用方。"
              :action="revoke"
            />
          </div>
        </template>
        <p v-else class="py-12 text-center">{{ busy ? '读取中…' : '从左侧选择令牌以读取生效配置' }}</p>
      </SCard>
    </div>
  </section>
</template>
<style scoped src="./gateway.css"></style>
