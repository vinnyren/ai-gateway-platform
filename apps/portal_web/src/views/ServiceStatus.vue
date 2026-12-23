<script setup lang="ts">
import { computed,ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api,unwrap,errorText,type Schemas } from '../api/client'
import { formatTime } from '../format'
import ActionDialog from '../staff/ActionDialog.vue'

const props=defineProps<{managed?:boolean;write?:boolean}>()
type Notice=Schemas['Publish']
const components:Notice['component'][]=['接口服务','计量与结算','管理工作台']
const statuses:Notice['state'][]=['处理中','恢复观察','已恢复','计划维护','取消维护']
const component=ref<Notice['component']>('接口服务')
const state=ref<Notice['state']>('处理中')
const message=ref('')
const revision=ref(0)
const start=ref('')
const end=ref('')
const schedule=computed(()=>state.value==='计划维护')
const ready=computed(()=>message.value.trim().length>=2 && (!schedule.value||(start.value && end.value>start.value && +new Date(end.value)>Date.now())))
const status=useQuery({queryKey:['public-status'],queryFn:()=>unwrap(api.GET('/api/v1/status')),refetchInterval:60000})
const checks=useQuery({queryKey:['public-verification'],queryFn:()=>unwrap(api.GET('/api/v1/status/verification')),enabled:!props.managed})
const summary=computed(()=>components.map(name=>{
  const items=(status.data.value?.events??[]).filter(e=>e.component===name)
  const plan=items.find(e=>e.state==='计划维护'||e.state==='取消维护')
  const now=Date.parse(status.data.value?.as_of??'')
  const maintenance=plan?.start && plan.end && Date.parse(plan.start)<=now && now<Date.parse(plan.end)
  const recent=items.find(e=>e.state!=='计划维护'&&e.state!=='取消维护')
  return {name, label:maintenance?'维护中':recent?.state??'暂无事件通报'}
}))
async function publish(note:string){
  await unwrap(api.POST('/api/v1/status',{body:{note,revision:revision.value,component:component.value,state:state.value,message:message.value,
    start:schedule.value?new Date(start.value).toISOString():null,end:schedule.value?new Date(end.value).toISOString():null}}))
  message.value=''
  await status.refetch()
}
</script>
<template>
  <section class="status-board">
    <div class="title">
      <h1 v-if="!managed">服务状态与模型验真</h1>
      <RouterLink v-if="managed" to="/status" target="_blank">查看公开页面 ↗</RouterLink>
      <a href="/api/v1/status/feed.xml">订阅公告 · Atom</a>
    </div>
    <p>最近 15 分钟的客户计量记录 · {{status.data.value?.calls??'读取中'}}。样本少于 20 次时不推断可用性。通报每分钟刷新，未通报的组件仍可能有异常。</p>
    <p v-if="status.error.value" role="alert">状态暂时无法读取</p>
    <div v-if="status.data.value" class="components">
      <div v-for="s in summary" :key="s.name">
        <strong>{{s.name}}</strong>
        <p :class="{'caution':['处理中','维护中'].includes(s.label)}">{{s.label}}</p>
      </div>
    </div>
    <div class="title">
      <h2>服务事件与维护计划</h2>
      <ActionDialog v-if="managed&&write&&status.data.value" label="发布状态公告" field="内部依据" confirm-text="确认公开"
        description="组件、状态、时间和公告正文将立即公开。请勿填写客户、上游、凭证和内部排查详情。内部依据仅写入审计。"
        :ready="!!ready" :action="publish" @open="revision=status.data.value.revision">
        <div class="notice-fields">
          <label>组件<select v-model="component"><option v-for="c in components" :key="c">{{c}}</option></select></label>
          <label>事件状态<select v-model="state"><option v-for="s in statuses" :key="s">{{s}}</option></select></label>
          <template v-if="schedule">
            <label>开始时间（本机）<input type="datetime-local" v-model="start" /></label>
            <label>结束时间（本机）<input type="datetime-local" v-model="end" /></label>
            <p>新计划替换同一组件上一条计划。取消时选择取消维护。</p>
          </template>
          <label>公开正文<textarea v-model.trim="message" maxlength="320" rows="3" placeholder="说明用户影响、可用替代和下一次更新时间"/></label>
        </div>
      </ActionDialog>
    </div>
    <p v-if="!status.data.value?.events.length">暂无公开通报</p>
    <ol>
      <li v-for="e in status.data.value?.events" :key="e.published_at">
        <span>{{formatTime(e.published_at)}}</span>
        <div><strong>{{e.component}} · {{e.state}}</strong>
          <p v-if="e.start&&e.end">{{formatTime(e.start)}} — {{formatTime(e.end)}}</p>
          <p>{{e.message}}</p>
        </div>
      </li>
    </ol>
    <template v-if="!managed">
      <h2>在架模型验真</h2>
      <p>对话模型按当前公开别名下的全部启用渠道汇总。正式基线和抽检有效时才显示通过。沙箱演练不对外背书。</p>
      <p v-if="checks.error.value" role="alert">{{errorText(checks.error.value)}}</p>
      <p v-else-if="!checks.data.value?.length">{{checks.isFetching.value?'正在核验证据':'暂无公开模型'}}</p>
      <ol><li v-for="r in checks.data.value" :key="r.model">
        <strong>{{r.model}}</strong><div>{{r.verdict}}<p v-if="r.last_at">最近抽检 {{formatTime(r.last_at)}}</p></div>
      </li></ol>
    </template>
  </section>
</template>
<style scoped>
.status-board{margin:18px auto;max-width:980px;display:grid;gap:12px;font-size:14px;line-height:1.7;overflow-wrap:anywhere}
.title{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
a{color:hsl(var(--primary));text-decoration:underline}
h1{font-size:23px;font-weight:600}h2{font-size:16px;font-weight:600}
p,span{color:hsl(var(--muted-foreground))}.caution{color:#a45109}
.components,ol{background:hsl(var(--card));border:1px solid hsl(var(--border));border-radius:10px}
.components{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(165px,100%),1fr))}
.components div,li{padding:12px 16px}
li{display:grid;grid-template-columns:2fr 3fr;gap:10px}
li+li{border-top:1px solid hsl(var(--border))}
.notice-fields,.notice-fields label{display:grid;gap:6px}
.notice-fields :is(input,textarea,select){border:1px solid hsl(var(--input));background:white;padding:8px;border-radius:6px}
@media(max-width:580px){li{grid-template-columns:1fr;gap:2px}}
</style>
