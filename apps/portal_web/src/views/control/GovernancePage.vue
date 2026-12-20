<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import { api, download, errorText, send, unwrap, type Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import { site } from '../../site'
import FeePreview from './FeePreview.vue'
import RetentionMatrix from './RetentionMatrix.vue'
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
  refetchInterval: 60000,
  queryFn: () => unwrap(api.GET('/api/v1/governance/retention')),
  enabled: computed(() => allowed.value && tab.value === 'retention')
})
const report = monthly.data
const review = retention.data
const policy = computed(() => review.value?.policy)
const subject = computed(() => me.data.value?.subject)
const stages = { showback: '成本展示', submitted: '已提交对账', approved: '已复核分摊', disputed: '存在异议', stale: '需重新对账', posted: '已过账', reversed: '已冲正' }
const states: Record<string, string> = { ok: '成功', failed: '异常', stale: '上报超时', unknown: '未上报', queued: '排队中' }
const receipt = ref('')
const reference = ref('')
const revision = ref('')
const policyRef = ref('')
const bps = ref('')
const locked = computed(() => ['posted', 'reversed'].includes(report.value?.stage ?? ''))
const policyReady = computed(() => Boolean(policyRef.value.trim()) && /^\d{1,5}$/.test(bps.value) && Number(bps.value) <= 10000)
type Line = Schemas['InvoiceLine']
const drafts = ref<{ department: string, lines: Line[] }[]>([])
const lines = computed(() => drafts.value.flatMap(group => group.lines))
const money = /^\d{1,12}(\.\d{1,6})?$/
const split=ref(false)
const basis=ref<Schemas['SharedFee']['basis']>('equal')
const methods={equal:'部门均摊', fixed:'固定比例',usage:'按估算推理成本'}
const voucher=ref('')
const fee=ref('')
const weights=ref<Record<string,number>>({})
const recipients=computed(()=>Array.from(new Map((report.value?.groups??[]).map(g=>[g.department_id,g.department]))))
const bpsSum=computed(()=>recipients.value.reduce((n,[key])=>n+Number(weights.value[key]??0),0))
const feeReady=computed(()=>!split.value || (money.test(fee.value) && Number(fee.value)>0 && voucher.value.trim()!=='' &&
 (basis.value!=='fixed' || (bpsSum.value===10000 && recipients.value.every(([id])=>Number.isInteger(weights.value[id]) && weights.value[id]!>=0)))))
const ready = computed(() => feeReady.value && Boolean(reference.value.trim()) && lines.value.length > 0 &&
  lines.value.every(line => line.supplier.trim() && line.contract_version.trim() && line.line_no.trim() &&
    /^[A-Z]{3}$/.test(line.currency) && money.test(line.original) && money.test(line.deduction) &&
    (/^0+(\.0+)?$/.test(line.deduction) || Boolean(line.adjustment_reason.trim())) &&
    /^\d{1,6}(\.\d{1,8})?$/.test(line.fx_rate) && Number(line.fx_rate) > 0))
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
  receipt.value = ''
  bps.value = String(report.value?.tolerance.basis_points ?? 0)
  policyRef.value = ''
}

function prepareInvoice() {
  prepare()
  drafts.value = (report.value?.groups ?? []).map(group => ({
    department: group.department,
    lines: group.lines.length ? group.lines.map(line => ({ ...line })) : [{
      department_id: group.department_id, channel_id: group.channel_id,
      supplier: '', contract_version: '', line_no: '', currency: 'CNY',
      original: '', deduction: '0', fx_rate: '1', adjustment_reason: ''
    }]
  }))
  const rule=report.value?.shared_fee
  split.value=!!rule
  fee.value=rule?.amount??''
  basis.value=rule?.basis??'equal'
  voucher.value=rule?.voucher??''
  weights.value=Object.fromEntries(recipients.value.map(([id])=>[id,rule?.bps?.[id]??0]))
  reference.value = report.value?.reference ?? ''
}

