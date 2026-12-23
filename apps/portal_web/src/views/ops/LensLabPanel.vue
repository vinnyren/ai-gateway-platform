<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api, unwrap, type Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { cost, useLensAction } from './lens'

const props = defineProps<{ manage:boolean; trace:string }>()
const emit = defineEmits<{ clear:[]; inspect:[trace:string] }>()
const { busy, run, error, notice } = useLensAction()
const lab = ref<Schemas['LensLab']>()
const prompt = ref<Schemas['PromptDraft']>({name:'',model:'',temperature:0,template:'{{input}}'})
const testInput = ref('')
const preview = computed(()=>prompt.value.template.replaceAll('{{input}}',()=>testInput.value))
const sample = ref<Schemas['CaseDraft']>({dataset:'',sample:'',expected:''})
const baseline = ref(0)
const candidate = ref(0)
const quality = ref(100)
const latency = ref('')
const budget = ref('')
const online = ref(false)
const sha = ref('')
const gate = ref<Schemas['LensGate']>()
function verify(){
  void run(async()=>{
    gate.value=undefined
    gate.value=await unwrap(api.GET('/api/v1/lens/gates/{sha}',{params:{
      path:{sha:sha.value},
      query:{dataset:sample.value.dataset,baseline_id:baseline.value,min_quality:quality.value,
        max_p95_ms:Number(latency.value),max_cost_micros:Number(budget.value)}
    }}))
  })
}
function verifyLive(p:Schemas['LensPrompt']){
  void run(async()=>{
    const live=await unwrap(api.GET('/api/v1/lens/prompts/{name}/live',{params:{path:{name:p.name}}}))
    notice.value='线上读取结果为 '+title(live)
    await load()
  })
}
const sets = computed(()=>Array.from(new Set(lab.value?.cases.map(c=>c.dataset))))
const cases = computed(()=>lab.value?.cases.filter(c=>c.dataset===sample.value.dataset)??[])
const arms = ['baseline','candidate'] as const
type Arm = typeof arms[number]
const sides = {baseline:'基线',candidate:'候选'}
const answers = ref<Record<number, Record<Arm,{answer:string;duration:string;cost:string}>>>({})
const active = (p:Schemas['LensPrompt'])=>lab.value?.prompts.find(q=>q.name===p.name&&q.active)
const title = (p:Schemas['LensPrompt'])=>'#'+p.id+' · '+p.name+' v'+p.version+' / '+p.model
watch([sha,quality,latency,budget,baseline,()=>sample.value.dataset],()=>{gate.value=undefined})
const ready = computed(()=>!!baseline.value&&!!candidate.value&&baseline.value!==candidate.value&&cases.value.length>0)
async function load(){
  const data=await unwrap(api.GET('/api/v1/lens/lab'))
  lab.value=data
  for(const c of data.cases){
    answers.value[c.id]??={baseline:{answer:'',duration:'',cost:''},candidate:{answer:'',duration:'',cost:''}}
  }
  if(!sample.value.dataset) sample.value.dataset=sets.value[0]??''
  if(!baseline.value) baseline.value=(data.prompts.find(p=>p.active)??data.prompts.at(-1))?.id??0
  if(!candidate.value) candidate.value=data.prompts.find(p=>p.id!==baseline.value)?.id??0
}
onMounted(()=>run(load))
function draft(){
  void run(async()=>{
    const result=await unwrap(api.POST('/api/v1/lens/prompts',{body:prompt.value}))
    notice.value='已创建版本 #'+result.id
    await load()
  })
}
function copy(p:Schemas['LensPrompt']){
  prompt.value={name:p.name,model:p.model,temperature:p.temperature,template:p.template}
  notice.value='已载入版本 #'+p.id+'，保存将创建新版本'
}
async function publish(p:Schemas['LensPrompt']){
  await unwrap(api.POST('/api/v1/lens/releases',{body:{prompt_id:p.id,previous_id:active(p)?.id??null}}))
  await load()
  notice.value=p.name+' 已切换至 v'+p.version
}
function save(){
  void run(async()=>{
    const result=await unwrap(api.POST('/api/v1/lens/cases',{body:{...sample.value,trace_id:props.trace||null}}))
    notice.value='已加入样例 #'+result.id
    sample.value.sample=sample.value.expected=''
    emit('clear')
    await load()
  })
}
function answer(id:number,arm:Arm):Schemas['LensAnswer']{
  const a=answers.value[id][arm]
  return {answer:a.answer,duration_ms:Number(a.duration),cost_micros:a.cost===''?null:Number(a.cost)}
}
async function evaluate(){
  const body:Schemas['LensExperiment']={
    dataset:sample.value.dataset, baseline_id:baseline.value,candidate_id:candidate.value,
    min_quality:quality.value,max_p95_ms:latency.value===''?null:Number(latency.value),
    max_cost_micros:budget.value===''?null:Number(budget.value),
    mode:online.value?'gateway':'offline',
    pairs:online.value?[]:cases.value.map(c=>({case_id:c.id,baseline:answer(c.id,'baseline'),candidate:answer(c.id,'candidate')}))
  }
  const result=await unwrap(api.POST('/api/v1/lens/evaluations',{body}))
  notice.value='评测 #'+result.id+(result.report.passed?' 通过门禁':' 未通过门禁')
  await load()
}
</script>

