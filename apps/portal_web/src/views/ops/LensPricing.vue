<script setup lang="ts">
import { useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { api,errorText,unwrap,type Schemas } from '../../api/client'
import { formatMicros } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
const client=useQueryClient()
const props=defineProps<{proposal:Schemas['LensProposal']}>()
const pricing=ref<Schemas['LensPricePreview']>()
const basis=computed(()=>({model:props.proposal.signal.model,version:props.proposal.before.version,
  hours:props.proposal.hours,until:props.proposal.until,fingerprint:props.proposal.fingerprint}))
const error=ref('')
const busy=ref(false)
const id=ref('')
async function calculate(){
  error.value=''
  pricing.value=undefined
  busy.value=true
  try{
    pricing.value=await unwrap(api.POST('/api/v1/lens/intelligence/pricing/preview',{body:basis.value}))
  }catch(e){error.value=errorText(e)}
  finally{busy.value=false}
}
async function submit(reason:string){
  id.value=await unwrap(api.POST('/api/v1/lens/intelligence/pricing',{body:{basis:basis.value,preview:pricing.value!,reason}}))
  await client.invalidateQueries({queryKey:['lens-pricing']})
}
</script>
<template>
  <div class="basis-full">
    <SButton v-if="!id" size="sm" variant="outline" :loading="busy" @click="calculate">测算保本倍率</SButton>
    <SAlert v-if="error" color="destructive" :description="error" />
    <div v-if="pricing" class="space-y-2 pt-2">
      <p>价目 V{{pricing.version}} · 成功调用 {{pricing.samples}} 条 · 缺报 {{pricing.missing}} 条 · 账单 {{formatMicros(pricing.bill)}} · 成本 {{formatMicros(pricing.cost)}}</p>
      <p>仅统计同版本按量结算，排除套餐、点数和专属价。{{pricing.detail}}</p>
      <template v-if="pricing.suggested && pricing.current">
        <strong>建议倍率 {{pricing.current/1e6}} → {{pricing.suggested/1e6}}</strong>
        <p v-if="id">已提交价目审批 {{id}}</p>
        <ActionDialog v-else label="调价送审" :action="submit"
          description="修改该模型的基础倍率会影响使用该基础价的客户。测算未考虑后续流量结构和折扣变化，复核通过前维持原价。" />
      </template>
    </div>
  </div>
</template>
