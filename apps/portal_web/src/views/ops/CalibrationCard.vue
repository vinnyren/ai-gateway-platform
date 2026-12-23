<script setup lang="ts">
import FieldReview from '../../staff/FieldReview.vue'
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import { useStaff } from '../../staff/perms'
import { blankPrice, unique, validPrice, type Price } from './priceForm'
import PriceRuleFields from './PriceRuleFields.vue'

const props = defineProps<{ version: number }>()
const { can } = useStaff()
const show = ref(false)
const source = ref('')
const today = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date())
const asOf = ref(today)
const rows = ref<{name:string;kind:'models'|'channels';price:Price}[]>([{name:'',kind:'models',price:blankPrice()}])
const error = ref('')
const pending = ref(false)
const report = ref<Schemas['Report'] | null>(null)
watch([source,asOf,rows], () => {
  report.value = null
  error.value = ''
}, {deep:true})
const url = '/api/v1/price-books/{version}/calibration'
const params = computed(() => ({ path: { version: String(props.version) } }))
const check = useQuery({
  queryKey: ['calibration', computed(() => props.version)],
  queryFn: () => unwrap(api.GET(url, { params: params.value }))
})
const last = computed(() => check.data.value)
const overdue = computed(
  () => !last.value || Date.now() >= Date.parse(last.value.as_of + 'T00:00:00+08:00') + 14 * 86400000
)
const parsed = computed(() => {
  if (!source.value.trim() || !asOf.value || asOf.value>today || !rows.value.length ||
    !rows.value.every(r => r.name.trim() && validPrice(r.price)) ||
    !unique(rows.value.map(r=>r.kind+'/'+r.name))) return null
  const group = (kind:string) => Object.fromEntries(rows.value.filter(r => r.kind===kind).map(r=>[r.name,r.price]))
  return {source:source.value,as_of:asOf.value,models:group('models'),channels:group('channels')}
})
async function compare() {
  if (!parsed.value || pending.value) return
  error.value = ''
  report.value = null
  pending.value = true
  try {
    report.value = await unwrap(
      api.POST(url, {
        params: params.value,
        body: parsed.value as Schemas['Snapshot']
      })
    )
    await check.refetch()
  } catch (e) {
    error.value = errorText(e)
  } finally {
    pending.value = false
  }
}

function download() {
  if (!report.value) return
  const link = document.createElement('a')
  const data = new Blob([JSON.stringify(report.value, null, 2)], { type: 'application/json' })
  link.href = URL.createObjectURL(data)
  link.download = 'calibration-v' + props.version + '.json'
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}
</script>

<template>
  <SCard title="双周校准" description="按厂商公开价核对模型基准成本和渠道成本。不会自动改价。">
    <SSpinner v-if="check.isPending.value" />
    <SAlert v-else-if="check.isError.value" color="destructive" :description="errorText(check.error.value)" />
    <div v-else class="flex flex-wrap items-center gap-3 text-sm">
      <STag v-if="overdue" color="warning" variant="soft" content="待校准" />
      <span v-if="last"
        >上次核对 {{ formatTime(last.checked_at) }} · 报价日期 {{ last.as_of }} · 已比 {{ last.compared }} · 变化
        {{ last.changed }} · 缺失 {{ last.missing }} · 新增 {{ last.new }}</span
      >
      <span v-else>当前版本暂无校准记录</span>
      <SButton
        v-if="can('price_book:request')"
        size="sm"
        variant="outline"
        :aria-expanded="show"
        @click="show = !show"
        >{{ show ? '收起校准' : '导入厂商报价' }}</SButton
      >
    </div>
    <form v-if="show && can('price_book:request')" class="mt-4 grid gap-3" @submit.prevent="compare">
      <p class="text-sm text-muted-foreground">
        按报价原币填写，每个模型或渠道只填一次。最多 2,000 条，未填写的现有条目会标为缺少报价。
      </p>
      <fieldset class="calibration" :disabled="pending">
        <div class="fields">
          <label>报价来源<input v-model.trim="source" maxlength="180" placeholder="例如 厂商公开价目表" required /></label>
          <label>报价日期<input v-model="asOf" type="date" :max="today" required /></label>
        </div>
        <div v-for="(item,i) in rows" :key="i" class="quote-rule">
          <div class="fields">
            <label>报价对象<select v-model="item.kind"><option value="models">模型</option><option value="channels">渠道</option></select></label>
            <label>报价标识<input v-model.trim="item.name" maxlength="200" required placeholder="与价目中的标识一致" /></label>
          </div>
          <PriceRuleFields v-model="item.price" />
          <SButton type="button" size="sm" variant="ghost" :disabled="rows.length===1" @click="rows.splice(i,1)">移除报价</SButton>
        </div>
        <SButton type="button" size="sm" variant="outline" :disabled="rows.length>=2000" @click="rows.push({name:'',kind:'models',price:blankPrice()})">增加报价</SButton>
      </fieldset>
      <SAlert v-if="error" color="destructive" :description="error" />
      <div class="flex gap-3">
        <SButton type="submit" :disabled="!parsed" :loading="pending">生成差异报告</SButton>
        <SButton v-if="report" type="button" variant="outline" @click="download">下载报告</SButton>
      </div>
      <div v-if="report" class="text-sm grid gap-2">
        <strong>v{{ report.version }} · {{ report.source }} · {{ report.as_of }}</strong>
        <p v-if="!report.differences.length">所有报价一致</p>
        <details v-for="d in report.differences" :key="d.kind + '/' + d.name">
          <summary class="cursor-pointer">
            {{ d.kind === 'models' ? '模型' : '渠道' }} · {{ d.name }} · {{ d.changed.join('、') }}
          </summary>
          <div class="fields">
            <FieldReview label="当前规则" :value="d.current" />
            <FieldReview label="厂商报价" :value="d.published" />
          </div>
        </details>
      </div>
    </form>
  </SCard>
</template>

<style scoped>
.calibration {font-size:13px;min-width:0}
.fields {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(144px,100%),1fr));gap:10px}
.fields input,.fields select {display:block;width:100%;margin-top:4px;padding:7px;border:1px solid hsl(var(--input));border-radius:6px;background:hsl(var(--background))}
.quote-rule {border-top:1px solid hsl(var(--border));padding:12px 0;margin-top:12px}
</style>
