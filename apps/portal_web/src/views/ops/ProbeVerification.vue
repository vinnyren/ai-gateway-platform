<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'
import { api, download, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import ProbeEditor from './ProbeEditor.vue'
import ProbeImport from './ProbeImport.vue'

type Entry = Schemas['ProbeEvent']
type Scenario = NonNullable<Schemas['ProbeRunIn']['scenario']>
const scenarios: Record<Scenario, string> = {
  normal: '正常响应', quota: '额度耗尽', mismatch: '型号不符', degraded: '能力下降', mixed: '随机混入', slow: '性能下降'
}
const banks = { F: 'F 指纹', C: 'C 能力', S: 'S 分布', R: 'R 一致性', E: 'E 轮换' }
const verdicts = { pass: '本轮达标', warning: '指标告警', inconclusive: '不可判定' }
const admission = {
  expired: '待建档', sandbox: '演练不参与准入', awaiting: '待完成抽检', hold: '暂缓准入，需复核及复测', eligible: '指标达标，可提交人工准入'
}
const labels = { profile: '基准建档', review: '复核记录', request: '采样任务', run: '抽检' }
const triggers = { event:'事件', manual: '手动', daily: '每日', weekly: '每周', retest: '复测', rotation: '月度轮换' }
const channels = useQuery({ queryKey: ['channels'], queryFn: () => unwrap(api.GET('/api/v1/channels')) })
const options = computed(() => (channels.data.value ?? []).filter(c => !c.personal_plan && c.model_kind.endsWith('_chat')))
const selected = ref(String(useRoute().query.probe ?? ''))
const channel = computed(() => selected.value ? options.value.find(c => c.id === selected.value) : options.value[0])
const id = computed(() => channel.value?.id ?? '')
const params = () => ({ path: { channel_id: id.value } })
const board = useQuery({
  queryKey: ['probe-board', id],
  queryFn: () => unwrap(api.GET('/api/v1/integrations/probes/{channel_id}', { params: params() })),
  enabled: computed(() => !!id.value)
})
const state = board.data
const prior = computed(() => {
  const previous = new Map<number, Entry>()
  const latest = new Map<string, Entry>()
  for (const entry of [...(state.value?.history ?? [])].reverse()) {
    if (entry.kind !== 'run' || !entry.measurement || entry.measurement.verdict === 'inconclusive') continue
    const key = [entry.profile_id, entry.scope].join('/')
    const last = latest.get(key)
    if (last) previous.set(entry.id, last)
    latest.set(key, entry)
  }
  return previous
})
function movement(entry: Entry, bank: Schemas['BankScore']) {
  const prev = prior.value.get(entry.id)?.measurement?.banks.find(b => b.bank === bank.bank)?.score
  if (prev == null || bank.score == null) return '—'
  return (bank.score > prev ? '+' : '') + (bank.score - prev).toFixed(2)
}
const profile = computed(() => state.value?.profile)
const scenario = ref<Scenario>('normal')
const error = ref('')
const ready = computed(() => channel.value?.status !== 'archived' && !board.isError.value)
const openItems = computed(() => (state.value?.pending.length ?? 0) + (state.value?.reviewed.length ?? 0) + (state.value?.awaiting.length ?? 0))
const change = (note: string) => ({ revision: state.value!.revision, note })
async function build(note: string, evidence?: unknown) {
  await unwrap(api.POST('/api/v1/integrations/probes/{channel_id}/profiles', {
    params: params(), body: { ...change(note), evidence: evidence as Schemas['ProbeReference'] | undefined }
  }))
  await board.refetch()
}
async function run(note: string, evidence?: unknown, retest?: number, request?: number) {
  await unwrap(api.POST('/api/v1/integrations/probes/{channel_id}/runs', {
    params: params(), body: {
      ...change(note), scenario: profile.value?.sandbox ? scenario.value : undefined,
      evidence: evidence as Schemas['ProbeTrace'] | undefined, retest_of: retest, request_id: request
    }
  }))
  await board.refetch()
}
async function inspect(note:string) {
  try {
    await unwrap(api.POST('/api/v1/integrations/probes/{channel_id}/dispatch',{params:params(),body:change(note)}))
  } finally {
    await board.refetch()
  }
}
async function review(entry: Entry, note: string) {
  await unwrap(api.POST('/api/v1/integrations/probes/{channel_id}/reviews', {
    params: params(), body: { ...change(note), run_id: entry.id }
  }))
  await board.refetch()
}
async function save(entry?: Entry) {
  error.value = ''
  try {
    const path = entry ? `evidence/${entry.id}` : `${id.value}/dataset`
    await download('/api/v1/integrations/probes/' + path, entry ? `probe-${entry.id}.json` : 'probe-dataset.json')
  } catch (e) {
    error.value = errorText(e)
  }
}
async function refresh() {
  await channels.refetch()
  if (id.value) await board.refetch()
}
</script>

<template>
  <section aria-label="五库验真" class="min-w-0 rounded-lg border bg-card p-4 text-sm">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="font-semibold">模型验真 · 五库抽检</h2>
      <SButton size="sm" variant="outline" :disabled="!id" :loading="board.isFetching.value" @click="refresh">刷新验真记录</SButton>
    </div>
    <p class="mt-1 text-xs text-muted-foreground">个人套餐仅限本人手动调用，不参加抽检。抽检只提供复核线索。演练使用本地模拟网关，不调用供应商、不扣用户额度。</p>
    <SAlert v-if="channels.isError.value || board.isError.value" color="destructive" :description="errorText(channels.error.value || board.error.value)" />
    <SAlert v-if="error" color="destructive" :description="error" />
    <p v-if="channels.isSuccess.value && !channel" class="mt-3">当前无可用验真目标，请在渠道管理选择非个人套餐的对话模型。</p>
    <div v-if="options.length" class="mt-3 flex flex-wrap items-center gap-2">
      <SSelect
        :model-value="id" :items="options.map(c => ({ value: c.id, label: c.name }))"
        aria-label="验真渠道" class="w-56 max-w-full" @update:model-value="selected = String($event)"
      />
      <code v-if="channel" class="min-w-0 break-all">{{ channel.model }} · {{ channel.upstream_model }}</code>
      <SButton variant="ghost" size="sm" @click="save()">下载当月题集</SButton>
    </div>
    <template v-if="state && channel">
      <p class="my-3 break-all">{{ state.dataset }} · {{ state.scorer }} · 待复核 {{ state.pending.length }} · 待复测 {{ state.reviewed.length }} · 待采集 {{ state.awaiting.length }}</p>
      <p class="mb-2 font-medium" :class="{ 'text-destructive': state.admission === 'hold' }">{{ admission[state.admission] }}</p>
      <p v-if="!ready">只读记录</p>
      <p v-else-if="!profile" class="mb-2 text-muted-foreground">当前版本尚无本月基准，请先建档。旧档案保留在历史记录中。</p>
      <p v-else class="mb-2 break-all">当前档案 #{{ profile.id }} · {{ profile.source }} · {{ profile.sandbox ? '仅供演练' : '授权证据' }}</p>
      <div v-if="ready" class="flex flex-wrap items-center gap-2">
        <template v-if="!openItems">
          <ActionDialog
            v-if="!profile || profile.sandbox" label="演练建档" :title="`演练建档 · ${channel.name}`"
            description="用本地正负样本分别校准五库，历史档案继续保留。" :action="note => build(note)"
          />
          <ProbeImport label="导入授权基准" :title="`导入授权基准 · ${channel.name}`" profile :submit="(data, note) => build(note, data)" />
        </template>
        <template v-if="profile?.sandbox">
          <SSelect v-model="scenario" :items="Object.entries(scenarios).map(([value, label]) => ({ value, label }))" aria-label="演练场景" class="w-36" />
          <ActionDialog label="手动抽检" variant="solid" :title="`手动抽检 · ${channel.name}`"
            :description="`模拟${scenarios[scenario]}，按当前档案执行全量抽检。`" :action="note => run(note)" />
        </template>
        <ProbeImport v-else-if="profile" label="导入抽检" :title="`导入抽检 · ${channel.name}`" :submit="(data, note) => run(note, data)" />
        <ActionDialog v-if="profile" label="事件抽检" :action="inspect"
          :description="profile.sandbox?'当前为本地正常场景演练，不代表真实供应商能力。':'针对投诉或上游异常发起全量抽检。生产环境按配置请求授权采集服务，未登记服务时生成待采集任务。'" />
      </div>
      <p v-if="profile" class="mt-2 text-xs text-muted-foreground">定时任务按北京时间运行，每日抽检指纹与一致性，周一或待复核时执行全量检查。正式采样待办与异常会影响准入。</p>
      <div class="mt-3 max-h-112 overflow-y-auto">
        <article v-for="entry in state.history" :key="entry.id" class="flex min-w-0 flex-col gap-1 border-t py-3">
          <div class="flex flex-wrap items-center gap-2">
            <strong>#{{ entry.id }} · {{ triggers[entry.trigger] }}{{ labels[entry.kind] }}</strong>
            <span>{{ entry.sandbox ? '演练' : '授权采样' }} · {{ entry.scope === 'daily' ? 'F + R' : '五库' }}</span>
            <span v-if="entry.run_id">关联 #{{ entry.run_id }}</span>
            <strong v-if="entry.kind === 'run' && entry.measurement">
              {{ entry.trigger === 'retest' && entry.measurement.verdict === 'pass' ? '复测恢复' : verdicts[entry.measurement.verdict] }}
            </strong>
            <span class="text-xs text-muted-foreground">{{ formatTime(entry.created_at) }}</span>
          </div>
          <p class="break-all text-xs">{{ entry.version }} · {{ entry.dataset }} · {{ entry.scorer }} · {{ entry.source }} · {{ entry.note }}</p>
          <template v-if="entry.measurement">
            <p v-if="entry.measurement.reasons.length" class="text-destructive">{{ entry.measurement.reasons.join('，') }}</p>
            <p class="break-all">回报 {{ entry.measurement.reported.join('、') || '未知' }} · {{ entry.measurement.attempted }} 次 · HTTP 成功率 {{ entry.measurement.success_percent }}% · 首字中位 {{ entry.measurement.median_first_ms ?? '—' }} ms · {{ entry.measurement.tokens_per_second ?? '—' }} token/s · {{ formatMicros(entry.measurement.cost_micros) }}</p>
            <details>
              <summary class="cursor-pointer text-primary">分库得分与校准线</summary>
              <div class="overflow-x-auto">
                <table class="w-full whitespace-nowrap text-left text-xs tabular-nums">
                  <thead><tr><th>题库</th><th>有效 / 计划</th><th>得分</th><th v-if="prior.has(entry.id)">较 #{{ prior.get(entry.id)?.id }}</th><th>校准线</th><th>难题</th><th v-if="entry.calibration">正 / 负样本</th></tr></thead>
                  <tbody>
                    <tr v-for="bank in entry.measurement.banks" :key="bank.bank">
                      <td>{{ banks[bank.bank] }}</td><td>{{ bank.valid }} / {{ bank.expected }}</td>
                      <td>{{ bank.score ?? '—' }}</td><td v-if="prior.has(entry.id)">{{ movement(entry, bank) }}</td><td>{{ bank.threshold ?? entry.calibration?.thresholds[bank.bank] ?? '—' }}</td>
                      <td>{{ bank.levels.hard ?? '—' }}</td>
                      <td v-if="entry.calibration">{{ entry.calibration.positive[bank.bank] }} / {{ entry.calibration.negative[bank.bank] }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <p v-if="entry.calibration" class="mt-1 text-xs">难题下限 {{ entry.calibration.thresholds.hard }} · 首字上限 {{ entry.calibration.max_first_ms }} ms · 吞吐下限 {{ entry.calibration.min_tokens_per_second }} token/s · 成功率下限 {{ entry.calibration.min_success }}%</p>
            </details>
          </template>
          <div class="flex flex-wrap gap-2">
            <SButton variant="outline" size="sm" @click="save(entry)">下载证据</SButton>
            <template v-if="ready">
              <ActionDialog v-if="state.pending.includes(entry.id)" label="复核异常" :title="`复核异常 #${entry.id}`"
                description="记录复核意见并转入复测，不自动停用渠道。" :action="note => review(entry, note)" />
              <template v-if="state.reviewed.includes(entry.id)">
                <ActionDialog v-if="entry.sandbox" label="执行复测" :title="`执行复测 #${entry.id}`"
                  :description="`模拟${scenarios[scenario]}，复测结果将关联原异常。`" :action="note => run(note, undefined, entry.id)" />
                <ProbeImport v-else label="导入复测" :title="`导入复测 #${entry.id}`" :submit="(data, note) => run(note, data, entry.id)" />
              </template>
              <ProbeImport v-if="state.awaiting.includes(entry.id)" label="提交采样" :title="`提交采样 #${entry.id}`" :submit="(data, note) => run(note, data, undefined, entry.id)" />
            </template>
          </div>
        </article>
      </div>
      <ProbeEditor :key="id" :channel-id="id" :ready="ready" @updated="board.refetch()" />
    </template>
  </section>
</template>
