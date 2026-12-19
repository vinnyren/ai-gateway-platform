<script setup lang="ts">
import type { Schemas } from '../../api/client'

type Budget = Schemas['CustomerBudget']
defineProps<{ legacy?: boolean }>()
const budget = defineModel<Budget>({ required: true })
const value = (event: Event) => (event.target as HTMLInputElement).value.trim()
const amount = (event: Event) => (value(event) === '' ? null : Number(value(event)))
function rates(map?: Record<string, number> | null) {
  return Object.entries(map ?? {})
    .map(([key, n]) => key + '=' + n)
    .join(', ')
}
function parse(event: Event) {
  const field = event.target as HTMLInputElement
  field.setCustomValidity('')
  const entries = value(event)
    .split(/[,，]/)
    .filter((s) => s.trim())
    .map((pair) => {
      const [name, number, extra] = pair.trim().split('=')
      if (
        !name.trim() ||
        !number?.trim() ||
        !Number.isFinite(Number(number)) ||
        Number(number) < 0 ||
        extra !== undefined
      )
        field.setCustomValidity('每项请按 名称=非负数 填写，多项用逗号分隔')
      return [name.trim(), Number(number)]
    })
  if (entries.length !== new Set(entries.map((entry) => entry[0])).size)
    field.setCustomValidity('同一项不能重复填写')
  return entries.length ? (Object.fromEntries(entries) as Record<string, number>) : null
}
function windows(event: Event) {
  const entries = parse(event)
  budget.value.budget_limits = entries
    ? Object.entries(entries).map(([budget_duration, max_budget]) => ({ budget_duration, max_budget }))
    : null
}
</script>

<template>
  <div class="ds-fields">
    <label
      >硬预算（元）<input
        type="number"
        min="0"
        step="any"
        placeholder="不限"
        :value="budget.max_budget"
        @input="budget.max_budget = amount($event)"
    /></label>
    <template v-if="!legacy">
      <label
        >预警金额（元）<input
          type="number"
          min="0"
          step="any"
          placeholder="不预警"
          :value="budget.soft_budget"
          @input="budget.soft_budget = amount($event)"
      /></label>
      <label
        >重置周期<input
          placeholder="留空不重置，如 1mo"
          :value="budget.budget_duration"
          @input="budget.budget_duration = value($event) || null"
      /></label>
      <label
        >达到上限<select v-model="budget.cap_policy">
          <option :value="null">沿用默认</option>
          <option value="pause_until_reset">暂停至重置</option>
          <option value="pause_allow_increase">暂停并允许申请提额</option>
        </select></label
      >
      <details class="ds-span">
        <summary>模型、速率与多周期上限</summary>
        <div class="ds-fields">
          <label
            >每分钟请求数<input
              type="number"
              min="0"
              :value="budget.rpm_limit"
              @input="budget.rpm_limit = amount($event)"
          /></label>
          <label
            >每分钟 Token 数<input
              type="number"
              min="0"
              :value="budget.tpm_limit"
              @input="budget.tpm_limit = amount($event)"
          /></label>
          <label class="ds-span"
            >允许的模型 ID<input
              placeholder="多个 ID 用逗号分隔"
              :value="budget.allowed_models?.join(', ')"
              @change="
                budget.allowed_models = value($event)
                  ? value($event)
                      .split(/[,，]/)
                      .map((x) => x.trim())
                      .filter(Boolean)
                  : null
              "
          /></label>
          <label class="ds-span"
            >按模型限制 RPM<input
              placeholder="model-a=20, model-b=10"
              :value="rates(budget.model_rpm_limit)"
              @change="budget.model_rpm_limit = parse($event)"
          /></label>
          <label class="ds-span"
            >按模型限制 TPM<input
              placeholder="model-a=8000, model-b=4000"
              :value="rates(budget.model_tpm_limit)"
              @change="budget.model_tpm_limit = parse($event)"
          /></label>
          <label class="ds-span"
            >独立周期上限（元）<input
              placeholder="1h=10, 7d=150"
              :value="budget.budget_limits?.map((w) => w.budget_duration + '=' + w.max_budget).join(', ')"
              @change="windows"
          /></label>
        </div>
      </details>
    </template>
  </div>
</template>
