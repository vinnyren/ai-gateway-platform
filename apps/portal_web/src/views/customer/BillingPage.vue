<script setup lang="ts">
import { collectionLabel } from '../../format'
import { verification } from '../../verification'
import { computed, ref } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import QRCode from 'qrcode'

import { accessToken, session, webConfig } from '../../auth'
import { api, errorText, unwrap } from '../../api/client'
import StatementPrint from '../../StatementPrint.vue'
import type { Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import { formatMicros, formatTime, parseYuan, statusLabel } from '../../format'
import PointWalletPanel from '../ops/PointWalletPanel.vue'
import PartnerPanel from '../PartnerPanel.vue'
import CommercePanel from '../CommercePanel.vue'
import PointOffers from '../PointOffers.vue'
import BillingDigest from './BillingDigest.vue'
import RefundCard from './RefundCard.vue'

type Order = Schemas['PaymentOrderOut']
type Statement = Schemas['StatementOut']
type OnlineChannel = Schemas['PaymentOrderIn']['channel']

const CHANNELS: Record<string, string> = { alipay: '支付宝', wechat: '微信支付', sandbox: '沙箱（测试）' }
const VOUCHER_TYPES = ['image/png', 'image/jpeg', 'application/pdf'] as const
type VoucherType = (typeof VOUCHER_TYPES)[number]

const queryClient = useQueryClient()
const shelfRevision = ref(0)
const { org, orgId, me } = useOrg()
const path = computed(() => ({ path: { org_id: orgId.value as string } }))
const enabled = computed(() => orgId.value !== null)

function refresh() {
  for (const key of ['orders', 'balance', 'subscriptions', 'statements', 'org-payment-limits']) {
    void queryClient.invalidateQueries({ queryKey: [key] })
  }
}

// ---- 在线充值 ----
const config = useQuery({ queryKey: ['web-config'], queryFn: webConfig })
const channels = computed(() => (config.data.value?.payment_channels ?? []).map(c => ({ label: CHANNELS[c] ?? c, value: c })))
const channel = ref<string>('')
const amount = ref('')
const limits = useQuery({
  queryKey: ['org-payment-limits', orgId],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/payment-limits', { params: path.value })),
  enabled
})
const topupHint = computed(() => {
  const l = limits.data.value
  if (!l || l.topup_daily_micros === 0) return null
  return `单日充值上限 ${formatMicros(l.topup_daily_micros)}，今日已充值 ${formatMicros(l.topup_used_micros)}。`
})

const qr = ref<{ order: string; image: string } | null>(null)

const checkout = useMutation({
  mutationFn: async () => {
    const micros = parseYuan(amount.value)
    if (micros === null) throw new Error('请输入正确的金额（元，最多两位小数）')
    const ch = channel.value || channels.value[0]?.value
    if (!ch) throw new Error('暂未开通在线支付')
    return unwrap(api.POST('/api/v1/customer-orgs/{org_id}/payment-orders', { headers: await verification('payment'), params: path.value, body: { channel: ch as OnlineChannel, amount_micros: micros } }))
  },
  onSuccess: async result => {
    refresh()
    // 沙箱渠道返回 sandbox:// 占位地址，不能跳转：留在本页，用充值记录里的「模拟支付」完成付款
    if (result.pay_url && /^https?:\/\//.test(result.pay_url)) {
      window.location.assign(result.pay_url)
    } else if (result.code_url) {
      qr.value = { order: result.order.out_trade_no, image: await QRCode.toDataURL(result.code_url, { width: 240, margin: 1 }) }
    }
  }
})

const sandboxNotice=ref('')
const sandboxDelay=useMutation({
  mutationFn:(order:Order)=>unwrap(api.POST('/api/v1/payments/sandbox/orders/{out_trade_no}/delay',{
    params:{path:{out_trade_no:order.out_trade_no}}
  })),
  onSuccess:order=>{
    sandboxNotice.value='已在沙箱收款，故意跳过回调。订单 '+order.out_trade_no+' 等待后台查单，财务也可以在收款页立即补单。'
  }
})
const sandboxPay = useMutation({
  mutationFn: (order: Order) =>
    unwrap(api.POST('/api/v1/payments/sandbox/orders/{out_trade_no}/pay', { params: { path: { out_trade_no: order.out_trade_no } }, body: {} })),
  onSuccess:(_,order)=>{
    sandboxNotice.value=order.status==='credited'?'已重新投递，重复通知不会增加余额。':'沙箱回调已处理，请核对订单状态。'
  },
  onSettled: refresh
})

// ---- 兑换码 ----
const code = ref('')
const redeem = useMutation({
  mutationFn: () => unwrap(api.POST('/api/v1/customer-orgs/{org_id}/redemptions', { params: path.value, body: { code: code.value.trim() } })),
  onSuccess: () => {
    code.value = ''
    refresh()
  }
})

// ---- 对公转账 ----
const transferAmount = ref('')
const payerNote = ref('')
const voucher = ref<File | null>(null)
const transfer = useMutation({
  mutationFn: async () => {
    const micros = parseYuan(transferAmount.value)
    if (micros === null) throw new Error('请输入正确的转账金额')
    const file = voucher.value
    if (!file || !VOUCHER_TYPES.includes(file.type as VoucherType)) throw new Error('请上传 PNG、JPEG 或 PDF 格式的回单')
    const data = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(String(reader.result).split(',')[1] ?? '')
      reader.onerror = () => reject(reader.error)
      reader.readAsDataURL(file)
    })
    return unwrap(
      api.POST('/api/v1/customer-orgs/{org_id}/bank-transfers', { headers: await verification('payment'),
        params: path.value,
        body: {
          amount_micros: micros,
          payer_note: payerNote.value.trim(),
          voucher: { filename: file.name, content_type: file.type as VoucherType, data_base64: data }
        }
      })
    )
  },
  onSuccess: () => {
    transferAmount.value = ''
    payerNote.value = ''
    voucher.value = null
    refresh()
  }
})

