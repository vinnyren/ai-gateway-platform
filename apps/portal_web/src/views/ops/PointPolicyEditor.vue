<script setup lang="ts">
import { computed } from 'vue'
import type { Draft } from './priceForm'
import type { Schemas } from '../../api/client'

const source = defineModel<Draft>({ required: true })
const defaults: Schemas['PointPolicy'] = {
  points_per_yuan: 100, contract_ppm: 1000000, period_ppm: 1000000, group_ppm: 1000000, rounding: 'nearest', rules: []
}
const factors = [
  ['contract_ppm', '合同折扣'], ['period_ppm', '时段系数'], ['group_ppm', '用户组系数']
] as const
const policy = computed(() => ({ ...defaults, ...(source.value?.points as Partial<typeof defaults> | undefined) }))
function update(field: keyof typeof defaults, value: string | number | Rule[]) {
  if (!source.value) return
  source.value.points = { ...policy.value, [field]: value }
}
function numberInput(event: Event, key: keyof typeof defaults, multiplier = 1) {
  const input = event.target as HTMLInputElement
  update(key, input.value ? Math.round(input.valueAsNumber * multiplier) : 0)
}
type Rule = Schemas['PointRule']
const stages = {channel:'渠道', period:'时段', group:'价格等级', volume:'用量阶梯', plan:'套餐折扣'}
const rules = computed(() => Array.isArray(policy.value.rules) ? policy.value.rules.filter(Boolean) : [])
const initial: Rule = { stage:'volume', ppm: 950000, model:'*', channel:'*', group:'*', minimum:0, start:0, end:24, priority:0, stop:false }
function changeRule(index:number, field:keyof Rule, event:Event) {
  const node = event.target as HTMLInputElement
  const value = node.type === 'checkbox' ? node.checked : node.type === 'number' ? (node.value ? node.valueAsNumber : null) : node.value
  update('rules', rules.value.map((rule,i) => i === index ? {...rule, [field]:value} : rule))
}
const billing = computed(() => ({rounding:'up', failure:'usage', ...(source.value?.billing as object)}))
function editBilling(field:string, event:Event) {
  source.value.billing = {...billing.value, [field]:(event.target as HTMLSelectElement).value}
}
const factor = computed(() => factors.reduce((result,[key]) => result * policy.value[key]/1e6,1))
</script>

<template>
  <fieldset :disabled="!source" class="points-grid">
    <legend>计费口径</legend>
    <label>微元舍入
      <select :value="billing.rounding" @change="editBilling('rounding',$event)">
        <option value="up">向上取整</option><option value="nearest">四舍五入</option><option value="down">向下取整</option>
      </select>
    </label>
    <label>失败调用
      <select :value="billing.failure" @change="editBilling('failure',$event)">
        <option value="usage">按实际用量</option><option value="waive">免收</option><option value="with_output">有输出才计费</option>
      </select>
    </label>
    <p>现金账最小单位为 1 微元。外币按本版汇率折合人民币，单价向上取整。拦截后没有计量事件的请求不收费。失败调用有可见输出或推理用量时，按“有输出”处理。</p>
  </fieldset>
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
    <p>每笔舍入至 0.01 点。默认合计倍率 {{ factor.toFixed(4) }}。审批后可按版本回放，回放不扣减钱包或套餐。</p>
    <strong v-if="factor < 0.1 || factor > 10" class="text-destructive">合计倍率应在 0.1 至 10 之间。</strong>
    <details class="all">
      <summary>条件倍率（{{ rules.length }}）</summary>
      <p>渠道 → 时段 → 价格等级 → 用量阶梯 → 套餐折扣。同一阶段以精确模型、最长前缀、全局为序，再按优先级从高到低选一条。时段和用量均含起点、不含终点。</p>
      <div v-for="(r,i) in rules" :key="i" class="points-grid rule">
        <label>阶段<select :value="r.stage" @change="changeRule(i,'stage',$event)">
          <option v-for="(name,k) in stages" :key="k" :value="k">{{ name }}</option>
        </select></label>
        <label>百万分比<input type="number" min="1" max="10000000" :value="r.ppm" @change="changeRule(i,'ppm',$event)" /></label>
        <label>模型或前缀 *<input :value="r.model ?? '*'" @change="changeRule(i,'model',$event)" /></label>
        <label>渠道<input :value="r.channel ?? '*'" @change="changeRule(i,'channel',$event)" /></label>
        <label>价格等级<input :value="r.group ?? '*'" @change="changeRule(i,'group',$event)" /></label>
        <label>起始小时<input type="number" min="0" max="23" :value="r.start ?? 0" @change="changeRule(i,'start',$event)" /></label>
        <label>结束小时<input type="number" min="0" max="24" :value="r.end ?? 24" @change="changeRule(i,'end',$event)" /></label>
        <label>最少 token<input type="number" min="0" :value="r.minimum ?? 0" @change="changeRule(i,'minimum',$event)" /></label>
        <label>少于 token<input type="number" min="1" :value="r.maximum" placeholder="不限" @change="changeRule(i,'maximum',$event)" /></label>
        <label>优先级<input type="number" :value="r.priority ?? 0" @change="changeRule(i,'priority',$event)" /></label>
        <label>停止叠加<input type="checkbox" :checked="r.stop" @change="changeRule(i,'stop',$event)" /></label>
        <SButton size="sm" type="button" variant="outline" @click="update('rules', rules.filter((_,j)=>i!==j))">移除规则</SButton>
      </div>
      <SButton size="sm" type="button" variant="outline" :disabled="rules.length>=100" @click="update('rules',[...rules, initial])">新增条件倍率</SButton>
    </details>
  </fieldset>
</template>
<style scoped>
.points-grid { display:grid;grid-template-columns:repeat(auto-fit,minmax(128px,1fr));gap:10px;min-width:0;font-size:13px }
.all { grid-column:1/-1 }
summary {cursor:pointer}
.rule {margin:12px 0;padding:10px;border:1px solid hsl(var(--border));border-radius:6px}
legend { padding-bottom:8px;font-weight:600 }
input,select { display:block;width:100%;padding:7px 10px;margin-top:4px;border-radius:6px;border:1px solid hsl(var(--input));background:white }
p {grid-column:1/-1;color:hsl(var(--muted-foreground))}
</style>
