<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, unwrap, type Schemas } from '../../api/client'
import { accessToken, session } from '../../auth'
import { formatTime, formatTokens } from '../../format'
import { useStaff } from '../../staff/perms'
import {usePlans,paths} from './personal/usePlans'
import {when,reason} from './personal/api'
import LensReplay from './LensReplay.vue'
import LensLabPanel from './LensLabPanel.vue'
import LensReviewPanel from './LensReviewPanel.vue'
import { categories, cost, stage, timeline, useLensAction } from './lens'

const { can } = useStaff()
const read = computed(()=>can('observability:read'))
const manage = computed(()=>can('integration:manage'))
const route = useRoute()
const router=useRouter()
const {records}=usePlans()
const sections = ['追踪与步骤','信号与调查','提示词与评测'] as const
const tab = ref<typeof sections[number]>('追踪与步骤')
const { busy, error, notice, run } = useLensAction()
const defaults = () => ({hours:336, q:'', model:'', errors:false, session_only:false})
const filter = ref(defaults())
const applied = ref(defaults())
const offset = ref(0)
const traces = ref<Schemas['LensTrace'][]>([])
const steps = ref<Schemas['LensSpan'][]>([])
const activeTrace = computed(() => steps.value[0]?.trace_id)
const receipt = computed(() => records.value.find(r => r.id === activeTrace.value || r.link === activeTrace.value))
function inspectPlan(e: Event) {
  const id = (e.target as HTMLSelectElement).value
  if (id && id === route.query.trace) openEvidence(id)
  else if (!id && !route.query.trace) reset()
  else void router.push({ path:'/admin/lens', query:id ? {trace:id} : {} })
}
const tree = computed(()=>timeline(steps.value))
const category = ref<Schemas['LensSignal']['category']>('error')
const focus = ref('')
const selected = computed(()=>steps.value.find(s=>s.span_id===focus.value))
const caseId = ref('')
const conversation = computed(() => steps.value[0]?.session_ref)
const viewKey = computed(() => {
  const subject = session.user?.profile.sub
  return subject ? 'lens-view:' + session.realm + ':' + subject : ''
})
const saved = ref('')
watch(viewKey, key => {
  saved.value = ''
  try {
    const value = key && sessionStorage.getItem(key)
    if (value && /^[a-f0-9]{32}:[a-f0-9]{16}$/.test(value)) saved.value = value
  } catch { /* 禁用本地存储时仍可查询。 */ }
}, { immediate:true })
function remember(value: string) {
  if (!viewKey.value) return
  try {
    if (value) sessionStorage.setItem(viewKey.value, value)
    else sessionStorage.removeItem(viewKey.value)
    saved.value = value
    notice.value = value ? '已保存到当前标签页，仅保留追踪和步骤编号。' : '已移除保存的视图。'
  } catch { error.value = '此浏览器不能保存视图，请允许会话存储。' }
}
function showConversation() {
  if (!conversation.value) return
  filter.value = { ...defaults(), q: conversation.value, session_only:true }
  search()
}
const flagged = ref<number>()
const file = ref<HTMLInputElement>()
const roles: Record<string,string> = {user:'用户',assistant:'助手',system:'系统',tool:'工具'}
const endpoint = window.location.origin+'/api/v1/lens/v1/traces'

