<script setup lang="ts">
import { computed } from 'vue'
import { parseJsonObject } from '../../staff/json'
import type { Schemas } from '../../api/client'

const draft = defineModel<string>({ required: true })
const source = computed(() => parseJsonObject(draft.value))
const defaults: Schemas['PointPolicy'] = {
  points_per_yuan: 100, contract_ppm: 1000000, period_ppm: 1000000, group_ppm: 1000000, rounding: 'nearest'
}
const factors = [
  ['contract_ppm', '合同折扣'], ['period_ppm', '时段系数'], ['group_ppm', '用户组系数']
] as const
const policy = computed(() => ({ ...defaults, ...(source.value?.points as Partial<typeof defaults> | undefined) }))
function update(field: keyof typeof defaults, value: string | number) {
  if (!source.value) return
  draft.value = JSON.stringify({ ...source.value, points: { ...policy.value, [field]: value } }, null, 2)
}
function numberInput(event: Event, key: keyof typeof defaults, multiplier = 1) {
  const input = event.target as HTMLInputElement
  update(key, input.value ? Math.round(input.valueAsNumber * multiplier) : 0)
}
</script>

<template>
  <fieldset :disabled="!source" class="points-grid">
    <legend>点点换算 · 影子计价</legend>
    <label>每元点数
      <input type="number" min="1" max="1000000" :value="policy.points_per_yuan" @input="numberInput($event, 'points_per_yuan')" />
    </label>
    <label v-for="[key,label] of factors" :key="key">{{ label }}（%）
      <input type="number" min="0.0001" step="0.0001" max="1000" :value="policy[key] / 10000" @change="numberInput($event, key, 10000)" />
    </label>
    <label>舍入方式
      <select :value="policy.rounding" @change="update('rounding', ($event.target as HTMLSelectElement).value)">
        <option value="nearest">四舍五入</option><option value="up">向上取整</option>
      </select>
    </label>
    <p>按售价依次叠加，合计倍率须在 0.1 至 10 之间。审批后可按版本回放，不扣减钱包或套餐。</p>
  </fieldset>
</template>
<style scoped>
.points-grid { display:grid;grid-template-columns:repeat(auto-fit,minmax(128px,1fr));gap:10px;min-width:0;font-size:13px }
legend { padding-bottom:8px;font-weight:600 }
input,select { display:block;width:100%;padding:7px 10px;margin-top:4px;border-radius:6px;border:1px solid hsl(var(--input));background:white }
p {grid-column:1/-1;color:hsl(var(--muted-foreground))}
</style>
