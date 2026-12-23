<script setup lang="ts">
import { collectionLabel } from '../../format'
/** 月结账单：核销与逾期宽限均须审批；逾期宽限天数为全局设置。 */
import { computed, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, download, errorText, unwrap } from '../../api/client'
import DailyClosing from './DailyClosing.vue'
import StatementPrint from '../../StatementPrint.vue'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime, statusLabel } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { statusColor } from '../../staff/labels'
import { parseAmount, toYuanInput } from '../../staff/money'
import { useStaff } from '../../staff/perms'

type Statement = Schemas['StatementOut']

const queryClient = useQueryClient()
const { can } = useStaff()
const statements = useQuery({ queryKey: ['statements'], queryFn: () => unwrap(api.GET('/api/v1/statements')) })
const grace = useQuery({
  queryKey: ['grace-days'],
  queryFn: () => unwrap(api.GET('/api/v1/billing-settings/overdue-grace-days')),
  enabled: computed(() => can('statement:read'))
})

const status = ref('issued')
const rows = computed(() => (statements.data.value ?? []).filter(s => status.value === 'all' || s.status === status.value))
const overdue = (s: Statement) => s.overdue

const received = ref('')
const reference = ref('')
const receivedMicros = computed(() => parseAmount(received.value))
async function settle(s: Statement, reason: string) {
  await unwrap(
    api.POST('/api/v1/statements/{statement_id}/settle-requests', {
      params: { path: { statement_id: s.id } },
      body: { received_micros: receivedMicros.value as number, bank_reference: reference.value.trim(), reason }
    })
  )
}
const until = ref('')
async function waive(s: Statement, reason: string) {
  await unwrap(api.POST('/api/v1/statements/{statement_id}/waiver-requests', { params: { path: { statement_id: s.id } }, body: { waived_until: until.value, reason } }))
}
const days = ref<number | null>(null)
async function setGrace(note: string) {
  await unwrap(api.PUT('/api/v1/billing-settings/overdue-grace-days', { body: { days: days.value as number, note } }))
  await queryClient.invalidateQueries({ queryKey: ['grace-days'] })
}
const exportError = ref<string | null>(null)
async function exportStatement(s: Statement) {
  exportError.value = null
  try {
    await download(`/api/v1/statements/${s.id}/export`, `statement-${s.period}-${s.customer_org_id.slice(0, 8)}.xlsx`)
  } catch (e) {
    exportError.value = errorText(e)
  }
}

const columns = [
  { accessorKey: 'customer_org_id', header: '客户组织' },
  { accessorKey: 'period', header: '账期' },
  { accessorKey: 'amount_due_micros', header: '应付' },
  { accessorKey: 'paid_micros', header: '已付' },
  { accessorKey: 'due_date', header: '到期日' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'id', header: '操作' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">月结账单</h1>
        <p class="text-sm text-muted-foreground">
          到期未结清且超过宽限期（当前 {{ grace.data.value?.days ?? '—' }} 天）的组织会被暂停授信。
        </p>
      </div>
      <ActionDialog
        v-if="can('statement:configure')"
        label="设置宽限天数"
        field="备注"
        :ready="days !== null"
        :action="setGrace"
        @open="days = grace.data.value?.days ?? 0"
      >
        <label class="flex flex-col gap-1 text-sm">逾期宽限（天）<SInputNumber v-model="days" :min="0" :max="90" /></label>
      </ActionDialog>
    </div>
    <DailyClosing v-if="can('statement:read') && can('ledger:read')" />
    <SSelect
      v-model="status"
      :items="[{ label: '未结清', value: 'issued' }, { label: '已结清', value: 'settled' }, { label: '全部', value: 'all' }]"
      class="w-32"
      aria-label="状态"
    />
    <SAlert v-if="statements.isError.value" color="destructive" :description="errorText(statements.error.value)" />
    <SAlert v-if="exportError" color="destructive" :description="exportError" />
    <STable :columns="columns" :data="rows" :row-key="(row: Statement) => row.id" :multiple="false">
      <template #customer_org_id="{ value, row }"><p>{{ row.customer_org_name }}</p><code class="text-xs">{{ value }}</code></template>
      <template #period="{ row }">
          {{ row.period }} · 第 {{row.revision}} 版
          <small class="block text-muted-foreground" :title="row.id">账单 {{row.id.slice(-8)}}</small>
          <p v-if="row.revision>1" class="text-xs">实付余额变动 {{formatMicros(row.paid_adjustment)}} · 赠送 {{formatMicros(row.gift_adjustment)}}。导出含修订差异。</p>
        </template>
        <template #amount_due_micros="{ row }">{{ formatMicros(row.amount_due_micros) }}<div v-if="row.total_micros > row.amount_due_micros" class="text-xs text-muted-foreground">结转 {{formatMicros(row.total_micros - row.amount_due_micros)}}</div></template>
      <template #paid_micros="{ value }">{{ formatMicros(Number(value)) }}</template>
      <template #due_date="{ row }">
        {{ row.due_date }}<div v-if="row.collection_stage" class="text-sm font-medium">{{collectionLabel(row.collection_stage)}}</div>
        <STag v-if="overdue(row)" size="xs" color="destructive" variant="soft" content="逾期" />
        <div v-if="row.waived_until" class="text-xs text-muted-foreground">宽限至 {{ row.waived_until }}</div>
      </template>
      <template #status="{ row }">
        <STag size="sm" variant="soft" :color="statusColor(row.status)" :content="statusLabel(row.status)" />
        <div v-if="row.settled_at" class="text-xs text-muted-foreground">{{ formatTime(row.settled_at) }}</div>
      </template>
      <template #id="{ row }">
        <div class="flex gap-1">
          <SButton size="sm" variant="ghost" @click="exportStatement(row)">导出</SButton>
          <StatementPrint :bill="row" />
          <template v-if="row.status === 'issued'">
            <ActionDialog
              v-if="can('statement:settle_request')"
              label="申请核销"
              variant="ghost"
              :ready="receivedMicros != null && receivedMicros <= row.amount_due_micros - row.paid_micros && reference.trim() !== ''"
              :action="(r: string) => settle(row, r)"
              @open="received = toYuanInput(row.amount_due_micros - row.paid_micros); reference = ''"
            >
              <label class="flex flex-col gap-1 text-sm">本次收款（元）<SInput v-model="received" /></label>
              <label class="flex flex-col gap-1 text-sm">银行流水号<SInput v-model="reference" :maxlength="100" /></label>
            </ActionDialog>
            <ActionDialog
              v-if="can('statement:waive_request')"
              label="申请宽限"
              variant="ghost"
              description="宽限期内不因该账单逾期暂停授信。"
              :ready="until !== ''"
              :action="(r: string) => waive(row, r)"
              @open="until = ''"
            >
              <label class="flex flex-col gap-1 text-sm">宽限至<input v-model="until" type="date" class="h-9 rounded border bg-card px-2" /></label>
            </ActionDialog>
          </template>
        </div>
      </template>
    </STable>
  </section>
</template>
