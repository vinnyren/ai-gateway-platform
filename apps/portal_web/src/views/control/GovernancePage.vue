<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import { api, download, errorText, send, unwrap } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import { site } from '../../site'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'

const { me, can } = useStaff()
const route = useRoute()
const tab = ref(route.query.tab === 'retention' ? 'retention' : 'cost')
const now = new Date()
const previous = new Date(now.getFullYear(), now.getMonth() - 1, 1)
const month = ref(typeof route.query.month === 'string' ? route.query.month :
  `${previous.getFullYear()}-${String(previous.getMonth() + 1).padStart(2, '0')}`)
const valid = computed(() => /^20\d\d-(0[1-9]|1[0-2])$/.test(month.value))
const allowed = computed(() => site.internalControl && can('governance:read'))
const monthly = useQuery({
  queryKey: ['governance-month', month],
  queryFn: () => unwrap(api.GET('/api/v1/governance/months/{month}', { params: { path: { month: month.value } } })),
  enabled: computed(() => allowed.value && tab.value === 'cost' && valid.value)
})
const retention = useQuery({
  queryKey: ['governance-retention'],
  queryFn: () => unwrap(api.GET('/api/v1/governance/retention')),
  enabled: computed(() => allowed.value && tab.value === 'retention')
})
const report = monthly.data
const review = retention.data
const policy = computed(() => review.value?.policy)
const subject = computed(() => me.data.value?.subject)
const stages = { showback: '成本展示', submitted: '已提交对账', approved: '已复核分摊', disputed: '存在异议', stale: '需重新对账' }
const states: Record<string, string> = { ok: '成功', failed: '异常', stale: '上报超时', unknown: '未上报', queued: '排队中' }
const amount = ref('')
const reference = ref('')
const revision = ref('')
const ready = computed(() => /^\d{1,12}(\.\d{1,6})?$/.test(amount.value.trim()) && Number(amount.value) > 0 && reference.value.trim() !== '')
const exporting = ref(false)
const exportError = ref('')
const issuesOnly = ref(false)
const rows = computed(() => (report.value?.rows ?? []).map((row, index) => ({
  ...row,
  allocation: report.value?.allocated_yuan[index],
  costIssue: row.missing_calls || row.unknown_calls ? `缺报 ${row.missing_calls} · 未知 ${row.unknown_calls}` : ''
})).filter(row => !issuesOnly.value || row.issue || row.costIssue))

watch(month, () => { exportError.value = ''; issuesOnly.value = false })

function prepare() {
  revision.value = report.value?.revision ?? ''
  amount.value = report.value?.invoice_yuan ?? ''
  reference.value = report.value?.reference ?? ''
}

async function invoice(note: string) {
  await send(api.POST('/api/v1/governance/months/{month}/invoice', {
    params: { path: { month: month.value } },
    body: { amount_yuan: amount.value.trim(), reference: reference.value.trim(), note, revision: revision.value }
  }))
  await monthly.refetch()
}

async function decide(decision: 'approve' | 'dispute', note: string) {
  await send(api.POST('/api/v1/governance/months/{month}/decision', {
    params: { path: { month: month.value } }, body: { decision, note, revision: revision.value }
  }))
  await monthly.refetch()
}

async function attest(note: string) {
  await send(api.POST('/api/v1/governance/retention/review', { body: { note, revision: revision.value } }))
  await retention.refetch()
}

