<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { useInfiniteQuery, useMutation, useQuery } from '@tanstack/vue-query'

import { api, errorText, send, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import { formatMicros, formatTime } from '../../format'

type Row = Schemas['UsageRecordOut']
const PAGE = 50

const { orgId, isAdmin } = useOrg()
const route = useRoute()
const router = useRouter()
const tokensList = useQuery({
  queryKey: ['tokens', orgId],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/tokens', {
    params: {path: {org_id:orgId.value!}}
  })),
  enabled: computed(() => !!orgId.value)
})
const keyId = computed({
  get: () => typeof route.query.token === 'string' ? route.query.token : '',
  set: (token:string) => void router.replace({query:token ? {token} : {}})
})
const at = computed(() => typeof route.query.at === 'string' && Number.isFinite(Date.parse(route.query.at))
  ? route.query.at : undefined)
const activity = useQuery({
  queryKey: ['token-activity', orgId,keyId,at],
  enabled:computed(() => !!orgId.value && !!keyId.value),
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/tokens/{token_id}/activity', {
    params: {path: {org_id:orgId.value!,token_id:keyId.value},query:{observed_at:at.value}}
  }))
})
const highest = computed(() => Math.max(1,...(activity.data.value ?? []).map(item => item.calls)))
const showEvents = ref(route.query.events === '1')
const events = useQuery({
  queryKey: ['own-moderation', orgId],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/moderation-events', {
    params: { path: { org_id: orgId.value! } }
  })),
  enabled: computed(() => showEvents.value && isAdmin.value && !!orgId.value)
})

const appeals: Record<string, string> = { pending: '申诉待复核', approved: '申诉通过', applied: '申诉通过', rejected: '申诉驳回', cancelled: '已撤回' }
const appeal = useMutation({
  mutationFn: (event_id:string) => send(api.POST('/api/v1/customer-orgs/{org_id}/moderation-events/{event_id}/appeal', {
    params: { path: { org_id:orgId.value!, event_id } }
  })),
  onSuccess: () => events.refetch()
})

const call = computed(() => typeof route.query.call === 'string' ? route.query.call.slice(0,200) : '')
type Environment = 'test'|'prod'|'unknown'
const envLabels:Record<Environment,string> = {test:'测试',prod:'生产',unknown:'未标记'}
const environment = ref<Environment|''>('')
const spend = useQuery({
  queryKey:['usage-environment',orgId,keyId,at,call],
  queryFn:()=>unwrap(api.GET('/api/v1/customer-orgs/{org_id}/usage-by-environment',{
    params:{path:{org_id:orgId.value!},query:{token_id:keyId.value||undefined,observed_at:at.value,call_id:call.value||undefined}}
  })),
  enabled:computed(()=>!!orgId.value),
  refetchInterval: q=>call.value && !q.state.error && q.state.dataUpdateCount < 16 && !q.state.data?.length ? 1000 : false
})
function envName(key:string|null|undefined){return envLabels[key as Environment] || envLabels.unknown}
const records = useInfiniteQuery({
  queryKey: ['usage', orgId,keyId,at,call,environment],
  refetchInterval: (query: { state: { error: unknown; dataUpdateCount: number; data?: {pages: unknown[]} } }) => call.value && !query.state.error && query.state.dataUpdateCount < 16 &&
    Array.isArray(query.state.data?.pages[0]) && !query.state.data.pages[0].length ? 1000 : false,
  initialPageParam: undefined as number | undefined,
  queryFn: ({ pageParam }) =>
    unwrap(
      api.GET('/api/v1/customer-orgs/{org_id}/usage-records', {
        params: {
          path: { org_id: orgId.value as string },
          query: { limit: PAGE, environment:environment.value||undefined, call_id:call.value || undefined, token_id:keyId.value || undefined, observed_at:at.value, ...(pageParam ? { before_id: pageParam } : {}) }
        }
      })
    ),
  getNextPageParam: last => (last.length === PAGE ? last[last.length - 1].id : undefined),
  enabled: computed(() => orgId.value !== null)
})

const rows = computed(() => records.data.value?.pages.flat() ?? [])

