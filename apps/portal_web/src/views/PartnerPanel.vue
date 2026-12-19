<script setup lang="ts">
import {computed,ref} from 'vue'
import {useQuery} from '@tanstack/vue-query'
import {api,unwrap,errorText,type Schemas} from '../api/client'
import {formatTime,formatMicros} from '../format'
import ActionDialog from '../staff/ActionDialog.vue'

const props=defineProps<{orgId?:string;review?:boolean;reward?:boolean}>()
const emit=defineEmits<{changed:[]}>()
const expanded=ref(false)
const previous=ref(false)
const {data,refetch,error,isFetching}=useQuery({
  queryKey:['partners',props.orgId,previous],enabled:expanded,retry:false,
  queryFn:()=>unwrap(api.GET('/api/v1/partners',{params:{query:{org_id:props.orgId,previous:previous.value}}}))
})
const business=useQuery({queryKey:['partner-business',previous],enabled:computed(()=>!!props.review&&expanded.value&&!props.orgId),
  queryFn:()=>unwrap(api.GET('/api/v1/partners/business',{params:{query:{previous:previous.value}}}))})
const orgs=useQuery({queryKey:['customer-orgs'],enabled:computed(()=>expanded.value&&!!props.reward&&!!data.value?.trial),
  queryFn:()=>unwrap(api.GET('/api/v1/customer-orgs'))})
const token=ref(''),name=ref(''),purpose=ref(''),cap=ref(50),bps=ref(1000)
const sponsor=ref(''),points=ref(10),days=ref(30),code=ref(''),created=ref('')
const selected=computed(()=>data.value?.options.find(o=>o.id===token.value))
const valid=computed(()=>!!token.value&&name.value.length>=2&&purpose.value.length>=2&&Number.isInteger(bps.value)&&
 bps.value>=0&&bps.value<=10000&&Number.isInteger(cap.value)&&cap.value>0&&cap.value<=10000000&&
 (!selected.value?.ceiling || cap.value*1000000<=selected.value.ceiling))
