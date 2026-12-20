<script setup lang="ts">
/**
 * 退款：组织管理员申请，金额先从实付余额冻结，财务审批后原路退回或对公转账。
 * 只有实付余额可退；赠送余额、套餐与兑换码赠送部分不可退。
 */
import { computed, reactive } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import { formatMicros, formatTime, parseYuan } from '../../format'
import { refundableMicros } from '../../refunds'
import ActionDialog from '../../staff/ActionDialog.vue'

type Order = Schemas['PaymentOrderOut']
type Refund = Schemas['RefundOut']

const props = defineProps<{ orders: Order[]; ordersReady: boolean; ordersFailed: boolean }>()
const emit = defineEmits<{ done: [] }>()

const CHANNELS: Record<string, string> = { alipay: '支付宝', wechat: '微信支付', sandbox: '沙箱（测试）' }
const STATUS: Record<string, string> = { requested: '待审核', approved: '退款中', refunded: '已退款', rejected: '已驳回' }

const queryClient = useQueryClient()
const { orgId, isAdmin } = useOrg()
const path = computed(() => ({ path: { org_id: orgId.value as string } }))

const refunds = useQuery({
  queryKey: ['org-refunds', orgId],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/refund-orders', { params: path.value })),
  enabled: computed(() => orgId.value !== null)
})

/** 可原路退回的线上支付单：已入账、扣掉已退与待审核的申请后还有余额 */
const refundable = (o: Order) => refundableMicros(o, refunds.data.value ?? [])
const originals = computed(() =>
  props.orders
    .filter(o => o.channel !== 'bank_transfer' && o.status === 'credited' && refundable(o) > 0)
    .map(o => ({
      label: `${formatTime(o.created_at)} ${CHANNELS[o.channel] ?? o.channel} ${formatMicros(o.paid_amount_micros || o.amount_micros)}（可退 ${formatMicros(refundable(o))}）`,
      value: o.id
    }))
)

const form = reactive({
  route: 'original' as 'original' | 'bank_transfer',
  order: '',
  amount: '',
  accountName: '',
  accountNo: '',
  bankName: ''
})
function reset() {
  Object.assign(form, { route: originals.value.length ? 'original' : 'bank_transfer', order: originals.value[0]?.value ?? '', amount: '', accountName: '', accountNo: '', bankName: '' })
}
const canApply = computed(() => props.ordersReady && refunds.isSuccess.value && !refunds.isFetching.value)
const micros = computed(() => parseYuan(form.amount))
const ready = computed(() => {
  if (!canApply.value || micros.value === null || micros.value <= 0) return false
  if (form.route === 'original') {
    const order = props.orders.find(o => o.id === form.order && o.status === 'credited' && o.channel !== 'bank_transfer')
    return !!order && refundable(order) > 0
  }
  return form.accountName.trim() !== '' && form.accountNo.trim().length >= 4 && form.bankName.trim() !== ''
})

async function submit(reason: string) {
  await unwrap(
    api.POST('/api/v1/customer-orgs/{org_id}/refund-requests', {
      params: path.value,
      body: {
        amount_micros: micros.value as number,
        route: form.route,
        payment_order_id: form.route === 'original' ? form.order : null,
        bank_account:
          form.route === 'bank_transfer'
            ? { account_name: form.accountName.trim(), account_no: form.accountNo.trim(), bank_name: form.bankName.trim() }
            : null,
        reason
      }
    })
  )
  await queryClient.invalidateQueries({ queryKey: ['org-refunds'] })
  emit('done')
}

const columns = [
  { accessorKey: 'created_at', header: '申请时间' },
  { accessorKey: 'route', header: '方式' },
  { accessorKey: 'amount_micros', header: '金额' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'note', header: '处理说明' }
]
</script>

<template>
  <SCard title="退款" description="只退实付余额；申请后金额先冻结，财务审核通过后原路退回或对公转账，驳回则解冻。">
    <div v-if="isAdmin" class="mb-3 flex items-center gap-3 justify-end">
      <p v-if="ordersFailed || refunds.isError.value" role="alert">支付或退款记录读取失败，请刷新后重试。</p>
      <p v-else-if="!canApply" role="status">正在核对原支付和退款记录…</p>
      <ActionDialog
        label="申请退款"
        :disabled="!canApply"
        field="退款原因"
        confirm-text="提交申请"
        :ready="ready"
        :action="submit"
        @open="reset"
      >
        <label class="flex flex-col gap-1 text-sm">
          退款方式
          <SSelect
            v-model="form.route"
            :items="[
              { label: '原路退回（线上支付）', value: 'original' },
              { label: '对公转账', value: 'bank_transfer' }
            ]"
          />
        </label>
        <label v-if="form.route === 'original'" class="flex flex-col gap-1 text-sm">
          退回到哪笔支付
          <SSelect v-if="originals.length" v-model="form.order" :items="originals" />
          <span v-else class="text-muted-foreground">没有可原路退回的线上支付，请选择对公转账。</span>
        </label>
        <template v-else>
          <label class="flex flex-col gap-1 text-sm">收款户名<SInput v-model="form.accountName" :maxlength="200" /></label>
          <label class="flex flex-col gap-1 text-sm">收款账号<SInput v-model="form.accountNo" :maxlength="64" /></label>
          <label class="flex flex-col gap-1 text-sm">开户行<SInput v-model="form.bankName" :maxlength="200" /></label>
        </template>
        <label class="flex flex-col gap-1 text-sm">退款金额（元）<SInput v-model="form.amount" inputmode="decimal" /></label>
      </ActionDialog>
    </div>
    <STable :columns="columns" :data="refunds.data.value ?? []" :row-key="(row: Refund) => row.id" :multiple="false">
      <template #created_at="{ value }">{{ formatTime(String(value)) }}</template>
      <template #route="{ value }">{{ value === 'original' ? '原路退回' : '对公转账' }}</template>
      <template #amount_micros="{ value }"><span class="tabular-nums">{{ formatMicros(Number(value)) }}</span></template>
      <template #status="{ value }">{{ STATUS[String(value)] ?? value }}</template>
      <template #note="{ value }">{{ value || '—' }}</template>
      <template #empty><SEmpty title="暂无退款" /></template>
    </STable>
  </SCard>
</template>
