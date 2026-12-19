<script setup lang="ts">
/** 退款：客户申请 → 财务提交审批 → 批准后原路退回或财务转账并登记流水号。 */
import { computed, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { staffStatus, statusColor } from '../../staff/labels'
import { useStaff } from '../../staff/perms'

type Refund = Schemas['RefundOut']

const queryClient = useQueryClient()
const { can } = useStaff()
const refunds = useQuery({ queryKey: ['refund-orders'], queryFn: () => unwrap(api.GET('/api/v1/refund-orders')) })
const status = ref('requested')
const rows = computed(() => (refunds.data.value ?? []).filter(r => status.value === 'all' || r.status === status.value))
const refresh = () => queryClient.invalidateQueries({ queryKey: ['refund-orders'] })
const path = (r: Refund) => ({ params: { path: { refund_id: r.id } } })

async function requestApproval(r: Refund, reason: string) {
  await unwrap(api.POST('/api/v1/refund-orders/{refund_id}/approval-requests', { ...path(r), body: { reason } }))
  await refresh()
}
async function reject(r: Refund, note: string) {
  await unwrap(api.POST('/api/v1/refund-orders/{refund_id}/reject', { ...path(r), body: { note } }))
  await refresh()
}
async function complete(r: Refund, bank_reference: string) {
  await unwrap(api.POST('/api/v1/refund-orders/{refund_id}/complete', { ...path(r), body: { bank_reference } }))
  await refresh()
}

// 仅在主动打开的单笔弹窗中保留收款信息，不写入列表或查询缓存。
type Verification = { refund: Refund; account?: Schemas['RefundBankAccountOut']; error?: string }
const verification = ref<Verification | null>(null)

async function verifyAccount(refund: Refund) {
  verification.value = { refund }
  const current = verification.value
  try {
    const account = await unwrap(api.GET('/api/v1/refund-orders/{refund_id}/bank-account', path(refund)))
    if (verification.value === current) current.account = account
  } catch (e) {
    if (verification.value === current) current.error = errorText(e)
  }
}

const columns = [
  { accessorKey: 'customer_org_id', header: '客户组织' },
  { accessorKey: 'amount_micros', header: '金额' },
  { accessorKey: 'route', header: '方式' },
  { accessorKey: 'reason', header: '原因' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'created_at', header: '申请时间' },
  { accessorKey: 'id', header: '操作' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div>
      <h1 class="text-xl font-semibold">退款</h1>
      <p class="text-sm text-muted-foreground">客户申请时退款金额已冻结；驳回后冻结金额回到充值余额。</p>
    </div>
    <SSelect
      v-model="status"
      :items="[
        { label: '待处理', value: 'requested' },
        { label: '已批准（待退款）', value: 'approved' },
        { label: '已退款', value: 'refunded' },
        { label: '已驳回', value: 'rejected' },
        { label: '全部', value: 'all' }
      ]"
      class="w-44"
      aria-label="状态"
    />
    <SAlert v-if="refunds.isError.value" color="destructive" :description="errorText(refunds.error.value)" />
    <STable :columns="columns" :data="rows" :row-key="(row: Refund) => row.id" :multiple="false">
      <template #customer_org_id="{ value }"><code class="text-xs">{{ value }}</code></template>
      <template #amount_micros="{ value }">{{ formatMicros(Number(value)) }}</template>
      <template #route="{ value }">{{ value === 'original' ? '原路退回' : '对公转账' }}</template>
      <template #reason="{ row }">
        <span class="line-clamp-2 text-sm">{{ row.reason }}</span>
        <span v-if="row.note" class="block text-xs text-muted-foreground">{{ row.note }}</span>
      </template>
      <template #status="{ value }">
        <STag size="sm" variant="soft" :color="statusColor(String(value))" :content="staffStatus(String(value))" />
      </template>
      <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
      <template #id="{ row }">
        <div class="flex gap-1">
          <template v-if="row.status === 'requested'">
            <ActionDialog
              v-if="can('refund:request')"
              label="提交审批"
              variant="ghost"
              field="审批理由"
              :action="(r: string) => requestApproval(row, r)"
            />
            <ActionDialog
              v-if="can('refund:reject')"
              label="驳回"
              variant="ghost"
              color="destructive"
              field="驳回说明（客户可见）"
              :action="(n: string) => reject(row, n)"
            />
          </template>
          <template v-if="row.status === 'approved' && row.route === 'bank_transfer' && can('refund:complete')">
            <SButton size="sm" variant="ghost" @click="verifyAccount(row)">核对收款信息</SButton>
            <ActionDialog label="登记已转账" variant="ghost" field="银行流水号" :action="(ref: string) => complete(row, ref)" />
          </template>
        </div>
      </template>
    </STable>
    <SDialog
      :open="verification !== null"
      title="核对收款信息"
      description="本次查看会记录在审计日志中。请核对退款单号、金额和收款账户后再打款。"
      @update:open="(open: boolean) => { if (!open) verification = null }"
    >
      <div v-if="verification" class="flex flex-col gap-2 text-sm break-all">
        <p>退款单号　<code>{{ verification.refund.id }}</code></p>
        <p>退款金额　{{ formatMicros(verification.refund.amount_micros) }}</p>
        <SAlert v-if="verification.error" color="destructive" :description="verification.error" />
        <template v-else-if="verification.account">
          <p>收款户名　{{ verification.account.account_name }}</p>
          <p>开户银行　{{ verification.account.bank_name }}</p>
          <p>银行账号　<code>{{ verification.account.account_no }}</code></p>
        </template>
        <p v-else>正在读取收款信息…</p>
      </div>
    </SDialog>
  </section>
</template>