const stages:Record<string,string>={active:'合作中',ended:'已结束',rejected:'已退回',pending:'待核准'}
async function apply(){
  await unwrap(api.POST('/api/v1/partners/{org_id}/apply',{params:{path:{org_id:props.orgId!}},
    body:{token:token.value,name:name.value,purpose:purpose.value,cap:cap.value*1000000,bps:bps.value}}))
  name.value='';purpose.value='';token.value=''
  await refetch()
}
async function reviewApp(id:string,decision:Schemas['Review']['decision'],note:string){
  await unwrap(api.POST('/api/v1/partners/{app_id}/review',{params:{path:{app_id:id}},body:{decision,note}}))
  await refetch()
}
async function invite(){
  const result=await unwrap(api.POST('/api/v1/partners/invites',{body:{sponsor:sponsor.value,points:points.value,days:days.value}}))
  created.value=result.id
}
async function redeem(){
  await unwrap(api.POST('/api/v1/partners/{org_id}/invites/{code}',{params:{path:{org_id:props.orgId!,code:code.value}}}))
  await refetch()
  emit('changed')
}
</script>
<template>
  <details class="ds-panel partners" @toggle="expanded=($event.target as HTMLDetailsElement).open">
    <summary>应用合作与分成</summary>
    <template v-if="expanded">
      <p>共享已有令牌的权限和月额度。合作生效后按该令牌的实际计费汇总，分成按自然月向下取整至微元，不触发资金划转。请为合作应用单独签发令牌。</p>
      <div class="ds-actions">
        <label>分成账期 <select v-model="previous"><option :value="false">本月</option><option :value="true">上月</option></select></label>
        <SButton variant="outline" :loading="isFetching" @click="refetch(); if(review) business.refetch()">刷新合作报表</SButton>
        <ActionDialog v-if="orgId&&data" label="申请接入应用" :field="null" :action="apply" :ready="valid"
          description="财务核准后即限制令牌月消费。审批期间请勿移交令牌，已有限额不能调高。">
          <div class="partner-fields">
            <label>应用名称<input maxlength="100" v-model.trim="name" /></label>
            <label>业务用途<input maxlength="300" v-model.trim="purpose" /></label>
            <label>专用令牌<select v-model="token"><option value="">选择有效令牌</option><option v-for="t in data.options" :key="t.id" :value="t.id">{{t.alias}} · {{t.id.slice(-6)}}</option></select></label>
            <p v-if="selected">现有月限额 {{selected.ceiling?formatMicros(selected.ceiling):'未限制'}}</p>
            <label>申请月限额（整元）<input type="number" min="1" v-model.number="cap"/></label>
            <label>分成基点<input type="number" min="0" max="10000" v-model.number="bps"/></label>
            <p>100 基点为 1%，分成基数为核准之后的计费额。套餐覆盖和未定价记录不产生分成。</p>
          </div>
        </ActionDialog>
      </div>
      <p v-if="business.error.value" role="alert">{{errorText(business.error.value)}}</p>
      <div v-if="business.data.value" class="promo">
        <strong>渠道经营明细 · {{previous?'上月':'本月'}}</strong>
        <p>活跃客户 {{business.data.value.active}} 家 · 前月 {{business.data.value.previous}} 家 · 连续使用 {{business.data.value.retained}} 家</p>
        <p>按客户调用发生日汇总。估算毛利为按量计费减已知上游成本。缺价或缺成本不推算毛利，套餐和试点点数不折算为按量收入。未含运营费、退款或税额。</p>
        <div class="ds-scroll" v-if="business.data.value.channels.length">
          <table><thead><tr><th>渠道 / 模型</th><th>口径</th><th>次数</th><th>按量计费</th><th>已知成本</th><th>缺价 / 缺成本</th><th>估算毛利</th></tr></thead>
          <tbody><tr v-for="(r,i) in business.data.value.channels" :key="i"><td>{{r.channel}} / {{r.model}}</td>
          <td>{{r.mode}}</td><td>{{r.calls}}</td><td>{{r.mode==='按量'?formatMicros(r.billed):'—'}}</td>
          <td>{{formatMicros(r.known_cost)}}</td><td>{{r.unpriced}} / {{r.missing}}</td>
          <td>{{r.margin==null?'—':formatMicros(r.margin)}}</td></tr></tbody></table>
        </div><p v-else>账期内没有客户调用。</p>
      </div>
      <p v-if="error" role="alert">{{errorText(error)}}</p>
      <p v-else-if="!data?.apps.length">暂无合作记录</p>
      <article v-for="a in data?.apps" :key="a.id" :aria-label="a.name">
        <strong>{{a.name}} · {{stages[a.stage]}}</strong>
        <p>{{a.org_name}} / {{a.alias}} · {{a.purpose}}</p>
        <p>申请月限额 {{formatMicros(a.cap)}} · 当前 {{a.live_cap?formatMicros(a.live_cap):'未限制'}} · 约定 {{a.bps/100}}%</p>
        <p>{{a.calls}} 次调用 · 计费 {{formatMicros(a.billed)}} · 应分成 {{formatMicros(a.share)}}</p>
        <p v-if="a.start_at">{{formatTime(a.start_at)}} 起 {{a.end_at?'至 '+formatTime(a.end_at):''}}</p>
        <div v-if="review" class="ds-actions">
          <template v-if="a.stage==='pending'">
            <ActionDialog label="核准合作" :description="'令牌 '+a.alias+' 月限额将变为 '+formatMicros(a.cap)+'，按 '+a.bps/100+'% 试算分成。'" :action="(note:string)=>reviewApp(a.id,'approve',note)"/>
            <ActionDialog label="退回合作" :action="(note:string)=>reviewApp(a.id,'reject',note)"/>
          </template>
          <ActionDialog v-if="a.stage==='active'" label="结束合作" description="从现在起停止分成。现有令牌继续有效并保留原限额，需要停用时请在令牌页吊销。" :action="(note:string)=>reviewApp(a.id,'end',note)"/>
        </div>
      </article>
      <div v-if="data?.trial&&(orgId||reward)" class="promo">
        <strong>邀请试用 · 仅本地</strong>
        <p>每个组织只能参与一次。邀请七天有效，受邀组织接受后双方同时获得限时赠点。禁止自邀或循环邀请。</p>
        <ActionDialog v-if="reward" label="生成试用邀请" :field="null" :action="invite" :ready="!!sponsor && points>=1&&points<=1000&&days>=1&&days<=90">
          <div class="partner-fields">
            <label>发起组织<select v-model="sponsor"><option value="">请选择</option><option v-for="o in orgs.data.value?.filter(o=>o.status==='active')" :value="o.id" :key="o.id">{{o.name}}</option></select></label>
            <label>双方各获赠点（1 至 1000）<input type="number" min="1" max="1000" v-model.number="points"/></label>
            <label>赠点有效天数（1 至 90）<input type="number" min="1" max="90" v-model.number="days"/></label>
          </div>
        </ActionDialog>
        <p v-if="created">七天有效 · 邀请码 <code>{{created}}</code></p>
        <p v-if="data.invitation">{{data.invitation.claimed_at?'已受邀领取':'邀请码 '+data.invitation.id}} · 双方各 {{data.invitation.units/100}} 点 · 有效至 {{formatTime(data.invitation.expires_at)}}</p>
        <p v-else-if="data.redeemed">已接受邀请，可到点点账户查赠送批次。</p>
        <ActionDialog v-else-if="orgId" label="接受试用邀请" :field="null" :action="redeem" :ready="/^[\da-f-]{36}$/i.test(code)">
          <div class="partner-fields"><label>试用邀请码<input v-model.trim="code" maxlength="36"/></label></div>
        </ActionDialog>
      </div>
    </template>
  </details>
</template>
<style scoped>
.partners {font-size:14px;line-height:1.7;padding:16px;overflow-wrap:anywhere}
summary{font-weight:600;cursor:pointer}
p{font-size:13px;color:hsl(var(--muted-foreground));margin:6px 0}
article,.promo{padding-top:12px;margin-top:12px;border-top:1px solid hsl(var(--border))}
.partner-fields,.partner-fields label{display:grid;min-width:0;gap:8px}
.partner-fields :is(input,select),.partners select{border:1px solid hsl(var(--border));border-radius:6px;padding:7px;background:white;min-width:0;max-width:100%}
</style>
