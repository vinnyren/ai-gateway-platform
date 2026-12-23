<script setup lang="ts">
import { computed, defineAsyncComponent, ref } from 'vue'
import { useRoute } from 'vue-router'
import { topics } from './featureGuide'
import { useStaff } from './staff/perms'
import { pageGuides } from './pageGuides'
const WorkflowSteps = defineAsyncComponent(() => import('./WorkflowSteps.vue'))
const boundaries:Record<string,string>={兼容:'需联调',沙箱:'沙箱',外验:'需集群验收',隔离:'内部演练'}
const props=defineProps<{path:string; menus: ReadonlyMap<string,string>}>()
const {can}=useStaff()
const route=useRoute()
const open=ref(!!route.query.topic || !!route.query.flow)
const sections=computed(()=>topics.filter(([,,,page,scope])=>'/admin/'+page===props.path&&(scope!=='隔离'||can('channel:manage_experiment'))))
const focus=computed(()=>sections.value.find(s=>s[0]===route.query.topic))
const guide=computed(()=>pageGuides[props.path.replace(/^\/admin\//,'')])
</script>
<template>
  <details v-if="guide" class="help" :open="open" @toggle="open=($event.target as HTMLDetailsElement).open">
    <summary>操作说明</summary>
    <div v-if="open">
      <section v-if="focus" class="rounded bg-muted p-3"><strong>{{focus[0]}} · {{focus[1]}}</strong><p>{{focus[5]}}</p></section>
      <section><strong>如何操作</strong><p>{{guide[0]}}</p></section>
      <section><strong>影响与核对</strong><p>{{guide[1]}}</p></section>
      <WorkflowSteps :menus="menus" :experiments="can('channel:manage_experiment')" />
      <dl v-if="sections.length">
        <div v-for="[id,name,,,scope,description] in sections" :key="id" class="topic">
          <dt>{{name}}<small>{{id}}</small><small v-if="boundaries[scope]" class="scope">{{boundaries[scope]}}</small></dt>
          <dd>{{description}}</dd>
        </div>
      </dl>
    </div>
  </details>
</template>
<style scoped>
.help{font-size:13px; margin-bottom:0;color:hsl(var(--muted-foreground))}
summary{width:max-content;display:flex;align-items:center;gap:7px;cursor:pointer;color:var(--ink);font-weight:550}
summary::before{content:'?';font:600 11px/15px system-ui;width:17px;height:17px;text-align:center;border-radius:50%;border:1px solid currentColor}
summary::after{content:'';width:6px;height:6px;border:solid currentColor;border-width:0 1.5px 1.5px 0;transform:rotate(45deg);margin:-3px 0 0 2px}
details[open] summary::after{transform:rotate(225deg);margin-top:2px}
.help>div{background:hsl(var(--card,0 0% 100%));border:1px solid hsl(var(--border));border-radius:9px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));padding:14px 18px;gap:24px;margin-top:10px;line-height:1.7}
strong{color:var(--ink);font-weight:600}
p{margin-top:4px}
dl{grid-column:1/-1;border-top:1px solid hsl(var(--border))}
.topic{display:grid;gap:8px 16px;grid-template-columns:minmax(180px,24%) minmax(0,1fr);padding:10px 0;border-bottom:1px solid hsl(var(--border))}
.topic:last-child{border-bottom:none;padding-bottom:0}
dt{color:var(--ink);font-weight:550;overflow-wrap:anywhere}
small{font-weight:400;margin-left:8px;color:hsl(var(--muted-foreground));white-space:nowrap}
.scope{display:inline-block;padding:1px 5px;border-radius:4px;background:hsl(var(--muted));color:hsl(var(--foreground));font-size:11px}
@media(max-width:760px){.topic,.help>div{grid-template-columns:minmax(0,1fr);gap:10px}}
</style>
