<script setup lang="ts">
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
const directory = computed(() => index.data.value)
const choice = ref<Schemas['KeyChoice']>()
const info = ref<Schemas['GatewayKeyInfo']>()
const values = ref<Schemas['PolicyValues']>()
const tags = ref(''),
  aliases = ref(''),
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
  values.value = { ...data.values }
  tags.value = (data.values.tags ?? []).join(', ')
  aliases.value = Object.entries(data.values.aliases ?? {})
    .map(([k, v]) => k + '=' + v)
    .join('\n')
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
  const pairs = aliases.value
    .split('\n')
    .map((t) => t.trim())
    .filter(Boolean)
    .map((t) => t.split('=').map((x) => x.trim()))
  if (pairs.some((t) => t.length !== 2 || !t[0] || !t[1])) throw new Error('请逐行填写 别名=模型')
  const body = {
    revision: info.value.revision,
    note,
    values: {
      ...values.value,
      aliases: Object.fromEntries(pairs),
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
        <p>按令牌别名查询网关策略。服务账号跟随项目，不随个人离职失效。</p>
      </div>
      <ActionDialog
        v-if="services"
        label="签发服务令牌"
        :field="null"
        variant="solid"
        confirm-text="签发"
        :ready="!!project && !!name && models.length > 0 && duration >= 1 && duration <= 366"
        :action="create"
        @open="
          name = ''
          project = ''
          duration = 30
          models = []
          cidrs = ''
          issued = ''
        "
      >
        <div class="gate flex flex-col gap-3">
          <label
            >所属项目<select v-model="project">
              <option value="">选择部门和项目</option>
              <option v-for="(p, id) in directory?.projects" :key="id" :value="id">{{ p }}</option>
            </select></label
          >
          <label>服务名<input v-model.trim="name" placeholder="例如 search-api" /></label>
          <label>有效天数<input type="number" v-model.number="duration" min="1" max="366" /></label>
          <label>来源网段<input v-model="cidrs" placeholder="多个网段用逗号分隔，留空不限" /></label>
          <p>可用模型，至少选择一个。新凭据仅显示一次。</p>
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
          @submit.prevent="
            q = keywords.trim()
            offset = 0
            index.refetch()
          "
        >
          <input v-model="keywords" placeholder="输入令牌别名" aria-label="令牌别名" /><SButton
            type="submit"
            size="sm"
            variant="outline"
            >搜索令牌</SButton
          >
        </form>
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
              <p>
                {{ choice.expires_at ? formatTime(choice.expires_at) : '长期' }} ·
                {{ info.revision.slice(0, 8) }}
              </p>
              <p>
                已用 {{ info.spend }} / {{ info.ceiling ?? '不限' }} · {{ info.duration || '未设置周期' }} ·
                网关计价单位
              </p>
              <p v-if="info.temp_amount">临时增额 {{ info.temp_amount }} · {{ info.temp_until }}</p>
            </div>
            <SButton size="sm" variant="outline" @click="inspect(choice)">重新核对</SButton>
          </div>
          <p>模型范围 · {{ choice.models.join('、') || '继承团队授权' }}</p>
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
            <label v-if="choice.scope !== '客户' && choice.models.length"
              >模型别名<textarea v-model="aliases" placeholder="每行填写 别名=授权模型" />
            </label>
            <label class="tick"><input type="checkbox" v-model="values.blocked" />暂停令牌</label>
          </fieldset>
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
