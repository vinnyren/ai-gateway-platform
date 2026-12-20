<script setup lang="ts">
/** 收款：线上支付单与对公转账；对公转账核对回单后申请入账，经审批生效。 */
import { computed, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, download, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { staffStatus, statusColor } from '../../staff/labels'
import { parseAmount, toYuanInput } from '../../staff/money'
import SandboxReceipts from "./SandboxReceipts.vue"
import PartnerPanel from '../PartnerPanel.vue'
import CommercePanel from '../CommercePanel.vue'
import PointOffers from '../PointOffers.vue'
import { useStaff } from '../../staff/perms'

type Order = Schemas['PaymentOrderOut']

const queryClient = useQueryClient()
const { can } = useStaff()
const orders = useQuery({ queryKey: ['payment-orders'], queryFn: () => unwrap(api.GET('/api/v1/payment-orders')) })

const status = ref('all')
const channel = ref('all')
const rows = computed(() =>
  (orders.data.value ?? []).filter(
    o => (status.value === 'all' || o.status === status.value) && (channel.value === 'all' || o.channel === channel.value)
  )
)

const received = ref('')
const reference = ref('')
const receivedMicros = computed(() => parseAmount(received.value))
async function requestCredit(o: Order, reason: string) {
  await unwrap(
    api.POST('/api/v1/payment-orders/{order_id}/credit-requests', {
      params: { path: { order_id: o.id } },
      body: { received_micros: receivedMicros.value as number, bank_reference: reference.value.trim(), reason }
    })
  )
}
async function reject(o: Order, note: string) {
  await unwrap(api.POST('/api/v1/payment-orders/{order_id}/reject', { params: { path: { order_id: o.id } }, body: { note } }))
  await queryClient.invalidateQueries({ queryKey: ['payment-orders'] })
}
const voucherError = ref<string | null>(null)
async function voucher(o: Order) {
  voucherError.value = null
  try {
    await download(`/api/v1/payment-orders/${o.id}/voucher`, `voucher-${o.out_trade_no}`)
  } catch (e) {
    voucherError.value = errorText(e)
  }
}

const limits = useQuery({
  queryKey: ['payment-limits'],
  queryFn: () => unwrap(api.GET('/api/v1/billing-settings/payment-limits'))
})
const topupInput = ref('')
const refundInput = ref('')
const topupMicros = computed(() => parseAmount(topupInput.value, { allowZero: true }))
const refundMicros = computed(() => parseAmount(refundInput.value, { allowZero: true }))
function openLimits() {
  topupInput.value = toYuanInput(limits.data.value?.topup_daily_micros)
  refundInput.value = toYuanInput(limits.data.value?.refund_daily_micros)
}
async function setLimits(note: string) {
  await unwrap(
    api.PUT('/api/v1/billing-settings/payment-limits', {
      body: { topup_daily_micros: topupMicros.value as number, refund_daily_micros: refundMicros.value as number, note }
    })
  )
  await queryClient.invalidateQueries({ queryKey: ['payment-limits'] })
}
function limitText(micros: number | undefined): string {
  if (micros === undefined) return '—'
  return micros === 0 ? '不限' : formatMicros(micros)
}

const CHANNELS: Record<string, string> = { alipay: '支付宝', wechat: '微信支付', sandbox: '沙箱', bank_transfer: '对公转账' }
const columns = [
  { accessorKey: 'out_trade_no', header: '订单' },
  { accessorKey: 'channel', header: '渠道' },
  { accessorKey: 'amount_micros', header: '金额' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'created_at', header: '创建' },
  { accessorKey: 'id', header: '操作' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">收款</h1>
        <p class="text-sm text-muted-foreground">线上支付由渠道回调自动入账；对公转账须核对银行回单后申请入账，审批通过后到账。</p>
        <p class="text-sm text-muted-foreground">
          每个客户组织单日充值上限 {{ limitText(limits.data.value?.topup_daily_micros) }}、退款上限
          {{ limitText(limits.data.value?.refund_daily_micros) }}（北京时间自然日），超限的下单与退款申请会被拒绝并记审计。
        </p>
      </div>
      <ActionDialog
        v-if="can('payment:configure')"
        label="设置单日上限"
        description="按客户组织、北京时间自然日累计；填 0 表示不限。"
        field="备注"
        :ready="typeof topupMicros === 'number' && typeof refundMicros === 'number'"
        :action="setLimits"
        @open="openLimits"
      >
        <label class="flex flex-col gap-1 text-sm">单日充值上限（元）<SInput v-model="topupInput" inputmode="decimal" /></label>
        <label class="flex flex-col gap-1 text-sm">单日退款上限（元）<SInput v-model="refundInput" inputmode="decimal" /></label>
      </ActionDialog>
    </div>
    <div class="flex gap-2">
      <SSelect
        v-model="status"
        :items="[
          { label: '全部状态', value: 'all' },
          { label: '待核实', value: 'submitted' },
          { label: '挂起待核', value: 'suspended' },
          { label: '待支付', value: 'created' },
          { label: '已支付', value: 'paid' },
          { label: '已入账', value: 'credited' },
          { label: '已驳回', value: 'rejected' },
          { label: '已关闭', value: 'closed' }
        ]"
        class="w-32"
        aria-label="状态"
      />
      <SSelect
        v-model="channel"
        :items="[{ label: '全部渠道', value: 'all' }, ...Object.entries(CHANNELS).map(([value, label]) => ({ value, label }))]"
        class="w-32"
        aria-label="渠道"
      />
    </div>
    <SAlert v-if="orders.isError.value" color="destructive" :description="errorText(orders.error.value)" />
    <SAlert v-if="voucherError" color="destructive" :description="voucherError" />
    <STable :columns="columns" :data="rows" :row-key="(row: Order) => row.id" :multiple="false">
      <template #out_trade_no="{ row }">
        <div class="flex flex-col">
          <code class="text-xs">{{ row.out_trade_no }}</code>
          <span class="font-mono text-xs text-muted-foreground">{{ row.customer_org_id }}</span>
          <span v-if="row.payer_note" class="text-xs text-muted-foreground">付款备注：{{ row.payer_note }}</span>
        </div>
      </template>
      <template #channel="{ value }">{{ CHANNELS[String(value)] ?? value }}</template>
      <template #amount_micros="{ row }">
        {{ formatMicros(row.amount_micros) }}
        <div v-if="row.paid_amount_micros != null && row.paid_amount_micros !== row.amount_micros" class="text-xs text-warning">
          实收 {{ formatMicros(row.paid_amount_micros) }}
        </div>
      </template>
      <template #status="{ value }">
        <STag size="sm" variant="soft" :color="statusColor(String(value))" :content="staffStatus(String(value))" />
      </template>
      <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
      <template #id="{ row }">
        <div class="flex gap-1">
          <SButton v-if="row.channel === 'bank_transfer'" size="sm" variant="ghost" @click="voucher(row)">回单</SButton>
          <template v-if="row.channel === 'bank_transfer' && (row.status === 'submitted' || row.status === 'suspended')">
            <ActionDialog
              v-if="can('payment:credit_request')"
              label="申请入账"
              variant="ghost"
              description="按银行流水实际到账金额填写；审批通过后入客户充值余额。"
              :ready="receivedMicros != null && reference.trim() !== ''"
              :action="(r: string) => requestCredit(row, r)"
              @open="received = toYuanInput(row.amount_micros); reference = ''"
            >
              <label class="flex flex-col gap-1 text-sm">实收金额（元）<SInput v-model="received" /></label>
              <label class="flex flex-col gap-1 text-sm">银行流水号<SInput v-model="reference" :maxlength="100" /></label>
            </ActionDialog>
            <ActionDialog
              v-if="can('payment:reject')"
              label="驳回"
              variant="ghost"
              color="destructive"
              field="驳回说明（客户可见）"
              :action="(n: string) => reject(row, n)"
            />
          </template>
        </div>
      </template>
    </STable>
    <SandboxReceipts />
    <PartnerPanel :review="can('payment:credit_request')" :reward="can('ledger:adjust_request')" />
    <CommercePanel :finance="can('payment:credit_request')" :compensate="can('ledger:adjust_request')" />
    <PointOffers :publish="can('plan:request') && can('price_book:read')" :retire="can('plan:retire')" />
  </section>
</template>