async function load(query = defaults(), start=0){
  const rows = await unwrap(api.GET('/api/v1/lens/traces',{params:{query:{...query,offset:start}}}))
  applied.value={...query}
  traces.value=rows
  offset.value=start
}
function search(query=filter.value, start=0){
  void run(async()=>{
    steps.value=[]
    traces.value=[]
    await load({...query},start)
  })
}
function reset(){
  filter.value=defaults()
  search()
}
async function inspect(trace_id:string,span_id=''){
  tab.value='追踪与步骤'
  flagged.value=undefined
  steps.value=[]
  steps.value=await unwrap(api.GET('/api/v1/lens/traces/{trace_id}',{params:{path:{trace_id}}}))
  focus.value=span_id || steps.value[0].span_id
  if(!selected.value) error.value='此证据步骤已过期，下面显示当前仍可查的步骤。'
}
function openEvidence(trace_id:string,span_id=''){
  void run(()=>inspect(trace_id,span_id))
}
// A deep link may change while the list or the previous trace is loading.
// Keep only the latest selection and load it once the current action completes.
watch([read, () => route.query.trace, () => route.query.span], ([ok, trace, span], _, onCleanup) => {
  if (!ok) return
  const show = () => run(async () => {
    traces.value = []
    if (typeof trace === 'string' && /^[a-f0-9]{32}$/.test(trace)) {
      filter.value = { ...defaults(), q: trace }
      await inspect(trace, typeof span === 'string' ? span : '')
      await load({ ...filter.value })
    } else {
      steps.value = []
      filter.value = defaults()
      await load()
    }
  })
  if (!busy.value) void show()
  else {
    const stop = watch(busy, pending => {
      if (!pending) {
        stop()
        void show()
      }
    })
    onCleanup(stop)
  }
}, { immediate: true })
function flag(){
  const s=selected.value
  if(!s) return
  void run(async()=>{
    const result=await unwrap(api.POST('/api/v1/lens/signals',{
      body:{trace_id:s.trace_id,span_id:s.span_id,category:category.value}
    }))
    flagged.value=result.id
    notice.value='已登记信号 #'+result.id
  })
}
function saveCase(){
  caseId.value=steps.value[0].trace_id
  tab.value='提示词与评测'
}
function upload(){
  void run(async()=>{
    const data=file.value?.files?.[0]
    if(!data || data.size>2*1024*1024) throw new Error('请选择 2 MiB 以内的 OTLP JSON 文件')
    const response=await fetch('/api/v1/lens/v1/traces',{method:'POST',body:data,
      headers:{Authorization:'Bearer '+accessToken(),'Content-Type':'application/json'}})
    if(!response.ok) throw new Error((await response.json()).detail ?? '导入失败')
    steps.value=[]
    filter.value=defaults()
    await load()
    if(file.value) file.value.value=''
    notice.value='追踪文件已接收，列表已刷新'
  })
}
</script>

