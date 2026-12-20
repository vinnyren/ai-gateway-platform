<script setup lang="ts">
import {computed,ref} from 'vue'
import {useQuery} from '@tanstack/vue-query'
import {api,errorText,unwrap} from '../../api/client'
import {useStaff} from '../../staff/perms'

export type WindowDraft = {start:string;end:string;selected:boolean;orgs:string[]}
const draft=defineModel<WindowDraft>({required:true})
const {can}=useStaff()
const filter=ref('')
const orgs=useQuery({
  queryKey:['customer-orgs'],
  queryFn:()=>unwrap(api.GET('/api/v1/customer-orgs')),
  enabled:computed(()=>can('customer_org:read')&&draft.value.selected)
})
const visible=computed(()=>(orgs.data.value??[]).filter(row=>(row.name+' '+row.id).includes(filter.value)))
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
      <label class="full">筛选客户组织（已选 {{draft.orgs.length}} 家）<input v-model.trim="filter" type="search" placeholder="名称或组织编号"/></label>
      <SAlert v-if="orgs.error.value" class="full" color="destructive" :description="errorText(orgs.error.value)"/>
      <div v-else class="full choices">
        <label v-for="row in visible" :key="row.id"><input type="checkbox" v-model="draft.orgs" :value="row.id"/>{{row.name}} · {{row.id.slice(0,8)}}</label>
        <span v-if="!visible.length">{{orgs.isPending.value?'正在加载组织':'没有匹配的组织，请调整筛选条件。'}}</span>
      </div>
    </template>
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
