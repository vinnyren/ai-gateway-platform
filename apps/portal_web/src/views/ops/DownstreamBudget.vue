<script setup lang="ts">
import { ref, watch, useId } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, unwrap, type Schemas } from '../../api/client'

type Budget = Schemas['CustomerBudget']
defineProps<{ legacy?: boolean }>()
const budget = defineModel<Budget>({ required: true })
const value = (event: Event) => (event.target as HTMLInputElement).value.trim()
const amount = (event: Event) => (value(event) === '' ? null : Number(value(event)))

const units = { s: '秒', m: '分钟', h: '小时', d: '天', w: '周', mo: '个月' }
type Period = { count: number | '', unit: string }
type Rule = { id: string, allow: boolean, rpm: number | '', tpm: number | '' }
type WindowLimit = Period & { yuan: number | '' }
const modelList = useId()
const market = useQuery({
  queryKey: ['marketplace', 'budgetChoices'],
  queryFn: () => unwrap(api.GET('/api/v1/marketplace')),
  staleTime: 60000
})
function period(code?: string | null): Period {
  const match = code?.match(/^(\d+)(mo|[smhdw])$/)
  return match ? { count: Number(match[1]), unit: match[2] } : { count: '', unit: 'mo' }
}
const duration = (p: Period) => String(p.count) + p.unit
const reset = ref<Period>(period())
const rules = ref<Rule[]>([])
const windows = ref<WindowLimit[]>([])

watch(budget, (b) => {
  reset.value = period(b.budget_duration)
  const ids = new Set([...(b.allowed_models ?? []), ...Object.keys(b.model_rpm_limit ?? {}), ...Object.keys(b.model_tpm_limit ?? {})])
  rules.value = Array.from(ids, id => ({
    id, allow: b.allowed_models?.includes(id) ?? false,
    rpm: b.model_rpm_limit?.[id] ?? '', tpm: b.model_tpm_limit?.[id] ?? ''
  }))
  windows.value = (b.budget_limits ?? []).map(w => ({ ...period(w.budget_duration), yuan: w.max_budget }))
}, { immediate: true })

function storeRates(key: 'rpm' | 'tpm') {
  const rows = rules.value.filter(r => r[key] !== '')
  return rows.length ? Object.fromEntries(rows.map(r => [r.id.trim(), Number(r[key])])) : null
}
watch(rules, rows => {
  const allowed = rows.filter(r => r.allow).map(r => r.id.trim())
  budget.value.allowed_models = allowed.length ? allowed : null
  budget.value.model_rpm_limit = storeRates('rpm')
  budget.value.model_tpm_limit = storeRates('tpm')
}, {deep:true})
watch(reset, p => { budget.value.budget_duration = p.count === '' ? null : duration(p) }, {deep:true})
watch(windows, rows => {
  budget.value.budget_limits = rows.length ? rows.map(w => ({
    budget_duration: duration(w), max_budget: Number(w.yuan)
  })) : null
}, {deep:true})
function invalidRule(r: Rule) {
  if (!r.id.trim()) return '选择或输入模型 ID'
  if (rules.value.filter(x => x.id.trim() === r.id.trim()).length > 1) return '同一模型只能设置一次'
  if (!r.allow && r.rpm === '' && r.tpm === '') return '请选择允许访问或设置一项速率上限'
  return ''
}
const duplicate = (row: WindowLimit) => windows.value.filter(w => duration(w) === duration(row)).length > 1
const vValidity = (el: HTMLInputElement, binding: { value: string }) => el.setCustomValidity(binding.value)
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
      <label>重置周期<input type="number" v-model="reset.count" min="1" max="999999" placeholder="留空不重置"></label>
      <label>重置单位<select v-model="reset.unit">
        <option v-for="(name, code) in units" :key="code" :value="code">{{ name }}</option>
      </select></label>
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
          <datalist :id="modelList">
            <option v-for="m in market.data.value?.models" :value="m.model" :key="m.model">{{ m.display_name }}</option>
          </datalist>
          <strong class="ds-span">模型授权与速率</strong>
          <p class="ds-span ds-tip">勾选任一模型后，仅允许勾选的模型。全部不勾选时不增加模型限制。可从公开目录选择，也可填写私有模型别名。留空的速率沿用上级设置。</p>
          <div v-for="(r, i) in rules" :key="i" class="ds-span ds-fields rule">
            <label>模型 ID<input v-model="r.id" required :list="modelList" v-validity="invalidRule(r)" /></label>
            <label class="ds-check"><input type="checkbox" v-model="r.allow">允许访问</label>
            <label>按模型限制 RPM<input type="number" v-model="r.rpm" min="0" placeholder="请求数 / 分钟"></label>
            <label>按模型限制 TPM<input type="number" v-model="r.tpm" min="0" placeholder="Token 数 / 分钟"></label>
            <small class="ds-span text-destructive" v-if="invalidRule(r)">{{ invalidRule(r) }}</small>
            <SButton type="button" size="sm" variant="outline" @click="rules.splice(i,1)">移除模型限制</SButton>
          </div>
          <SButton type="button" size="sm" variant="outline" @click="rules.push({id:'',allow:false,rpm:'',tpm:''})">添加模型限制</SButton>
          <strong class="ds-span">独立周期上限</strong>
          <p class="ds-span ds-tip">各周期分别累计。任一周期达到上限即触发上限策略。可同时约束小时用量和每周总额。</p>
          <div v-for="(w, i) in windows" :key="i" class="ds-span ds-fields rule">
            <label>周期长度<input type="number" required min="1" max="999999" v-model="w.count" v-validity="duplicate(w) ? '周期重复' : ''"></label>
            <label>周期单位<select v-model="w.unit">
              <option v-for="(name,code) in units" :key="code" :value="code">{{ name }}</option>
            </select></label>
            <label>独立周期上限（元）<input type="number" required min="0" step="any" v-model="w.yuan"></label>
            <SButton type="button" size="sm" variant="outline" @click="windows.splice(i,1)">移除周期</SButton>
            <small v-if="duplicate(w)" class="ds-span text-destructive">周期重复，请调整长度或单位</small>
          </div>
          <SButton type="button" size="sm" variant="outline" @click="windows.push({count:1,unit:'d',yuan:''})">添加预算周期</SButton>
        </div>
      </details>
    </template>
  </div>
</template>
<style scoped>
.rule { border: 1px solid var(--border); border-radius: 8px; padding: 12px; align-items: end; }
</style>
