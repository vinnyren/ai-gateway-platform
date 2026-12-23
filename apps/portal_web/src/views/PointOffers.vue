<script setup lang="ts">
import PointChainFields,{fallbacks} from './PointChainFields.vue'
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../api/client'
import { formatMicros, formatTime } from '../format'
import ActionDialog from '../staff/ActionDialog.vue'
import { useLatestPriceBook } from '../staff/perms'

type Offer = Schemas['OfferOut']
type Order = Schemas['Subscribe']
const props = defineProps<{orgId?:string;publish?:boolean;retire?:boolean}>()
const emit = defineEmits<{changed:[]}>()
const shelf = useQuery({
  queryKey:['point-offers',computed(()=>props.orgId ?? 'staff')],
  queryFn:()=>unwrap(api.GET('/api/v1/point-offers',{params:{query:{org_id:props.orgId}}}))
})
const {content} = useLatestPriceBook(() => Boolean(props.publish))
const visible = computed(() => (shelf.data.value?.offers ?? []).filter(o => !props.orgId || !o.retired ||
  shelf.data.value?.subscriptions.some(s => s.offer===o.id && (s.current || Date.parse(s.starts)>Date.now()))))
const compare=ref('')
const dueOnly=ref(false)
const metric=(id:string)=>shelf.data.value?.metrics?.find(m=>m.offer===id)
const compared=computed(()=>visible.value.filter(o=>
  (!dueOnly.value||!!metric(o.id)?.due)&&[o.name,o.model,...(o.models??[])].some(name=>name.toLowerCase().includes(compare.value.trim().toLowerCase()))))
const per=(o:Offer)=>{
  const count=o.unit==='points'?100:o.unit==='tokens'?1000000:1
  return formatMicros(Math.round(o.price_micros*count/o.quantity))+' / '+(o.unit==='tokens'?'百万 Token':o.unit==='points'?'点':'次')
}
const active = computed(() => shelf.data.value?.subscriptions.find(s => s.current))
const next = computed(() => shelf.data.value?.subscriptions.find(s => Date.parse(s.starts)>Date.now()))
const title = (id:string) => visible.value.find(o=>o.id===id)?.name
function display(unit:string,n:number) {
  return unit==='points' ? (n/100).toFixed(2)+' 点' : n.toLocaleString()+(unit==='requests'?' 次':' token')
}
function defaults(): Schemas['OfferIn'] {
  return {funded:!shelf.data.value?.simulation_allowed,addon_first:false,fallback:'points',concurrency:0,rpm:0,models:[],name:'',model:'*',unit:'requests',quantity:1000,price_micros:30000000,months:1,trial_days:7,trial_quantity:10}
}
const form = ref(defaults())
const price = ref(30)
watch(()=>form.value.model,model=>{form.value.models=model==='*'?[]:[model]})
const error = computed(() => {
  const f=form.value
  if (!f.name.trim() || !(price.value>0) || !(f.quantity>0)) return '请填写名称、售价和正式额度。'
  if (f.trial_quantity>f.quantity || Boolean(f.trial_quantity)!==Boolean(f.trial_days)) return '试用天数和额度应同时填写。试用额度不能超过正式额度。'
  return ''
})
async function publishOffer() {
  const unit = form.value.unit==='points'?100:1
  await unwrap(api.POST('/api/v1/point-offers',{body:{
    ...form.value,price_micros:Math.round(price.value*1e6),quantity:Math.round(form.value.quantity*unit),
    trial_quantity:Math.round(form.value.trial_quantity*unit)
  }}))
  await shelf.refetch()
}
async function retireOffer(o:Offer) {
  await unwrap(api.POST('/api/v1/point-offers/{offer_id}/retire',{params:{path:{offer_id:o.id}}}))
  await shelf.refetch()
}
const message = ref('')
async function subscribe(o:Offer, action:Order['action']) {
  const previous = action==='purchase' || action==='trial'?'':active.value?.key ?? ''
  const slot=JSON.stringify(['trial-offer',props.orgId,o.id,action,previous,shelf.data.value?.version])
  const key = sessionStorage.getItem(slot) ?? crypto.randomUUID()
  sessionStorage.setItem(slot,key)
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/point-subscriptions',{
    params:{path:{org_id:props.orgId!}},body:{use_balance:o.funded,request_id:key,version:shelf.data.value!.version!,offer:o.id,previous,action}
  }))
  sessionStorage.removeItem(slot)
  message.value = (action==='cancel'?'已退订「'+o.name+'」当前周期，':'已更新「'+o.name+'」的订阅，')+(o.funded?'请在点点账户查看余额流水':'仅记录模拟收付')
  await shelf.refetch()
  emit('changed')
}
</script>