const columns = [
  { accessorKey: 'occurred_at', header: '时间' },
  { accessorKey: 'model', header: '模型' },
  { accessorKey:'environment', header:'环境' },
  { accessorKey: 'usage', header: '用量（次、张、秒或输入 / 输出 token）' },
  { accessorKey: 'bill_micros', header: '费用' },
  { accessorKey: 'succeeded', header: '结果' }
]
function tokens(row: Row): string {
  const u = row.usage
  const input = (u.input_tokens ?? 0) + (u.cache_read_tokens ?? 0) + (u.cache_write_tokens ?? 0)
  if (row.model_kind==='image_generation') return input.toLocaleString('zh-CN') + ' 张'
  if (row.model_kind==='transcription') return input.toLocaleString('zh-CN') + ' 秒'
  const output = (u.output_tokens ?? 0) + (u.reasoning_tokens ?? 0)
  if (row.model_kind==='rerank' && !input && !output) return row.succeeded ? '1 次' : '—'
  return `${input.toLocaleString('zh-CN')} / ${output.toLocaleString('zh-CN')}`
}

function cost(row: Row): string {
  if (row.plan_field) return '套餐抵扣'
  const debit = row.wallet_debit
  if (debit) {
    if (debit.requests) return '套餐抵扣 ' + debit.requests + ' 次'
    if (debit.tokens) return '套餐抵扣 ' + debit.tokens + ' Token'
    return debit.points + ' 点'
  }
  return formatMicros(row.bill_micros)
}

function outcome(row: Row): string {
  if (row.usage_source === 'estimated') {
    const u = row.usage
    const cached = row.succeeded && u.cache_read_tokens && !u.input_tokens && !u.output_tokens && !u.reasoning_tokens && !u.cache_write_tokens
    return cached ? '语义缓存命中（按本次输入估算）' : '内容安全截断（按已输出计费）'
  }
  return row.succeeded ? '成功' : '失败'
}
</script>