<template>
  <div class="line">
    <p class="hint grow">请仅录入合成样例与可供员工查看的模板。不得包含凭证、个人信息或客户正文。</p>
    <SButton variant="outline" size="sm" :loading="busy" @click="run(load)">刷新实验室</SButton>
  </div>
  <p v-if="error" class="text-destructive" role="alert">{{error}}</p>
  <p v-if="notice" role="status">{{notice}}</p>
  <section v-if="manage" class="work-panel box">
    <h2>添加评测样例</h2>
    <p v-if="trace">关联追踪 <code>{{trace}}</code>。只保存编号，请另填合成输入。<SButton size="sm" variant="ghost" @click="emit('clear')">移除关联</SButton></p>
    <form class="line" @submit.prevent="save">
      <label>数据集<input v-model.trim="sample.dataset" required list="existing-sets" maxlength="96" placeholder="选择或新建" /></label>
      <datalist id="existing-sets"><option v-for="name in sets" :key="name" :value="name" /></datalist>
      <label class="grow">合成输入<input v-model.trim="sample.sample" required maxlength="1024" /></label>
      <label class="grow">预期答案<input v-model.trim="sample.expected" required maxlength="1024" /></label>
      <SButton type="submit" :disabled="busy">添加样例</SButton>
    </form>
  </section>
  <section class="work-panel box">
    <h2>提示词版本</h2>
    <form v-if="manage" class="draft" @submit.prevent="draft">
      <div class="line">
        <label class="grow">提示词名称<input v-model.trim="prompt.name" required maxlength="96" placeholder="同名自动递增版本" /></label>
        <label class="grow">模型 ID<input v-model.trim="prompt.model" required maxlength="96" list="lens-models" /></label>
        <datalist id="lens-models"><option v-for="model in lab?.gateway_models" :key="model" :value="model" /></datalist>
        <label>温度<input v-model.number="prompt.temperature" type="number" min="0" max="2" step="0.01" required /></label>
      </div>
      <label><span>提示词模板（保留 <code v-pre>{{input}}</code> 占位符）</span>
        <textarea v-model="prompt.template" maxlength="4096" required rows="2" />
      </label>
      <div class="line">
        <label class="grow">预览输入<input v-model="testInput" maxlength="1024" placeholder="本地预览，不调用网关" /></label>
        <SButton type="submit" :disabled="busy||!prompt.template.includes('{{input}}')">保存新版本</SButton>
      </div>
      <pre v-if="testInput">{{preview}}</pre>
    </form>
    <p class="hint">发布后，按名称读取线上提示词的应用会获取所选版本。可从最近 1,000 个版本选择回滚目标。</p>
    <p v-if="!lab?.prompts.length">暂无版本。保存两个版本后即可配对评测。</p>
    <div v-else class="work-table overflow-x-auto">
      <table aria-label="提示词版本"><thead><tr><th>版本 / 模型</th><th>模板</th><th>温度</th><th>状态</th><th v-if="manage">操作</th></tr></thead>
        <tbody><tr v-for="p in lab.prompts" :key="p.id">
          <td>{{title(p)}}<code>{{formatTime(p.created_at)}}</code></td>
          <td><div class="text-block">{{p.template}}</div></td><td>{{p.temperature}}</td>
          <td :class="{'text-success':p.active}">{{p.active?'线上生效':'未启用'}}</td>
          <td v-if="manage">
            <SButton size="sm" variant="ghost" :disabled="busy" @click="copy(p)">载入模板</SButton>
            <SButton v-if="p.active" size="sm" variant="ghost" :disabled="busy" @click="verifyLive(p)">核对线上版本</SButton>
            <ActionDialog v-else :label="(active(p)?.version??0)>p.version?'回滚版本':'发布版本'"
              :description="'将 '+p.name+' 切换到 v'+p.version+'，模型 '+p.model+'。下次读取线上模板时生效。'"
              :field="null" :disabled="busy" :action="()=>publish(p)" />
          </td>
        </tr></tbody>
      </table>
    </div>
  </section>
  <section class="work-panel box">
    <h2>数据集与配对评测</h2>
    <p class="hint">提供最近 100 个数据集，每组最多 100 个样例。</p>
    <div class="line">
      <label>评测数据集<select v-model="sample.dataset"><option v-for="name in sets" :key="name" :value="name">{{name}}</option></select></label>
      <template v-if="manage">
        <label>基线版本<select v-model="baseline"><option v-for="p in lab?.prompts" :key="p.id" :value="p.id">{{title(p)}}</option></select></label>
        <label>候选版本<select v-model="candidate"><option v-for="p in lab?.prompts" :key="p.id" :value="p.id">{{title(p)}}</option></select></label>
        <label v-if="lab?.gateway_models.length" class="check"><input v-model="online" type="checkbox" />通过网关运行</label>
      </template>
    </div>
    <p v-if="!cases.length" class="hint">请选择包含样例的数据集。</p>
    <p v-else-if="!online" class="hint">离线模式使用两组实测结果。答案去除首尾空白后逐字比较，成本按微元填写，未知请留空。只存评分、错例编号和汇总指标。</p>
    <p v-else>在线评测每条样例分别调用基线与候选模型，最多 20 条。可用模型为 {{lab?.gateway_models.join('、')}}。</p>
    <form class="draft" @submit.prevent="!online && ready && run(evaluate)">
      <div v-for="c in cases" :key="c.id" class="sample">
        <p><strong>#{{c.id}} · {{c.sample}}</strong> → {{c.expected}}
          <SButton v-if="c.trace_id" size="sm" variant="ghost" @click="emit('inspect',c.trace_id)">关联追踪</SButton>
        </p>
        <template v-if="manage && !online">
          <div v-for="side in arms" :key="side" class="line">
            <label class="grow">{{sides[side]}}答案<input v-model="answers[c.id][side].answer" required maxlength="4096" /></label>
            <label>{{sides[side]}}耗时（ms）<input v-model="answers[c.id][side].duration" type="number" min="0" max="86400000" required /></label>
            <label>{{sides[side]}}成本（微元）<input v-model="answers[c.id][side].cost" type="number" min="0" max="1000000000000" /></label>
          </div>
        </template>
      </div>
      <div v-if="manage" class="line">
        <label>最低正确率（%）<input v-model.number="quality" type="number" min="0" max="100" required /></label>
        <label>P95 上限（ms）<input v-model="latency" type="number" min="1" max="86400000" placeholder="不限" /></label>
        <label>总成本上限（微元）<input v-model="budget" type="number" min="0" max="100000000000000" placeholder="不限" /></label>
        <SButton v-if="!online" type="submit" :disabled="!ready||busy">运行评测</SButton>
        <ActionDialog v-else label="在线评测" :disabled="!ready||busy||cases.length>20" :field="null" :action="evaluate"
          :description="'将发送合成样例和模板，使用专用预算令牌，预计 '+cases.length*2+' 次计费调用。'" />
      </div>
    </form>
    <p class="hint">候选正确率还须达到基线。设置成本上限后，缺失成本的评测不能通过门禁。</p>
  </section>
  <section class="work-panel box">
    <h2>最近评测与 PR 门禁</h2>
    <form v-if="manage" class="draft" @submit.prevent="verify">
      <p class="hint">门禁只认可名为 pr-提交哈希 的最新候选版本的在线评测。先在上方选择基线、数据集，并填写正确率、P95 和成本三个阈值。此处仅查询，未匹配时拒绝通过。</p>
      <div class="line">
        <label class="grow">PR 提交哈希<input v-model.trim="sha" required pattern="[0-9a-f]{40}" maxlength="40" placeholder="40 位小写十六进制" /></label>
        <SButton type="submit" variant="outline" :disabled="busy||!baseline||!cases.length||latency===''||budget===''">检查 PR 门禁</SButton>
      </div>
      <p v-if="gate" role="status" :class="gate.passed?'text-success':'text-destructive'">
        {{gate.passed?'PR 检查通过':'PR 检查未通过'}} {{gate.reasons.join('、')}} {{gate.evaluation_id?' · 评测 #'+gate.evaluation_id:''}}
      </p>
    </form>
    <p v-if="!lab?.runs.length" class="hint">运行评测后可在这里比较正确率、延迟和成本。</p>
    <details v-for="(item,index) in lab?.runs" :key="item.id" :open="index===0">
      <summary>#{{item.id}} · {{item.dataset}} · {{item.mode==='gateway'?'在线':'离线'}} · {{formatTime(item.created_at)}}
        <span :class="item.report.passed?'text-success':'text-destructive'">{{item.report.passed?'通过门禁':'未通过门禁'}}</span>
      </summary>
      <p>{{item.report.reasons.join('、')}} · {{item.report.case_ids.length}} 个样例 · 最低正确率 {{item.report.min_quality}}% · P95 上限 {{item.report.max_p95_ms??'不限'}} · 成本上限 {{item.report.max_cost_micros==null?'不限':cost(item.report.max_cost_micros)}}</p>
      <div class="work-table overflow-x-auto">
        <table aria-label="评测对比"><thead><tr><th>版本</th><th>模型</th><th>正确率</th><th>P95</th><th>总成本</th><th>错例编号</th></tr></thead>
          <tbody><tr v-for="side in arms" :key="side">
            <td>{{sides[side]}} #{{side==='baseline'?item.baseline_id:item.candidate_id}}</td>
            <td>{{item.report[side].model}}</td><td>{{item.report[side].quality}}%</td>
            <td>{{item.report[side].p95_ms}} ms</td><td>{{cost(item.report[side].cost_micros)}}</td>
            <td>{{item.report[side].misses.join('、')||'无'}}</td>
          </tr></tbody>
        </table>
      </div>
    </details>
  </section>
</template>
<style scoped>
.draft,.sample { display:grid; grid-template-columns:minmax(0,1fr); gap:12px }
.sample { padding-block:10px; border-top:1px solid hsl(var(--border)) }
.text-block, pre { min-width:150px; max-width:420px; white-space:pre-wrap; overflow-wrap:anywhere }
pre { max-width:100% }
</style>