<template>
  <section v-if="shelf.error.value || (shelf.data.value?.enabled && (!orgId || visible.length))" class="offers work-panel p-5" aria-label="点点套餐货架">
    <header>
      <h2>点点套餐</h2>
      <SButton variant="ghost" size="sm" @click="shelf.refetch()">刷新货架</SButton>
      <ActionDialog v-if="publish" label="上架点点套餐" :field="null" :ready="!error"
        description="余额套餐从组织实付余额扣款，模拟套餐仅供本地试用。每个组织对每款套餐有一次试用机会。上架后要调价，请发布新套餐并下架原套餐。"
        @open="form=defaults();price=30" :action="publishOffer">
        <div class="fields">
          <label v-if="shelf.data.value?.simulation_allowed">使用组织实付余额结算<input type="checkbox" v-model="form.funded" /></label>
          <p>{{ form.funded?'订阅和续费从组织实付余额扣款，退订按未使用额度退回原余额。':'模拟套餐仅在隔离环境展示，不扣组织余额。' }}</p>
          <label>套餐名称<input v-model.trim="form.name" maxlength="100" required /></label>
          <label>模型范围<select v-model="form.model"><option value="*">全部已定价模型</option>
            <option v-for="m in Object.keys(content?.models ?? {})" :key="m" :value="m">{{ m }}</option>
          </select></label>
          <details v-if="form.model!=='*'" class="extra-models">
            <summary>另选适用模型（共 {{form.models?.length}} 个）</summary>
            <label v-for="m in Object.keys(content?.models ?? {}).filter(m=>m!==form.model)" :key="m">
              <input v-model="form.models" type="checkbox" :value="m" />{{m}}
            </label>
          </details>
          <label>计量单位<select v-model="form.unit">
            <option value="requests">调用次数</option><option value="tokens">Token</option><option value="points">点点</option>
          </select></label>
          <label>订阅周期<select v-model="form.months">
            <option :value="1">月</option><option :value="3">季</option><option :value="12">年</option>
          </select></label>
          <label>售价（元）<input v-model.number="price" type="number" required min="0.01" step="0.01" /></label>
          <label>正式额度<input v-model.number="form.quantity" type="number" required :min="form.unit==='points'?0.01:1" :step="form.unit==='points'?0.01:1" /></label>
          <label>试用天数<input v-model.number="form.trial_days" type="number" min="0" max="30" required /></label>
          <label>试用额度<input v-model.number="form.trial_quantity" type="number" min="0" :step="form.unit==='points'?0.01:1" required /></label>
          <PointChainFields v-model="form" />
          <p>试用与正式额度使用相同单位。试用天数和额度都填 0 即不提供试用。套餐期满不滚存。</p>
          <span v-if="error" class="text-destructive">{{error}}</span>
        </div>
      </ActionDialog>
    </header>
    <p>余额套餐确认时从组织实付余额扣款，不使用赠款或授信。网关扣减需由财务在价目表的点点账户启用预扣。到期不滚存，续订或降级从下周期生效。</p>
    <SAlert v-if="shelf.error.value" color="destructive" :description="errorText(shelf.error.value)" />
    <p v-if="message" role="status">{{ message }}</p>
    <p v-if="next">下一周期已安排「{{ title(next.offer) }}」，{{ formatTime(next.starts) }} 生效。</p>
    <details class="compare">
      <summary>{{orgId?'对比套餐单价与额度':'套餐销售与续费跟踪'}}</summary>
      <div class="buttons">
        <label>套餐或模型<input type="search" v-model="compare" placeholder="按名称筛选"/></label>
        <label v-if="!orgId" class="due"><input type="checkbox" v-model="dueOnly"/>仅看七天内待续订</label>
      </div>
      <p>单价按正式额度全部用完时估算。{{orgId?'选择下方套餐可在确认前核对升级差价。':'生效和试用按当前订阅统计，七日待续不含已安排下一期的批次。其余为累计记录，结算净额扣除退订和升级抵扣。'}}</p>
      <div class="scroll" v-if="compared.length">
        <table>
          <thead><tr><th>套餐</th><th>正式额度</th><th>周期售价</th><th>折合单价</th><th>并发 / 每分钟</th>
            <template v-if="!orgId"><th>试用 / 生效</th><th>七日待续</th><th>已排期</th><th>续订 / 升级 / 退订</th><th>结算净额</th></template>
          </tr></thead>
          <tbody><tr v-for="o in compared" :key="o.id">
            <td>{{o.name}} · {{o.funded?'实付余额':'模拟'}} {{o.retired?'（已下架）':''}}</td><td>{{display(o.unit,o.quantity)}}</td>
            <td>{{formatMicros(o.price_micros)}} / {{o.months}} 个月</td><td>{{per(o)}}</td>
            <td>{{o.concurrency||'不限'}} / {{o.rpm||'不限'}}</td>
            <template v-if="!orgId">
              <td>{{metric(o.id)?.trials??0}} / {{metric(o.id)?.active??0}}</td>
              <td>{{metric(o.id)?.due??0}}</td><td>{{metric(o.id)?.queued??0}}</td>
              <td>{{metric(o.id)?.renewals??0}} / {{metric(o.id)?.upgrades??0}} / {{metric(o.id)?.cancellations??0}}</td>
              <td>{{formatMicros(metric(o.id)?.net_micros??0)}}</td>
            </template>
          </tr></tbody>
        </table>
      </div>
      <p v-else>暂无符合条件的套餐。</p>
    </details>
    <p v-if="active && shelf.data.value?.pending_change" class="warning">修改本期权益前请联系财务关闭点点预扣，等待网关同步并结清在途请求。下一期可正常续订或降级。</p>
    <div class="grid-offers">
      <article v-for="o in visible" :key="o.id" :aria-label="o.name">
        <p>{{ o.funded?'实付余额结算':'模拟收付' }}</p>
        <h3>{{ o.name }} <span v-if="o.retired"> · 已下架</span></h3>
        <b>{{ formatMicros(o.price_micros) }} / {{ o.months }} 个月</b>
        <p>{{ o.model==='*'?'全部已授权模型':(o.models?.join('、')||o.model) }} · {{ display(o.unit,o.quantity) }}</p>
        <p>并发 {{ o.concurrency || '不限' }} · 每分钟 {{ o.rpm || '不限' }}</p>
        <p>{{ o.addon_first?'加量包 → 套餐':'套餐 → 加量包' }} → {{fallbacks[o.fallback]}}。同时遵守组织限制。</p>
        <p v-if="o.trial_days">试用 {{ o.trial_days }} 天 · {{ display(o.unit,o.trial_quantity) }}</p>
        <template v-if="orgId && shelf.data.value?.version">
          <p v-if="o.authorized === false" class="warning">组织未获套餐所需的产品授权，暂不可订购或续订。</p>
          <div v-if="o.authorized !== false && !active && !o.retired && next?.offer!==o.id" class="buttons">
            <ActionDialog v-if="o.trial_days && !shelf.data.value.tried.includes(o.id)" label="开始试用" :field="null"
              :description="'立即开通 '+o.trial_days+' 天试用，到期不自动续费。'" :action="()=>subscribe(o,'trial')" />
            <ActionDialog :label="o.funded?'余额订阅':'模拟订阅'" :field="null" :description="(o.funded?'立即从组织实付余额扣除 ':'即日起在试运行账本登记 ')+formatMicros(o.price_micros)" :action="()=>subscribe(o,'purchase')" />
          </div>
          <p v-if="!active && next?.offer===o.id">下期已排期 · {{formatTime(next.starts)}} 生效。当前周期已结束，下期安排保留。</p>
          <template v-if="active?.offer===o.id">
            <p v-if="active.ledger_txn_id">资金流水 {{ active.ledger_txn_id }}</p>
            <progress :value="active.remaining" :max="active.quantity" aria-label="剩余额度"></progress>
            <p>{{ active.action==='trial'?'试用中':'生效中' }} · 剩余 {{ display(o.unit,active.remaining) }} · 至 {{ formatTime(active.expires) }}</p>
            <p v-if="!next && Date.parse(active.expires)-Date.now()<=604800000" class="warning">七天内到期。{{o.retired?'该套餐已下架，请查看其他套餐。':active.action==='trial'?'可转为正式订阅。':'可提前安排续订。'}}未确认不会自动扣款。</p>
            <div class="buttons">
              <ActionDialog v-if="o.authorized !== false && active.action==='trial' && !o.retired" label="转正式订阅" :field="null"
                :description="(o.funded?'结束试用，从实付余额扣除 ':'结束试用，按 ')+formatMicros(o.price_micros)+' 重新计算正式周期。'" :action="()=>subscribe(o,'upgrade')" />
              <ActionDialog v-if="o.authorized !== false && !next && !o.retired && active.action!=='trial'" label="续订一期" :field="null"
                :description="(o.funded?'立即从实付余额扣除 ':'按 ')+formatMicros(o.price_micros)+' 续订，当前周期到期后生效。'" :action="()=>subscribe(o,'renew')" />
              <ActionDialog v-if="active.remaining" :label="o.funded?'退订余额套餐':'退订试运行套餐'" color="destructive" :field="null"
                :description="'立即终止当前批次，按未用额度比例退回'+(o.funded?'实付余额 ':'模拟金额 ')+formatMicros(active.cancel_micros)+'。已安排的下一期保持不变。'"
                :action="()=>subscribe(o,'cancel')" />
            </div>
          </template>
          <template v-else-if="o.authorized !== false && active && active.funded===o.funded && !next && !o.retired">
            <p v-if="o.price_micros>active.price_micros">升级可抵 {{formatMicros(active.credit_micros)}}，预估补差 {{formatMicros(o.price_micros-active.credit_micros)}}。</p>
            <ActionDialog v-if="o.price_micros > active.price_micros" label="立即升级" :field="null"
              :description="(o.funded?'立即使用组织实付余额。':'')+'剩余周期与未用额度取较低值抵扣，预计补差 '+formatMicros(o.price_micros-active.credit_micros)+'，以确认时刻为准。'"
              :action="()=>subscribe(o,'upgrade')" />
            <ActionDialog v-if="o.price_micros < active.price_micros" label="下周期降级" :field="null"
              :description="(o.funded?'立即从实付余额扣除 ':'按 ')+formatMicros(o.price_micros)+' 预订下一期，当前批次仍可使用至到期。'" :action="()=>subscribe(o,'downgrade')" />
          </template>
        </template>
        <ActionDialog v-if="retire && !o.retired" label="下架点点套餐" :field="null" color="destructive"
          description="停止新增订阅，原批次在有效期内仍能使用、升级或退订。" :action="()=>retireOffer(o)" />
      </article>
    </div>
  </section>
