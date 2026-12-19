<script setup lang="ts">
/** 审批中心（maker-checker）：运营与内控后台共用，列表范围由服务端按权限与数据范围裁剪。 */
import { ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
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
    <SSelect v-model="status" :items="tabs" class="w-36" aria-label="状态" />
    <SAlert v-if="approvals.isError.value" color="destructive" :description="errorText(approvals.error.value)" />
    <SAlert v-if="loadError" color="destructive" :description="loadError" />
    <STable :columns="columns" :data="approvals.data.value ?? []" :row-key="(row: Approval) => row.id" :multiple="false">
      <template #type="{ row }">
        <div class="flex flex-col">
          <span>{{ approvalType(row.type) }}</span>
          <span class="font-mono text-xs text-muted-foreground">{{ row.target_type }} {{ row.target_id.slice(0, 8) }}</span>
        </div>
      </template>
      <template #reason="{ value }"><span class="line-clamp-2 text-sm">{{ value }}</span></template>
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
              <ActionDialog label="批准" :description="guardImpact(row)" variant="ghost" color="success" field="审批意见" optional :action="(t: string) => approve(row, t)" />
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
        <div><span class="text-muted-foreground">申请理由：</span>{{ detail.reason }}</div>
        <div v-if="detail.checker">
          <span class="text-muted-foreground">审批人：</span><code class="text-xs">{{ detail.checker }}</code> · {{ formatTime(detail.decided_at) }}
          <div v-if="detail.decision_note">意见：{{ detail.decision_note }}</div>
        </div>
        <div v-if="detail.applied_at"><span class="text-muted-foreground">生效时间：</span>{{ formatTime(detail.applied_at) }}</div>
        <SAlert v-if="detail.type === 'lens_guard'" color="warning" :description="guardImpact(detail)" />
        <FieldReview label="申请内容" :value="detail.payload" />
        <FieldReview v-if="detail.current" label="当前值" :value="detail.current" />
        <div v-if="detail.status === 'pending'" class="flex gap-2">
          <template v-if="detail.can_decide">
            <ActionDialog label="批准" :description="guardImpact(detail)" color="success" field="审批意见" optional :action="(t: string) => approve(detail as Approval, t)" />
            <ActionDialog label="驳回" color="destructive" field="驳回意见" :action="(t: string) => reject(detail as Approval, t)" />
          </template>
          <ActionDialog v-else-if="detail.can_cancel" label="撤回" :field="null" confirm-text="撤回" :action="() => cancel(detail as Approval)" />
        </div>
      </div>
    </SDrawer>
  </section>
</template>