function pickVoucher(event: Event) {
  voucher.value = (event.target as HTMLInputElement).files?.[0] ?? null
}

// ---- 订单、套餐、账单 ----
const orders = useQuery({
  queryKey: ['orders', orgId],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/payment-orders', { params: path.value })),
  enabled
})
const plans = useQuery({ queryKey: ['plans'], queryFn: () => unwrap(api.GET('/api/v1/plans')) })
const subscriptions = useQuery({
  queryKey: ['subscriptions', orgId],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/plan-subscriptions', { params: path.value })),
  enabled
})
// 响应丢失时保留本次购买号，刷新或重试仍取同一份订阅。确认成功后再购买才生成新号。
function purchasePlan(code: string) {
  const org = orgId.value
  if (!org || purchase.isPending.value) return
  const slot = JSON.stringify(['gw.purchase', session.user?.profile.sub, org, code])
  const key = sessionStorage.getItem(slot) ?? crypto.randomUUID()
  sessionStorage.setItem(slot, key)
  purchase.mutate({ org, code, key, slot })
}

const purchase = useMutation({
  mutationFn: ({ org, code, key }: { org: string; code: string; key: string; slot: string }) =>
    unwrap(api.POST('/api/v1/customer-orgs/{org_id}/plan-subscriptions', {
      params: { path: { org_id: org }, header: { 'Idempotency-Key': key } },
      body: { plan_code: code }
    })),
  onSuccess: (_, { slot, key }) => {
    if (sessionStorage.getItem(slot) === key) sessionStorage.removeItem(slot)
  },
  onSettled: refresh
})
const statements = useQuery({
  queryKey: ['statements', orgId],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/statements', { params: path.value })),
  enabled: computed(() => enabled.value && org.data.value?.billing_mode === 'postpaid')
})

const exportError = ref<string | null>(null)
async function exportStatement(s: Statement) {
  exportError.value = null
  const token = accessToken()
  const response = await fetch(`/api/v1/statements/${s.id}/export`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {}
  })
  if (!response.ok) {
    exportError.value = `导出失败（${response.status}）`
    return
  }
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = `账单-${s.period}.xlsx`
  link.click()
  URL.revokeObjectURL(url)
}

const orderColumns = [
  { accessorKey: 'created_at', header: '时间' },
  { accessorKey: 'channel', header: '方式' },
  { accessorKey: 'amount_micros', header: '金额' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'out_trade_no', header: '操作' }
]
const statementColumns = [
  { accessorKey: 'period', header: '账期' },
  { accessorKey: 'charges_micros', header: '本期消费' },
  { accessorKey: 'amount_due_micros', header: '应付' },
  { accessorKey: 'paid_micros', header: '已付' },
  { accessorKey: 'due_date', header: '付款期限' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'id', header: '操作' }
]
const firstError = computed(() =>
  [checkout, redeem, transfer, purchase, sandboxPay, sandboxDelay].map(m => m.error.value).find(e => e) ?? null
)
</script>

