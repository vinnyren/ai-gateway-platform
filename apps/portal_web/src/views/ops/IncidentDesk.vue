<script setup lang="ts">
import { ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { useStaff } from '../../staff/perms'
import ActionDialog from '../../staff/ActionDialog.vue'
import { formatTime } from '../../format'

const { can } = useStaff()
const limit = ref(3)
const minutes = ref(30)
const incidents = useQuery({
  queryKey: ['operations-incidents'],
  queryFn: () => unwrap(api.GET('/api/v1/operations/incidents')),
  refetchInterval: 30000
})
async function handle(row: Schemas['Incident'], action: Schemas['IncidentAction']['action'], note: string, value?: number) {
  await unwrap(api.POST('/api/v1/operations/incidents/{incident_id}', {
    params: { path: { incident_id: row.id } }, body: { action, note, value, version: row.version }
  }))
  await incidents.refetch()
}
</script>

<template>
  <details class="ds-panel incidents">
    <summary>任务告警　{{ incidents.data.value?.filter(i => !i.recovered_at && i.state !== '静默中').length ?? '—' }} 项待处理</summary>
    <p class="ds-tip">同一任务连续异常合并为一条。静默仅暂时收起提醒，后续成功上报会自动标记恢复。最近 100 条记录。</p>
    <SAlert v-if="incidents.error.value" color="destructive" :description="errorText(incidents.error.value)" />
    <p class="ds-empty" v-else-if="incidents.data.value?.length === 0">暂无告警</p>
    <article v-for="row in incidents.data.value" :key="row.id" :aria-label="row.label + '告警'">
      <div>
        <strong>{{ row.label }}</strong>　<span :class="{danger: row.state === '严重'}">{{ row.state }}</span>
        <span> · 连续 {{ row.occurrences }} 次 · {{ row.escalate }} 次升级</span>
        <p>{{ row.owner ?? '尚未认领' }} · {{ formatTime(row.opened_at) }} 至 {{ formatTime(row.recovered_at ?? row.last_at) }}</p>
        <p v-if="row.state === '静默中'">静默至 {{ formatTime(row.muted_until) }}</p>
        <p v-if="!row.recovered_at">{{ row.action_hint }}</p>
      </div>
      <div class="ds-actions" v-if="!row.recovered_at && can('maintenance:retry')">
        <ActionDialog v-if="!row.owner" label="认领" :description="row.label" :action="(n:string) => handle(row,'ack',n)" />
        <ActionDialog v-if="row.state !== '静默中'" label="静默" :description="row.label" :action="(n:string) => handle(row,'mute',n,minutes)">
          <label>静默分钟 <input type="number" min="1" max="1440" v-model.number="minutes"/></label>
        </ActionDialog>
        <ActionDialog v-else label="恢复提醒" :description="row.label" :action="(n:string) => handle(row,'resume',n)" />
        <ActionDialog label="升级阈值" :description="row.label + '达到指定连续异常次数时显示严重。'" @open="limit = row.escalate" :action="(n:string) => handle(row,'threshold',n,limit)">
          <label>连续异常次数 <input type="number" min="1" max="100" v-model.number="limit"/></label>
        </ActionDialog>
      </div>
    </article>
  </details>
</template>

<style scoped>
.incidents summary { padding: 14px 18px; cursor:pointer; font-weight:600 }
article { display:flex; gap:16px; justify-content:space-between; align-items:center; flex-wrap:wrap; padding:16px 18px; border-top:1px solid hsl(var(--border)); font-size:14px }
article p { font-size:13px; margin-top:5px; color:hsl(var(--muted-foreground)); overflow-wrap:anywhere }
.danger { color:#b42318 }
input { border:1px solid hsl(var(--border)); padding:6px 10px; border-radius:5px }
</style>
