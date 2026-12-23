<script setup lang="ts">
/** 审批中心（maker-checker）：运营与内控后台共用，列表范围由服务端按权限与数据范围裁剪。 */
import { ref,computed,watch } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, send, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import FieldReview from '../../staff/FieldReview.vue'
import { approvalType, staffStatus, statusColor } from '../../staff/labels'
import { useStaff } from '../../staff/perms'

import { impact } from './lensGuard'

type Approval = Schemas['ApprovalItemOut']
type Status = Schemas['ApprovalStatus']

const queryClient = useQueryClient()
const { me, can } = useStaff()

const typeFilter=ref('department_budget')
const flows=useQuery({
  queryKey:['approval-flows'],
  queryFn:()=>unwrap(api.GET('/api/v1/approval-flows')),
  enabled:computed(()=>can('staff_role:manage'))
})
const policy=computed(()=>flows.data.value?.find(v=>v.kind===typeFilter.value))
const reviewers=ref(1)
const hours=ref(48)
watch(flows.data,options=>{
  if(options?.length&&!options.some(v=>v.kind===typeFilter.value))typeFilter.value=options[0].kind
})
watch(policy,rule=>{
  if(rule){reviewers.value=rule.reviewers;hours.value=rule.review_hours}
},{immediate:true})
async function change(reason:string) {
  if(!policy.value)return
  await send(api.PUT('/api/v1/approval-flows',{body:{...policy.value,reason,reviewers:reviewers.value,review_hours:hours.value}}))
  await flows.refetch()
}
const due=(row:Approval)=>new Date(row.created_at).getTime()+row.review_hours*3600000<Date.now()
const status = ref<Status | 'all'>('pending')
const approvals = useQuery({
  queryKey: ['approvals', status],
  queryFn: () =>
    unwrap(api.GET('/api/v1/approvals', { params: { query: { status: status.value === 'all' ? undefined : status.value } } }))
})

const refresh = () => Promise.all([
  queryClient.invalidateQueries({ queryKey: ['approvals'] }),
  queryClient.invalidateQueries({ queryKey: ['intelligence'] })
])

function guardImpact(a: Approval) {
  if (a.type !== 'lens_guard') return undefined
  const before = a.current as Schemas['LensGuard']
  const change = a.payload as Schemas['LensChange']
  return impact(a.target_id, before.rules, change.rules) + change.summary
}

const path = (a: Approval) => ({ params: { path: { approval_id: a.id } } })

async function approve(a: Approval, note: string) {
  await unwrap(api.POST('/api/v1/approvals/{approval_id}/approve', { ...path(a), body: { note: note || null } }))
  await refresh()
  detail.value = null
}
async function reject(a: Approval, note: string) {
  await unwrap(api.POST('/api/v1/approvals/{approval_id}/reject', { ...path(a), body: { note } }))
  await refresh()
  detail.value = null
}
async function cancel(a: Approval) {
  await unwrap(api.POST('/api/v1/approvals/{approval_id}/cancel', path(a)))
  await refresh()
  detail.value = null
}

const mine = (a: Approval) => a.maker === me.data.value?.subject
const detail = ref<Approval | null>(null)

const loadError = ref('')
async function showDetail(row: Approval) {
  loadError.value = ''
  try {
    // 部门申请人可能仅有本人列表读取权，只有显式审批读取权才额外请求快照。
    detail.value = can('approval:read')
      ? { ...row, ...await unwrap(api.GET('/api/v1/approvals/{approval_id}', path(row))) }
      : row
  } catch (error) {
    loadError.value = errorText(error)
  }
}