</template>
<style scoped>
.offers {display:grid;grid-template-columns:minmax(0,1fr);min-width:0;gap:10px;font-size:13px;overflow-wrap:anywhere}
header,.buttons {display:flex;align-items:center;gap:8px;flex-wrap:wrap}
h2 {font-weight:600;font-size:16px;margin-right:auto}
h3 {font-weight:600}
.grid-offers,.fields {display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr))}
.fields {font-size:14px;grid-template-columns:repeat(auto-fit,minmax(min(100%,165px),1fr))}
.fields p,.fields span {grid-column:1/-1}
input,select {display:block;margin-top:4px;padding:7px;border:1px solid hsl(var(--input));background:hsl(var(--background));width:100%;border-radius:6px}
article {border:1px solid hsl(var(--border));border-radius:8px;padding:12px;display:grid;gap:8px;align-content:start}
p {color:hsl(var(--muted-foreground))}
progress {width:100%}
.extra-models {max-height:10rem;overflow:auto;overflow-wrap:anywhere}
.extra-models label {display:flex;align-items:center;gap:6px}
.extra-models input {width:auto}
.compare summary {cursor:pointer;font-weight:600;padding:5px 0}
.compare p {margin:8px 0}
.compare .due {display:flex;align-items:center;gap:6px}
.due input {width:auto;margin:0;accent-color:hsl(var(--primary))}
.scroll {overflow:auto;max-width:100%}
table {border-collapse:collapse;width:100%;text-align:left;white-space:nowrap;font-variant-numeric:tabular-nums}
td,th {border-bottom:1px solid hsl(var(--border));padding:10px 12px}
.warning {color:#a65310}
</style>
