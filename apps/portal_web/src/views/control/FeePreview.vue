<script setup lang="ts">
import { ref, watch } from 'vue'
import { api, errorText, unwrap, type Schemas } from '../../api/client'

const props = defineProps<{
  month: string
  revision: string
  amount: string
  basis: Schemas['SharedFee']['basis']
  weights: Record<string, number>
  valid: boolean
}>()
const rows = ref<Schemas['FeeShare'][]>([])
const error = ref('')
const busy = ref(false)
let generation = 0
watch(props, () => {
  generation++
  rows.value = []
  error.value = ''
  busy.value = false
}, { deep: true })

async function preview() {
  const version = ++generation
  busy.value = true
  error.value = ''
  rows.value = []
  try {
    const result = await unwrap(api.POST('/api/v1/governance/months/{month}/fee-preview', {
      params: { path: { month: props.month } },
      body: {
        revision: props.revision, amount: props.amount, basis: props.basis,
        bps: props.basis === 'fixed' ? { ...props.weights } : {},
      },
    }))
    if (version === generation) rows.value = result
  } catch (reason) {
    if (version === generation) error.value = errorText(reason)
  } finally {
    if (version === generation) busy.value = false
  }
}
</script>

<template>
  <section aria-label="平台费试算" aria-live="polite">
    <p>按部门试算，含部门明确但未标记项目的用量。正式分摊前需补齐项目。试算无需凭证，不产生账单和分录。</p>
    <SButton type="button" variant="outline" :disabled="!valid || !revision" :loading="busy" @click="preview">试算平台费</SButton>
    <p v-if="error" role="alert">{{ error }}</p>
    <table v-if="rows.length">
      <thead><tr><th>部门</th><th>{{ basis === 'fixed' ? '基点' : basis === 'usage' ? '成本（微元）' : '份数' }}</th><th>预计分摊（元）</th></tr></thead>
      <tbody><tr v-for="row in rows" :key="row.department_id"><td>{{ row.department }}</td><td>{{ row.weight }}</td><td>{{ row.amount_yuan }}</td></tr></tbody>
    </table>
  </section>
</template>