async function exportCsv() {
  if (!report.value) return
  exportError.value = ''
  exporting.value = true
  try {
    await download(`/api/v1/governance/months/${month.value}/allocation.csv?revision=${report.value.revision}`, `allocation-${month.value}.csv`)
  } catch (error) {
    exportError.value = errorText(error)
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <section class="governance flex flex-col gap-4">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h1 class="text-xl font-semibold">成本与留存治理</h1>
      <RouterLink v-if="can('audit:read')" :to="{ path: '/admin/system/audit', query: { action: 'governance.' } }">查看治理审计</RouterLink>
    </div>
    <div class="flex flex-wrap gap-2">
      <SButton :variant="tab === 'cost' ? 'solid' : 'outline'" @click="tab = 'cost'">月度分摊</SButton>
      <SButton :variant="tab === 'retention' ? 'solid' : 'outline'" @click="tab = 'retention'">留存复核</SButton>
    </div>
    <SAlert v-if="!allowed && !me.isLoading.value" color="warning" description="需要全局治理查看权限。" />
    <template v-else-if="allowed && tab === 'cost'">
      <div class="flex flex-wrap items-center gap-3">
        <label>账期 <input v-model="month" type="month" min="2000-01" max="2099-12" class="h-9 rounded border bg-card px-2" /></label>
        <SButton variant="outline" :disabled="!valid" :loading="monthly.isFetching.value" @click="monthly.refetch()">刷新</SButton>
        <RouterLink v-if="can('cost_report:read')" :to="{ path: '/admin/cost-report', query: { month } }">核对成本报表</RouterLink>
      </div>
      <SAlert v-if="!valid" color="warning" description="请选择有效账期。" />
      <SAlert v-else-if="monthly.isError.value" color="destructive" :description="errorText(monthly.error.value)" />
      <template v-else-if="report">
        <SCard>
          <div class="flex flex-col gap-3">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h2 class="font-semibold">全公司 · {{ stages[report.stage] }}</h2>
              <span class="muted">{{ report.timezone }} 自然月 · 最近汇总 {{ formatTime(report.computed_at) }}</span>
            </div>
            <dl class="stats">
              <div><dt>网关估算成本</dt><dd>{{ !report.rows.length ? '暂无用量' : (report.missing_calls || report.unknown_calls) && report.total_yuan === '0.000000' ? '待核实' : '¥' + report.total_yuan }}</dd></div>
              <div><dt>估算成本归属率</dt><dd>{{ report.coverage_percent ? report.coverage_percent + '%' : '—' }}</dd></div>
              <div><dt>待归属成本</dt><dd>¥{{ report.isolated_yuan }}</dd></div>
              <div><dt>供应商总额</dt><dd>{{ report.invoice_yuan ? '¥' + report.invoice_yuan : '待录入' }}</dd></div>
            </dl>
            <p v-if="report.reference">凭证 {{ report.reference }} · 提交人 {{ report.submitted_by }} · 网关减供应商 {{ report.difference_yuan }} 元 · 绝对差异率 {{ report.difference_percent }}%</p>
            <p v-if="report.latest" class="muted">最近记录 #{{ report.latest.id }} · {{ report.latest.actor }} · {{ formatTime(report.latest.occurred_at) }} · {{ report.latest.note }}</p>
            <SAlert v-if="report.blockers.length" color="warning" title="尚不能分摊" :description="report.blockers.join('。')" />
            <p class="muted">日汇总可能未计入阶梯价和按次费，须按供应商账单核验，不可直接记账。账期结束、成本上报完整、用量全部归属且差异率低于 0.5% 后，由另一人复核。按成本比例分摊，导出清单不会扣款。</p>
            <div class="flex flex-wrap items-center gap-2">
              <template v-if="can('governance:manage')">
                <ActionDialog v-if="report.stage !== 'approved'" :label="report.reference ? '重新提交对账' : '录入供应商总额'" variant="solid"
                  :description="month + ' 全公司部门调用，填写扣除优惠后的同口径供应商合计。'" field="核对说明" :ready="ready" :action="invoice" @open="prepare">
                  <label>供应商总额（元，最多六位小数）<SInput v-model="amount" inputmode="decimal" :maxlength="19" /></label>
                  <label>账单或凭证编号<SInput v-model="reference" :maxlength="200" /></label>
                </ActionDialog>
                <ActionDialog v-if="report.stage === 'submitted' && !report.blockers.length && report.submitted_by !== subject"
                  label="复核分摊" field="复核依据" :description="month + ' 按预览金额分摊，复核后可导出。'"
                  :action="(note: string) => decide('approve', note)" @open="prepare" />
                <span v-if="report.stage === 'submitted' && !report.blockers.length && report.submitted_by === subject" class="muted">请另一位治理人员复核。</span>
                <ActionDialog v-if="report.stage === 'submitted' || report.stage === 'approved'" label="登记异议" field="异议说明" color="warning"
                  description="立即暂停本月分摊导出，核实后须重新提交对账。" :action="(note: string) => decide('dispute', note)" @open="prepare" />
              </template>
              <SButton v-if="report.stage === 'approved' && !report.blockers.length" :loading="exporting" @click="exportCsv">导出分摊 CSV</SButton>
            </div>
            <SAlert v-if="exportError" color="destructive" :description="exportError" />
          </div>
        </SCard>
        <div class="flex flex-wrap justify-between gap-2">
          <h2 class="font-semibold">归属与分摊明细 · {{ rows.length }} 项</h2>
          <label><input v-model="issuesOnly" type="checkbox" /> 只看异常</label>
        </div>
        <div v-if="rows.length" class="table-wrap">
          <table>
            <thead><tr><th>部门 / 项目</th><th>模型 / 渠道</th><th>调用</th><th>估算成本</th><th>分摊预览（元）</th><th>核查结果</th></tr></thead>
            <tbody>
              <tr v-for="(row, i) in rows" :key="i">
                <td>{{ row.department }}<small>{{ row.project }}</small></td>
                <td>{{ row.model || '未上报' }}<small>{{ row.channel_id || '未上报' }}</small></td>
                <td>{{ row.calls }}</td>
                <td>{{ row.costIssue && !row.cost_micros ? '待核实' : formatMicros(row.cost_micros) }}</td>
                <td>{{ row.allocation ?? '—' }}</td>
                <td :class="{ warning: row.issue || row.costIssue }">{{ [row.issue, row.costIssue].filter(Boolean).join(' · ') || '已归属' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="muted">{{ issuesOnly ? '当前没有归属或上报异常。' : '本月暂无部门用量。可切换账期，或核查用量日汇总任务。' }}</p>
      </template>
    </template>
    <template v-else-if="allowed">
      <div class="flex flex-wrap items-center gap-3">
        <SButton variant="outline" :loading="retention.isFetching.value" @click="retention.refetch()">刷新配置</SButton>
        <RouterLink v-if="can('onboarding:read')" to="/admin/compliance">核对合规签核</RouterLink>
        <RouterLink v-if="can('maintenance:read')" to="/admin/runtime">查看运行中心</RouterLink>
      </div>
      <SAlert v-if="retention.isError.value" color="destructive" :description="errorText(retention.error.value)" />
      <template v-else-if="review && policy">
        <SCard>
          <div class="flex flex-col gap-3">
            <h2 class="font-semibold">门户留存配置 · {{ review.reviewed ? '已复核' : review.latest ? '配置或签核已变化' : '待复核' }}</h2>
            <dl class="stats">
              <div><dt>调用内容</dt><dd>{{ policy.content_months }} 个月</dd></div>
              <div><dt>结算明细（PostgreSQL）</dt><dd>{{ policy.usage_days }} 天</dd></div>
              <div><dt>违规记录</dt><dd>{{ policy.moderation_months }} 个月</dd></div>
              <div><dt>审计锚点锁定</dt><dd>{{ !policy.anchor_days ? '未锁定' : policy.anchor_days + ' 天' }}</dd></div>
            </dl>
            <p>已开启内容留存 {{ policy.retaining_departments }} / {{ policy.departments }} 个部门 · 内容调阅{{ policy.retrieval_enabled ? '已配置' : '未配置' }}</p>
            <p v-if="policy.signed_by">合规签核 {{ policy.signed_months }} 个月 · {{ policy.signed_by }} · {{ formatTime(policy.signed_at) }}</p>
            <p v-if="review.latest" class="muted">上次复核 #{{ review.latest.id }} · {{ review.latest.actor }} · {{ formatTime(review.latest.occurred_at) }} · {{ review.latest.note }}</p>
            <SAlert v-if="review.blockers.length" color="warning" :description="review.blockers.join('。')" />
            <p class="muted">复核只记录当前配置与任务摘要。部署参数、部门策略和合规签核变更后须重新复核。这里不会触发清理，也不验证存储内容。</p>
            <div v-if="can('governance:manage') && !review.blockers.length">
              <span v-if="policy.signed_by === subject">须由签核人以外的治理人员复核。</span>
              <ActionDialog v-else label="复核留存配置" variant="solid" field="复核依据与待跟进事项"
                description="请核对签核月数、各类留存期限及任务状态。不要填写密钥或调用正文。"
                :action="attest" @open="revision = review?.revision ?? ''" />
            </div>
          </div>
        </SCard>
        <h2 class="font-semibold">审计与留存任务</h2>
        <div class="table-wrap">
          <table>
            <thead><tr><th>任务</th><th>最近状态</th><th>完成时间</th></tr></thead>
            <tbody><tr v-for="task in review.tasks" :key="task.label">
              <td>{{ task.label }}</td><td :class="{ warning: task.state !== 'ok' }">{{ states[task.state] ?? task.state }}</td>
              <td>{{ formatTime(task.finished_at) }}</td>
            </tr></tbody>
          </table>
        </div>
      </template>
    </template>
  </section>
</template>

<style scoped>
.governance { font-size: 14px; line-height: 1.6; overflow-wrap: anywhere; }
.governance a { color: var(--ink); text-decoration: underline; text-underline-offset: 3px; }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 14px; }
.stats dt, .muted, small { display: block; color: hsl(var(--muted-foreground)); font-size: 13px; }
.stats dd { margin: 3px 0 0; font-size: 17px; font-weight: 600; }
.table-wrap { overflow: auto; background: hsl(var(--card)); border: 1px solid hsl(var(--border)); border-radius: 10px; max-height: 55vh; }
table { width: 100%; text-align: left; white-space: nowrap; }
th, td { padding: 10px 14px; border-bottom: 1px solid hsl(var(--border)); }
th { position: sticky; top: 0; background: hsl(var(--muted)); font-weight: 500; }
.warning { color: hsl(var(--warning)); }
</style>
