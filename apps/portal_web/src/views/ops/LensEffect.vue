<script setup lang="ts">
import { computed,ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api,unwrap,errorText,type Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
const props=defineProps<{id:string;manage:boolean}>()
const enabled=ref(false)
const params={path:{approval_id:props.id}}
const query=useQuery({queryKey:['lens-effect',props.id],enabled,
  queryFn:()=>unwrap(api.GET('/api/v1/lens/intelligence/effects/{approval_id}',{params}))})
const board=query.data
const snapshot=computed(()=>board.value?.current)
function rows(w:Schemas['LensWindow']){
  const value=(n?:number|null)=>n==null?'—':Number(n.toFixed(2))
  return [w.calls,w.rejected,w.failed,value(w.p95),value(w.cost),w.priced+' / '+w.metered,value(w.quality),value(w.reviewed)]
}
const names=['入口调用','护栏拒绝','其余失败','P95 毫秒','次均成本（微元）','有成本 / 计量','候选评测分','人工标注分']
async function save(reason:string){
  await unwrap(api.POST('/api/v1/lens/intelligence/effects/{approval_id}',{params,body:{reason}}))
  await query.refetch()
}
</script>
<template>
  <details class="basis-full min-w-0" @toggle="enabled=($event.target as HTMLDetailsElement).open">
    <summary class="cursor-pointer font-semibold">核查生效结果</summary>
    <div v-if="enabled" class="grid min-w-0 gap-2 pt-3">
      <SAlert v-if="query.error.value" color="destructive" :description="errorText(query.error.value)" />
      <SSpinner v-if="query.isPending.value" />
      <template v-if="snapshot && board">
        <b>{{snapshot.direction}}</b>
        <p>从 {{formatTime(snapshot.start)}} 起对照 · {{formatTime(snapshot.applied_at)}} 下发 · 截至 {{formatTime(snapshot.end)}}{{snapshot.superseded?' · 已被后续版本替换':''}}</p>
        <p>以成功下发为界，前后比较等长窗口，最长各 24 小时。护栏拒绝来自网关错误码，成本和质量的同期变化也可能受流量结构影响。横线表示无样本。</p>
        <SAlert v-if="snapshot.missing.length" color="warning" :description="snapshot.missing.join('、')+'读取失败，请勿按零解读。'" />
        <table class="text-left text-xs tabular-nums" aria-label="护栏效果对照">
          <thead><tr><th>指标</th><th>下发前</th><th>下发后</th></tr></thead>
          <tbody><tr class="border-t" v-for="(key,i) in names" :key="key"><td class="py-1">{{key}}</td>
            <td>{{rows(snapshot.before)[i]}}</td><td>{{rows(snapshot.after)[i]}}</td></tr></tbody>
        </table>
        <div class="flex flex-wrap gap-2">
          <SButton size="sm" variant="ghost" @click="query.refetch()">更新对照</SButton>
          <ActionDialog v-if="manage" label="登记效果复核" :action="save" description="保存提交时重新读取的窗口、缺报项和复核意见。如需回滚，请另行申请审批。" />
        </div>
        <p v-if="!board.history.length">尚未登记效果复核</p>
        <p v-for="entry in board.history" :key="entry.id">
          {{formatTime(entry.created_at)}} · {{entry.actor}} · {{entry.report.direction}} · 拦截 {{entry.report.after.rejected}} 次 · {{entry.reason}}
        </p>
      </template>
    </div>
  </details>
</template>