const columns = [
  { accessorKey: 'type', header: '类型' },
  { accessorKey: 'reason', header: '申请理由' },
  { accessorKey: 'maker', header: '申请人' },
  { accessorKey: 'created_at', header: '申请时间' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'id', header: '操作' }
]
const tabs = [
  { label: '待审批', value: 'pending' },
  { label: '已批准', value: 'approved' },
  { label: '已生效', value: 'applied' },
  { label: '已驳回', value: 'rejected' },
  { label: '已撤回', value: 'cancelled' },
  { label: '全部', value: 'all' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div>
      <h1 class="text-xl font-semibold">审批中心</h1>
      <p class="text-sm text-muted-foreground">申请人不能审批自己的申请；批准后由系统自动执行并记入审计日志。</p>
    </div>
    <details v-if="can('staff_role:manage')" class="rounded-lg border bg-card p-4 text-sm">
      <summary class="cursor-pointer font-medium">审批节点与时限</summary>
      <p class="my-3 text-muted-foreground">仅影响新申请。所有复核人都必须有对应业务审批权，且与申请人和其他复核人不同。请先确认人员充足。逾期只提醒，不能自动放行。</p>
      <SAlert v-if="flows.isError.value" color="destructive" :description="errorText(flows.error.value)" />
      <div class="flex flex-wrap items-end gap-3">
        <label class="grid gap-1">业务类型<select v-model="typeFilter" class="rounded border bg-background p-2">
          <option v-for="p in flows.data.value" :key="p.kind" :value="p.kind">{{approvalType(p.kind)}}</option>
        </select></label>
        <label class="grid gap-1">复核人数<select v-model.number="reviewers" class="rounded border bg-background p-2">
          <option :value="1">一人复核</option><option :value="2">两人依次复核</option></select></label>
        <label class="grid gap-1">处理时限（小时）<input v-model.number="hours" type="number" min="1" max="720" class="rounded border bg-background p-2" /></label>
        <ActionDialog label="更新审批流程" :action="change" :ready="!!policy && Number.isInteger(hours) && hours>=1 && hours<=720"
          :description="`当前 ${policy?.reviewers} 人、${policy?.review_hours} 小时。新申请改为 ${reviewers} 人、${hours} 小时。`" />
      </div>
    </details>
    <SSelect v-model="status" :items="tabs" class="w-36" aria-label="状态" />
    <SAlert v-if="approvals.isError.value" color="destructive" :description="errorText(approvals.error.value)" />
    <SAlert v-if="loadError" color="destructive" :description="loadError" />
    <STable :columns="columns" :data="approvals.data.value ?? []" :row-key="(row: Approval) => row.id" :multiple="false">
      <template #type="{ row }">
        <div class="flex flex-col">
          <span>{{ approvalType(row.type) }}</span>
          <small v-if="row.status==='pending'" :class="due(row)?'text-amber-700':'text-muted-foreground'">{{row.first_checker?'待终审':row.reviewers===2?'待初审':'单级复核'}} · {{ due(row)?'已逾期':row.review_hours+' 小时内' }}</small>
          <span class="font-mono text-xs text-muted-foreground">{{ row.target_type }} {{ row.target_id.slice(0, 8) }}</span>
        </div>
      </template>
      <template #reason="{ row, value }"><span class="line-clamp-2 text-sm">{{ row.type==='content_access' && row.payload.allow_export ? '【含加密导出】' : '' }}{{ value }}</span></template>
      <template #maker="{ row }">
        <span class="font-mono text-xs">{{ row.maker.slice(0, 8) }}</span>
        <STag v-if="mine(row)" class="ml-1" size="xs" variant="soft" content="我" />
      </template>
      <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
      <template #status="{ value }">
        <STag size="sm" variant="soft" :color="statusColor(String(value))" :content="staffStatus(String(value))" />
      </template>
      <template #id="{ row }">
        <div class="flex gap-1">
          <SButton size="sm" variant="ghost" @click="showDetail(row)">详情</SButton>
          <template v-if="row.status === 'pending'">
            <template v-if="row.can_decide">
              <ActionDialog label="批准" :description="guardImpact(row)" variant="ghost" color="success" field="审批意见" :optional="row.reviewers===1" :action="(t: string) => approve(row, t)" />
              <ActionDialog label="驳回" variant="ghost" color="destructive" field="驳回意见" :action="(t: string) => reject(row, t)" />
            </template>
            <ActionDialog v-else-if="row.can_cancel" label="撤回" variant="ghost" :field="null" confirm-text="撤回" description="撤回后申请作废，需要时可重新提交。" :action="() => cancel(row)" />
          </template>
        </div>
      </template>
    </STable>
    <SEmpty v-if="approvals.data.value && approvals.data.value.length === 0" title="没有审批单" />

    <SDrawer
      :open="detail !== null"
      side="right"
      class="w-full sm:max-w-2xl"
      :title="detail ? approvalType(detail.type) : ''"
      :show-fullscreen="false"
      :show-confirm="false"
      @update:open="(v: boolean) => { if (!v) detail = null }"
    >
      <div v-if="detail" class="flex flex-col gap-3 overflow-auto p-1 text-sm">
        <div><span class="text-muted-foreground">状态：</span>{{ staffStatus(detail.status) }}</div>
        <div><span class="text-muted-foreground">对象：</span>{{ detail.target_type }} <code class="text-xs">{{ detail.target_id }}</code></div>
        <div><span class="text-muted-foreground">申请人：</span><code class="text-xs">{{ detail.maker }}</code> · {{ formatTime(detail.created_at) }}</div>
        <p v-if="detail.type==='content_access'" class="font-semibold">{{detail.payload.allow_export ? '含导出权限 · 允许申请人下载本次调用的加密取证包' : '仅可在授权时限内查看本次调用'}}</p>
        <div><span class="text-muted-foreground">申请理由：</span>{{ detail.reason }}</div>
        <div v-if="detail.checker">
          <span class="text-muted-foreground">审批人：</span><code class="text-xs">{{ detail.checker }}</code> · {{ formatTime(detail.decided_at) }}
          <div v-if="detail.decision_note">意见：{{ detail.decision_note }}</div>
        </div>
        <div v-if="detail.applied_at"><span class="text-muted-foreground">生效时间：</span>{{ formatTime(detail.applied_at) }}</div>
        <SAlert v-if="detail.type === 'lens_guard'" color="warning" :description="guardImpact(detail)" />
        <div v-if="detail.first_checker" class="break-all">首位复核人 {{detail.first_checker}} · {{detail.first_note}}</div>
        <FieldReview label="申请内容" :value="detail.payload" />
        <FieldReview v-if="detail.current" label="当前值" :value="detail.current" />
        <div v-if="detail.status === 'pending'" class="flex gap-2">
          <template v-if="detail.can_decide">
            <ActionDialog label="批准" :description="guardImpact(detail)" color="success" field="审批意见" :optional="detail.reviewers===1" :action="(t: string) => approve(detail as Approval, t)" />
            <ActionDialog label="驳回" color="destructive" field="驳回意见" :action="(t: string) => reject(detail as Approval, t)" />
          </template>
          <ActionDialog v-else-if="detail.can_cancel" label="撤回" :field="null" confirm-text="撤回" :action="() => cancel(detail as Approval)" />
        </div>
      </div>
    </SDrawer>
  </section>
</template>
