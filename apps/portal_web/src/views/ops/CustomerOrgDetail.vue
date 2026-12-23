<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime, statusLabel } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { staffStatus, statusColor } from '../../staff/labels'
import { parseAmount, toYuanInput } from '../../staff/money'
import { useLatestPriceBook, useStaff } from '../../staff/perms'
import { formatExpiry } from '../../tokens'

const props = defineProps<{ orgId: string }>()

const queryClient = useQueryClient()
const { can } = useStaff()
const path = computed(() => ({ params: { path: { org_id: props.orgId } } }))

const org = useQuery({
  queryKey: ['customer-org', computed(() => props.orgId)],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}', path.value))
})
const balance = useQuery({
  queryKey: ['customer-org-balance', computed(() => props.orgId)],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/balance', path.value)),
  enabled: computed(() => can('ledger:read'))
})

const tab = ref(can('ledger:read') ? 'ledger' : 'members')
const tabs = computed(() =>
  [
    { value: 'ledger', label: '账本', show: can('ledger:read') },
    { value: 'members', label: '成员', show: true },
    { value: 'tokens', label: '令牌', show: true },
    { value: 'plans', label: '套餐', show: true },
    { value: 'payments', label: '支付', show: can('payment:read') },
    { value: 'refunds', label: '退款', show: can('refund:read') },
    { value: 'statements', label: '月结账单', show: can('statement:read') },
    { value: 'moderation', label: '违规记录', show: can('moderation:read') },
    { value: 'sms', label: '短信', show: can('sms:read') },
    { value: 'emails', label: '通知邮件', show: can('notification:read') }
  ].filter(t => t.show)
)

