<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { api, errorText, unwrap } from '../../api/client'
import { webConfig } from '../../auth'
import { formatMicros, formatTime, statusLabel } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'

const { can }=useStaff()
const cache=useQueryClient()
const cfg=useQuery({queryKey:['web-config'],queryFn:webConfig})
const enabled=computed(()=>cfg.data.value?.payment_channels?.includes('sandbox') && can('payment:read'))
const expanded=ref(false)
const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date())
const day=ref(today)
const feedback=ref('')
const journal=useQuery({
  queryKey:['sandbox-receipts',day], enabled:()=>!!enabled.value&&expanded.value&&!!day.value,
  queryFn:()=>unwrap(api.GET('/api/v1/payments/sandbox/reconciliation',{params:{query:{day:day.value}}}))
})
const data=computed(()=>journal.data.value)
const problems:Record<string,string>={
  bill_only:'未找到支付单',not_credited:'支付单尚未入账',amount_mismatch:'支付金额不符',
  order_only:'缺少渠道收款回执',ledger_mismatch:'清算分录不符',refund_order_only:'缺少退款回执',
  refund_bill_only:'未找到对应退款单',refund_payment_mismatch:'原支付单不匹配',
  refund_amount_mismatch:'退款金额不符',refund_not_completed:'退款未完成',
  refund_date_mismatch:'退款日期不符',refund_ledger_mismatch:'退款清算分录不符'
}
async function reload(){
  await Promise.all([journal.refetch(),cache.invalidateQueries({queryKey:['payment-orders']}),
    cache.invalidateQueries({queryKey:['refund-orders']})])
}
async function recover(trade:string,note:string){
  const r=await unwrap(api.POST('/api/v1/payments/sandbox/orders/{out_trade_no}/recover',{
    params:{path:{out_trade_no:trade}},body:{note}
  }))
  feedback.value='查单完成，补入 '+r.credited+' 笔，挂起 '+r.suspended+' 笔。'
  await reload()
}
async function refund(note:string){
  const r=await unwrap(api.POST('/api/v1/payments/sandbox/execute-refunds',{body:{note}}))
  feedback.value='本次沙箱原路退回 '+r.refunded+' 笔，处理中 '+r.pending+' 笔，失败 '+r.failed+' 笔。'
  await reload()
}
</script>

<template>
  <details v-if="enabled" class="ds-panel receipts" @toggle="expanded=($event.target as HTMLDetailsElement).open">
    <summary>沙箱查单与三方对账</summary>
    <p>只核对模拟渠道、门户订单和账本。客户在充值记录中模拟回调丢失后，后台会主动查单。财务也可在这里立即查询并补单，重复回调不重复入账。</p>
    <div class="controls">
      <label>回执日期<input type="date" v-model="day" required min="2000-01-01" :max="today"/></label>
      <SButton size="sm" variant="outline" :loading="journal.isFetching.value" :disabled="!day" @click="journal.refetch()">重新对账</SButton>
      <ActionDialog v-if="can('refund:complete')" label="执行已批准沙箱退款" :action="refund"
        description="处理所有账期已通过复核且已到执行时间的沙箱原路退款，最多 100 笔。不会发起真实退款。"/>
    </div>
    <p role="status" v-if="feedback">{{feedback}}</p>
    <SAlert v-if="journal.error.value" color="destructive" :description="errorText(journal.error.value)"/>
    <template v-if="data">
      <p>北京时间 {{data.day}} · 已核对 {{data.checked}} 笔回执 · 差异 {{data.differences.length}} 项。下方显示最近 200 笔回执。</p>
      <p class="warning" v-for="(d,i) in data.differences" :key="i">{{d.ref}} · {{problems[d.kind]??'待财务核对'}}</p>
      <p v-if="data.independent" role="status">本机独立收付服务 · {{ data.payments == null ? '服务不可用，请稍后重试' : '累计收款 '+data.payments+' 笔 · 退款 '+data.refunds+' 笔 · 测试票据 '+data.invoices+' 张' }}。仅测试账，不连接银行或税务系统。</p>
      <div v-if="data.receipts.length" class="records">
        <article v-for="r in data.receipts" :key="r.trade+r.refund" :aria-label="r.trade">
          <div>{{r.refund?'原路退款':r.delayed?'模拟回调丢失':'模拟收款'}} · {{formatTime(r.captured_at)}}<small>{{r.trade}}</small></div>
          <b>{{formatMicros(r.amount_micros)}}</b>
          <span>{{r.state==='refunded'?'已退款':statusLabel(r.state)}}</span>
          <ActionDialog v-if="(data.independent || r.delayed) && !r.refund && r.state==='created' && can('payment:configure')"
            label="查单并补账" :description="'仅处理这笔模拟收款 '+r.trade+'，按原始回执核对金额并入账。'"
            :action="(note:string)=>recover(r.trade,note)"/>
        </article>
      </div>
      <p v-else>当天暂无沙箱回执。</p>
    </template>
  </details>
</template>

<style scoped>
.receipts{min-width:0;padding:16px 20px;font-size:14px;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
summary{font-weight:600;cursor:pointer}
p,small{display:block;color:hsl(var(--muted-foreground));font-size:13px;line-height:1.6;margin:8px 0}
.warning{color:#a65310}
.controls,article{display:flex;align-items:center;flex-wrap:wrap;gap:10px 16px}
input{border-radius:6px;border:1px solid hsl(var(--border));padding:6px;margin-left:8px;max-width:100%}
.records{max-height:390px;overflow:auto}
article{padding:10px 0;border-top:1px solid hsl(var(--border))}
article div{flex:1 1 200px;min-width:0}
article small{margin:2px 0}
</style>
