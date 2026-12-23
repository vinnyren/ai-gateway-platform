<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api, unwrap, type Schemas } from '../../api/client'
import { formatTime } from '../../format'
import { categories, stage, useLensAction } from './lens'
import ActionDialog from '../../staff/ActionDialog.vue'

defineProps<{ manage:boolean }>()
defineEmits<{ inspect:[trace:string,span:string] }>()
const { busy, error, run, notice } = useLensAction()
const rule = ref<Schemas['LensRule']>({hours:24,slow_ms:5000,model:''})
const reviewer = ref('')
const data = ref<Schemas['LensReviews']>()
const flags = ref<Schemas['LensSignal'][]>([])
const valid = () => Number.isInteger(rule.value.hours) && rule.value.hours>=1 && rule.value.hours<=336 &&
  Number.isInteger(rule.value.slow_ms) && rule.value.slow_ms>=1 && rule.value.slow_ms<=86400000
async function load(){
  data.value=await unwrap(api.GET('/api/v1/lens/investigations'))
  flags.value=await unwrap(api.GET('/api/v1/lens/signals'))
}
onMounted(()=>run(load))
async function investigate(){
  const report=await unwrap(api.POST('/api/v1/lens/investigations',{body:{...rule.value,reviewer:reviewer.value||null}}))
  notice.value='已完成调查 #'+report.id+'，复核 '+report.reviewed+' 条追踪'
  await load()
}
function schedule(){
  void run(async()=>{
    const job=await unwrap(api.POST('/api/v1/lens/schedules',{body:rule.value}))
    notice.value='任务 #'+job.id+' 已创建，等待调查进程执行'
    await load()
  })
}
function toggle(job:Schemas['LensSchedule']){
  void run(async()=>{
    await unwrap(api.PATCH('/api/v1/lens/schedules/{job_id}',{params:{path:{job_id:job.id},query:{enabled:!job.enabled}}}))
    await load()
  })
}
</script>
<template>
  <section v-if="manage" class="work-panel box">
    <h2>调查失败模式</h2>
    <p class="hint">在每条追踪中查找失败、超时及同一工具调用至少 3 次的步骤。回查证据后按类型、模型与步骤分组。规则调查每次最多 1,000 条，模型评审最多 20 条。</p>
    <form class="line" @submit.prevent="!reviewer && run(investigate)">
      <label>回看时长（小时）<input v-model.number="rule.hours" type="number" required min="1" max="336" /></label>
      <label>慢调用阈值（毫秒）<input v-model.number="rule.slow_ms" type="number" required min="1" max="86400000" /></label>
      <label>调查模型<input v-model.trim="rule.model" maxlength="96" placeholder="全部模型" /></label>
      <label>评审方式<select v-model="reviewer">
        <option value="">本地规则</option>
        <option v-for="m in data?.reviewers" :key="m" :value="m">{{m}}</option>
      </select></label>
      <SButton v-if="!reviewer" type="submit" :disabled="busy||!valid()">立即调查</SButton>
      <ActionDialog v-else label="模型评审" :field="null" :disabled="busy||!valid()" :action="investigate"
        :description="'通过专用预算令牌调用 '+reviewer+'，最多计费 20 次。仅提交候选编号、步骤类型、耗时及异常标记。'" />
      <SButton type="button" variant="outline" :disabled="busy||!!reviewer||!valid()" @click="schedule">创建定时调查</SButton>
    </form>
    <p class="hint">定时任务按回看时长循环，使用本地规则。需启动独立调查进程。失败 5 分钟后重试。</p>
  </section>
  <div class="line"><span v-if="notice" role="status" class="text-success grow">{{notice}}</span>
    <span v-if="error" role="alert" class="text-destructive grow">{{error}}</span>
    <SButton size="sm" variant="outline" :loading="busy" @click="run(load)">刷新调查</SButton>
  </div>
  <div v-if="data?.schedules.length" class="work-table overflow-x-auto">
    <table aria-label="定时调查"><thead><tr><th>任务</th><th>范围</th><th>周期 / 慢调用</th><th>状态</th><th>下次执行</th><th v-if="manage">操作</th></tr></thead>
      <tbody><tr v-for="job in data.schedules" :key="job.id">
        <td>#{{job.id}}</td><td>{{job.model || '全部模型'}}</td><td>{{job.hours}} 小时 / {{job.slow_ms}} ms</td>
        <td>{{!job.enabled?'已暂停':job.last_failure?'执行失败':Date.parse(job.next_run)<Date.now()-120000?'等待执行，请检查进程':'已启用'}}</td>
        <td>{{job.enabled?formatTime(job.next_run):'—'}}</td>
        <td v-if="manage"><SButton size="sm" variant="ghost" :disabled="busy" @click="toggle(job)">{{job.enabled?'暂停任务':'恢复任务'}}</SButton></td>
      </tr></tbody>
    </table>
  </div>
  <section class="work-panel box">
    <h2>调查发现</h2>
    <p v-if="!data?.investigations.length" class="hint">暂无调查结果。运行一次调查后可查看证据。</p>
    <details v-for="(result,index) in data?.investigations" :key="result.id" :open="index===0">
      <summary>#{{result.id}} · {{formatTime(result.created_at)}} · {{result.model||'全部模型'}} · {{result.reviewed}} 条追踪 / {{result.findings.length}} 组异常</summary>
      <p class="hint">{{result.schedule_id?'定时任务 #'+result.schedule_id:'手动调查'}} · {{result.reviewer||'本地规则'}} · 回看 {{result.hours}} 小时 · 阈值 {{result.slow_ms}} ms · 每组最多列举 5 条证据{{result.truncated?' · 已达上限，缩小范围后重试':''}}</p>
      <p v-if="!result.findings.length">未发现符合条件且可复验的异常。</p>
      <div v-for="(f,i) in result.findings" :key="i" class="line">
        <strong>{{categories[f.category]}} × {{f.occurrences}}</strong> {{f.model}} · {{stage(f.operation)}}
        <SButton v-for="e in f.evidence" :key="e.signal_id" size="sm" variant="ghost" @click="$emit('inspect',e.trace_id,e.span_id)">
          证据 #{{e.signal_id}} {{e.error || (e.duration_ms==null?'':e.duration_ms+' ms')}}
        </SButton>
      </div>
    </details>
  </section>
  <h2>最近信号 · {{flags.length}} 条</h2>
  <p v-if="!flags.length" class="hint">打开追踪时间线标记步骤，或执行调查。</p>
  <div v-else class="work-table overflow-x-auto">
    <table aria-label="信号"><thead><tr><th>编号</th><th>类型 / 时间</th><th>模型</th><th>追踪 / 步骤</th><th>操作</th></tr></thead>
      <tbody><tr v-for="item in flags" :key="item.id">
        <td>#{{item.id}}</td><td>{{categories[item.category]}}<code>{{formatTime(item.created_at)}}</code></td>
        <td>{{item.model||'未上报'}}</td><td><code>{{item.trace_id.slice(0,16)}} / {{item.span_id}}</code></td>
        <td><SButton size="sm" variant="ghost" @click="$emit('inspect',item.trace_id,item.span_id)">查看证据</SButton>
          <RouterLink v-if="manage" :to="'/admin/lens-insights?signal='+item.id">转为护栏</RouterLink>
        </td>
      </tr></tbody>
    </table>
  </div>
</template>