const key = (name: string) => [name, computed(() => props.orgId)]
const on = (name: string) => computed(() => tab.value === name)
const ledger = useQuery({
  queryKey: key('org-ledger'),
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/ledger', { params: { path: { org_id: props.orgId }, query: { limit: 100 } } })),
  enabled: on('ledger')
})
const members = useQuery({ queryKey: key('org-members'), queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/members', path.value)), enabled: on('members') })
const tokens = useQuery({ queryKey: key('org-tokens'), queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/tokens', path.value)), enabled: on('tokens') })
const plans = useQuery({
  queryKey: key('org-plans'),
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/plan-subscriptions', { params: { path: { org_id: props.orgId }, query: { include_expired: true } } })),
  enabled: on('plans')
})
const payments = useQuery({ queryKey: key('org-payments'), queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/payment-orders', path.value)), enabled: on('payments') })
const refunds = useQuery({ queryKey: key('org-refunds'), queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/refund-orders', path.value)), enabled: on('refunds') })
const statements = useQuery({ queryKey: key('org-statements'), queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/statements', path.value)), enabled: on('statements') })
const moderation = useQuery({ queryKey: key('org-moderation'), queryFn: () => unwrap(api.GET('/api/v1/moderation/events', { params: { query: { customer_org_id: props.orgId } } })), enabled: on('moderation') })
const emails = useQuery({ queryKey: key('org-emails'), queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/email-messages', path.value)), enabled: on('emails') })
const sms = useQuery({ queryKey: key('org-sms'), queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/sms-messages', path.value)), enabled: on('sms') })

const refreshOrg = () =>
  Promise.all([
    queryClient.invalidateQueries({ queryKey: ['customer-org'] }),
    queryClient.invalidateQueries({ queryKey: ['customer-orgs'] }),
    queryClient.invalidateQueries({ queryKey: ['customer-org-balance'] })
  ])

// —— 动作 ——
async function openOrg() {
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/open', path.value))
  await refreshOrg()
}

const { tiers } = useLatestPriceBook(() => can('customer_org:set_tier'))
const tier = ref('')
async function setTier(note: string) {
  await unwrap(api.PUT('/api/v1/customer-orgs/{org_id}/price-tier', { ...path.value, body: { tier: tier.value, note } }))
  await refreshOrg()
}

async function freeze(note: string) {
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/freeze', { ...path.value, body: { note } }))
  await refreshOrg()
}
async function unfreeze(reason: string) {
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/unfreeze-requests', { ...path.value, body: { reason } }))
}

const credit = ref('')
const terms = ref<number | null>(30)
const creditMicros = computed(() => parseAmount(credit.value, { allowZero: true }))
async function requestCredit(reason: string) {
  await unwrap(
    api.POST('/api/v1/customer-orgs/{org_id}/credit-requests', {
      ...path.value,
      body: { credit_limit_micros: creditMicros.value as number, payment_terms_days: terms.value ?? 30, reason }
    })
  )
}

const adjAccount = ref<'paid' | 'gifted'>('gifted')
const adjAmount = ref('')
const adjMemo = ref('')
const adjBill = ref('')
const chosenBill = computed(() => statements.data.value?.find(s=>s.id===adjBill.value))
const adjMicros = computed(() => parseAmount(adjAmount.value, { allowNegative: true }))
async function requestAdjust(reason: string) {
  await unwrap(
    api.POST('/api/v1/customer-orgs/{org_id}/ledger-adjustments', {
      ...path.value,
      body: { statement_id: chosenBill.value?.id, statement_revision: chosenBill.value?.revision, account: adjAccount.value, delta_micros: adjMicros.value as number, memo: adjMemo.value.trim(), reason }
    })
  )
}

async function disableMember(m: Schemas['MemberOut'], note: string) {
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/members/{member_id}/disable', { params: { path: { org_id: props.orgId, member_id: m.id } }, body: { note } }))
  await queryClient.invalidateQueries({ queryKey: ['org-members'] })
}

const limits = ref({ daily: '', monthly: '', total: '' })
function editLimits(t: Schemas['CustomerTokenOut']) {
  limits.value = { daily: toYuanInput(t.limit_daily_micros), monthly: toYuanInput(t.limit_monthly_micros), total: toYuanInput(t.limit_total_micros) }
}
const parsedLimits = computed(() => ({
  daily: parseAmount(limits.value.daily),
  monthly: parseAmount(limits.value.monthly),
  total: parseAmount(limits.value.total)
}))
const limitsValid = computed(() => Object.values(parsedLimits.value).every(v => v !== null))
async function saveLimits(t: Schemas['CustomerTokenOut'], note: string) {
  const l = parsedLimits.value
  await unwrap(
    api.PUT('/api/v1/customer-orgs/{org_id}/tokens/{token_id}/limits', {
      params: { path: { org_id: props.orgId, token_id: t.id } },
      body: { daily_micros: l.daily ?? null, monthly_micros: l.monthly ?? null, total_micros: l.total ?? null, note }
    })
  )
  await queryClient.invalidateQueries({ queryKey: ['org-tokens'] })
}

const KINDS: Record<string, string> = {
  top_up: '充值',
  gift: '赠送',
  consumption: '调用结算',
  adjustment: '手工调账',
  plan_purchase: '购买套餐',
  refund: '退款',
  statement_settle: '账单核销'
}
const ACCOUNTS: Record<string, string> = { paid: '充值', gifted: '赠送', receivable: '应收', refunding: '退款冻结' }
const money = (v: unknown) => (v == null ? '不限' : formatMicros(Number(v)))
</script>

<template>
  <div class="flex flex-col gap-4 overflow-auto p-1">
    <SAlert v-if="org.isError.value" color="destructive" :description="errorText(org.error.value)" />
    <template v-if="org.data.value">
      <div class="flex flex-wrap items-center gap-2">
        <h2 class="text-lg font-semibold">{{ org.data.value.name }}</h2>
        <STag size="sm" variant="soft" :color="statusColor(org.data.value.status)" :content="statusLabel(org.data.value.status)" />
        <STag size="sm" variant="outline" :content="`实名：${staffStatus(org.data.value.kyc_status)}`" />
      </div>
      <dl class="grid grid-cols-2 gap-x-6 gap-y-1 text-sm md:grid-cols-3">
        <div><dt class="inline text-muted-foreground">计费：</dt><dd class="inline">{{ statusLabel(org.data.value.billing_mode) }}</dd></div>
        <div><dt class="inline text-muted-foreground">价格等级：</dt><dd class="inline">{{ org.data.value.price_tier }}</dd></div>
        <div>
          <dt class="inline text-muted-foreground">授信：</dt>
          <dd class="inline">{{ formatMicros(org.data.value.credit_limit_micros) }} · 账期 {{ org.data.value.payment_terms_days }} 天</dd>
        </div>
        <div><dt class="inline text-muted-foreground">开户时间：</dt><dd class="inline">{{ formatTime(org.data.value.opened_at) }}</dd></div>
        <div><dt class="inline text-muted-foreground">联系人手机：</dt><dd class="inline">{{ org.data.value.contact_phone_masked ?? '未验证' }}</dd></div>
        <div><dt class="inline text-muted-foreground">注册时间：</dt><dd class="inline">{{ formatTime(org.data.value.created_at) }}</dd></div>
      </dl>
      <div v-if="balance.data.value" class="grid grid-cols-2 gap-3 md:grid-cols-4">
        <SCard v-for="b in [
          ['可用', balance.data.value.available_micros],
          ['充值余额', balance.data.value.paid_micros],
          ['赠送余额', balance.data.value.gifted_micros],
          ['应收', balance.data.value.receivable_micros]
        ]" :key="String(b[0])" size="sm">
          <div class="text-xs text-muted-foreground">{{ b[0] }}</div>
          <div class="text-lg font-semibold">{{ formatMicros(Number(b[1])) }}</div>
        </SCard>
      </div>

      <div class="flex flex-wrap gap-2">
        <ActionDialog
          v-if="can('customer_org:open') && org.data.value.status === 'pending'"
          label="开户"
          :field="null"
          confirm-text="开户"
          description="开户需实名已通过且合规开关已打开；开户后客户即可签发令牌。"
          :action="openOrg"
        />
        <ActionDialog
          v-if="can('customer_org:set_tier')"
          label="调整价格等级"
          field="备注"
          :ready="tier !== '' && tier !== org.data.value.price_tier"
          :action="setTier"
          @open="tier = org.data.value?.price_tier ?? ''"
        >
          <SSelect v-model="tier" :items="tiers.map(t => ({ label: t, value: t }))" aria-label="价格等级" />
        </ActionDialog>
        <ActionDialog
          v-if="can('credit:request')"
          label="申请授信"
          description="提交后需另一位有审批权限的同事批准。额度填 0 即取消授信。"
          :ready="creditMicros != null && terms != null"
          :action="requestCredit"
          @open="credit = toYuanInput(org.data.value?.credit_limit_micros); terms = org.data.value?.payment_terms_days ?? 30"
        >
          <label class="flex flex-col gap-1 text-sm">授信额度（元）<SInput v-model="credit" inputmode="decimal" /></label>
          <label class="flex flex-col gap-1 text-sm">账期（天，0–180）<SInputNumber v-model="terms" :min="0" :max="180" /></label>
        </ActionDialog>
        <ActionDialog
          v-if="can('ledger:adjust_request')"
          label="申请调账"
          description="正数加款、负数扣款；需审批后入账。"
          :ready="adjMicros != null && adjMemo.trim() !== '' && (!adjBill || !!chosenBill)"
          :action="requestAdjust"
          @open="adjAmount = ''; adjMemo = ''; adjBill = ''; statements.refetch()"
        >
          <label class="grid gap-1 text-sm">关联争议账单
            <select class="rounded-md border p-2" v-model="adjBill">
              <option value="">独立余额调整</option>
              <option v-for="b in statements.data.value" :key="b.id" :value="b.id">{{b.period}} · 第 {{b.revision}} 版 · 应付 {{formatMicros(b.amount_due_micros)}}</option>
            </select>
          </label>
          <p v-if="chosenBill" class="text-xs text-muted-foreground">复核后向余额入账，在原账单上追加修订差异并通知客户。发票、应付和核销记录保持不变。</p>
          <SAlert v-if="statements.isError.value" color="destructive" description="账单加载失败，请关闭重试。" />
          <SSelect v-model="adjAccount" :items="[{ label: '赠送余额', value: 'gifted' }, { label: '充值余额', value: 'paid' }]" aria-label="科目" />
          <label class="flex flex-col gap-1 text-sm">金额（元，可为负）<SInput v-model="adjAmount" /></label>
          <label class="flex flex-col gap-1 text-sm">账本摘要（客户可见）<SInput v-model="adjMemo" :maxlength="200" /></label>
        </ActionDialog>
        <ActionDialog
          v-if="can('moderation:freeze') && org.data.value.status === 'active'"
          label="冻结"
          color="destructive"
          field="冻结说明"
          description="冻结后该组织全部调用立即暂停，解冻需走审批。"
          :action="freeze"
        />
        <ActionDialog
          v-if="can('moderation:unfreeze_request') && org.data.value.status === 'frozen'"
          label="申请解冻"
          description="提交后需另一位有审批权限的同事批准。"
          :action="unfreeze"
        />
      </div>

      <STabs v-model="tab" :items="tabs" />

      <template v-if="tab === 'ledger'">
        <SAlert v-if="ledger.isError.value" color="destructive" :description="errorText(ledger.error.value)" />
        <STable
          :columns="[
            { accessorKey: 'created_at', header: '时间' },
            { accessorKey: 'account', header: '科目' },
            { accessorKey: 'kind', header: '类型' },
            { accessorKey: 'delta_micros', header: '变动' },
            { accessorKey: 'memo', header: '摘要' }
          ]"
          :data="ledger.data.value ?? []"
          :row-key="(r: Schemas['LedgerEntryOut']) => String(r.entry_id)"
          :multiple="false"
        >
          <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
          <template #account="{ value }">{{ ACCOUNTS[String(value)] ?? value }}</template>
          <template #kind="{ value }">{{ KINDS[String(value)] ?? value }}</template>
          <template #delta_micros="{ value }">
            <span :class="Number(value) < 0 ? 'text-destructive' : 'text-success'">{{ formatMicros(Number(value)) }}</span>
          </template>
        </STable>
      </template>

      <template v-else-if="tab === 'members'">
        <STable
          :columns="[
            { accessorKey: 'display_name', header: '称呼' },
            { accessorKey: 'idp_subject', header: '账号 ID' },
            { accessorKey: 'role', header: '角色' },
            { accessorKey: 'status', header: '状态' },
            { accessorKey: 'id', header: '' }
          ]"
          :data="members.data.value ?? []"
          :row-key="(r: Schemas['MemberOut']) => r.id"
          :multiple="false"
        >
          <template #idp_subject="{ value }"><code class="text-xs">{{ value }}</code></template>
          <template #role="{ value }">{{ statusLabel(String(value)) }}</template>
          <template #status="{ value }">{{ statusLabel(String(value)) }}</template>
          <template #id="{ row }">
            <ActionDialog
              v-if="can('member:manage') && row.status === 'active'"
              label="停用"
              variant="ghost"
              color="destructive"
              field="停用说明"
              description="停用后该成员的全部令牌会被吊销。"
              :action="(n: string) => disableMember(row, n)"
            />
          </template>
        </STable>
      </template>

      <template v-else-if="tab === 'tokens'">
        <STable
          :columns="[
            { accessorKey: 'alias', header: '令牌' },
            { accessorKey: 'status', header: '状态' },
            { accessorKey: 'limit_daily_micros', header: '日限额' },
            { accessorKey: 'limit_monthly_micros', header: '月限额' },
            { accessorKey: 'limit_total_micros', header: '总限额' },
            { accessorKey: 'expires_at', header: '有效期至' },
            { accessorKey: 'id', header: '' }
          ]"
          :data="tokens.data.value ?? []"
          :row-key="(r: Schemas['CustomerTokenOut']) => r.id"
          :multiple="false"
        >
          <template #status="{ value }">{{ statusLabel(String(value)) }}</template>
          <template #limit_daily_micros="{ value }">{{ money(value) }}</template>
          <template #limit_monthly_micros="{ value }">{{ money(value) }}</template>
          <template #limit_total_micros="{ value }">{{ money(value) }}</template>
          <template #expires_at="{ row }">{{ formatExpiry(row.expires_at) }}</template>
          <template #id="{ row }">
            <ActionDialog
              v-if="can('token:set_limits') && row.status === 'active'"
              label="设置限额"
              variant="ghost"
              field="备注"
              description="按令牌实际扣费统计，套餐内调用不计。日、月额度按北京时间重置，总限额不重置。任一上限触发都会限制调用。单位为元，留空表示不限制该项。"
              :ready="limitsValid"
              :action="(n: string) => saveLimits(row, n)"
              @open="editLimits(row)"
            >
              <label class="flex flex-col gap-1 text-sm">日限额<SInput v-model="limits.daily" /></label>
              <label class="flex flex-col gap-1 text-sm">月限额<SInput v-model="limits.monthly" /></label>
              <label class="flex flex-col gap-1 text-sm">总限额<SInput v-model="limits.total" /></label>
            </ActionDialog>
          </template>
        </STable>
      </template>

      <template v-else-if="tab === 'plans'">
        <STable
          :columns="[
            { accessorKey: 'plan_name', header: '套餐' },
            { accessorKey: 'price_micros', header: '价格' },
            { accessorKey: 'starts_at', header: '生效' },
            { accessorKey: 'expires_at', header: '到期' }
          ]"
          :data="plans.data.value ?? []"
          :row-key="(r: Schemas['PlanSubscriptionOut']) => r.id"
          :multiple="false"
        >
          <template #price_micros="{ value }">{{ formatMicros(Number(value)) }}</template>
          <template #starts_at="{ value }">{{ formatTime(value as string) }}</template>
          <template #expires_at="{ value }">{{ formatTime(value as string) }}</template>
        </STable>
      </template>

      <template v-else-if="tab === 'payments'">
        <STable
          :columns="[
            { accessorKey: 'out_trade_no', header: '订单号' },
            { accessorKey: 'channel', header: '渠道' },
            { accessorKey: 'amount_micros', header: '金额' },
            { accessorKey: 'status', header: '状态' },
            { accessorKey: 'created_at', header: '创建' }
          ]"
          :data="payments.data.value ?? []"
          :row-key="(r: Schemas['PaymentOrderOut']) => r.id"
          :multiple="false"
        >
          <template #amount_micros="{ value }">{{ formatMicros(Number(value)) }}</template>
          <template #status="{ value }">{{ statusLabel(String(value)) }}</template>
          <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
        </STable>
      </template>

      <template v-else-if="tab === 'refunds'">
        <STable
          :columns="[
            { accessorKey: 'amount_micros', header: '金额' },
            { accessorKey: 'route', header: '方式' },
            { accessorKey: 'reason', header: '原因' },
            { accessorKey: 'status', header: '状态' },
            { accessorKey: 'created_at', header: '申请' }
          ]"
          :data="refunds.data.value ?? []"
          :row-key="(r: Schemas['RefundOut']) => r.id"
          :multiple="false"
        >
          <template #amount_micros="{ value }">{{ formatMicros(Number(value)) }}</template>
          <template #route="{ value }">{{ value === 'original' ? '原路退回' : '对公转账' }}</template>
          <template #status="{ value }">{{ staffStatus(String(value)) }}</template>
          <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
        </STable>
      </template>

      <template v-else-if="tab === 'statements'">
        <STable
          :columns="[
            { accessorKey: 'period', header: '账期' },
            { accessorKey: 'total_micros', header: '应付' },
            { accessorKey: 'paid_micros', header: '已付' },
            { accessorKey: 'due_date', header: '到期日' },
            { accessorKey: 'status', header: '状态' }
          ]"
          :data="statements.data.value ?? []"
          :row-key="(r: Schemas['StatementOut']) => r.id"
          :multiple="false"
        >
          <template #total_micros="{ value }">{{ formatMicros(Number(value)) }}</template>
          <template #paid_micros="{ value }">{{ formatMicros(Number(value)) }}</template>
          <template #status="{ value }">{{ statusLabel(String(value)) }}</template>
        </STable>
      </template>

      <template v-else-if="tab === 'moderation'">
        <SAlert v-if="moderation.isError.value" color="destructive" :description="errorText(moderation.error.value)" />
        <STable
          :columns="[
            { accessorKey: 'occurred_at', header: '时间' },
            { accessorKey: 'stage', header: '阶段' },
            { accessorKey: 'model', header: '模型' },
            { accessorKey: 'labels', header: '标签' },
            { accessorKey: 'call_id', header: '调用 ID' }
          ]"
          :data="moderation.data.value ?? []"
          :row-key="(r: Schemas['ModerationEventOut']) => r.event_id"
          :multiple="false"
        >
          <template #occurred_at="{ value }">{{ formatTime(value as string) }}</template>
          <template #stage="{ value }">{{ value === 'input' ? '输入' : '输出' }}</template>
          <template #labels="{ value }">{{ (value as string[]).join('、') }}</template>
          <template #call_id="{ value }"><code class="text-xs">{{ value }}</code></template>
        </STable>
      </template>

      <template v-else-if="tab === 'sms'">
        <STable
          :columns="[
            { accessorKey: 'created_at', header: '时间' },
            { accessorKey: 'template', header: '模板' },
            { accessorKey: 'phone_masked', header: '手机号' },
            { accessorKey: 'status', header: '状态' },
            { accessorKey: 'error', header: '错误' }
          ]"
          :data="sms.data.value ?? []"
          :row-key="(r: Schemas['SmsMessageOut']) => r.id"
          :multiple="false"
        >
          <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
          <template #status="{ value }">{{ staffStatus(String(value)) }}</template>
        </STable>
      </template>

      <template v-else-if="tab === 'emails'">
        <STable
          :columns="[
            { accessorKey: 'created_at', header: '时间' },
            { accessorKey: 'kind', header: '类别' },
            { accessorKey: 'recipients_masked', header: '收件人' },
            { accessorKey: 'status', header: '状态' },
            { accessorKey: 'attempts', header: '尝试' },
            { accessorKey: 'error', header: '结果' }
          ]"
          :data="emails.data.value ?? []"
          :row-key="(r: Schemas['EmailMessageOut']) => r.id"
          :multiple="false"
        >
          <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
          <template #recipients_masked="{ row }">{{ row.recipients_masked.join('，') || '—' }}</template>
          <template #status="{ row }">
            <STag size="sm" variant="soft" :color="statusColor(row.status)" :content="staffStatus(row.status)" />
            <div v-if="row.sent_at" class="text-xs text-muted-foreground">{{ formatTime(row.sent_at) }}</div>
          </template>
          <template #error="{ row }"><span class="text-xs">{{ row.error ?? '' }}</span></template>
        </STable>
      </template>
    </template>
  </div>
</template>
