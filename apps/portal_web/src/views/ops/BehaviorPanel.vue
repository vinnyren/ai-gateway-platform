<script setup lang="ts">
import { ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, send, unwrap, type Schemas } from '../../api/client'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'

const { can }=useStaff()
const query=useQuery({
  queryKey:['behavior'],
  queryFn:()=>unwrap(api.GET('/api/v1/moderation/behavior')),
  refetchOnWindowFocus:false
})
const names={signup:'注册',invite:'领取邀请',payment:'充值申请'}
const draft=ref<Schemas['Controls']>()
const state=query.data
watch(state,value=>{
  if(value)draft.value={...value.controls,human_check:[...(value.controls.human_check??[])],require_mfa:[...(value.controls.require_mfa??[])],denied:[...(value.controls.denied??[])]}
},{immediate:true})
async function save(reason:string) {
  if(!draft.value||!state.value)return
  await send(api.PUT('/api/v1/moderation/behavior',{body:{revision:state.value.revision,controls:draft.value,reason}}))
  await query.refetch()
}
</script>
<template>
  <details class="rounded-lg border bg-card p-4 text-sm">
    <summary class="cursor-pointer font-medium">注册与资金行为风控</summary>
    <SAlert v-if="query.isError.value" color="destructive" :description="errorText(query.error.value)" />
    <div v-if="state && draft" class="mt-3 space-y-3">
      <p class="text-muted-foreground">每 10 分钟独立计数。注册按来源地址，其余按账号。超限或手工限制后拒绝办理。多因素校验依赖身份源签发的认证记录，请先确认已部署。人机核验为两分钟内有效的一次性算术题，仅作基础交互检查。模型请求在路由和单钥规则中控制。</p>
      <fieldset :disabled="!can('moderation:configure')" class="space-y-3">
        <div class="grid gap-4 sm:grid-cols-3">
          <div v-for="(label,k) in names" :key="k" class="grid gap-2">
            <label>{{ label }}次数上限<input v-model.number="draft[k]" type="number" required min="1" max="10000" class="block w-full rounded border bg-background p-2" /></label>
            <label><input v-model="draft.human_check" type="checkbox" :value="k" /> {{ label }}须人机核验</label>
            <label><input v-model="draft.require_mfa" type="checkbox" :value="k" /> {{ label }}须多因素认证</label>
          </div>
        </div>
        <h3 class="font-medium">限制名单 · 保存后生效</h3>
        <label v-for="code in new Set([...(draft.denied??[]),...(state.controls.denied??[]),...state.signals.map(s=>s.code)])" :key="code" class="mr-3 inline-flex items-center gap-1">
          <input v-model="draft.denied" type="checkbox" :value="code" />
          {{ state.signals.find(s=>s.code===code) ? names[state.signals.find(s=>s.code===code)!.action] : '历史来源' }} · {{ code.slice(-8) }}
        </label>
        <span v-if="!state.signals.length && !draft.denied?.length">暂无近期来源</span>
      </fieldset>
      <div class="flex flex-wrap gap-2">
        <ActionDialog v-if="can('moderation:configure')" label="保存行为规则" description="手工限制会持续到取消勾选并保存后。注册场景下同一出口的用户会同时受影响。" :ready="Object.values([draft.signup,draft.invite,draft.payment]).every(n=>Number.isInteger(n)&&n>0&&n<=10000)" :action="save" />
        <SButton variant="outline" size="sm" @click="query.refetch()">重读风控</SButton>
      </div>
      <p v-for="s in state.signals.slice(0,8)" :key="s.at+s.code" class="border-t pt-2 tabular-nums">
        {{new Date(s.at).toLocaleString('zh-CN')}} · {{names[s.action]}} · {{s.code.slice(-8)}} · 窗口第 {{s.count}} 次 · {{s.decision}}
      </p>
    </div>
  </details>
</template>
