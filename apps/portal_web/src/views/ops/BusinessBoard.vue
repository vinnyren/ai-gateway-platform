<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { formatTime, formatMicros } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'

const props=defineProps<{period?:'previous'|'current'}>()
const {can}=useStaff()
const allowed=computed(()=>can('payment:read')&&can('ledger:read'))
const prior=ref(false)
const previous=computed(()=>props.period?props.period==='previous':prior.value)
const info=useQuery({
  queryKey:['partner-business',previous], enabled:allowed,
  queryFn:()=>unwrap(api.GET('/api/v1/partners/business',{params:{query:{previous:previous.value}}}))
})
const board=computed(()=>info.data.value)
const expense=computed(()=>board.value?.expenses[0])
const metrics=computed(()=>{
  const data=board.value
  if(!data)return []
  const gross=data.channels.reduce((n,r)=>n+r.revenue_micros,0)+data.unused_plan_micros
  const known=data.channels.reduce((n,r)=>n+r.known_cost,0)
  const partner=data.channels.reduce((n,r)=>n+r.share_micros,0)
  const pending=data.channels.some(r=>r.margin==null)
  const allocated=expense.value?.amount_micros??0
  return [
    {label:'按量与套餐收入',value:formatMicros(gross)},
    {label:'已知上游成本',value:formatMicros(known)},
    {label:'估算毛利',value:pending?'待核算':formatMicros(gross-known)},
    {label:'合作分成',value:formatMicros(partner)},
    {label:'运营费用',value:expense.value?formatMicros(allocated):'未登记'},
    {label:'扣除分成与费用后',value:pending||!expense.value?'待核算':formatMicros(gross-known-partner-allocated)}
  ]
})
const filter=ref('')
const warnings=ref(false)
const rows=computed(()=>(board.value?.channels??[]).filter(r=>
  (!warnings.value||r.discrepancies||r.invoiced_calls!==r.calls||r.margin==null||r.margin<0||(r.contribution_micros??0)<0) &&
  [r.model,r.channel,r.mode].some(n=>n.toLowerCase().includes(filter.value.trim().toLowerCase()))))
