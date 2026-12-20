<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import { parseAmount } from '../../staff/money'
import ActionDialog from '../../staff/ActionDialog.vue'
import '../AlertControls.css'

const props=defineProps<{ticket:Schemas['SupportTicket']; compensate?:boolean; trial:boolean}>()
const emit=defineEmits<{done:[]}>()
const enabled=ref(false)
const params={path:{org_id:props.ticket.org,ticket_id:props.ticket.id}}
const query=useQuery({
  queryKey:['ticket-impact',props.ticket.org,props.ticket.id],enabled,
  queryFn:()=>unwrap(api.GET('/api/v1/customer-orgs/{org_id}/tickets/{ticket_id}/impact',{params}))
})
const impact=query.data
const sample=computed(()=>impact.value?.window)
const minute=ref('')
const failure=ref('')
const ceiling=ref('')
const tariff=computed(()=>{
  const per_minute=parseAmount(minute.value,{allowZero:true})
  const per_failure=parseAmount(failure.value,{allowZero:true})
  const cap=parseAmount(ceiling.value)
  if(per_minute==null || per_failure==null || !cap || Math.max(per_minute,per_failure,cap)>1e10) return
  return {per_minute,per_failure,ceiling:cap}
})
const amount=computed(()=>tariff.value&&sample.value?Math.min(tariff.value.ceiling,
  tariff.value.per_minute*sample.value.minutes+tariff.value.per_failure*sample.value.failures):0)
async function submit(note:string){
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/tickets/{ticket_id}',{
    params,body:{action:'compensate',note,tariff:tariff.value,micros:amount.value}
  }))
  emit('done')
  await query.refetch()
}
</script>

<template>
  <details class="alert-controls" @toggle="enabled=($event.target as HTMLDetailsElement).open">
    <summary>故障测算与验真仲裁</summary>
    <div v-if="enabled" class="content">
      <SAlert v-if="query.error.value" color="destructive" :description="errorText(query.error.value)" />
      <SSpinner v-if="query.isPending.value" />
      <template v-if="impact">
        <div class="bar">
          <strong>{{impact.model??'未关联调用'}}</strong>
          <SButton variant="outline" size="sm" @click="query.refetch()">重新核查调用</SButton>
        </div>
        <p v-if="impact.orders?.length">前后 24 小时有验真复核工单 {{impact.orders.map(id=>'#'+id).join('、')}}，请联系渠道管理员核对证据后再回复。时间相近不能证明故障原因。</p>
        <p class="help">取关联调用前后各 30 分钟内、本组织同模型和渠道的连续失败段。由首个失败计至首次成功，未恢复时计至末次失败，向上取整至少 1 分钟。请按双方约定核对适用性。</p>
        <template v-if="sample">
          <strong>计入 {{sample.minutes}} 分钟 · 失败 {{sample.failures}} 次 · 涉及 {{sample.keys}} 把密钥</strong>
          <small>开始 {{formatTime(sample.first_failure)}} · 末次失败 {{formatTime(sample.last_failure)}} · {{sample.recovered_at?'恢复 '+formatTime(sample.recovered_at):'窗口内未见恢复样本'}}</small>
        </template>
        <p v-if="impact.unavailable">{{impact.unavailable}}</p>
        <div v-else-if="sample && compensate && ticket.status==='working'">
          <ActionDialog label="测算故障赔付" field="赔付依据（客户可见）" :action="submit" :ready="amount>0"
            @open="minute=failure=ceiling=''" :description="(trial?'本地试运行。':'')+'按合同填写单价与封顶金额，最多两位小数。提交时服务器复算，由另一人审批，批准后记入赠送余额。'">
            <div class="alert-fields">
              <label>每分钟（元）<input v-model="minute" inputmode="decimal" placeholder="不用此项填 0" /></label>
              <label>每次失败（元）<input v-model="failure" inputmode="decimal" placeholder="不用此项填 0" /></label>
              <label>单次封顶（元）<input v-model="ceiling" inputmode="decimal" placeholder="最多 10000" /></label>
              <p class="wide">{{sample.minutes}} 分钟 × 分钟单价 + {{sample.failures}} 次 × 失败单价</p>
              <strong class="wide">封顶后建议赔付 {{amount?formatMicros(amount):'请完整填写，合计须为正数'}}</strong>
            </div>
          </ActionDialog>
        </div>
        <p v-else-if="ticket.status==='open'">分派客服后可提交赔付测算。</p>
      </template>
    </div>
  </details>
</template>
