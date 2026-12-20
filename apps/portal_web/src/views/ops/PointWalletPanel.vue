<script setup lang="ts">
import ActionDialog from '../../staff/ActionDialog.vue'
import PointChainFields,{ fallbacks } from '../PointChainFields.vue'
import PointRefill from '../customer/PointRefill.vue'
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'

type Command = Schemas['PointCommand']
type Batch = Schemas['Batch']
const props = defineProps<{ canRefill?:boolean; orgId?: string; models?: string[]; writable?: boolean }>()
const chosen = ref('')
const org = computed(() => props.orgId || chosen.value)
const orgs = useQuery({
  queryKey: ['customer-orgs'],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs')),
  enabled: computed(() => !props.orgId)
})
const state = ref<Schemas['PointWallet']>()
const check = ref<Schemas['PointCheck']>()
const pending = ref(false)
function getPolicy(): Schemas['PointPolicyChange'] {
  const current=state.value?.policy
  return {revision:current?.revision??0,enabled:current?.enabled??false,reason:'',
    concurrency:current?.concurrency??0,rpm:current?.rpm??0,addon_first:current?.addon_first??false,
    fallback:current?.fallback??'points'}
}
const policy=ref(getPolicy())
async function changePolicy(reason:string) {
  pending.value=true
  try {
    state.value=await unwrap(api.PUT('/api/v1/customer-orgs/{org_id}/point-wallet/policy',
      {params:params(),body:{...policy.value,reason}}))
    confirm.value=false
    message.value=''
  } finally {pending.value=false}
}
const error = ref('')
const message = ref('')
const confirm = ref(false)
const form = ref<Command>({
  kind: 'paid', units: 0, unit: 'points', request_id: '', version: 0, batch: '', name: '',
  model: '*', channel: '', price_micros: 0, days: 30, months: 1, succeeded: true
})
const input = ref(1000)
const output = ref(500)
const amount = ref(10)
const price = ref(20)
const options: Record<Command['kind'], string> = {
  paid: '付费入账', gift: '赠送点点', plan: '订阅套餐', addon: '加量包',
  trial: '按量扣减', refund: '退还付费点点', upgrade: '升级套餐', renew: '续订套餐',
  downgrade: '下周期降级', cancel: '退订套餐'
}
const sources: Record<string, string> = { plan: '套餐', addon: '加量包', gift: '赠送', paid: '付费' }
const titles: Record<string, string> = { ...options, expiry: '到期作废', usage: '调用结算' }
const plan = computed(() => ['plan', 'addon', 'renew', 'upgrade', 'downgrade'].includes(form.value.kind))
const targeted = computed(() => ['renew', 'upgrade', 'downgrade', 'refund', 'cancel'].includes(form.value.kind))
const unit = computed(() => plan.value ? form.value.unit : 'points')
const selected = computed(() => state.value?.batches.find(b => b.id === form.value.batch))
function active(b: Batch) {
  return Date.parse(b.starts) <= Date.now() && (!b.expires || Date.parse(b.expires) > Date.now())
}
const targets = computed(() => state.value?.batches.filter(b =>
  active(b) && !b.id.startsWith('wallet-') && b.source === (form.value.kind === 'refund' ? 'paid' : 'plan') &&
  (b.remaining || ['renew', 'downgrade'].includes(form.value.kind))))
const amountUnits = computed(() => Math.round(amount.value * (unit.value === 'points' ? 100 : 1)))
const ready = computed(() => state.value && !state.value.frozen && !pending.value &&
  (!targeted.value || targets.value?.some(b => b.id===form.value.batch)) &&
  (form.value.kind === 'trial' ? form.value.model !== '*' : form.value.kind === 'cancel' || amountUnits.value > 0) &&
  (form.value.kind !== 'refund' || amountUnits.value <= (selected.value?.remaining ?? 0)))