const amount=ref(0)
const basis=ref<Schemas['ExpenseInput']['basis']>('calls')
const draft=ref({period:'',revision:0})
function prepare(){
  amount.value=(expense.value?.amount_micros??0)/1000000
  basis.value=expense.value?.basis??'calls'
  draft.value={period:board.value!.period,revision:expense.value?.revision??0}
}
async function save(note:string) {
  await unwrap(api.POST('/api/v1/partners/operating-expense',{body:{
    ...draft.value, note,basis:basis.value,amount_micros:Math.round(amount.value*1000000)
  }}))
  await info.refetch()
}
const value=(n:number|null|undefined)=>n==null?'待核算':formatMicros(n)
const label={calls:'按调用次数',revenue:'按收入占比'}
</script>
<template>
  <section v-if="allowed" class="business" aria-label="经营与渠道损益">
    <header>
      <h2>渠道经营明细 · {{previous?'上月':'本月'}}</h2>
      <label v-if="!period">经营账期
        <select v-model="prior"><option :value="false">本月</option><option :value="true">上月</option></select>
      </label>
      <SButton size="sm" variant="outline" :loading="info.isFetching.value" @click="info.refetch()">刷新经营数据</SButton>
      <ActionDialog v-if="can('payment:configure') && board" label="登记运营成本" :title="'登记运营成本 · '+board.period"
        :ready="Number.isFinite(amount)&&amount>=0&&amount<=100000000" :action="save" @open="prepare"
        description="录入本账期已发生的运营费用总额，更新时整笔替换并保留版本。只用于经营分析，不写入钱包或客户账单。">
        <div class="expense">
          <label>本期运营费用（元）<input v-model.number="amount" type="number" min="0" step="0.000001" max="100000000" required /></label>
          <label>分摊依据<select v-model="basis"><option v-for="(text,k) in label" :key="k" :value="k">{{text}}</option></select></label>
          <p>若所选依据合计为零，费用将单列为待分摊。</p>
        </div>
      </ActionDialog>
    </header>
    <SAlert v-if="info.error.value" color="destructive" :description="errorText(info.error.value)"/>
    <p v-if="info.isLoading.value">正在归集收入与渠道成本…</p>
    <template v-if="board">
      <dl>
        <div v-for="metric in metrics" :key="metric.label"><dt>{{metric.label}}</dt><dd>{{metric.value}}</dd></div>
      </dl>
      <p>截至 {{formatTime(board.until)}} · 活跃 {{board.active}} 家 · 前月 {{board.previous}} 家 · 连续使用 {{board.retained}} 家 · 留存率 {{board.previous?(board.retained*100/board.previous).toFixed(1)+'%':'暂无基数'}}</p>
      <p>点点实付余额本期净收 {{ value(board.point_debit_micros - board.point_return_micros) }} · 扣款 {{ value(board.point_debit_micros) }} · 退回 {{ value(board.point_return_micros) }}。按入账时间统计，不含模拟收付，单列以避免和使用估值重复计入渠道收入。</p>
      <p>已实现收入型客户终身价值（LTV）{{board.lifetime.customers ? value(board.lifetime.average_micros) : '暂无数据'}}
        <span v-if="board.lifetime.customers"> · 自 {{formatTime(board.lifetime.first_at)}} 起，账本累计服务收入 {{value(board.lifetime.total_micros)}}，产生收入的客户 {{board.lifetime.customers}} 家。</span>
      </p>
      <details>
        <summary>查看分摊依据与成本版本</summary>
        <p>按量收入取调用结算额。套餐按本期实际覆盖时长摊销，再按成功扣减的请求数分给渠道。已摊销但未产生调用的收入 {{value(board.unused_plan_micros)}} 单列。点点按请求时快照折元展示，试运行价值不计入现金收入。</p>
        <p>组合成本含产出阶段及汇总模型。缺少售价或成本时暂停毛利估算。利润按调用发生时间统计，未包含税费。客户终身价值按截至账期末的账本消费与购买套餐累计收入除以贡献收入的客户数计算。</p>
        <p>当前待分摊运营费用 {{value(board.unallocated_micros)}}。下列记录保留最近 10 次登记。</p>
        <p v-for="e in board.expenses" :key="e.revision">第 {{e.revision}} 版 · {{formatTime(e.at)}} · {{formatMicros(e.amount_micros)}} · {{label[e.basis]}} · {{e.note}}</p>
        <p v-if="!expense">暂无运营成本版本。由财务登记后可查看分摊后损益。</p>
      </details>
      <details :open="!!period">
        <summary>渠道损益 · {{board.channels.length}} 组</summary>
        <header>
          <input v-model="filter" type="search" aria-label="筛选经营明细" placeholder="渠道、模型或扣费方式" />
          <label><input type="checkbox" v-model="warnings"/>只看亏损或计费缺口</label>
        </header>
        <p>采购凭证采用日对账的最新更正版本，按调用发生月归集。凭证齐全、金额一致且已登记费用后，核实损益等于收入扣除采购、合作分成和运营分摊。跨月迟到的凭证请按结算键核对。</p>
        <div v-if="rows.length" class="scroll">
          <table>
            <thead><tr><th>渠道 / 模型</th><th>扣费方式</th><th>次数</th><th>按量收入</th><th>套餐摊销</th><th>点点参考价值</th><th>已知成本</th><th>采购凭证 / 调用</th><th>采购实额</th><th>核实损益</th><th>缺价 / 缺成本</th><th>估算毛利</th><th>合作分成</th><th>运营分摊</th><th>分摊后损益</th></tr></thead>
            <tbody><tr v-for="(r,i) in rows" :key="i">
              <td>{{r.channel}} / {{r.model}}</td><td>{{r.mode}}</td><td>{{r.calls}}</td>
              <td>{{value(r.billed)}}</td><td>{{value(r.amortized_micros)}}</td><td>{{value(r.nominal_points_micros)}}</td>
              <td>{{value(r.known_cost)}}</td>
              <td>{{r.invoiced_calls}} / {{r.calls}}<span v-if="r.discrepancies" class="loss"> · {{r.discrepancies}} 笔差异</span></td>
              <td>{{r.invoiced_calls?value(r.invoiced_micros??0):'待登记'}}</td>
              <td :class="{loss:(r.verified_margin??0)<0}">{{r.verified_margin==null?'待核实':value(r.verified_margin)}}</td><td>{{r.unpriced}} / {{r.missing}}</td>
              <td :class="{loss:(r.margin??0)<0}">{{value(r.margin)}}</td>
              <td>{{value(r.share_micros)}}</td><td>{{expense?value(r.allocated_micros):'未登记'}}</td>
              <td :class="{loss:expense&&(r.contribution_micros??0)<0}">{{expense?value(r.contribution_micros):'待登记'}}</td>
            </tr></tbody>
          </table>
        </div>
        <p v-else>{{board.channels.length?'没有符合筛选条件的记录。':'账期内没有客户调用。'}}</p>
      </details>
    </template>
  </section>
</template>
<style scoped>
.business{min-width:0;font-size:13px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
h2{font-weight:600;font-size:16px;margin-right:auto}
header{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
dl{display:grid;gap:14px;grid-template-columns:repeat(3,minmax(0,1fr));margin:16px 0}
dt,p,.expense p{color:hsl(var(--muted-foreground));line-height:1.65}
dd{font-size:clamp(15px,1.3vw,20px);font-weight:600}
details{border-top:1px solid hsl(var(--border));margin-top:10px}
summary{font-weight:600;cursor:pointer;padding:10px 0}
.expense,.expense label{display:grid;gap:9px}
select,input:not([type=checkbox]){border:1px solid hsl(var(--border));border-radius:6px;padding:6px 9px;background:hsl(var(--background));max-width:100%}
input[type=checkbox]{margin-right:6px;accent-color:hsl(var(--primary))}
.scroll{max-width:100%;overflow:auto}
table{white-space:nowrap;width:100%;text-align:right;font-size:13px}
th,td{padding:10px;border-bottom:1px solid hsl(var(--border))}
th:first-child,td:first-child{text-align:left}
.loss{color:hsl(var(--destructive))}
@media(max-width:600px){dl{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>