<template>
  <section class="lens flex flex-col text-sm">
    <header class="line">
      <div class="grow"><h1>Lens 开发者</h1><p class="text-muted-foreground">从运行记录定位异常，验证提示词和模型变更。</p></div>
      <RouterLink to="/admin/lens-insights">查看用量洞察 →</RouterLink>
    </header>
    <nav v-if="read" class="switch" aria-label="开发者视图">
      <button v-for="item in sections" :key="item" :disabled="busy" :aria-pressed="tab===item" @click="tab=item">{{item}}</button>
    </nav>
    <template v-if="read && tab==='追踪与步骤'">
      <div class="work-panel box">
        <div class="line" v-if="records.length">
          <label class="grow">个人套餐调用
            <select :value="receipt?.id||''" @change="inspectPlan">
              <option value="">选择调用，查看完整追踪</option>
              <option v-for="r in records.filter(x=>x.link)" :key="r.id" :value="r.id">{{when(r.start)}} · {{r.model}} · {{reason(r)}}</option>
            </select>
          </label>
          <template v-if="receipt">
            <RouterLink :to="paths.usage(receipt.channel,receipt.id)">用量与计费明细</RouterLink>
            <RouterLink :to="'/admin/lens?trace='+(activeTrace===receipt.id?receipt.link:receipt.id)">{{activeTrace===receipt.id?'网关请求':'完整链路'}}</RouterLink>
          </template>
        </div>
        <form class="line" @submit.prevent="search()">
          <label>时间范围<select v-model="filter.hours"><option v-for="n in [1,24,168,336]" :key="n" :value="n">近 {{ n>=24 ? n/24+' 天' : '1 小时' }}</option></select></label>
          <label>模型<input v-model.trim="filter.model" maxlength="256" placeholder="全部模型" /></label>
          <label class="grow">追踪编号或会话摘要<input v-model.trim="filter.q" maxlength="32" :required="filter.session_only" :pattern="filter.session_only ? '[a-f0-9]{16}' : '[a-f0-9]{1,32}'" placeholder="追踪前缀或完整会话摘要" /></label>
          <label class="check"><input v-model="filter.session_only" type="checkbox" />精确匹配会话</label>
          <label class="check"><input v-model="filter.errors" type="checkbox" />仅看失败</label>
          <SButton type="submit" :loading="busy" :disabled="busy">查询追踪</SButton>
          <SButton type="button" variant="outline" :disabled="busy" @click="reset">重置</SButton>
        </form>
        <div v-if="saved" class="line">
          <a :href="router.resolve({path:'/admin/lens',query:{trace:saved.split(':')[0],span:saved.split(':')[1]}}).href">恢复取证视图</a>
          <span class="hint">打开时重新校验权限及保留期限。</span>
          <SButton size="sm" variant="ghost" :disabled="busy" @click="remember('')">删除取证视图</SButton>
        </div>
        <details v-if="manage">
          <summary>接入智能体追踪</summary>
          <p>使用员工管理权限的 Bearer 令牌，向以下地址推送 OTLP/HTTP。支持 JSON、Protobuf 和 gzip。</p>
          <code>{{endpoint}}</code>
          <p>需要关联上游步骤时，由采集端在同一追踪中附上网关追踪页的租户摘要（gateway.tenant_ref）与请求摘要（gateway.trace_ref）。系统会核验两者归属。</p>
          <form class="line" @submit.prevent="upload">
            <label class="grow">本地 OTLP JSON<input ref="file" type="file" accept=".json,application/json" required /></label>
            <SButton type="submit" variant="outline" :disabled="busy">导入追踪</SButton>
          </form>
        </details>
        <p class="hint">近 14 天的网关请求及 OTel 步骤。仅保留消息角色与运行指标，正文和工具参数不入库。</p>
      </div>
      <nav v-if="activeTrace && selected" class="line evidence-path" aria-label="取证层级">
        <SButton size="sm" variant="ghost" :disabled="busy" @click="showConversation">会话 {{conversation}}</SButton>
        <span aria-hidden="true">/</span>
        <SButton size="sm" variant="ghost" :disabled="busy" @click="openEvidence(activeTrace)">追踪 {{activeTrace.slice(0,12)}}</SButton>
        <span aria-hidden="true">/</span>
        <span aria-current="step">{{stage(selected.operation)}} · {{selected.span_id}}</span>
        <SButton v-if="viewKey" size="sm" variant="outline" :disabled="busy" @click="remember(activeTrace+':'+selected.span_id)">保存取证视图</SButton>
      </nav>
      <LensReplay :focus="focus" :steps="steps" :manage="can('audit:read')" />
      <p v-if="error" role="alert" class="text-destructive">{{error}}</p>
      <p v-if="notice" role="status" class="text-success">{{notice}}</p>
      <section v-if="steps.length" class="work-panel box" aria-label="步骤时间线">
        <div class="line">
          <div class="grow"><h2>步骤时间线 · {{steps.length}} 步</h2><code>{{steps[0].trace_id}}</code></div>
          <SButton v-if="manage" size="sm" :disabled="busy" @click="saveCase">存入数据集</SButton>
          <SButton size="sm" variant="outline" :disabled="busy" @click="steps=[]; notice=''">收起时间线</SButton>
        </div>
        <div class="flow">
          <button v-for="s in tree" :key="s.span_id" class="step" :aria-pressed="s.span_id===focus" :disabled="busy"
             @click="focus=s.span_id; flagged=undefined; notice=''">
            <span :style="{paddingLeft:Math.min(s.depth,4)*12+'px'}">{{s.detached?'断链 · ':s.depth?'↳ ':''}}{{stage(s.operation)}} · {{s.tool || s.model || s.span_id.slice(0,6)}}</span>
            <span class="track"><i :class="{bad:s.failed}" :style="s.style"></i></span>
            <span :class="{'text-destructive':s.failed}">{{s.failed?'失败':'无报错'}} · {{s.duration_ms==null?'未上报':s.duration_ms+' ms'}}</span>
          </button>
        </div>
        <template v-if="selected">
          <p><code>{{selected.span_id}}</code> · 开始偏移 +{{tree.find(s=>s.span_id===focus)?.offset}} ms · 输入 {{formatTokens(selected.input_tokens)}} / 输出 {{formatTokens(selected.output_tokens)}} Token · 成本 {{cost(selected.cost_micros)}} {{selected.error}}</p>
          <p v-if="selected.roles.length">消息顺序　{{selected.roles.map(r=>roles[r]).join(' → ')}}</p>
          <form v-if="manage" class="line" @submit.prevent="flag">
            <label>信号类型<select v-model="category"><option v-for="(text,key) in categories" :key="key" :value="key">{{text}}</option></select></label>
            <SButton type="submit" size="sm" :disabled="busy">标记信号</SButton>
            <RouterLink v-if="flagged" :to="'/admin/lens-insights?signal='+flagged">转为护栏 →</RouterLink>
          </form>
        </template>
      </section>
      <p v-if="!traces.length && !error" class="hint">{{busy?'正在查询…':'没有匹配的运行记录。可接入 OTLP 或调整筛选条件。'}}</p>
      <div v-else-if="traces.length" class="work-table overflow-x-auto">
        <table aria-label="运行记录"><thead><tr><th>开始时间 / 编号</th><th>来源 / 会话</th><th>模型</th><th>耗时</th><th>步骤</th><th>结果</th><th>操作</th></tr></thead>
          <tbody><tr v-for="t in traces.slice(0,50)" :key="t.source+t.trace_id">
            <td>{{formatTime(new Date(t.at_ms).toISOString())}}<code>{{t.trace_id.slice(0,16)}}</code></td>
            <td>{{t.source==='otel'?'OpenTelemetry':'网关'}}<code>{{t.session_ref}}</code></td>
            <td>{{t.model||'未上报'}}</td><td>{{t.duration_ms==null?'未上报':t.duration_ms+' ms'}}</td><td>{{t.steps}}</td>
            <td :class="t.failures?'text-destructive':'text-success'">{{t.failures?t.failures+' 步失败':'无报错'}}</td>
            <td><SButton variant="ghost" size="sm" :disabled="busy" @click="openEvidence(t.trace_id)">查看步骤</SButton></td>
          </tr></tbody>
        </table>
      </div>
      <div v-if="offset || traces.length>50" class="line">
        <SButton variant="outline" :disabled="busy||!offset" @click="search(applied,offset-50)">上一页</SButton>
        第 {{offset/50+1}} 页
        <SButton variant="outline" :disabled="busy||traces.length<=50||offset>=100000" @click="search(applied,offset+50)">下一页</SButton>
      </div>
    </template>
    <LensReviewPanel v-else-if="read && tab==='信号与调查'" :manage="manage" @inspect="openEvidence" />
    <LensLabPanel v-else-if="read" :manage="manage" :trace="caseId" @clear="caseId=''" @inspect="openEvidence" />
  </section>
