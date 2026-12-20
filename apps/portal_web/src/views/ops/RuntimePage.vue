<script setup lang="ts">
import { computed, ref } from 'vue'
import { Icon } from '@iconify/vue'
import LocalLab from './LocalLab.vue'
import OfflineLab from './OfflineLab.vue'
import { useQuery } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'
import ServiceStatus from '../ServiceStatus.vue'
import IncidentDesk from './IncidentDesk.vue'
import DutyDesk from './DutyDesk.vue'
import ProbeResults from './ProbeResults.vue'

type Job = Schemas['TaskStatus']
const { can } = useStaff()
const scaling=useQuery({queryKey:['scaling'],queryFn:()=>unwrap(api.GET('/api/v1/operations/scaling')),refetchInterval:30000})
const drill = useQuery({queryKey:['ledger-drill'],queryFn:()=>unwrap(api.GET('/api/v1/operations/ledger-drill'))})
const evidence = computed(()=>drill.data.value?.evidence)
const scale=computed(()=>scaling.data.value)
const jobs = useQuery({
  queryKey: ['operations-tasks'],
  queryFn: () => unwrap(api.GET('/api/v1/operations/tasks')),
  refetchInterval: 30000
})
const portal = useQuery({
  queryKey: ['operations-portal'],
  queryFn: () => unwrap(api.GET('/healthz')),
  retry: false,
  refetchInterval: 60000
})
const services = useQuery({
  queryKey: ['operations-services'],
  queryFn: () => unwrap(api.GET('/api/v1/operations/services')),
  refetchInterval: 60000,
  retry: false
})
function refresh() {
  void Promise.all([jobs.refetch(), services.refetch(), portal.refetch()])
}
const selected = ref('')
const detail = computed(() => jobs.data.value?.find((r) => r.task === selected.value))
const history = useQuery({
  queryKey: ['operations-history', selected],
  queryFn: () =>
    unwrap(
      api.GET('/api/v1/operations/tasks/{task}/history', {
        params: { path: { task: selected.value }, query: { limit: 200 } }
      })
    ),
  enabled: computed(() => !!selected.value),
  refetchInterval: 30000
})
const labels: Record<string, string> = {
  ok: '正常',
  failed: '失败或有差异',
  stale: '已超时',
  queued: '排队中',
  unknown: '未上报'
}
const filters = [
  { key: 'all', title: '全部任务', icon: 'lucide:layers-3' },
  { key: 'issue', title: '待处理', icon: 'lucide:circle-alert' },
  { key: 'ok', title: '正常', icon: 'lucide:circle-check' },
  { key: 'queued', title: '排队中', icon: 'lucide:clock-3' },
  { key: 'unknown', title: '未上报', icon: 'lucide:circle-dashed' }
]
const byState = (s: string) =>
  (jobs.data.value ?? []).filter(
    (j) => s === 'all' || (s === 'issue' ? ['failed', 'stale'].includes(j.state) : j.state === s)
  )
const mode = ref('all')
const search = ref('')
const priority = ['failed', 'stale', 'queued', 'ok', 'unknown']
const rows = computed(() =>
  byState(mode.value)
    .filter((j) => [j.task, j.label, j.group].some((v) => v.includes(search.value.trim().toLowerCase())))
    .sort((a, b) => priority.indexOf(a.state) - priority.indexOf(b.state))
)
const message = ref('')
async function retry(j: Job, note: string) {
  if (!j.latest) return
  const result = await unwrap(
    api.POST('/api/v1/operations/tasks/{task}/retry', {
      params: { path: { task: j.task } },
      body: { run_id: j.latest.id, note }
    })
  )
  message.value = `${j.label}已加入队列，重试编号 ${result.id}。可在运行历史查看结果。`
  await jobs.refetch()
}