async function invoice(note: string) {
  await send(api.POST('/api/v1/governance/months/{month}/invoice', {
    params: { path: { month: month.value } },
    body: { shared_fee:split.value ? {basis:basis.value,amount:fee.value,voucher:voucher.value,
      bps:basis.value==='fixed'?weights.value:{}} : null, lines: lines.value, reference: reference.value.trim(), note, revision: revision.value }
  }))
  await monthly.refetch()
}

async function setTolerance(note: string) {
  await send(api.POST('/api/v1/governance/months/{month}/tolerance', {
    params: { path: { month: month.value } },
    body: { reference: policyRef.value.trim(), basis_points: Number(bps.value), note, revision: revision.value }
  }))
  await monthly.refetch()
}

async function acknowledge(note: string) {
  await send(api.POST('/api/v1/governance/months/{month}/receipt', {
    params: { path: { month: month.value } },
    body: { receipt_id: receipt.value.trim(), reverses: report.value?.receipt_id, note, revision: revision.value }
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

const evidenceStates = { ok: '抽检通过', failed: '抽检异常', expired: '已过期', stale: '依据已变更', unknown: '证据不足' }
const holdKind = ref<Schemas['HoldIn']['kind']>('department')
const principalId = ref('')
const since = ref('')
const until = ref('')
const canHold = computed(() => /^[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(principalId.value.trim()) &&
  Boolean(since.value && until.value && since.value <= until.value))
const evidenceError = ref('')
const downloading = ref(false)

function prepareHold() {
  revision.value = review.value?.revision ?? ''
  holdKind.value = 'department'
  principalId.value = since.value = until.value = ''
}

async function freeze(note: string) {
  await send(api.POST('/api/v1/governance/retention/holds', {
    body: { kind: holdKind.value, principal_id: principalId.value.trim(), since: since.value,
      until: until.value, note, revision: revision.value }
  }))
  await retention.refetch()
}

async function capture(hold_id: number, note: string) {
  await send(api.POST('/api/v1/governance/retention/holds/{hold_id}/capture', {
    params: { path: { hold_id } }, body: { note, revision: revision.value }
  }))
  await retention.refetch()
}

async function release(hold_id: number, note: string) {
  await send(api.POST('/api/v1/governance/retention/holds/{hold_id}/release', {
    params: { path: { hold_id } }, body: { note, revision: revision.value }
  }))
  await retention.refetch()
}

async function inspect(note: string) {
  await send(api.POST('/api/v1/governance/retention/inspect', { body: { note, revision: revision.value } }))
  await retention.refetch()
}

async function exportEvidence() {
  if (!review.value) return
  evidenceError.value = ''
  downloading.value = true
  try {
    await download(`/api/v1/governance/retention/evidence.json?revision=${review.value.revision}`, 'retention-evidence.json')
  } catch (error) {
    evidenceError.value = errorText(error)
  } finally {
    downloading.value = false
  }
}

async function exportCsv(focus=false) {
  if (!report.value) return
  exportError.value = ''
  exporting.value = true
  try {
    await download(`/api/v1/governance/months/${month.value}/allocation.csv?revision=${report.value.revision}&layout=${focus?"focus":"local"}`, `${focus?"focus":"allocation"}-${month.value}.csv`)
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
            <p>容差制度 {{ report.tolerance.reference }} · 版本 {{ report.tolerance.version || '演示' }} ·
              {{ report.tolerance.basis_points ? '各组绝对差异率须低于 ' + (report.tolerance.basis_points / 100) + '%' : '各组金额须完全一致' }}
            </p>
            <p class="muted">每个部门按渠道核对账单，再按组内估算成本分摊。日汇总可能未含阶梯价和按次费。过账和冲正只登记内部财务回执，不扣款。</p>
            <div v-if="report.shared_fee" class="fee">
              <strong>平台运营费 ¥{{report.shared_fee.amount}} · {{methods[report.shared_fee.basis]}}</strong>
              <p>凭证 {{report.shared_fee.voucher}} · 与供应商推理费分列，随本月清单复核、过账或冲正。</p>
              <p v-for="s in report.shares" :key="s.department_id">{{s.department}} · 依据 {{s.weight}}{{report.shared_fee.basis==='fixed'?' 基点':report.shared_fee.basis==='usage'?' 微元':' 份'}} · 分摊 ¥{{s.amount_yuan}}</p>
            </div>
            <p v-if="!report.tolerance.version" class="muted">演示容差只供试算和导出。过账前须先登记本月正式制度，再提交明细并由另一人复核。</p>
            <p v-if="report.approval_id" class="muted">复核 #{{ report.approval_id }} · 汇总截止 {{ formatTime(report.cutoff) }} · 明细版本 {{ report.detail_version }}</p>
            <p v-if="report.receipt_id">过账回执 {{ report.receipt_id }} · ¥{{ report.invoice_yuan }}
              <span v-if="report.reversal_id"> · 冲正回执 {{ report.reversal_id }} · −¥{{ report.invoice_yuan }} · 净额 ¥0</span>
            </p>
            <div class="flex flex-wrap items-center gap-2">
              <template v-if="can('governance:manage')">
                <template v-if="!locked && report.stage !== 'approved'">
                  <ActionDialog label="登记容差制度" :description="month + ' 当月生效。登记后原对账失效，须重新提交。1 基点等于 0.01%，填 0 要求金额完全一致。'"
                    field="制度依据" :ready="policyReady" :action="setTolerance" @open="prepare">
                    <label>制度文件编号<SInput v-model="policyRef" :maxlength="100" /></label>
                    <label>容差基点（0 至 10000）<SInput v-model="bps" inputmode="numeric" :maxlength="5" /></label>
                  </ActionDialog>
                  <ActionDialog v-if="report.groups.length" :label="report.reference ? '重新提交对账' : '录入供应商账单'" variant="solid"
                    :description="month + ' 每组填写同一供应商、合同和币种下的凭证行。抵扣与原币同币种，汇率按每单位原币折合人民币填写。'"
                    field="核对说明" :ready="ready" :action="invoice" @open="prepareInvoice">
                    <label>账单或凭证编号<SInput v-model="reference" :maxlength="200" /></label>
                    <div class="invoice-scroll">
                      <label><input v-model="split" type="checkbox"/>另行分摊平台运营费</label>
                      <fieldset v-if="split" class="fee">
                        <legend>按本月有调用的部门分摊</legend>
                        <p>运营费单独列示，不计入模型成本和客户扣费。尾差按最大余数补齐到微元。</p>
                        <label>运营费金额（元）<SInput v-model="fee" inputmode="decimal"/></label>
                        <label>运营费凭证<SInput v-model="voucher" :maxlength="120"/></label>
                        <label>分摊方式<select v-model="basis"><option v-for="(v,k) in methods" :value="k" :key="k">{{v}}</option></select></label>
                        <template v-if="basis==='fixed'">
                          <label v-for="[id,dept] in recipients" :key="id">{{dept}} · 分摊基点<input type="number" min="0" max="10000" step="1" v-model.number="weights[id]"/></label>
                          <p>已分配 {{bpsSum}} / 10000 基点。1 基点为 0.01%。</p>
                        </template>
                        <FeePreview :month="month" :revision="revision" :amount="fee" :basis="basis" :weights="weights" :valid="money.test(fee)&&Number(fee)>0&&(basis!=='fixed'||bpsSum===10000)"/>
                      </fieldset>
                      <fieldset v-for="(group, k) in drafts" :key="k">
                        <legend>{{ group.department }} / {{ group.lines[0]?.channel_id }}</legend>
                        <div v-for="(line, i) in group.lines" :key="i" class="line-fields">
                          <label>供应商<SInput v-model="line.supplier" :maxlength="100" /></label>
                          <label>合同版本<SInput v-model="line.contract_version" :maxlength="80" /></label>
                          <label>凭证行号<SInput v-model="line.line_no" :maxlength="80" /></label>
                          <label>币种（三位大写）<SInput v-model="line.currency" :maxlength="3" /></label>
                          <label>原币金额<SInput v-model="line.original" inputmode="decimal" /></label>
                          <label>抵扣金额<SInput v-model="line.deduction" inputmode="decimal" /></label>
                          <label>汇率<SInput v-model="line.fx_rate" inputmode="decimal" /></label>
                          <label>调整原因<SInput v-model="line.adjustment_reason" :maxlength="500" /></label>
                          <SButton v-if="i" type="button" variant="ghost" @click="group.lines.splice(i, 1)">移除账单行</SButton>
                        </div>
                        <SButton type="button" variant="outline"
                          @click="group.lines.push({ ...group.lines[0]!, line_no: '', original: '', deduction: '0', adjustment_reason: '' })">添加账单行</SButton>
                      </fieldset>
                    </div>
                  </ActionDialog>
                </template>
                <ActionDialog v-if="(report.stage === 'approved' && report.tolerance.version) || report.stage === 'posted'"
                  :label="report.stage === 'posted' ? '登记关联冲正' : '登记过账回执'"
                  :color="report.stage === 'posted' ? 'warning' : 'primary'"
                  :description="month + ' · ¥' + report.invoice_yuan + (report.receipt_id ? ' 全额冲正回执 ' + report.receipt_id + '，停止导出，保留原记录。' : ' 登记后冻结清单，只能关联全额冲正。')"
                  :ready="!!receipt.trim()" :action="acknowledge" @open="prepare">
                  <label>财务回执编号<SInput v-model="receipt" :maxlength="100" /></label>
                </ActionDialog>
                <ActionDialog v-if="report.stage === 'submitted' && !report.blockers.length && report.submitted_by !== subject"
                  label="复核分摊" field="复核依据" :description="month + ' 按预览金额分摊，复核后可导出。'"
                  :action="(note: string) => decide('approve', note)" @open="prepare" />
                <span v-if="report.stage === 'submitted' && !report.blockers.length && report.submitted_by === subject" class="muted">请另一位治理人员复核。</span>
                <ActionDialog v-if="report.stage === 'submitted' || report.stage === 'approved'" label="登记异议" field="异议说明" color="warning"
                  description="立即暂停本月分摊导出，核实后须重新提交对账。" :action="(note: string) => decide('dispute', note)" @open="prepare" />
              </template>
              <SButton v-if="(report.stage === 'approved' || report.stage === 'posted') && !report.blockers.length" :loading="exporting" @click="exportCsv()">导出分摊 CSV</SButton>
              <SButton v-if="(report.stage === 'approved' || report.stage === 'posted') && !report.blockers.length" variant="outline" :loading="exporting" @click="exportCsv(true)">导出 FOCUS 映射</SButton>
              <small v-if="report.stage === 'approved' || report.stage === 'posted'">映射列使用人民币分摊额、部门、项目、模型及凭证，供财务系统核对。</small>
            </div>
            <SAlert v-if="exportError" color="destructive" :description="exportError" />
          </div>
        </SCard>
        <template v-if="report.groups.length">
          <h2 class="font-semibold">部门与渠道对账 · {{ report.groups.length }} 组</h2>
          <div class="table-wrap">
            <table aria-label="部门与渠道对账">
              <thead><tr><th>部门 / 渠道</th><th>估算（元）</th><th>账单（元）</th><th>差异（元）</th><th>核对结果</th><th>供应商 / 合同 / 凭证行 · 原币与折算依据</th></tr></thead>
              <tbody><tr v-for="(group, i) in report.groups" :key="i">
                <td>{{ group.department }}<small>{{ group.channel_id || '未上报' }}</small></td>
                <td>{{ group.estimated_yuan }}</td><td>{{ group.invoice_yuan ?? '—' }}</td>
                <td>{{ group.difference_yuan ?? '—' }}</td>
                <td :class="{warning: group.issue}">{{ group.issue || '符合容差' }}</td>
                <td>
                  <p v-for="line in group.lines" :key="line.line_no">
                    {{ line.supplier }} / {{ line.contract_version }} / {{ line.line_no }} ·
                    {{ line.currency }} ({{ line.original }} − {{ line.deduction }}) × {{ line.fx_rate }}
                    {{ line.adjustment_reason }}
                  </p>
                  <span v-if="!group.lines.length">{{ group.invoice_yuan ? '单组总额试算' : '待录入' }}</span>
                </td>
              </tr></tbody>
            </table>
          </div>
        </template>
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
        <RetentionMatrix />
        <SAlert v-if="!review.healthy" :color="review.execution_state === 'failed' || review.evidence_state === 'failed' ? 'destructive' : 'warning'"
          :title="'任务执行 · ' + states[review.execution_state] + '　存储证据 · ' + evidenceStates[review.evidence_state]"
          description="政策签核与任务执行分别核对。请查看下方失败任务、缺失证据及保全范围。" />
        <SAlert v-else color="success" title="政策已复核，任务正常，存储抽检通过" />
        <div class="flex flex-wrap items-center gap-2">
          <ActionDialog v-if="can('governance:manage')" label="抽检存储证据" variant="solid" field="抽检依据"
            description="读取分区和对象生命周期，核对最新归档清单，解压一个非空日的用量并校验摘要。不会回写数据。"
            :action="inspect" @open="revision = review?.revision ?? ''" />
          <SButton variant="outline" :loading="downloading" @click="exportEvidence">导出留存证据</SButton>
          <ActionDialog v-if="can('governance:manage')" label="冻结保全" field="保全依据与工单号"
            description="按主体和 UTC 日期暂停清理，包含起止当天。冻结持续至另一人确认解除。已销毁的数据无法恢复。"
            :action="freeze" :ready="canHold" @open="prepareHold">
            <label>主体类型
              <select v-model="holdKind" class="h-9 rounded border bg-card px-2">
                <option value="department">部门</option><option value="customer_org">客户组织</option>
              </select>
            </label>
            <label>主体 ID<SInput v-model="principalId" placeholder="部门或客户组织的 UUID" /></label>
            <label>开始日期 <input v-model="since" type="date" class="h-9 rounded border bg-card px-2" /></label>
            <label>结束日期 <input v-model="until" type="date" :min="since" class="h-9 rounded border bg-card px-2" /></label>
          </ActionDialog>
        </div>
        <SAlert v-if="evidenceError" color="destructive" :description="evidenceError" />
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
            <p v-for="item in review.history" :key="item.id" class="muted">复核记录 #{{ item.id }} · {{ item.actor }} · {{ formatTime(item.occurred_at) }} · {{ item.note }}
              <small v-if="item.signed_by">当时签核 {{ item.signed_months }} 个月 · {{ item.signed_by }} · {{ formatTime(item.signed_at) }}</small>
            </p>
            <SAlert v-if="review.blockers.length" color="warning" :description="review.blockers.join('。')" />
            <p class="muted">部署参数、部门策略和合规签核变更后须重新复核。这里仅展示最近 10 次复核，完整记录见治理审计。</p>
            <div v-if="can('governance:manage') && !review.blockers.length">
              <span v-if="policy.signed_by === subject">须由签核人以外的治理人员复核。</span>
              <ActionDialog v-else label="复核留存配置" variant="solid" field="复核依据与待跟进事项"
                description="请核对签核月数、各类留存期限及任务状态。不要填写密钥或调用正文。"
                :action="attest" @open="revision = review?.revision ?? ''" />
            </div>
          </div>
        </SCard>
        <div class="flex flex-wrap justify-between gap-2">
          <h2 class="font-semibold">存储证据 · {{ evidenceStates[review.evidence_state] }}</h2>
          <span class="muted">有效期 {{ policy.evidence_hours }} 小时</span>
        </div>
        <template v-if="review.inspection && review.inspected_by">
          <p>抽检 #{{ review.inspected_by.id }} · {{ review.inspected_by.actor }} · {{ formatTime(review.inspection.checked_at) }}
            · 截止 {{ formatTime(review.inspection.valid_until) }}</p>
          <div class="table-wrap">
            <table aria-label="留存存储抽检">
              <thead><tr><th>核验项</th><th>结果</th><th>执行证据</th></tr></thead>
              <tbody><tr v-for="check in review.inspection.checks" :key="check.label">
                <td>{{ check.label }}</td><td :class="{ warning: check.state !== 'ok' }">{{ check.state === 'unknown' ? '未验证' : states[check.state] }}</td>
                <td class="evidence-detail">{{ check.detail }}</td>
              </tr></tbody>
            </table>
          </div>
        </template>
        <p v-else class="muted">尚未抽检，需由治理人员发起只读核验。</p>
        <h2 class="font-semibold">保全范围 · {{ review.holds.length }} 项</h2>
        <p v-if="review.holds.length" class="muted">冻结只约束应用清理。请求轨迹和审计镜像仍按存储期限到期，请在到期前固化快照。迟到数据须再次固化。对象存储自动删除规则需另行核实。</p>
        <div v-if="review.holds.length" class="table-wrap">
          <table aria-label="保全范围">
            <thead><tr><th>主体</th><th>日期（UTC）</th><th>登记人 / 依据</th><th>最新快照</th><th>状态</th></tr></thead>
            <tbody><tr v-for="hold in review.holds" :key="hold.id">
              <td>{{ hold.kind === 'department' ? '部门' : '客户组织' }} #{{ hold.id }}<small>{{ hold.principal_id }}</small></td>
              <td>{{ hold.since }} 至 {{ hold.until }}</td><td>{{ hold.actor }}<small>{{ hold.note }}</small></td>
              <td>
                <small v-for="snap in hold.captures" :key="snap.source" :title="snap.sha256">
                  #{{ snap.event_id }} {{ snap.source === 'request_trace' ? '请求轨迹' : '审计镜像' }} {{ snap.row_count }} 行 · {{ formatTime(snap.occurred_at) }}
                </small>
                <span v-if="!hold.captures.length">尚未固化</span>
                <ActionDialog v-if="can('governance:manage')" label="固化保全快照" field="固化依据与工单号"
                  :description="'按保全 #' + hold.id + ' 复制当前仍可读取的请求轨迹与直接关联的审计元数据。仅保存到受限库，不展示原文。'"
                  :action="(note: string) => capture(hold.id, note)" @open="revision = review?.revision ?? ''" />
              </td>
              <td>已冻结
                <ActionDialog v-if="can('governance:manage') && hold.actor !== subject" label="解除保全" field="解除依据与工单号"
                  color="warning" :description="'解除 #' + hold.id + ' · ' + hold.principal_id + ' 的保全，后续例行任务将按期限处理到期数据。'"
                  :action="(note: string) => release(hold.id, note)" @open="revision = review?.revision ?? ''" />
              </td>
            </tr></tbody>
          </table>
        </div>
        <p v-else class="muted">当前没有生效的保全范围。</p>
        <h2 class="font-semibold">审计与留存任务</h2>
        <div class="table-wrap">
          <table>
            <thead><tr><th>任务</th><th>最近状态</th><th>完成时间</th></tr></thead>
            <tbody><tr v-for="task in review.tasks" :key="task.label">
              <td>{{ task.label }}<small v-if="task.run_id">#{{ task.run_id }}</small></td><td :class="{ warning: task.state !== 'ok' }">{{ states[task.state] ?? task.state }}</td>
              <td>{{ formatTime(task.finished_at) }}</td>
            </tr></tbody>
          </table>
        </div>
      </template>
    </template>
  </section>
</template>

<style scoped>
.fee{display:grid;gap:8px;font-size:13px;border:1px solid hsl(var(--border));padding:12px;border-radius:8px}
.fee input,.fee select{border:1px solid hsl(var(--input));padding:6px;background:white;border-radius:6px}
.evidence-detail { white-space: normal; min-width: 200px; max-width: 50vw; overflow-wrap: anywhere; }
.invoice-scroll { max-height: 36vh; overflow: auto; padding: 4px; }
.invoice-scroll fieldset { min-width: 0; padding-bottom: 8px; }
.invoice-scroll legend { font-weight: 600; overflow-wrap: anywhere; }
.line-fields { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin: 6px 0; }
.line-fields label { min-width: 0; font-size: 13px; }
.governance { font-variant-numeric: tabular-nums; font-size: 14px; line-height: 1.6; overflow-wrap: anywhere; }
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
