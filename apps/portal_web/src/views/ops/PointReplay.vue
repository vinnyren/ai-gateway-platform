<script setup lang="ts">
import { ref, watch } from 'vue'
import { api, unwrap, errorText, type Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'

const props = defineProps<{ versions: number[]; latest: number }>()
const version = ref(props.latest)
const result = ref<Schemas['Replay']>()
const error = ref('')
const busy = ref(false)
let revision = 0
watch(() => props.latest, v => { version.value = v })
watch(version, () => { revision++; result.value = undefined; error.value = ''; busy.value = false })
async function run() {
  const id = ++revision
  busy.value = true
  result.value = undefined
  error.value = ''
  try {
    const report = await unwrap(api.GET('/api/v1/price-books/{version}/points-replay', {
      params: { path: { version: String(version.value) } }
    }))
    if (id === revision) result.value = report
  } catch (e) {
    if (id === revision) error.value = errorText(e)
  } finally {
    if (id === revision) busy.value = false
  }
}
</script>
<template>
  <section aria-label="点点回放" class="work-panel p-5">
    <div class="flex flex-wrap items-center gap-3">
      <h2 class="text-base font-semibold mr-auto">点点回放</h2>
      <select v-model.number="version" aria-label="回放价目版本" class="p-2 text-sm bg-muted rounded">
        <option v-for="v in versions" :key="v" :value="v">价目 v{{ v }}</option>
      </select>
      <SButton size="sm" :loading="busy" @click="run">回放近 30 天</SButton>
    </div>
    <p class="text-sm text-muted-foreground mt-2">最多核对最近 5,000 条客户计量记录。按所选版本重新试算，原账单保持不变。点点按原报价折元，组合按实际产出比例回放，现金套餐抵扣不参与。</p>
    <SAlert v-if="error" color="destructive" :description="error" />
    <div v-if="result" role="status" class="text-sm mt-4">
      <p>v{{ result.version }} · 每元 {{ result.policy.points_per_yuan }} 点 · {{ result.policy.rounding === 'up' ? '向上取整' : '四舍五入' }} · 截至 {{ formatTime(result.end) }}</p>
      <p class="mt-2">检查 {{ result.examined }} 条{{ result.limited ? '（已截取）' : '' }}，可比 {{ result.matched }} 条，排除套餐 {{ result.excluded_plan }} 条、缺价 {{ result.missing_price }} 条。</p>
      <p v-if="result.ledger_mismatch" class="text-destructive">计量与原账借方不符 {{ result.ledger_mismatch }} 条，需财务核对。</p>
      <div v-if="result.matched" class="results">
        <span>原计费折元<b>{{ formatMicros(result.original_micros) }}</b></span>
        <span>模拟点数<b>{{ result.charged }}</b></span>
        <span>折合金额<b>{{ formatMicros(result.replay_micros) }}</b></span>
        <span>舍入尾差（点）<b>{{ result.residue }}</b></span>
      </div>
      <p v-else class="mt-2">没有可比的计量记录，请检查所选版本是否包含这些模型和价格等级。</p>
    </div>
  </section>
</template>
<style scoped>
.results {display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:16px;margin-top:16px}
.results span {color:hsl(var(--muted-foreground));min-width:0}
.results b {display:block;color:var(--ink);font-size:18px;overflow-wrap:anywhere}
</style>