const columns = [
  { accessorKey: 'label', header: '任务名称' },
  { accessorKey: 'group', header: '业务范围' },
  { accessorKey: 'state', header: '任务状态' },
  { accessorKey: 'latest', header: '最近结束时间' },
  { accessorKey: 'retry', header: '最近重试' },
  { accessorKey: 'task', header: '操作' }
]
const retryLabel = (j: Job) => {
  if (!j.retry) return '—'
  if (!j.retry.finished_at) return '已提交'
  return j.retry.exit_code === 0 ? '复核通过' : j.retry.exit_code === 2 ? '新记录已覆盖' : '复核失败'
}
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1>运行中心</h1>
        <p class="text-sm text-muted-foreground">任务每 30 秒刷新。服务检查不调用模型。</p>
      </div>
      <SButton
        variant="outline"
        :loading="jobs.isFetching.value || services.isFetching.value"
        @click="refresh"
      >
        <Icon icon="lucide:refresh-cw" />刷新
      </SButton>
    </div>
    <IncidentDesk />
    <SAlert v-if="services.isError.value" color="destructive" :description="errorText(services.error.value)" />
    <div v-else class="services">
      <span v-if="!portal.isPending.value">
        <i :class="{ down: portal.isError.value || portal.data.value?.status !== 'ok' }" />门户 API
        <small>{{ !portal.isError.value && portal.data.value?.status === 'ok' ? '在线' : '未响应' }}</small>
      </span>
      <span v-for="s in services.data.value" :key="s.name">
        <i :class="{ down: !s.available }" />{{ s.name }}
        <small>{{ s.available ? s.elapsed_ms + ' ms' : '连接失败' }}</small>
      </span>
      <span v-if="services.isPending.value">正在检查服务连接…</span>
    </div>
    <SAlert v-if="jobs.isError.value" color="destructive" :description="errorText(jobs.error.value)" />
    <SSpinner v-if="jobs.isPending.value" />
    <template v-else-if="jobs.data.value">
      <div class="signals" role="group" aria-label="任务状态筛选">
        <button v-for="s in filters" :key="s.key" :aria-pressed="mode === s.key" :class="s.key" @click="mode = s.key">
          <span><Icon :icon="s.icon" />{{ s.title }}</span
          ><strong>{{ byState(s.key).length }}</strong>
        </button>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-2">
        <SInput v-model="search" placeholder="搜索任务名称或业务范围" aria-label="搜索任务" class="w-64" clearable />
        <span class="text-xs text-muted-foreground">未上报可能表示尚未启用或首次运行未完成</span>
      </div>
      <SAlert v-if="message" color="success" :description="message" />
      <STable
        class="runtime-list"
        :columns="columns"
        :data="rows"
        :row-key="(row: Job) => row.task"
        :multiple="false"
      >
        <template #label="{ row }">
          <strong>{{ row.label }}</strong
          ><code class="block text-xs text-muted-foreground">{{ row.task }}</code>
          <small v-if="row.local_schedule" class="block text-muted-foreground">{{ row.local_schedule }}</small>
        </template>
        <template #state="{ row }">
          <STag
            size="sm"
            variant="soft"
            :color="
              row.state === 'ok'
                ? 'success'
                : row.state === 'failed'
                  ? 'destructive'
                  : row.state === 'stale'
                    ? 'warning'
                    : 'secondary'
            "
            :content="labels[row.state]"
          />
        </template>
        <template #latest="{ row }">{{ formatTime(row.latest?.finished_at) }}</template>
        <template #retry="{ row }">{{ retryLabel(row) }}</template>
        <template #task="{ row }">
          <SButton size="sm" variant="ghost" @click="selected = row.task">运行历史</SButton>
          <ActionDialog
            v-if="row.retryable && can('maintenance:retry')"
            label="重试"
            :title="'重试' + row.label"
            description="只读复核，结果单独记录。不会修改余额、执行退款或覆盖定时任务告警。"
            confirm-text="提交重试"
            :action="(note) => retry(row, note)"
          />
        </template>
      </STable>
    </template>
    <DutyDesk />
    <details class="ds-panel p-4">
      <summary class="font-semibold cursor-pointer">公开状态与维护公告</summary>
      <ServiceStatus managed :write="can('maintenance:retry')" />
    </details>
    <details class="ds-panel p-4">
      <summary class="font-semibold cursor-pointer">账本恢复演练 · {{ drill.data.value?.status ?? '尚无结果' }}</summary>
      <div class="mt-3 space-y-2 text-sm">
        <p v-if="evidence?.gateway">网关切换记录 · {{ formatTime(evidence.gateway.at) }} · {{evidence.continuity ? "同机隔离网络，独立数据库和队列" : "同机两个实例共享数据库"}}，{{!evidence.continuity || evidence.continuity.same_token ? "同一令牌" : "令牌一致性未确认"}}切换前 HTTP {{evidence.gateway.primary}}，首实例停机后 HTTP {{evidence.gateway.secondary}}，再次调用 HTTP {{evidence.gateway.repeated}}。</p>
        <div v-if="evidence?.continuity" class="space-y-1 rounded-lg bg-muted p-3">
          <strong>联合切换核对 · 从停止接入到服务就绪 {{evidence.continuity.ready_ms}} ms</strong>
          <p>备用库{{evidence.continuity.standby_db_readonly?'拒写':'拒写未确认'}} · 备用队列{{evidence.continuity.standby_queue_readonly?'拒写':'拒写未确认'}} · 原站{{evidence.continuity.primary_stopped?'已停止':'停机未确认'}} · 网络{{evidence.continuity.isolated?'已隔离':'隔离未确认'}}</p>
          <p>价目版本 {{evidence.continuity.price_before}} → {{evidence.continuity.price_after}} · 摘要{{evidence.continuity.price_digest_matched?'一致':'异常'}} · 归档解密核验 {{evidence.continuity.decrypted_and_matched}} / {{evidence.continuity.objects}} · 结算 {{evidence.continuity.settled_calls}} / 3 次</p>
          <p v-for="(stream,name) in evidence.continuity.streams" :key="name" class="break-all">
            {{ name === 'usage_events' ? '用量' : name === 'content_events' ? '内容' : '链路' }}游标 {{stream.source}} → {{stream.restored}} · 积压 {{stream.lag}} · 待确认 {{stream.pending}}
          </p>
          <p>核对切换时点的游标、价目和加密对象。若数据不一致，请暂停恢复写入，核查复制进度和原站隔离状态。</p>
        </div>
        <p v-if="evidence?.target==='logical_snapshot'">在隔离库恢复逻辑备份，逐行核对交易、分录、账户和调用记录。演练仅覆盖报告中的数据库，未验证异地恢复。</p>
        <p v-else-if="evidence?.target==='physical_standby'">本机隔离双库 · 物理备份与流复制 · 预写日志{{evidence.replayed?'已追平':'未确认'}} · 停主库至备库可写 {{ evidence.writable ? evidence.promotion_ms + ' ms' : '未验证' }}。不代表异地容灾。</p>
        <p v-else-if="evidence">单机隔离库使用平台迁移和合成分录。核验全量备份后，通过预写日志恢复到指定标记，不接触在线账本。</p>
        <SAlert v-if="drill.isError.value" color="destructive" :description="errorText(drill.error.value)" />
        <template v-if="evidence">
          <p>{{ evidence.engine }} · {{ formatTime(evidence.at) }} · {{ evidence.continuity?'联合演练耗时':evidence.target==='physical_standby'?'逻辑导入耗时':'演练耗时' }} {{ evidence.seconds }} 秒 · 下季度起点 {{ formatTime(drill.data.value?.due) }}</p>
          <p v-if="evidence.target!=='ledger_checkpoint'">调用记录 {{evidence.usage_rows}} 条 · 数据逐行{{evidence.matched_rows?'一致':'不一致'}} · 账户{{evidence.accounts_consistent?'平衡':'异常'}}</p>
          <p>备份校验{{ evidence.backup_verified?'成功':'失败' }} · 恢复前 {{ evidence.before }} 笔 · 恢复后 {{ evidence.after }} 笔 · 分录 {{ evidence.entries }} 条 · 余额差额 {{ evidence.difference }} 微元</p>
        </template>
        <SButton variant="outline" size="sm" :loading="drill.isFetching.value" @click="drill.refetch()">重读演练报告</SButton>
      </div>
    </details>
    <details class="ds-panel p-4 text-sm" v-if="scale?.drill" style="overflow-wrap:anywhere">
      <summary class="font-semibold cursor-pointer">多活与弹性伸缩 · 本机历史演练</summary>
      <p class="mt-3">{{scale.drill.workload}} · {{formatTime(scale.drill.completed_at)}} · 单机 Kubernetes，仅验证{{scale.drill.workload==='shuheng-inference'?'网关入口':scale.drill.workload==='shuheng-web'?'门户':'该工作负载的'}}副本。演练已结束，不代表当前集群状态或跨地域容灾。</p>
      <p>故障前、切换期与恢复后请求分别通过 {{scale.drill.requests.join(' / ')}} 次，恢复就绪耗时 {{scale.drill.restore_ms}} ms。</p>
      <p>移除 {{scale.drill.removed}} 后，由 {{scale.drill.responders[1]?.join('、')}} 响应。</p>
      <p v-for="(host,name) in scale.drill.after" :key="name">恢复节点 {{host}} · {{name}}</p>
      <details class="mt-3">
        <summary class="cursor-pointer">控制器事件与负载明细</summary>
        <p v-for="(event,index) in scale.drill.events" :key="index" class="border-t py-2">{{formatTime(event.at)}} · {{event.reason==='SuccessfulRescale'?'伸缩成功':'控制器事件'}} · {{event.message}}</p>
        <p v-for="point in scale.drill.samples" :key="point.at" class="border-t py-2">{{formatTime(point.at)}} · {{point.phase==='load'?'加载中':point.phase==='baseline'?'基线':'卸载后'}} · CPU {{point.cpu}}% · 当前 {{point.current}} → 期望 {{point.desired}} · 就绪 {{point.ready}}</p>
      </details>
    </details>
    <details class="ds-panel p-4">
      <summary class="font-semibold cursor-pointer">弹性伸缩 · {{ scale?.status ?? '未取得状态' }}</summary>
      <div class="text-sm mt-3">
        <p>集群按目标负载自动调整副本。此处只读，超过五分钟没有更新的快照标记为过期。</p>
        <template v-if="scale?.name">
          <p>{{scale.name}} · 副本 {{scale.current}} → {{scale.desired}} · 边界 {{scale.minimum}} 至 {{scale.maximum}}</p>
          <p>CPU {{scale.current_cpu??'—'}}% / 目标 {{scale.target_cpu??'—'}}% · 最近变更 {{formatTime(scale.last_scale)}}</p>
          <p>{{scale.conditions?.join('　')}} · 采集 {{formatTime(scale.observed_at)}}</p>
        </template>
        <p v-else>请由运维核对 HPA 快照采集和只读挂载状态。</p>
      </div>
    </details>
    <LocalLab v-if="can('channel:manage_experiment')" />
    <OfflineLab v-if="can('channel:manage_experiment')" />
    <ProbeResults v-if="can('channel:manage_experiment')" />
    <SDrawer
      :open="!!detail"
      :title="detail?.label + ' · 运行历史'"
      side="right"
      :show-confirm="false"
      :show-fullscreen="false"
      class="w-full sm:max-w-xl"
      @update:open="
        (v: boolean) => {
          if (!v) selected = ''
        }
      "
    >
      <div v-if="detail" class="grid gap-3 text-sm">
        <p>{{ detail.minutes ? '超时阈值 ' + detail.minutes + ' 分钟' : '人工任务' }} · 最多保留最近 200 条</p>
        <p v-if="detail.local_schedule">{{ detail.local_schedule }}。执行结果以最近记录为准。</p>
        <p>最近成功时间 {{ formatTime(detail.latest?.last_success_at) }}</p>
        <p v-if="detail.retry">
          重试 #{{ detail.retry.id }} · {{ retryLabel(detail) }} ·
          {{ formatTime(detail.retry.finished_at ?? detail.retry.requested_at) }}
        </p>
        <SAlert v-if="history.isError.value" color="destructive" :description="errorText(history.error.value)" />
        <SSpinner v-else-if="history.isPending.value" />
        <SEmpty v-else-if="!history.data.value?.length" title="暂无运行记录" />
        <article v-for="r in history.data.value" :key="r.id" class="border-t py-3">
          <strong>#{{ r.id }} · 退出码 {{ r.exit_code }}</strong>
          <p>{{ formatTime(r.started_at) }} 至 {{ formatTime(r.finished_at) }}</p>
          <p v-if="r.differences != null">
            差异 {{ r.differences }} 条
            <span v-if="r.difference_micros != null">· {{ formatMicros(r.difference_micros) }}</span>
          </p>
        </article>
      </div>
    </SDrawer>
  </section>
