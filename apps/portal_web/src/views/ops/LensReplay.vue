<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { formatTime } from '../../format'
import { staffStatus } from '../../staff/labels'
import { api, unwrap, errorText, type Schemas } from '../../api/client'
import ActionDialog from '../../staff/ActionDialog.vue'
import { stage, cost } from './lens'

const props=defineProps<{steps:Schemas['LensSpan'][];manage:boolean;focus:string}>()
const tag=new TextEncoder().encode('LENS1')
const key=ref('')
const secret=ref('')
const file=ref<HTMLInputElement>()
const error=ref('')
type Packet={manifest:Schemas['LensManifest'];spans:Schemas['LensSpan'][]}
const local=ref<Packet>()
const expanded=ref(false)
const trace=computed(()=>props.steps[0]?.trace_id)
const tickets=useQuery({
  queryKey:['lens-export',trace],
  enabled:computed(()=>props.manage && expanded.value && !!trace.value),
  queryFn:()=>unwrap(api.GET('/api/v1/lens/traces/{trace_id}/replay',{params:{path:{trace_id:trace.value}}}))
})
const status=(v:string)=>v==='used'?'已下载':v==='expired'?'已过期':staffStatus(v)
function toggle(event:Event){
  expanded.value=(event.target as HTMLDetailsElement).open
  if(!expanded.value) reset()
}
const spans=computed(()=>local.value?.spans??props.steps)
const position=ref(0)
const current=computed(()=>spans.value[position.value])
const timer=ref<number>()
const ready=!!window.crypto?.subtle

function stop(){
  window.clearInterval(timer.value)
  timer.value=undefined
}
function play(){
  if(timer.value) return stop()
  if(position.value===spans.value.length-1) position.value=0
  timer.value=window.setInterval(()=>{
    if(position.value<spans.value.length-1) position.value++
    if(position.value>=spans.value.length-1) stop()
  },900)
}
function reset(){
  stop()
  position.value=0
  error.value=''
  local.value=undefined
  key.value=''
  secret.value=''
  if(file.value) file.value.value=''
}
watch(()=>props.steps,reset)
watch([()=>props.steps,()=>props.focus,expanded], () => {
  if (local.value || !expanded.value) return
  stop()
  position.value=Math.max(0,props.steps.findIndex(step=>step.span_id===props.focus))
}, { immediate:true })
onUnmounted(stop)

async function apply(reason:string){
  await unwrap(api.POST('/api/v1/lens/traces/{trace_id}/replay',{params:{path:{trace_id:trace.value}},body:{reason}}))
  await tickets.refetch()
}
async function download(approval_id:string){
  const data=await unwrap(api.POST('/api/v1/lens/traces/{trace_id}/replay/{approval_id}',{
    params:{path:{trace_id:trace.value,approval_id}}
  }))
  const bytes=Uint8Array.from(atob(data.file),c=>c.charCodeAt(0))
  const link=document.createElement('a')
  link.download='lens-'+Date.now()+'.lens'
  link.href=URL.createObjectURL(new Blob([bytes],{type:'application/octet-stream'}))
  key.value=data.key
  link.click()
  window.setTimeout(()=>URL.revokeObjectURL(link.href),30000)
  await tickets.refetch()
}
async function decrypt(){
  stop()
  error.value=''
  position.value=0
  local.value=undefined
  try{
    const source=file.value?.files?.[0]
    if(!source || source.size>8*1024*1024 || !/^[a-f0-9]{64}$/i.test(secret.value)) throw Error()
    const raw=Uint8Array.from(secret.value.match(/../g)!,s=>parseInt(s,16))
    const cipher=await crypto.subtle.importKey('raw',raw,'AES-GCM',false,['decrypt'])
    raw.fill(0)
    const bytes=new Uint8Array(await source.arrayBuffer())
    if(!tag.every((b,i)=>b===bytes[i])) throw Error()
    const iv=bytes.slice(tag.length,tag.length+12)
    const plain=await crypto.subtle.decrypt({name:'AES-GCM',iv,additionalData:tag},
      cipher,bytes.slice(tag.length+12))
    const [header,...lines]=new TextDecoder().decode(plain).split('\n')
    const m:Schemas['LensManifest']=JSON.parse(header)
    const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(lines.join('\n')))
    const hash=Array.from(new Uint8Array(digest),n=>n.toString(16).padStart(2,'0')).join('')
    if(lines.length>2000 || m.digest!==hash) throw Error()
    const data:Packet={manifest:m,spans:lines.map(line=>JSON.parse(line))}
    if(m.schema_version!==1 || m.algorithm!=='AES-256-GCM' || !Array.isArray(data.spans)
      || !m.steps || m.steps>2000 || data.spans.length!==m.steps
      || !/^[a-f0-9]{32}$/.test(m.trace_id) || !/^[a-f0-9]{16}$/.test(m.tenant_ref)
      || data.spans.some(s=>(s.trace_id!==m.trace_id&&s.trace_id!==m.gateway_ref)
        || !Number.isSafeInteger(s.start_ms) || typeof s.operation!=='string')) throw Error()
    local.value=data
  }catch{error.value='未能打开证据，请核对文件与 64 位解密密钥。'}
  finally{secret.value=''}
}
</script>

