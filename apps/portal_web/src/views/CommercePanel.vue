<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../api/client'
import { formatMicros, formatTime, parseYuan } from '../format'
import TicketImpact from './ops/TicketImpact.vue'
import ActionDialog from '../staff/ActionDialog.vue'

type Ticket = Schemas['SupportTicket']
type Invoice = Schemas['CustomerInvoice']
type InvoiceAction = Schemas['InvoiceAction']['action']
type TicketAction = Schemas['TicketAction']['action']
const props = defineProps<{
  orgId?:string
  bills?:Schemas['StatementOut'][]
  finance?:boolean
  compensate?:boolean
}>()
const board = useQuery({
  queryKey:['commerce',computed(() => props.orgId ?? 'staff')],
  queryFn:() => unwrap(api.GET('/api/v1/commerce',{params:{query:{org_id:props.orgId}}})),
  refetchInterval:60000
})
const data = computed(() => board.data.value)
const filter = ref('')
const issueTitle = ref('')
const invoiceNo = ref('')
const statement = ref('')
const ticketBill = ref('')
const subject = ref('')
const call = ref('')
const response = ref<Schemas['NewTicket']['severity']>('normal')
const owner = ref('')
const amount = ref('')
const requestId = ref('')
const invoiceStatuses:Record<string,string> = {requested:'待开票',issued:'已开票',rejected:'已驳回',reversing:'待红冲',reversed:'已红冲'}
const ticketStatuses:Record<string,string> = {open:'待分派',working:'处理中',resolved:'待客户确认',closed:'已结案'}
const priority:Record<string,string> = {critical:'紧急 · 1 小时',high:'高 · 4 小时',normal:'普通 · 24 小时'}
const actions:Record<string,string> = {open:'提交',reply:'回复',assign:'分派',compensate:'申请赔付',reopen:'重新打开',resolve:'提交解决方案',close:'确认结案'}
const statuses:Record<string,string> = {pending:'待复核',approved:'已批准',applied:'已入账',cancelled:'已撤回',rejected:'已驳回'}
const invoices = computed(() => (data.value?.invoices ?? []).filter(i =>
  [i.org_name,i.title,i.period,i.receipt,i.red_receipt].some(v=>v?.includes(filter.value.trim()))))
const tickets = computed(() => (data.value?.tickets ?? []).filter(t =>
  [t.org_name,t.subject,t.id,t.period,t.call_id].some(v=>v?.includes(filter.value.trim()))))
const candidates = computed(() => (props.bills ?? []).filter(b => b.amount_due_micros>0 &&
  !data.value?.invoices.some(i=>i.statement_id===b.id && !['rejected','reversed'].includes(i.status))))
function begin() {
  requestId.value = crypto.randomUUID()
  subject.value = issueTitle.value = call.value = ticketBill.value = ''
  statement.value = candidates.value[0]?.id ?? ''
  response.value = 'normal'
}
async function apply() {
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/invoices',{
    params:{path:{org_id:props.orgId!}},
    body:{statement_id:statement.value,title:issueTitle.value.trim(),request_id:requestId.value}
  }))
  await board.refetch()
}
async function invoiceAction(item:Invoice,action:InvoiceAction,note:string) {
  const reference = ['issue','reverse'].includes(action) ? invoiceNo.value.trim() : ''
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/invoices/{invoice_id}',{
    params:{path:{org_id:item.org,invoice_id:item.id}},body:{action,reference,note}
  }))
  await board.refetch()
}
async function create(note:string) {
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/tickets',{
    params:{path:{org_id:props.orgId!}},
    body:{request_id:requestId.value,note,severity:response.value,subject:subject.value.trim(),
      call_id:call.value.trim()||null,statement_id:ticketBill.value||null}
  }))
  await board.refetch()
}
async function handle(t:Ticket,action:TicketAction,note:string) {
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/tickets/{ticket_id}',{
    params:{path:{org_id:t.org,ticket_id:t.id}},
    body:{action,note,assignee:action==='assign'?owner.value:null,
      micros:action==='compensate' ? parseYuan(amount.value) ?? 0 : 0}
  }))
  await board.refetch()
}
</script>