const available = computed(() => state.value?.batches.filter(active) ?? [])
const totals = computed(() => Object.entries(sources).map(([source, label]) => {
  const batches = available.value.filter(b => b.source === source && b.remaining)
  const sum = (unit: string) => batches.filter(b => b.unit === unit).reduce((n,b) => n + b.remaining, 0)
  return { label, value: ['points','requests','tokens'].filter(u => sum(u)).map(u => display(sum(u), u)).join(' · ') || '0',
    micros: batches.reduce((n,b) => n + Math.round(b.unit === 'points' ? b.remaining*10000/b.rate : b.price_micros*b.remaining/b.quantity), 0) }
}))
const credit = computed(() => {
  const b = selected.value
  if (!b) return 0
  if (form.value.kind === 'refund') return Math.round(b.remaining * 10000/b.rate) - Math.round((b.remaining - amountUnits.value) * 10000/b.rate)
  const unused = Math.floor(b.price_micros*b.remaining/b.quantity)
  if (form.value.kind === 'upgrade' && b.expires) {
    const end = Date.parse(b.expires)
    return Math.min(unused, Math.floor(b.price_micros * (end-Date.now()) / (end-Date.parse(b.starts))))
  }
  return unused
})
function display(units: number, kind = 'points') {
  return kind === 'points' ? (units/100).toFixed(2) + ' 点' : units.toLocaleString() + (kind === 'requests' ? ' 次' : ' token')
}
function batchById(id: string) {
  return state.value?.batches.find(b => b.id === id)
}
function params() { return { path: { org_id: org.value } } }
let revision = 0
async function load() {
  const id = ++revision
  message.value = error.value = ''
  check.value = undefined
  confirm.value = false
  pending.value = true
  try {
    const result = await unwrap(api.GET('/api/v1/customer-orgs/{org_id}/point-wallet', { params: params() }))
    if (id === revision) state.value = result
  } catch (e) {
    if (id === revision) error.value = errorText(e)
  } finally {
    if (id === revision) pending.value = false
  }
}
watch(org, value => {
  state.value = undefined
  form.value.batch = ''
  revision++
  if (value) void load()
}, { immediate: true })
watch(() => form.value.kind, kind => {
  form.value.batch = ''
  form.value.model = kind === 'trial' ? props.models?.[0] ?? '*' : '*'
  form.value.unit = 'points'
  amount.value = 10
})
watch(() => form.value.batch, () => {
  const b = selected.value
  if (!b) return
  if (form.value.kind === 'refund') amount.value = b.remaining/100
  if (form.value.kind === 'renew') {
    form.value.unit = b.unit as Command['unit']
    amount.value = b.quantity/(b.unit === 'points' ? 100 : 1)
    form.value.model = b.models[0]
    price.value = b.price_micros/1e6
  }
})
watch([form, amount, price, input, output], () => { confirm.value = false }, { deep: true })
async function submit() {
  if (!ready.value || !state.value?.current_version) return
  if (!confirm.value) { confirm.value = true; return }
  const command: Command = {
    ...form.value, unit: unit.value, units: amountUnits.value, version: state.value.current_version,
    price_micros: plan.value ? Math.round(price.value*1e6) : 0,
    usage: form.value.kind === 'trial' ? { input_tokens: input.value, output_tokens: output.value, cache_read_tokens: 0, cache_write_tokens: 0, reasoning_tokens: 0 } : null
  }
  const slot = JSON.stringify(['gw.points', org.value, command])
  command.request_id = sessionStorage.getItem(slot) ?? crypto.randomUUID()
  sessionStorage.setItem(slot, command.request_id)
  pending.value = true
  message.value = error.value = ''
  check.value = undefined
  try {
    state.value = await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/point-wallet/orders', { params: params(), body: command }))
    sessionStorage.removeItem(slot)
    form.value.batch = ''
    confirm.value = false
    message.value = options[command.kind] + '已记入试运行流水'
  } catch (e) { error.value = errorText(e) }
  finally { pending.value = false }
}
async function reconcile() {
  pending.value = true
  message.value = error.value = ''
  check.value = undefined
  try {
    const report = await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/point-wallet/reconcile', { params: params(), body: undefined }))
    await load()
    check.value = report
  } catch (e) { error.value = errorText(e) }
  finally { pending.value = false }
}
</script>
<template>
  <PointRefill v-if="canRefill&&orgId&&state?.rate&&state.current_version" :rate="state.rate" :sandbox="state.trial_enabled" :org-id="orgId" :version="state.current_version" @changed="load()" />
  <section v-if="!orgId || state?.transactions.length || state?.policy || error" aria-label="点点账户" class="wallet work-panel p-5">
    <div class="flex items-center flex-wrap gap-2">
      <h2 class="font-semibold text-base mr-auto">点点账户{{ state?.trial_enabled ? " · 本地试运行" : "" }}</h2>
      <select v-if="!orgId" v-model="chosen" :disabled="pending" aria-label="点点客户组织">
        <option value="" disabled>选择客户组织</option>
        <option v-for="o in orgs.data.value" :key="o.id" :value="o.id">{{ o.name }} · {{ o.id.slice(0,8) }}</option>
      </select>
      <SButton v-if="org" size="sm" variant="outline" :disabled="pending" @click="load">刷新点账</SButton>
      <SButton v-if="state && writable" size="sm" variant="outline" :disabled="pending" @click="reconcile">三账核对</SButton>
    </div>
    <p class="text-muted-foreground">先选客户组织，再核对批次和网关预扣状态。试运行订单只记录模拟收付。</p>
    <SAlert v-if="error || orgs.error.value" color="destructive" :description="error || errorText(orgs.error.value)" />
    <SAlert v-if="state?.frozen" color="destructive" description="对账存在差异，点点账户已冻结。" />
    <div v-if="check" role="status" class="notice">
      交易 {{ check.transactions }} 笔，含结算调用 {{ check.measured }} 笔 · 净入账 {{ formatMicros(check.funds_micros) }} · 尾差 {{ check.residue }} 点
      <strong>{{ check.discrepancies.length ? '差异流水 ' + check.discrepancies.join('、') : '三账一致' }}</strong>
    </div>
    <template v-if="state">
      <div class="line">
        <b>网关点点预扣 · {{state.policy?.enabled?'启用':'关闭'}}</b>
        <template v-if="state.policy">
          <span>策略 v{{state.policy.revision}} · {{state.policy.synced===state.policy.revision?'已同步':'待同步'}}</span>
          <span v-if="state.policy.observed_at">采样于 {{formatTime(state.policy.observed_at)}} · 在途 {{state.policy.held}} 笔</span>
          <span v-if="state.policy.enabled">{{state.policy.addon_first?'加量包 → 套餐':'套餐 → 加量包'}} → {{fallbacks[state.policy.fallback]}}</span>
          <span v-if="state.policy.enabled">并发 {{state.policy.concurrency||'不限'}} · 每分钟 {{state.policy.rpm||'不限'}}</span>
        </template>
        <ActionDialog v-if="writable" label="设置网关预扣" :disabled="pending" :action="changePolicy"
          @open="policy=getPolicy()" :description="'调整 '+(orgs.data.value?.find(o=>o.id===org)?.name||org)+' 的调用扣费方式。保存后请刷新点账确认同步状态。'">
          <label class="switch"><input v-model="policy.enabled" type="checkbox" />启用点点预扣</label>
          <PointChainFields v-if="policy.enabled" v-model="policy" />
          <p v-else>关闭后，新请求使用普通套餐与现金账户。已预扣的请求继续按原批次结算。</p>
          <p v-if="policy.enabled">普通套餐优先。其余调用先校验令牌、组织、成员与标签预算，再按以下规则分配额度。额度不足且未允许转现金时，网关拒绝本次请求。</p>
          <p v-if="state.trial_enabled">模拟批次只供演练，实付余额批次可查资金流水。</p>
        </ActionDialog>
      </div>
      <p v-if="state.policy && (state.policy.enabled || state.policy.synced!==state.policy.revision || state.policy.held)" class="text-muted-foreground">退款、升级、退订及手工按量扣减前，请先关闭预扣，待同步且在途为零后再操作。下方余额为已入账数，展开批次可查看在途预扣。</p>
      <div class="balances">
        <div v-for="item in totals" :key="item.label">
          <span>{{ item.label }}</span><b>{{ item.value }}</b><span>≈ {{ formatMicros(item.micros) }}</span>
        </div>
      </div>
      <form v-if="state.trial_enabled && writable && state.current_version" @submit.prevent="submit">
        <fieldset class="fields" :disabled="pending || state.frozen">
          <label>点账操作<select v-model="form.kind"><option v-for="(title,kind) in options" :key="kind" :value="kind">{{ title }}</option></select></label>
          <label v-if="targeted">原批次<select v-model="form.batch" required>
            <option value="" disabled>请选择批次</option>
            <option v-for="b in targets" :key="b.id" :value="b.id">{{ b.id.slice(-8) }} · {{ display(b.remaining,b.unit) }} · 汇率 v{{ b.rate_id }}</option>
          </select></label>
          <template v-if="plan">
            <label>额度单位<select v-model="form.unit"><option value="points">点点</option><option value="requests">次数</option><option value="tokens">Token</option></select></label>
            <label>订阅周期<select v-model="form.months"><option :value="1">月</option><option :value="3">季</option><option :value="12">年</option></select></label>
            <label>价格（元）<input v-model.number="price" type="number" min="0" step="0.01" required /></label>
          </template>
          <label v-if="form.kind === 'trial' || plan">适用模型<select v-model="form.model">
            <option v-if="plan" value="*">全部模型</option>
            <option v-for="m in models" :key="m" :value="m">{{ m }}</option>
          </select></label>
          <template v-if="form.kind === 'trial'">
            <label>未缓存输入量<input v-model.number="input" type="number" min="0" required /></label>
            <label>可见输出量<input v-model.number="output" type="number" min="0" required /></label>
          </template>
          <label v-else-if="form.kind !== 'cancel'">{{ unit === 'points' ? '点点数量' : '额度数量' }}
            <input v-model.number="amount" type="number" :min="unit === 'points' ? 0.01 : 1" :step="unit === 'points' ? 0.01 : 1" required />
          </label>
          <label v-if="form.kind === 'gift'">赠送有效期（天）<input v-model.number="form.days" type="number" min="1" max="3650" required /></label>
          <SButton type="submit" size="sm" :disabled="!ready">{{ confirm ? '确认记账' : '核对操作' }}</SButton>
        </fieldset>
        <p v-if="form.kind === 'trial'">手工按量扣减仅支持独立模型。组合模型需要实际阶段记录，请在模型上架页试算分摊。</p>
        <p v-if="selected && form.kind === 'upgrade'">剩余周期与未用额度取较低值抵扣，预计补差 {{ formatMicros(Math.round(price*1e6)-credit) }}，以记账时间为准。</p>
        <p v-if="selected && ['refund','cancel'].includes(form.kind)">预计退还 {{ formatMicros(credit) }}，确认后立即扣除相应额度。</p>
        <p v-if="confirm" class="notice">请确认{{ options[form.kind] }}，按价目 v{{ state.current_version }} 记入本地试运行账本。</p>
        <p v-if="message" role="status" class="notice">{{ message }}</p>
      </form>
      <details v-if="state.batches.length">
        <summary>批次与有效期（{{ state.batches.length }}）</summary>
        <div v-for="b in state.batches" :key="b.id" class="line">
          <b>{{ sources[b.source] }} · {{ b.id.slice(-8) }}</b>
          <span>{{ display(b.remaining,b.unit) }} / {{ display(b.quantity,b.unit) }}</span>
          <span v-if="state.policy?.reserved[b.id]">预扣 {{display(state.policy.reserved[b.id],b.unit)}}</span>
          <span>汇率 v{{ b.rate_id }} · {{ b.rate }} 点/元</span>
          <span>{{ formatTime(b.starts) }} 至 {{ b.expires ? formatTime(b.expires) : '永久' }}</span>
          <span>{{ b.models.join('、') }} · {{ active(b) ? (b.remaining ? '生效中' : '已用尽') : Date.parse(b.starts) > Date.now() ? '待生效' : '已到期' }}</span>
        </div>
      </details>
      <details v-if="state.transactions.length">
        <summary>逐笔分账与月度尾差（最近 {{ state.transactions.length }} 笔）</summary>
        <p v-for="(value,month) in state.monthly_residue" :key="month">{{ month }} 尾差 {{ value }} 点</p>
        <div v-for="t in state.transactions" :key="t.key" class="line">
          <b>{{ titles[t.kind] }} · {{ formatTime(t.at) }}</b>
          <span>价目 v{{ t.version }} · 汇率 v{{ t.rate_id }}</span>
          <span v-if="t.ledger_txn_id">资金流水 {{ t.ledger_txn_id }}</span>
          <span v-if="t.micros !== null">{{ formatMicros(t.micros) }}</span>
          <span v-if="t.quote">{{ formatMicros(t.quote.sale_micros) }} × {{ t.rate }} × {{ t.quote.factors_ppm.map(n => n/1e6).join(' × ') }} ≈ {{ t.quote.charged }} 点，尾差 {{ t.quote.residue }} 点</span>
          <span v-for="e in t.entries" :key="e.batch">{{ sources[batchById(e.batch)?.source ?? ''] }} {{ e.batch.slice(-8) }} {{ display(e.units,batchById(e.batch)?.unit) }}</span>
        </div>
      </details>
      <p v-else class="text-muted-foreground">尚无点点流水。</p>
    </template>
  </section>
</template>
<style scoped>
.wallet { display:grid;grid-template-columns:minmax(0,1fr);gap:14px;font-size:13px;min-width:0;overflow-wrap:anywhere }
.balances,.fields {display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(145px,100%),1fr));align-items:end;min-width:0}
.balances {padding:14px;border-block:1px solid var(--line,hsl(var(--border)))}
.balances b {display:block;font-size:18px;margin:4px 0}
.balances span,.line span {color:hsl(var(--muted-foreground))}
select,input {display:block;min-width:0;max-width:100%;padding:6px;border-radius:6px;border:1px solid hsl(var(--input));background:hsl(var(--background))}
label, .wallet > * {min-width:0;max-width:100%}
label select,label input {width:100%;margin-top:4px}
.switch {display:flex;gap:8px;align-items:center}
.switch input {width:auto;margin:0}
summary {cursor:pointer;font-weight:500}
.line {display:flex;gap:6px 14px;flex-wrap:wrap;padding:10px 0;border-bottom:1px solid hsl(var(--border))}
.notice {padding:8px 12px;background:hsl(var(--muted));border-radius:6px;margin-top:8px}
.notice strong {margin-left:10px}
</style>
