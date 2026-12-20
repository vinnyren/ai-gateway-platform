<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, send, unwrap, type Schemas } from '../../api/client'
import { useStaff } from '../../staff/perms'
import ActionDialog from '../../staff/ActionDialog.vue'

type Policy = Schemas['ContentPolicy']
const { can } = useStaff()
const edit = computed(() => can('moderation:configure'))
const query = useQuery({
  queryKey: ['screening'],
  queryFn: () => unwrap(api.GET('/api/v1/moderation/policy')),
  refetchOnWindowFocus: false
})
const state = query.data
const defaults: Policy = { inbound: 'off', outbound: 'off', service: false, unavailable: 'block', detectors: ['phone','email','identity'] }
const draft = ref<Policy>({...defaults})
const orgs=useQuery({queryKey:['customer-orgs'],enabled:edit,queryFn:()=>unwrap(api.GET('/api/v1/customer-orgs'))})
const models=useQuery({queryKey:['screening-models'],enabled:edit,queryFn:async()=>{
  const channels=await unwrap(api.GET('/api/v1/channels'))
  return [...new Set(channels.map(c=>c.model))].sort()
}})
const org=computed(()=>draft.value.organization)
const keys=useQuery({
  queryKey:['org-tokens',org], enabled:computed(()=>edit.value && !!org.value),
  queryFn:()=>unwrap(api.GET('/api/v1/customer-orgs/{org_id}/tokens',{params:{path:{org_id:org.value!}}}))
})
const failure = ref('')
const probing = ref(false)
const result = ref<Schemas['ScreeningPreview']>()
const sample = ref('请联系 demo@example.test')
const historyId = ref(0)
const modes = { off: '关闭增强检测', log: '记录后放行', mask: '替换后放行', block: '拦截' }
const detectors = { phone: '手机', email: '邮箱', identity: '证件', injection: '提示注入', entity: '姓名字段' }
const caption = (p: Policy) => [p.organization?'客户 '+(orgs.data.value?.find(o=>o.id===p.organization)?.name??p.organization):'全部客户',p.token?'令牌尾号 '+p.token.slice(-8):'全部令牌',p.model||'全部模型',modes[p.inbound],modes[p.outbound],p.service?(p.unavailable==='block'?'外审故障拦截':'外审故障转本地'):'本地',p.detectors?.map(k=>detectors[k]).join('、')].join(' / ')
function load(p: Policy) {
  draft.value = { ...p, detectors: [...(p.detectors ?? [])] }
}
watch(state, s => { if(s) load(s.current.policy) }, {immediate:true})
watch([draft,sample], () => {result.value=undefined; failure.value=''}, {deep:true})
function restore() {
  const version=state.value?.history.find(v=>v.version===historyId.value)
  load(version?.policy??defaults)
}
async function trial() {
  probing.value=true
  result.value=undefined
  failure.value=''
  const input=draft.value
  const snapshot=caption(input)+sample.value
  try {
    const info=await unwrap(api.POST('/api/v1/moderation/policy/trial',{body:{policy:input,sample:sample.value}}))
    if (snapshot===caption(draft.value)+sample.value) result.value=info
  } catch(e){ failure.value=errorText(e) } finally { probing.value=false }
}
async function release(note:string){
  if(!state.value) return
  await send(api.PUT('/api/v1/moderation/policy',{body:{policy:draft.value,previous:state.value.current.version,note}}))
  await query.refetch()
}
</script>