<template>
  <section class="flex flex-col gap-4">
    <div>
      <h1 class="text-xl font-semibold">调用明细</h1>
      <p class="text-sm text-muted-foreground">近 90 天，按时间倒序。时间为北京时间。</p>
    </div>
    <div v-if="call" class="rounded-lg border bg-card p-3 text-sm break-all">
      调用编号 {{call}}
      <RouterLink class="ml-2 text-primary" to="/admin/my/usage">查看全部调用</RouterLink>
      <p v-if="!rows.length && !records.isError.value" class="mt-1 text-muted-foreground">暂无可见记录。刚提交的调用会自动查询约 15 秒，结算延迟时请稍后刷新。</p>
    </div>
    <div class="flex flex-wrap items-center gap-3">
      <label class="text-sm">按环境筛选
        <select v-model="environment" class="ml-1 rounded border bg-card p-2">
          <option value="">全部环境</option>
          <option v-for="(label,env) in envLabels" :key="env" :value="env">{{label}}</option>
        </select>
      </label>
      <label class="text-sm">按令牌筛选
        <select v-model="keyId" class="ml-1 max-w-52 border rounded p-2">
          <option value="">全部可见令牌</option>
          <option v-for="t in tokensList.data.value" :key="t.id" :value="t.id">{{t.alias}}</option>
        </select>
      </label>
      <RouterLink v-if="isAdmin" class="text-sm text-primary" to="/admin/my/notifications">查看分级提醒</RouterLink>
      <RouterLink v-if="at" class="text-sm text-primary" :to="{query:{token:keyId}}">返回实时用量</RouterLink>
    </div>
    <SAlert v-if="tokensList.error.value || activity.error.value" color="destructive" :description="errorText(tokensList.error.value || activity.error.value)" />
    <SCard v-if="keyId && activity.data.value" title="单令牌用量 · 最近 24 小时">
      <p class="text-sm">按小时统计调用次数，最高 {{ Math.max(...activity.data.value.map(i=>i.calls)) }} 次。
        {{at ? '截至告警发生时 ' + formatTime(at) : ''}}
        {{rows.length ? '最近调用 ' + formatTime(rows[0].occurred_at) : '当前范围暂无调用'}}
      </p>
      <div class="spark" role="img" :aria-label="activity.data.value.map(i=>i.calls+' 次').join('、')">
        <div v-for="i in activity.data.value" :key="i.hour" :style="{height: (i.calls / highest * 100)+'%'}"
             :title="formatTime(i.hour) + ' 起 · ' + i.calls + ' 次 · ' + i.failed + ' 次失败'" />
      </div>
      <details class="text-sm"><summary>逐小时用量与费用</summary>
        <p v-for="i in activity.data.value" :key="i.hour">{{formatTime(i.hour)}} 起 · {{i.calls}} 次 · 失败 {{i.failed}} 次 · {{formatMicros(i.micros)}}</p>
      </details>
    </SCard>
    <div v-if="isAdmin" class="flex flex-col gap-3">
      <SButton class="self-start" variant="outline" :aria-expanded="showEvents" @click="showEvents = !showEvents">
        {{ showEvents ? '收起违规记录' : '查看违规记录' }}
      </SButton>
      <template v-if="showEvents">
        <p class="text-sm text-muted-foreground">本组织最近 500 条内容安全记录，不显示请求正文。申诉通过后不再计入冻结次数。已冻结组织仍需联系运营申请解冻，计费异议请另行核对。</p>
        <SAlert v-if="appeal.isError.value" color="destructive" :description="errorText(appeal.error.value)" />
        <SAlert v-if="events.isError.value" color="destructive" :description="errorText(events.error.value)" />
        <SSpinner v-else-if="events.isPending.value" />
        <STable v-else :data="events.data.value ?? []" :row-key="(r: Schemas['ModerationEventOut']) => r.event_id"
          :multiple="false" :columns="[
            { accessorKey: 'occurred_at', header: '时间' }, { accessorKey: 'model', header: '模型' },
            { accessorKey: 'stage', header: '阶段' }, { accessorKey: 'labels', header: '标签' },
            { accessorKey: 'call_id', header: '调用 ID' }, { accessorKey:'appeal', header:'误判复核' }
          ]">
          <template #occurred_at="{ value }">{{ formatTime(String(value)) }}</template>
          <template #stage="{ value }">{{ value === 'input' ? '输入' : '输出' }}</template>
          <template #labels="{ row }">{{ row.labels.join('、') }}</template>
          <template #appeal="{ row }">
            <span v-if="row.appeal">{{ appeals[row.appeal] }}</span>
            <SPopconfirm v-else title="将此记录提交合规复核？" confirm-text="确认申诉" @confirm="appeal.mutate(row.event_id)">
              <template #trigger><SButton size="sm" variant="outline" :disabled="appeal.isPending.value">申诉</SButton></template>
            </SPopconfirm>
          </template>
          <template #empty><SEmpty title="暂无违规记录" /></template>
        </STable>
      </template>
    </div>
    <section aria-label="环境分账" class="space-y-2 rounded-lg border p-4 text-sm">
      <h2 class="font-semibold">环境分账</h2>
      <p class="text-muted-foreground">按令牌签发环境汇总可见的留存明细，含未加载的分页。环境筛选只改变下方明细，测试与生产共用组织钱包。</p>
      <p v-if="spend.isError.value" role="alert">{{errorText(spend.error.value)}}</p>
      <p v-else-if="spend.isPending.value">正在汇总…</p>
      <p v-else-if="!spend.data.value?.length">暂无已结算的调用。</p>
      <dl v-else class="flex flex-wrap gap-6 tabular-nums">
        <div v-for="v in spend.data.value" :key="v.environment">
          <dt>{{envName(v.environment)}} · {{v.calls}} 次</dt>
          <dd class="text-lg font-semibold">{{formatMicros(v.bill_micros)}}</dd>
        </div>
      </dl>
    </section>
    <SAlert v-if="records.isError.value" color="destructive" :description="errorText(records.error.value)" />
    <STable v-else :columns="columns" :data="rows" :row-key="(row: Row) => row.id" :multiple="false">
      <template #occurred_at="{ value }">{{ formatTime(String(value)) }}</template>
      <template #environment="{ row }">{{envName(row.environment)}}</template>
      <template #usage="{ row }"><span class="tabular-nums">{{ tokens(row) }}</span></template>
      <template #bill_micros="{ row }"><span class="tabular-nums">{{ cost(row) }}</span></template>
      <template #succeeded="{ row }">{{ outcome(row) }}</template>
      <template #empty><SEmpty title="暂无调用记录" /></template>
    </STable>
    <SButton
      v-if="records.hasNextPage.value"
      variant="outline"
      class="self-center"
      :loading="records.isFetchingNextPage.value"
      @click="records.fetchNextPage()"
    >
      加载更多
    </SButton>
  </section>
</template>

<style scoped>
.spark { display:grid; grid-template-columns: repeat(24, minmax(0,1fr)); gap:3px; align-items:end; height:90px; margin:12px 0; border-bottom:1px solid hsl(var(--border)) }
.spark div { background:hsl(var(--primary)); border-radius:2px 2px 0 0 }
summary { cursor:pointer }
</style>