<template>
  <details class="work-panel box" @toggle="toggle">
    <summary>脱敏回放与加密证据</summary>
    <p>先查看一条追踪的步骤，或在本地打开授权证据包。按时间顺序逐步回放运行指标，不调用模型，不还原正文。</p>
    <p v-if="!ready" class="text-destructive">请在 HTTPS 或本机环境使用加密导入导出。</p>
    <div v-if="current" class="grid gap-2">
      <p v-if="local" role="status">本地证据 · 清单校验通过 · 租户摘要 {{local.manifest.tenant_ref}} · {{local.manifest.failures}} 步失败
        {{local.manifest.gateway_ref?' · 含已核验网关步骤':''}}</p>
      <p class="font-semibold">第 {{position+1}} / {{spans.length}} 步 · +{{current.start_ms-spans[0].start_ms}} ms · {{stage(current.operation)}} · {{current.model||current.tool}} · {{current.failed?'失败':'完成'}}</p>
      <p>{{current.source==='gateway'?'网关':'智能体'}} · 耗时 {{current.duration_ms??'—'}} ms · 成本 {{cost(current.cost_micros)}}</p>
      <input aria-label="回放进度" type="range" min="0" :max="spans.length-1" v-model.number="position" @input="stop" />
      <div class="line">
        <SButton size="sm" variant="outline" :disabled="!position" @click="stop(); position--">上一步</SButton>
        <SButton size="sm" :disabled="spans.length<2" @click="play">{{timer?'暂停回放':'自动回放'}}</SButton>
        <SButton size="sm" variant="outline" :disabled="position===spans.length-1" @click="stop(); position++">下一步</SButton>
        <SButton v-if="local" size="sm" variant="ghost" @click="reset">清除本地回放</SButton>
      </div>
    </div>
    <div v-if="current && !local && manage && ready" class="grid min-w-0 gap-2">
      <div class="line">
        <ActionDialog label="申请导出证据" :action="apply"
          description="仅打包当前追踪和同一租户的已核验网关步骤，最多 2000 步。另一位管理员批准后，本人可在 24 小时内下载一次。"/>
        <SButton size="sm" variant="outline" @click="tickets.refetch()">核对导出审批</SButton>
        <RouterLink to="/admin/approvals">审批中心 →</RouterLink>
      </div>
      <SAlert v-if="tickets.error.value" color="destructive" :description="errorText(tickets.error.value)" />
      <article v-for="t in tickets.data.value" :key="t.id" class="min-w-0 border-t py-2 [overflow-wrap:anywhere]">
        <p>{{status(t.status)}} · {{formatTime(t.created_at)}} · {{t.manifest.steps}} 步 · {{t.reason}}</p>
        <p>租户摘要 {{t.manifest.tenant_ref}}{{t.manifest.gateway_ref?' · 含同租户网关步骤':''}} · 清单摘要 {{t.manifest.digest}}</p>
        <div v-if="t.status==='applied'" class="line">
          <span v-if="t.expires">{{formatTime(t.expires)}} 前有效</span>
          <ActionDialog label="加密导出" :field="null" :action="()=>download(t.id)"
            description="确认下载一次性证据包。服务器采用 AES-256-GCM 加密，下载后请单独保存本次密钥。" />
        </div>
      </article>
    </div>
    <div v-if="key" class="line">
      <label class="grow">解密密钥<input readonly :value="key" @focus="($event.target as HTMLInputElement).select()"/></label>
      <SButton size="sm" variant="outline" @click="key=''">隐去密钥</SButton>
      <p class="basis-full">关闭面板后密钥将清除。请先单独保存，勿与证据包一起发送。</p>
    </div>
    <form v-if="ready" class="line" @submit.prevent="decrypt">
      <label class="grow">本地证据包<input ref="file" type="file" accept=".lens" required /></label>
      <label class="grow">输入解密密钥<input v-model.trim="secret" type="password" autocomplete="off" maxlength="64" required /></label>
      <SButton type="submit" variant="outline">本地解密</SButton>
    </form>
    <p v-if="error" role="alert" class="text-destructive">{{error}}</p>
    <p class="hint">本地解密不会上传文件或密钥。只打开来自可信同事的文件，最大 8 MiB。</p>
  </details>
</template>