<template>
  <details class="rounded-lg border bg-card p-4 text-sm">
    <summary class="cursor-pointer font-medium">双向检测与版本管理</summary>
    <SAlert v-if="query.isError.value || failure" color="destructive" :description="failure || errorText(query.error.value)" />
    <div v-if="state" class="mt-3 space-y-3">
      <p>当前 v{{ state.current.version }} · {{ !state.current.version ? '基础规则' : state.current.version===state.delivered ? '已送达共享配置' : '等待同步或回读' }} · {{ caption(state.current.policy) }}</p>
      <p class="text-muted-foreground">增强检测只用于客户文本，基础敏感词始终优先拦截。观察和替换不计入冻结次数。开启输出检测后每段最多缓存 262144 个字符，审核结束再下发，超限截断。</p>
      <fieldset :disabled="!edit" class="grid gap-3 md:grid-cols-2">
        <p class="md:col-span-2">范围取下列条件的交集。每次发布会替换当前增强策略，范围外继续执行基础敏感词规则。启用严格启动的网关要求输入和输出均已启用。</p>
        <label>适用客户<select :value="draft.organization??''" @change="draft.organization=($event.target as HTMLSelectElement).value||null; draft.token=null">
          <option value="">全部客户</option><option v-for="o in orgs.data.value" :key="o.id" :value="o.id">{{o.name}}</option>
        </select></label>
        <label>适用令牌<select :value="draft.token??''" :disabled="!org" @change="draft.token=($event.target as HTMLSelectElement).value||null">
          <option value="">全部令牌</option><option v-for="t in keys.data.value" :value="t.id" :key="t.id">{{t.alias}} · {{t.id.slice(-8)}}</option>
        </select></label>
        <label>适用模型<select :value="draft.model??''" @change="draft.model=($event.target as HTMLSelectElement).value||null">
          <option value="">全部模型</option><option v-for="m in models.data.value" :key="m">{{m}}</option>
        </select></label>
        <p v-if="orgs.isError.value || keys.isError.value || models.isError.value" role="alert">读取授权范围失败，请检查权限后重新打开页面。</p>
        <label>输入处置<select v-model="draft.inbound"><option v-for="(v,k) in modes" :key="k" :value="k">{{ v }}</option></select></label>
        <label>输出处置<select v-model="draft.outbound"><option v-for="(v,k) in modes" :key="k" :value="k">{{ v }}</option></select></label>
        <div class="flex flex-wrap gap-4 md:col-span-2">
          <label v-for="(v,k) in detectors" :key="k"><input v-model="draft.detectors" type="checkbox" :value="k" /> {{ v }}</label>
        </div>
        <label><input v-model="draft.service" type="checkbox" /> 同时送审至部署指定服务</label>
        <label v-if="draft.service">服务不可用<select v-model="draft.unavailable"><option value="block">拒绝放行</option><option value="local">仅用本地规则并留痕</option></select></label>
      </fieldset>
      <p v-if="draft.service" class="text-amber-700">发布后，网关会将范围内启用方向的客户原文发给部署指定服务，请先确认授权。外审命中且选择替换时隐藏整段。试验时只对外发送固定文本“今天是晴天。”，输入和输出均需通过。下方试样仅用于本地规则。</p>
      <div v-if="edit" class="flex flex-wrap items-center gap-2">
        <label>历史版本<select v-model="historyId"><option :value="0">初始配置</option><option v-for="v in state.history" :value="v.version" :key="v.version">v{{ v.version }} · {{ v.actor }} · {{ v.note }}</option></select></label>
        <SButton size="sm" variant="outline" @click="restore">载入历史配置</SButton>
        <SButton size="sm" variant="ghost" @click="query.refetch()">重读审核版本</SButton>
      </div>
      <template v-if="edit">
        <p class="break-words">拟发布 · {{ caption(draft) }}</p>
        <label class="block">脱敏试样<input v-model="sample" type="text" maxlength="4096" class="mt-1 w-full rounded border bg-background p-2" /></label>
        <div class="flex flex-wrap items-center gap-2">
          <SButton size="sm" variant="outline" :loading="probing" :disabled="probing || !sample.trim() || !draft.detectors?.length" @click="trial">{{draft.service?'试验规则并探测外审':'试验本地规则'}}</SButton>
          <ActionDialog label="发布审核版本" description="确认当前与拟发布的差异。历史回退也会生成新版本。启用外审时，请确认客户原文已获送审授权。" :ready="!!result" :action="release" />
        </div>
        <p v-if="result?.review_ms != null" role="status">外审输入与输出均通过 · 探测耗时 {{result.review_ms}} 毫秒。仅验证常规试样，实际命中请核对审核记录。</p>
        <p v-if="result">近 30 天本范围同方向的 {{result.historical_total}} 条审核记录中，{{result.historical_matches}} 条包含所选标签。仅比对标签，不调取历史正文。当前试验有效期 30 分钟。</p>
        <p v-if="result" class="break-words">命中 {{ result.labels.join('、') || '无' }} · 替换预览 {{ result.masked }}</p>
      </template>
    </div>
  </details>
</template>
<style scoped>
select { max-width:100%; margin-left:8px; padding:6px; border:1px solid var(--border); border-radius:6px; background:var(--background) }
</style>
