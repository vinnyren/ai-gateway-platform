<script setup lang="ts">
import {computed,ref} from 'vue'
import {useQuery} from '@tanstack/vue-query'
import {api,errorText,unwrap} from '../../api/client'
import ActionDialog from '../../staff/ActionDialog.vue'
import {formatMicros,formatTime} from '../../format'

const props=defineProps<{orgId:string;version:number;rate:number;sandbox:boolean}>()
const emit=defineEmits<{changed:[]}>()
const route='/api/v1/customer-orgs/{org_id}/point-wallet/refill'
const params=computed(()=>({path:{org_id:props.orgId}}))
const {data,error,isFetching,refetch}=useQuery({queryKey:['point-refill',props.orgId],queryFn:async()=>{
  const res=await api.GET(route,{params:params.value})
  if(res.error)throw res.error
  return res.data??null
}})
const enabled=ref(false)
const funded=ref(false)
const consent=ref(false)
const threshold=ref(10)
const amount=ref(100)
const daily=ref(200)
const revision=ref(0)
const valid=computed(()=>[threshold.value,amount.value,daily.value].every(v=>Number.isInteger(v)&&v>=1&&v<=1000000)
 && (!enabled.value || !funded.value || (consent.value && (amount.value*1e6)%props.rate===0)) && daily.value>=amount.value && amount.value<=100000)
function prepare(){
  const row=data.value
  funded.value=!props.sandbox || !!row?.funded
  consent.value=false
  enabled.value=row?.enabled??false
  revision.value=row?.revision??0
  threshold.value=(row?.threshold??1000)/100
  amount.value=(row?.amount??10000)/100
  daily.value=(row?.daily??20000)/100
}
async function save(){
  await unwrap(api.PUT(route,{params:params.value,body:{funded:funded.value,revision:revision.value,version:props.version,enabled:enabled.value,
    threshold:threshold.value*100,amount:amount.value*100,daily:daily.value*100}}))
  await refetch()
  emit('changed')
}
</script>
<template>
  <section class="ds-panel p-4 text-sm" aria-label="自动补点">
    <div class="flex flex-wrap gap-3 items-center">
      <strong>自动补点 · {{data?.funded || !sandbox ? "实付余额" : "本地试运行"}}</strong>
      <span>{{data?.enabled?'已启用':'未启用'}}</span>
      <ActionDialog label="设置自动补点" :disabled="isFetching||!!error" :field="null" :ready="valid" @open="prepare" :action="save"
        description="启用后立即核对余额。资金仅来自已授权的组织实付余额或本地模拟账户。">
        <div class="refill">
          <label>启用策略<input type="checkbox" v-model="enabled"/></label>
          <label v-if="sandbox">使用实付余额补点<input type="checkbox" v-model="funded"/></label>
          <label>余额低于（点）<input type="number" min="1" v-model.number="threshold"/></label>
          <label>单次补充（点）<input type="number" min="1" max="100000" v-model.number="amount"/></label>
          <label>每日上限（点）<input type="number" min="1" v-model.number="daily"/></label>
          <template v-if="funded && enabled">
            <p>按 {{rate}} 点/元，每次扣 {{formatMicros(Math.round(amount*1e6/rate))}}，每日最多 {{formatMicros(Math.floor(daily/amount)*Math.round(amount*1e6/rate))}}。余额不足将跳过。</p>
            <p v-if="(amount*1e6)%rate!==0" role="alert">按当前汇率无法精确到微元，请调整单次补充点数。</p>
            <label>同意按以上限额自动扣除组织实付余额<input type="checkbox" v-model="consent"/></label>
          </template>
          <p>请填正整数，每日上限至少覆盖一次补充。每天最多十次，修改策略不清零。余额含有效赠点，套餐和加量包单独核算。</p>
        </div>
      </ActionDialog>
    </div>
    <p v-if="error" role="alert">{{errorText(error)}}</p>
    <p v-if="data?.enabled">低于 {{data.threshold/100}} 点时补 {{data.amount/100}} 点，每日不超过 {{data.daily/100}} 点。价目 v{{data.version}}。</p>
    <p v-if="data?.outcome">{{data.outcome}} · {{formatTime(data.checked_at)}}</p>
    <p class="text-muted-foreground">保存时与后台对账时各检查一次。价目改变或对账差异会暂停补充。未执行时按原因每天提醒一次。扣款后可在逐笔分账查看资金流水。</p>
  </section>
</template>
<style scoped>
p {margin-top:6px;font-size:13px;line-height:1.7}
.refill label {display:flex;align-items:center;justify-content:space-between;margin:10px 0;gap:8px}
.refill input[type=number]{border:1px solid hsl(var(--input));padding:7px;border-radius:6px;max-width:45%}
</style>