</template>

<style>
.lens { min-width:0; overflow-wrap:anywhere }
.lens .line { display:flex; flex-wrap:wrap; align-items:end; gap:12px }
.lens .evidence-path { align-items:center; gap:6px; font-size:13px }
.lens .line > * { min-width:0; max-width:100% }
.lens header.line { align-items:center }
.lens .switch { display:flex; gap:clamp(12px,3vw,32px); border-bottom:1px solid hsl(var(--border)) }
.lens .switch button { padding:0 0 11px; border-bottom:2px solid transparent; font-weight:550 }
.lens .switch button[aria-pressed=true] { color:hsl(var(--primary)); border-color:currentColor }
.lens .hint,.lens code,.lens small { color:hsl(var(--muted-foreground)); font-size:12px }
.lens .box { padding:18px; display:grid; gap:14px; grid-template-columns:minmax(0,1fr) }
.lens h2 { font-weight:600; font-size:16px }
.lens summary { cursor:pointer; font-weight:550 }
.lens details[open] > summary,.lens details[open] > p { margin-bottom:10px }
.lens label { display:grid; gap:5px; font-size:13px; min-width:0 }
.lens label.check { display:flex; align-items:center; height:36px }
.lens input:not([type=checkbox]),.lens textarea,.lens select {
  background:white; border:1px solid hsl(var(--input)); padding:7px 9px; border-radius:7px; min-width:0;
  max-width:100%; width:100%; font-size:14px; min-height:36px
}
.lens table { width:100%; border-spacing:0 }
.lens td { white-space:nowrap }
.lens td code { display:block }
.lens a { color:hsl(var(--primary)); font-weight:550 }
.lens .flow { max-height:350px; overflow:auto }
.lens .step { display:grid; width:100%; text-align:left; gap:14px; padding:9px; grid-template-columns:minmax(140px,1fr) 2fr 130px; align-items:center; border-radius:6px }
.lens .step[aria-pressed=true],.lens .step:hover { background:var(--tint) }
.lens .step span:last-child { text-align:right; font-variant-numeric:tabular-nums }
.lens .track { height:9px; position:relative; border-radius:4px; background:hsl(var(--muted)) }
.lens .track i { height:100%; min-width:3px; border-radius:4px; position:absolute; background:hsl(var(--primary)) }
.lens .track i.bad { background:hsl(var(--destructive)) }
@media(max-width:640px){
  .lens .box { padding:13px }
  .lens .step { grid-template-columns:1fr auto; font-size:12px; gap:6px }
  .lens .track { grid-row:2; grid-column:1/-1 }
  .lens .line { gap:9px }
  .lens .line > label { flex:1 1 130px }
  .lens .switch { font-size:13px }
}
</style>
