<script setup lang="ts">
import { ref } from 'vue'
import { api, unwrap, type Schemas } from '../../api/client'
import ActionDialog from '../../staff/ActionDialog.vue'

const props = defineProps<{
  orgId: string
  subject: string
  tag?: string
  name: string
  current?: Schemas['BudgetRevision']
}>()
const emit = defineEmits<{ saved: [] }>()
const period = ref<'daily' | 'monthly'>('monthly')
const cap = ref('')
const points = ref('')
const rpm = ref<number | ''>('')
const tpm = ref<number | ''>('')
const webhook = ref(false)
const operation = ref('')
const version = ref(0)
function prepare() {
  operation.value = crypto.randomUUID()
  const v = props.current
  version.value = v?.version ?? 0
  period.value = v?.period ?? 'monthly'
  cap.value = v?.cap_micros ? String(v.cap_micros / 1e6) : ''
  const raw = String(v?.cap_centipoints ?? 0).padStart(3, '0')
  points.value = v?.cap_centipoints ? raw.slice(0,-2) + '.' + raw.slice(-2) : ''
  rpm.value = v?.rpm ?? ''
  tpm.value = v?.tpm ?? ''
  webhook.value = v?.webhook ?? false
}
async function save(note: string, reset: boolean) {
  if (cap.value && !/^\d+(\.\d{1,6})?$/.test(cap.value)) throw new Error('预算最多支持六位小数')
  const [whole, fraction = ''] = cap.value.split('.')
  const amount = Number(whole) * 1e6 + Number(fraction.padEnd(6, '0'))
  if (cap.value && (!Number.isSafeInteger(amount) || amount < 1)) throw new Error('预算金额超出范围')
  if (points.value && !/^\d+(\.\d{1,2})?$/.test(points.value)) throw new Error('点点上限最多支持两位小数')
  const [units, cents = ''] = points.value.split('.')
  const limit = Number(units) * 100 + Number(cents.padEnd(2, '0'))
  if (points.value && (!Number.isSafeInteger(limit) || limit < 1)) throw new Error('点点上限超出范围')
  await unwrap(api.PUT('/api/v1/customer-management/{org_id}/budgets/{subject_id}', {
    params: { path: { org_id: props.orgId, subject_id: props.subject } },
    body: {
      tag: props.tag ?? null, expected_version: version.value, operation_id: operation.value, reset, note,
      period: period.value, cap_centipoints: points.value ? limit : null, cap_micros: cap.value ? amount : null, rpm: rpm.value || null,
      tpm: tpm.value || null, webhook: webhook.value
    }
  }))
}
</script>

<template>
  <ActionDialog label="分配预算" :description="name" :action="note => save(note, false)" @open="prepare" @done="emit('saved')">
    <div class="ds-form">
      <label>预算上限（元）<input v-model.trim="cap" inputmode="decimal" placeholder="留空不限"/></label>
      <label>点点上限（点）<input v-model.trim="points" inputmode="decimal" placeholder="留空不限，如 50.25"/></label>
      <label>重置周期<select v-model="period"><option value="monthly">每月 1 日零点</option><option value="daily">每日零点</option></select></label>
      <div class="ds-fields">
        <label>每分钟请求数<input v-model.number="rpm" type="number" min="1" step="1" placeholder="留空不限"/></label>
        <label>每分钟 Token 数<input v-model.number="tpm" type="number" min="1" step="1" placeholder="留空不限"/></label>
      </div>
      <label class="ds-check"><input type="checkbox" v-model="webhook"/>预算不足时发送签名 Webhook</label>
      <small>按北京时间累计。点点上限按实扣点数控制，不含次数包、Token 包和现金。金额上限含换点前售价，普通套餐整笔抵扣不占金额。两项可同时设置，调额保留本期用量。Webhook 仅用于金额预算。</small>
    </div>
  </ActionDialog>
  <ActionDialog v-if="current?.cap_micros || current?.cap_centipoints" label="期中重置" color="warning" variant="ghost"
    :description="name + ' 的已用预算将从当前时刻重新累计，原账单和未结算请求保留在原版本。'"
    :action="note => save(note, true)" @open="prepare" @done="emit('saved')"/>
</template>