</template>

<style scoped>
.services,
.services span,
.signals span {
  display: flex;
  align-items: center;
  gap: 8px;
}
.services {
  flex-wrap: wrap;
  gap: 10px 24px;
  font-size: 13px;
}
.services i {
  width: 7px;
  height: 7px;
  background: #0c956c;
  border-radius: 50%;
}
.services .down {
  background: #cf3847;
}
.services small {
  font:
    12px ui-monospace,
    monospace;
  color: hsl(var(--muted-foreground));
}
.signals {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 12px;
}
.signals button {
  padding: 16px 19px;
  border: 1px solid hsl(var(--border));
  background: white;
  border-radius: 12px;
  text-align: left;
  transition: 0.15s;
}
.signals button:hover,
.signals button[aria-pressed='true'] {
  border-color: hsl(var(--primary));
  background: var(--tint);
}
.signals span {
  font-size: 14px;
  color: hsl(var(--muted-foreground));
}
.signals strong {
  display: block;
  margin-top: 6px;
  font-size: 26px;
  line-height: 1.25;
  font-weight: 600;
}
.signals .issue svg,
.signals .issue strong {
  color: #be4340;
}
.signals .ok svg {
  color: #00835d;
}
@media (max-width: 760px) {
  .signals {
    grid-template-columns: repeat(3, 1fr);
    gap: 6px;
  }
  .signals button {
    padding: 10px;
  }
  .signals span {
    font-size: 13px;
    gap: 3px;
  }
  .signals strong {
    font-size: 20px;
  }
}
@media (max-width: 760px) {
  .runtime-list :deep(table),
  .runtime-list :deep(tbody) {
    display: block;
    width: 100%;
  }
  .runtime-list :deep(thead) {
    display: none;
  }
  .runtime-list :deep(tr) {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 4px 6px;
    padding: 14px;
    border-bottom: 1px solid hsl(var(--border));
  }
  .runtime-list :deep(tr td) {
    border: 0;
    padding: 0;
    min-width: 0;
    width: auto !important;
    white-space: normal;
    overflow-wrap: anywhere;
  }
  .runtime-list :deep(tr td:nth-child(3)) {
    grid-area: 1/2;
    text-align: right;
  }
  .runtime-list :deep(tr td:nth-child(2)) {
    grid-area: 2/1;
    color: hsl(var(--muted-foreground));
    font-size: 13px;
  }
  .runtime-list :deep(tr td:nth-child(4)) {
    grid-area: 3/1/4/3;
    font-size: 13px;
  }
  .runtime-list :deep(tr td:nth-child(5)) {
    display: none;
  }
  .runtime-list :deep(tr td:nth-child(6)) {
    grid-area: 3/2;
    justify-self: end;
  }
  .runtime-list :deep(tr td button) {
    min-height: 32px;
  }
}
</style>
