<script setup lang="ts">
import ReplayCoverage from './ReplayCoverage.vue'
import {computed,ref,watch} from 'vue'
import {useQuery} from '@tanstack/vue-query'
import {api,errorText,unwrap,type Schemas} from '../../api/client'
import {formatMicros} from '../../format'
import {useStaff} from '../../staff/perms'

export type WindowDraft = {start:string;end:string;selected:boolean;orgs:string[]}
const draft=defineModel<WindowDraft>({required:true})
const props=defineProps<{base:number;content:Record<string,unknown>|null}>()
const {can}=useStaff()
const filter=ref('')
const orgs=useQuery({
  queryKey:['customer-orgs'],
  queryFn:()=>unwrap(api.GET('/api/v1/customer-orgs')),
  enabled:computed(()=>can('customer_org:read')&&draft.value.selected)
})
const visible=computed(()=>(orgs.data.value??[]).filter(row=>(row.name+' '+row.id).includes(filter.value)))
const ratio = ref(10)
const count = computed(() => orgs.data.value?.length ?? 0)
const size = computed(() => Math.ceil(count.value * ratio.value / 100))
function selectCohort() {
  // 按不可变组织编号生成可复核的名单，发布仍按审批时的显式组织集合执行。
  draft.value.orgs = (orgs.data.value ?? []).map(o=>o.id).sort().slice(0,size.value)
  filter.value = ''
}
const result = ref<Schemas['Replay']>()
const busy = ref(false)
const failure = ref('')
let revision=0
watch([draft,props],()=>{
  revision++
  result.value=undefined
  failure.value=''
  busy.value=false
},{deep:true})
async function preview() {
  if (!props.content || (draft.value.selected && !draft.value.orgs.length)) return
  const version=++revision
  busy.value=true
  result.value=undefined
  failure.value=''
  try {
    const report=await unwrap(api.POST('/api/v1/price-books/impact',{body:{
      content:props.content, release:{base:props.base, orgs:draft.value.selected ? draft.value.orgs : []}
    }}))
    if (version===revision) result.value=report
  } catch(e) {
    if (version===revision) failure.value=errorText(e)
  } finally {
    if (version===revision) busy.value=false
  }
}
</script>
<template>
  <fieldset class="scope">
    <legend>发布范围与时间</legend>
    <label>适用组织<select v-model="draft.selected">
      <option :value="false">全部组织</option><option v-if="can('customer_org:read')" :value="true">指定组织灰度</option>
    </select></label>
    <label>生效时间（北京）<input v-model="draft.start" type="datetime-local"/></label>
    <label>自动回退时间（北京）<input v-model="draft.end" type="datetime-local"/></label>
    <template v-if="draft.selected">
      <label>按组织数灰度（%）<input type="number" v-model.number="ratio" min="1" max="99" step="1"/></label>
      <div class="self-end">
        <SButton type="button" variant="outline" :disabled="!Number.isInteger(ratio)||ratio<1||ratio>99||size>=count||count>=500" @click="selectCohort">按比例选取</SButton>
      </div>
      <p class="full" v-if="count>=500">组织列表达到 500 家显示上限，请按明确名单勾选。</p>
      <p class="full" v-else>共 {{count}} 家组织，按编号排序并向上取整，选取后将替换当前名单。至少保留一家对照组织。已选 {{draft.orgs.length}} 家，实际占比 {{count?(draft.orgs.length*100/count).toFixed(1):0}}%。</p>
      <label class="full">筛选客户组织（已选 {{draft.orgs.length}} 家）<input v-model.trim="filter" type="search" placeholder="名称或组织编号"/></label>
      <SAlert v-if="orgs.error.value" class="full" color="destructive" :description="errorText(orgs.error.value)"/>
      <div v-else class="full choices">
        <label v-for="row in visible" :key="row.id"><input type="checkbox" v-model="draft.orgs" :value="row.id"/>{{row.name}} · {{row.id.slice(0,8)}}</label>
        <span v-if="!visible.length">{{orgs.isPending.value?'正在加载组织':'没有匹配的组织，请调整筛选条件。'}}</span>
      </div>
    </template>
    <section v-if="can('ledger:read')" class="full" aria-label="调价影响">
      <SButton type="button" variant="outline" :disabled="!content || (draft.selected && !draft.orgs.length)" :loading="busy" @click="preview">回放调价影响</SButton>
      <p>按当前范围重算近 30 天已结算用量。按量保留现金计价，扣点按新规则折元，不写账。</p>
      <p v-if="failure" role="alert">{{failure}}</p>
      <div v-if="result" role="status">
        <strong>受影响组织 {{result.affected_customers}} / {{result.sampled_customers}} 家 · 变价 {{result.affected_calls}} / {{result.matched}} 笔</strong>
        <p>历史 {{formatMicros(result.original_micros)}} · 草稿 {{formatMicros(result.projected_micros)}} · 收入差额 {{formatMicros(result.projected_micros-result.original_micros)}}</p>
        <p>排除套餐 {{result.excluded_plan}} 笔、缺价 {{result.missing_price}} 笔。{{result.matched?'':'暂无可比用量。'}}</p>
        <ReplayCoverage :report="result" />
        <p v-if="result.ledger_mismatch" class="text-destructive">有 {{result.ledger_mismatch}} 笔与原账不符，请先核对。</p>
      </div>
    </section>
    <p class="full">留空表示复核通过后生效、持续有效。到达回退时间后恢复本次发布前的全量版本。新审批通过后会替换原有发布安排，在途调用沿用开始时的版本。</p>
  </fieldset>
</template>
<style scoped>
.scope {min-width:0;display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(min(175px,100%),1fr));font-size:13px}
legend {font-weight:600;margin-bottom:8px}
label {min-width:0}
input:not([type=checkbox]),select {margin-top:4px;border:1px solid hsl(var(--input));border-radius:6px;width:100%;min-width:0;display:block;padding:7px;background:hsl(var(--background))}
.full {grid-column:1/-1}
.choices {max-height:9rem;overflow:auto;display:grid;gap:6px}
.choices label {display:flex;align-items:center;gap:8px;overflow-wrap:anywhere}
p {color:hsl(var(--muted-foreground))}
</style>