<template>
  <section class="flex flex-col gap-4">
    <h1 class="text-xl font-semibold">充值与账单</h1>
    <PointWalletPanel :can-refill="me.data.value?.member?.role==='org_admin'" v-if="orgId"  :key="orgId+shelfRevision" :org-id="orgId" />
    <SAlert v-if="firstError" color="destructive" :description="errorText(firstError)" />
    <SAlert v-if="redeem.isSuccess.value" color="success" :description="`兑换成功，${formatMicros(redeem.data.value?.amount_micros ?? 0)} 已入账。`" />
    <SAlert v-if="transfer.isSuccess.value" color="success" description="转账回单已提交，财务核实到账后入账。" />

    <div class="grid gap-4 grid-cols-[repeat(auto-fill,minmax(min(100%,320px),1fr))]">
      <SCard title="在线充值" description="到账即入实付余额，可申请原路退款。">
        <form class="flex flex-col gap-3" @submit.prevent="checkout.mutate()">
          <SSelect v-if="channels.length > 1" v-model="channel" :items="channels" placeholder="支付方式" aria-label="支付方式" />
          <SInput v-model="amount" placeholder="金额（元）" inputmode="decimal" aria-label="充值金额" />
          <p v-if="topupHint" class="text-xs text-muted-foreground">{{ topupHint }}</p>
          <SButton type="submit" :loading="checkout.isPending.value" :disabled="channels.length === 0 || org.data.value?.status === 'closed'">
            {{ channels.length === 0 ? '暂未开通在线支付' : '去支付' }}
          </SButton>
        </form>
      </SCard>

      <SCard title="兑换码" description="兑换码面额计入赠送余额（部分批次为实付），不可退款。">
        <form class="flex flex-col gap-3" @submit.prevent="redeem.mutate()">
          <SInput v-model="code" placeholder="输入兑换码" :maxlength="64" aria-label="兑换码" />
          <SButton type="submit" :loading="redeem.isPending.value" :disabled="code.trim().length < 10">兑换</SButton>
        </form>
      </SCard>

      <SCard title="对公转账" description="转账后上传银行回单，财务核实到账后入账。">
        <form class="flex flex-col gap-3" @submit.prevent="transfer.mutate()">
          <SInput v-model="transferAmount" placeholder="转账金额（元）" inputmode="decimal" aria-label="转账金额" />
          <SInput v-model="payerNote" placeholder="付款账户名称与转账附言" :maxlength="500" aria-label="付款说明" />
          <input type="file" accept="image/png,image/jpeg,application/pdf" class="text-sm w-full min-w-0" aria-label="银行回单" @change="pickVoucher" />
          <SButton type="submit" :loading="transfer.isPending.value" :disabled="!transferAmount || !payerNote.trim() || !voucher">提交回单</SButton>
        </form>
      </SCard>
    </div>

    <SCard v-if="(plans.data.value ?? []).length" title="套餐" description="套餐内额度优先抵扣，超出部分按量计费。">
      <div class="flex flex-col gap-3">
        <SAlert v-if="purchase.isSuccess.value" color="success" :description="`已购买「${purchase.data.value?.plan_name}」。再次购买将创建新订阅。`" />
        <SAlert v-if="purchase.isError.value" color="warning" description="若购买结果未确认，请在本标签页重试同一套餐，系统将复用原购买号。" />
        <div v-for="p in plans.data.value" :key="p.code" class="flex items-center justify-between gap-4 border-b pb-3 last:border-0">
          <div>
            <div class="font-medium">{{ p.name }}</div>
            <div class="text-sm text-muted-foreground">{{ p.duration_days }} 天 · {{ formatMicros(p.price_micros) }}</div>
          </div>
          <SPopconfirm
            :title="`从余额扣除 ${formatMicros(p.price_micros)} 购买「${p.name}」？`"
            confirm-text="购买"
            @confirm="purchasePlan(p.code)"
          >
            <template #trigger><SButton size="sm" variant="outline" :loading="purchase.isPending.value">购买</SButton></template>
          </SPopconfirm>
        </div>
        <div v-for="s in subscriptions.data.value" :key="s.id" class="text-sm">
          生效中：{{ s.plan_name }}（至 {{ formatTime(s.expires_at) }}）
        </div>
      </div>
    </SCard>

    <SCard title="充值记录">
      <template v-if="channels.some(c=>c.value==='sandbox')">
        <p class="text-sm text-muted-foreground">沙箱仅供本地验证。选择模拟回调丢失后，保持订单待支付，等待后台查单。已入账的沙箱订单可重发回调，验证是否重复入账。</p>
        <p v-if="sandboxNotice" role="status" class="text-sm break-all my-2">{{sandboxNotice}}</p>
      </template>
      <STable :columns="orderColumns" :data="orders.data.value ?? []" :row-key="(row: Order) => row.id" :multiple="false">
        <template #created_at="{ value }">{{ formatTime(String(value)) }}</template>
        <template #channel="{ value }">{{ CHANNELS[String(value)] ?? (value === 'bank_transfer' ? '对公转账' : value) }}</template>
        <template #amount_micros="{ value }"><span class="tabular-nums">{{ formatMicros(Number(value)) }}</span></template>
        <template #status="{ value }">{{ statusLabel(String(value)) }}</template>
        <template #out_trade_no="{ row }">
          <div v-if="row.channel==='sandbox' && channels.some(c=>c.value==='sandbox')" class="flex flex-wrap gap-1">
            <template v-if="row.status==='created'">
              <SButton size="sm" variant="ghost" :disabled="sandboxDelay.isPending.value" @click="sandboxPay.mutate(row)">模拟支付</SButton>
              <SButton size="sm" variant="ghost" :disabled="sandboxPay.isPending.value" @click="sandboxDelay.mutate(row)">模拟回调丢失</SButton>
            </template>
            <SButton v-else-if="row.status==='credited'" size="sm" variant="ghost" :loading="sandboxPay.isPending.value" @click="sandboxPay.mutate(row)">重发沙箱回调</SButton>
          </div>
          <span v-else aria-hidden="true">—</span>
        </template>
        <template #empty><SEmpty title="暂无充值记录" /></template>
      </STable>
    </SCard>

    <RefundCard
      :orders="orders.data.value ?? []"
      :orders-ready="orders.isSuccess.value && !orders.isFetching.value"
      :orders-failed="orders.isError.value"
      @done="refresh"
    />

    <SCard v-if="org.data.value?.billing_mode === 'postpaid'" title="月结账单" description="不足一分的零头计入下一期。">
      <SAlert v-if="exportError" color="destructive" :description="exportError" class="mb-3" />
      <STable :columns="statementColumns" :data="statements.data.value ?? []" :row-key="(row: Statement) => row.id" :multiple="false">
        <template #due_date="{ row }">{{row.due_date}}<div v-if="row.collection_stage" class="text-sm font-medium">{{collectionLabel(row.collection_stage)}}</div></template>
        <template #charges_micros="{ value }"><span class="tabular-nums">{{ formatMicros(Number(value)) }}</span></template>
        <template #period="{ row }">
          {{ row.period }} · 第 {{row.revision}} 版
          <small class="block text-muted-foreground" :title="row.id">账单 {{row.id.slice(-8)}}</small>
          <p v-if="row.revision>1" class="text-xs">实付余额变动 {{formatMicros(row.paid_adjustment)}} · 赠送 {{formatMicros(row.gift_adjustment)}}。导出含修订差异。</p>
        </template>
        <template #amount_due_micros="{ value }"><span class="tabular-nums">{{ formatMicros(Number(value)) }}</span></template>
        <template #paid_micros="{ value }"><span class="tabular-nums">{{ formatMicros(Number(value)) }}</span></template>
        <template #status="{ value }">{{ statusLabel(String(value)) }}</template>
        <template #id="{ row }"><SButton size="sm" variant="ghost" @click="exportStatement(row)">导出 Excel</SButton><StatementPrint :bill="row" /></template>
        <template #empty><SEmpty title="暂无账单" /></template>
      </STable>
    </SCard>

    <BillingDigest v-if="orgId" :key="'digest-'+orgId" :org-id="orgId" :bills="statements.data.value" />
    <PartnerPanel v-if="orgId && me.data.value?.member?.role==='org_admin' && org.data.value?.status==='active'" :key="'p'+orgId" :org-id="orgId" @changed="shelfRevision++" />
    <CommercePanel v-if="orgId" :key="orgId" :org-id="orgId" :bills="statements.data.value" />
    <PointOffers v-if="orgId" :key="'shelf-'+orgId" :org-id="orgId" @changed="shelfRevision++" />
    <SDialog :open="qr !== null" title="微信扫码支付" description="支付完成后余额会自动更新。" @update:open="(open: boolean) => { if (!open) { qr = null; refresh() } }">
      <img v-if="qr" :src="qr.image" alt="微信支付二维码" class="mx-auto h-60 w-60" />
    </SDialog>
  </section>
</template>