<template>
  <section class="commerce work-panel p-5" aria-label="客户发票与工单">
    <header>
      <h2>客户发票与工单</h2>
      <input v-model="filter" aria-label="筛选发票与工单" placeholder="客户、抬头、账期或工单" />
      <SButton size="sm" variant="outline" :loading="board.isFetching.value" @click="board.refetch()">刷新办理进度</SButton>
    </header>
    <SAlert v-if="board.isError.value" color="destructive" :description="errorText(board.error.value)" />
    <template v-if="data">
      <header>
        <h3>月结发票</h3>
        <ActionDialog v-if="orgId && bills?.length" label="申请发票" :field="null" :action="apply" @open="begin"
          description="每张账单仅可保留一份有效发票。整单开具，红冲完成后可重新申请。"
          :ready="Boolean(statement && issueTitle.trim())">
          <div class="form-fields">
            <label>开票账单<select v-model="statement">
              <option v-for="b in candidates" :key="b.id" :value="b.id">{{ b.period }} · {{ formatMicros(b.amount_due_micros) }}</option>
            </select></label>
            <p v-if="!candidates.length">没有待开票的正额账单。</p>
            <label>发票抬头<input v-model="issueTitle" maxlength="160" placeholder="与开票资料一致的完整名称" /></label>
          </div>
        </ActionDialog>
      </header>
      <p v-if="data?.local_receipts">本机演练可由独立服务自动生成票据回执，红冲会核对原票。测试票据无税务效力。</p>
      <p v-else>开票金额取月结账单应付额。财务线下办理后登记回执，红冲时关联原票全额冲销。平台不直接开具税务发票。</p>
      <p v-if="!invoices.length">暂无匹配的发票申请。</p>
      <article v-for="i in invoices" :key="i.id" :aria-label="i.title">
        <header>
          <b>{{ i.title }} · {{ i.period }}</b>
          <strong>{{ invoiceStatuses[i.status] }}</strong>
        </header>
        <p>{{ i.org_name }} · 账单 {{ formatMicros(i.micros) }} · 已开净额 {{ formatMicros(i.net_micros) }}</p>
        <p v-if="i.receipt">原票 {{ i.receipt }} <span v-if="i.red_receipt"> · 红票 {{ i.red_receipt }}</span></p>
        <p v-if="i.note">{{ i.note }}</p>
        <div class="buttons">
          <ActionDialog v-if="orgId && i.status==='issued'" label="申请红冲" :action="(n:string)=>invoiceAction(i,'reverse_request',n)" />
          <template v-if="finance && ['requested','reversing'].includes(i.status)">
            <ActionDialog :label="i.status==='requested'?'登记开票':'登记红冲'" field="办理说明（客户可见）"
              :description="i.title+' · '+i.period+' · '+formatMicros(i.status==='requested'?i.micros:-i.micros)+'。请核实原票与办理金额。'"
              :ready="Boolean(data?.local_receipts || invoiceNo.trim())" @open="invoiceNo=''" :action="(n:string)=>invoiceAction(i,i.status==='requested'?'issue':'reverse',n)">
              <label class="grid gap-1 text-sm">票据回执号{{data?.local_receipts ? "（留空由本机生成）" : ""}}<SInput v-model="invoiceNo" :maxlength="100" /></label>
            </ActionDialog>
            <ActionDialog label="驳回申请" color="destructive" field="驳回理由（客户可见）"
              :action="(n:string)=>invoiceAction(i,i.status==='requested'?'reject':'decline_reverse',n)" />
          </template>
        </div>
      </article>

      <header>
        <h3>支持工单</h3>
        <ActionDialog v-if="orgId" label="新建工单" field="问题描述" :action="create" @open="begin"
          :ready="Boolean(subject.trim())" description="请选择业务影响程度，响应时限自提交时起算。请勿粘贴密钥或完整请求正文。">
          <div class="form-fields">
            <label>工单主题<input v-model="subject" maxlength="120" placeholder="简述故障或账务问题" /></label>
            <label>首次响应时限<select v-model="response">
              <option value="critical">服务中断 · 1 小时</option>
              <option value="high">主要功能受影响 · 4 小时</option>
              <option value="normal">普通咨询 · 24 小时</option>
            </select></label>
            <label v-if="bills?.length">关联账单<select v-model="ticketBill">
              <option value="">不关联</option>
              <option v-for="b in bills" :key="b.id" :value="b.id">{{ b.period }} · {{ formatMicros(b.amount_due_micros) }}</option>
            </select></label>
            <p>如需核查故障，请填写失败调用号以便客服测算影响。</p>
            <label>关联调用号（选填）<input v-model="call" maxlength="200" placeholder="仅可关联本组织可查的调用" /></label>
          </div>
        </ActionDialog>
      </header>
      <p v-if="!tickets.length">暂无匹配的工单。</p>
      <article v-for="t in tickets" :key="t.id" :aria-label="t.subject">
        <header><b>{{ t.subject }}</b><strong>{{ ticketStatuses[t.status] }}</strong></header>
        <p>{{ t.org_name }} · {{ t.id }} <span v-if="t.period"> · {{ t.period }}</span><span v-if="t.call_id"> · 调用 {{ t.call_id }}</span></p>
        <p :class="{'text-destructive':t.overdue}">
          {{ priority[t.severity] }} · {{ t.assignee || '未分派' }} · 应在 {{ formatTime(t.due_at) }} 前首次回复
          <span v-if="t.responded_at"> · 首次回复 {{ formatTime(t.responded_at) }}</span>
          <b v-if="t.overdue"> · 响应超时</b>
        </p>
        <p v-if="t.compensation_status">{{ data.trial_enabled?'试运行赠额':'赔付赠额' }} {{ formatMicros(t.compensation_micros ?? 0) }} · {{ statuses[t.compensation_status] }}
          <span v-if="t.ledger_txn_id"> · 流水 {{ t.ledger_txn_id }}</span>
        </p>
        <p v-if="t.assessment">核定 {{t.assessment.window.minutes}} 分钟 × {{formatMicros(t.assessment.tariff.per_minute)}} + {{t.assessment.window.failures}} 次 × {{formatMicros(t.assessment.tariff.per_failure)}} · 封顶 {{formatMicros(t.assessment.tariff.ceiling)}}</p>
        <TicketImpact v-if="!orgId && t.call_id" :ticket="t" :compensate="compensate" :trial="data.trial_enabled" @done="board.refetch()" />
        <details>
          <summary>处理记录（{{ t.messages.length }}）</summary>
          <p v-for="(m,index) of t.messages" :key="index">
            <b>{{ m.from_staff?'客服':'客户' }} · {{ actions[m.action] }}</b> {{ formatTime(m.created_at) }}<br/>{{ m.note }}
          </p>
        </details>
        <div v-if="['open','working'].includes(t.status)" class="buttons">
          <ActionDialog v-if="data.can_handle" label="分派工单" field="处理说明（客户可见）"
            description="请选择已在门户登录且未停用的客服、财务或管理员。分派不会停止首次响应计时。"
            :ready="Boolean(owner)" @open="owner=data?.operators[0]?.id ?? ''" :action="(n:string)=>handle(t,'assign',n)">
            <label class="form-fields">处理人<select v-model="owner">
              <option v-for="u in data.operators" :key="u.id" :value="u.id">{{ u.label }}</option>
            </select></label>
          </ActionDialog>
          <ActionDialog v-if="orgId || (data.can_handle && t.assignee)" label="回复工单" field="回复内容" :action="(n:string)=>handle(t,'reply',n)" />
          <ActionDialog v-if="data.trial_enabled && compensate && t.assignee && !['pending','approved','applied'].includes(t.compensation_status ?? '')"
            label="申请试赔付" description="仅用于本地试运行。复核通过后计入本地赠送余额，不能退回现金。"
            field="赔付依据（客户可见）" @open="amount=''" :ready="Boolean(parseYuan(amount))" :action="(n:string)=>handle(t,'compensate',n)">
            <label class="grid gap-1 text-sm">赠送金额（元）<SInput v-model="amount" placeholder="精确到分" /></label>
          </ActionDialog>
          <ActionDialog v-if="data.can_handle && t.assignee" label="提交解决方案" field="解决方案"
            :disabled="t.compensation_status==='pending'" :action="(n:string)=>handle(t,'resolve',n)" />
        </div>
        <div v-if="orgId && t.status==='resolved'" class="buttons">
          <ActionDialog label="确认结案" field="确认说明" :action="(n:string)=>handle(t,'close',n)" />
          <ActionDialog label="重新打开" field="未解决的问题" :action="(n:string)=>handle(t,'reopen',n)" />
        </div>
      </article>
    </template>
  </section>
</template>

<style scoped>
.commerce {display:grid;gap:12px;font-size:13px;min-width:0;overflow-wrap:anywhere}
header,.buttons {display:flex;gap:8px;flex-wrap:wrap;align-items:center}
header h2,header h3,header b {margin-right:auto}
h2,h3 {font-size:16px;font-weight:600}
h3 {font-size:14px}
article {padding:12px;border:1px solid hsl(var(--border));border-radius:8px;display:grid;gap:6px}
article strong {color:hsl(var(--primary))}
p {color:hsl(var(--muted-foreground));line-height:1.6}
summary {cursor:pointer;font-weight:500}
details p {margin:6px 0}
input,select {width:100%;min-width:0;display:block;border:1px solid hsl(var(--input));background:hsl(var(--background));padding:7px 10px;border-radius:6px}
header input {width:min(220px,100%)}
.form-fields {display:grid;gap:10px;font-size:14px}
.form-fields label {display:grid;gap:4px}
</style>
