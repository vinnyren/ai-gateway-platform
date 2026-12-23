<script setup lang="ts">
/** 套餐：上新经审批；下架后不再售卖，已购的到期为止。 */
import PointOffers from '../PointOffers.vue'
import { computed, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useLatestPriceBook } from '../../staff/perms'
import { staffStatus, statusColor } from '../../staff/labels'
import { useStaff } from '../../staff/perms'

type Plan = Schemas['PlanOut']

const queryClient = useQueryClient()
const { can } = useStaff()
const includeRetired = ref(false)
const plans = useQuery({
  queryKey: ['plans', includeRetired],
  queryFn: () => unwrap(api.GET('/api/v1/plans', { params: { query: { include_retired: includeRetired.value } } }))
})

const {content} = useLatestPriceBook(() => can('price_book:read'))
function newPlan() {
  return {code:'', name:'', price:30, duration_days:30, buckets:[
    {models:['*'],unit:'tokens',limit:1000000,window:'rolling_5h'},
    {models:['*'],unit:'requests',limit:1000,window:'daily'}
  ]}
}
const draft = ref(newPlan())
const issue = computed(() => {
  const d=draft.value
  if (!/^[\x21-\x7e]{1,64}$/.test(d.code) || !d.name.trim()) return '请填写唯一的英文编码和套餐名称。'
  if (!Number.isSafeInteger(d.duration_days) || d.duration_days<1 || d.price<0 || !Number.isSafeInteger(Math.round(d.price*1e6))) return '请检查有效天数和价格。'
  if (!d.buckets.length || d.buckets.length>8) return '请保留 1 至 8 个额度桶。'
  if (d.buckets.some(b => !b.models.length || (b.models.includes('*') && b.models.length>1))) return '每个额度桶请选择全部模型或指定模型。'
  if (d.buckets.some(b => b.limit<=0 || !Number.isSafeInteger(b.unit==='micros'?Math.round(b.limit*1e6):b.limit))) return '额度必须大于零，次数和 token 仅支持整数。'
  return ''
})
async function requestPublish(reason: string) {
  const {price,buckets,...meta} = draft.value
  const plan = {...meta, price_micros:Math.round(price*1e6),buckets:buckets.map(b => ({
    ...b,limit:b.unit==='micros'?Math.round(b.limit*1e6):b.limit
  }))}
  await unwrap(api.POST('/api/v1/plans/publish-requests', { body: { plan, reason } }))
}
async function retire(p: Plan, note: string) {
  await unwrap(api.POST('/api/v1/plans/{code}/retire', { params: { path: { code: p.code } }, body: { note } }))
  await queryClient.invalidateQueries({ queryKey: ['plans'] })
}

const UNITS: Record<string, string> = { micros: '金额', tokens: 'token', requests: '次' }
const WINDOWS: Record<string, string> = { rolling_5h: '滚动 5 小时', daily: '每天', weekly_7d: '滚动 7 天', monthly: '每月', lifetime: '有效期内' }
const bucketText = (b: Record<string, unknown>) =>
  `${(b.models as string[]).join(',')}：${WINDOWS[String(b.window)] ?? b.window} ${
    b.unit === 'micros' ? formatMicros(Number(b.limit)) : `${Number(b.limit).toLocaleString('zh-CN')} ${UNITS[String(b.unit)] ?? b.unit}`
  }`

const columns = [
  { accessorKey: 'name', header: '套餐' },
  { accessorKey: 'price_micros', header: '价格' },
  { accessorKey: 'duration_days', header: '时长' },
  { accessorKey: 'buckets', header: '额度' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'code', header: '' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">套餐</h1>
        <p class="text-sm text-muted-foreground">额度窗口：滚动 5 小时、每天、滚动 7 天、每月、有效期内；单位：金额（微元）、token、次。</p>
      </div>
      <ActionDialog
        v-if="can('plan:request')"
        label="上新套餐"
        variant="solid"
        description="套餐经另一位同事复核后发布。已发布的编码不可复用，调整价格请使用新编码。"
        :ready="!issue"
        :action="requestPublish"
        @open="draft = newPlan()"
      >
        <div class="plan-form">
          <div class="fields">
            <label>套餐编码<input v-model.trim="draft.code" maxlength="64" placeholder="例如 pro-month" required /></label>
            <label>套餐名称<input v-model.trim="draft.name" placeholder="例如 专业版月包" required /></label>
            <label>售价（元）<input v-model.number="draft.price" type="number" min="0" step="0.000001" required /></label>
            <label>有效期（天）<input v-model.number="draft.duration_days" type="number" min="1" required /></label>
          </div>
          <p>售价为 0 时免费开通。有效期从购买时开始计算，到期未用额度失效。</p>
          <p>额度桶按模型、窗口和单位分别统计。一次请求须能由一个桶完整覆盖，超额时转用余额。自然日和自然月按北京时间重置，滚动窗口持续计算过去 5 小时或 7 天。</p>
          <fieldset v-for="(b,i) in draft.buckets" :key="i">
            <legend>额度桶 {{ i+1 }}</legend>
            <div class="fields">
              <label>计量单位<select v-model="b.unit" @change="b.limit=b.unit==='micros'?10:1000">
                <option value="tokens">Token</option><option value="requests">调用次数</option><option value="micros">金额（元）</option>
              </select></label>
              <label>额度上限（{{ b.unit==='micros'?'元':UNITS[b.unit] }}）<input v-model.number="b.limit" type="number" :min="b.unit==='micros'?0.000001:1" :step="b.unit==='micros'?0.000001:1" required /></label>
              <label>重置窗口<select v-model="b.window">
                <option v-for="(name,key) in WINDOWS" :key="key" :value="key">{{ name }}</option>
              </select></label>
            </div>
            <p>{{ b.unit==='tokens'?'含输入、输出、缓存读写和推理用量。':b.unit==='micros'?'按客户售价扣减额度。':'每次命中套餐的调用计 1 次。' }}</p>
            <div class="models">
              <label><input type="checkbox" :checked="b.models.includes('*')" @change="b.models=($event.target as HTMLInputElement).checked?['*']:[]" />全部模型（含后续上架）</label>
              <label v-for="name in Object.keys(content?.models ?? {})" :key="name">
                <input type="checkbox" :checked="b.models.includes(name)" @change="b.models=($event.target as HTMLInputElement).checked?[...b.models.filter(m=>m!=='*'),name]:b.models.filter(m=>m!==name)" />{{ name }}
              </label>
            </div>
            <SButton type="button" variant="ghost" size="sm" :disabled="draft.buckets.length===1" @click="draft.buckets.splice(i,1)">移除额度桶</SButton>
          </fieldset>
          <SButton type="button" variant="outline" size="sm" :disabled="draft.buckets.length>=8" @click="draft.buckets.push({models:['*'],unit:'requests',limit:1000,window:'monthly'})">增加额度桶</SButton>
          <span v-if="issue" class="text-xs text-destructive">{{ issue }}</span>
        </div>
      </ActionDialog>
    </div>
    <label class="flex items-center gap-2 text-sm"><SSwitch v-model="includeRetired" />显示已下架</label>
    <SAlert v-if="plans.isError.value" color="destructive" :description="errorText(plans.error.value)" />
    <STable :columns="columns" :data="plans.data.value ?? []" :row-key="(row: Plan) => row.code" :multiple="false">
      <template #name="{ row }">
        <div class="flex flex-col">
          <span>{{ row.name }}</span>
          <span class="font-mono text-xs text-muted-foreground">{{ row.code }} · {{ formatTime(row.created_at) }}</span>
        </div>
      </template>
      <template #price_micros="{ value }">{{ formatMicros(Number(value)) }}</template>
      <template #duration_days="{ value }">{{ value }} 天</template>
      <template #buckets="{ value }">
        <ul class="text-xs">
          <li v-for="(b, i) in value as Record<string, unknown>[]" :key="i">{{ bucketText(b) }}</li>
        </ul>
      </template>
      <template #status="{ value }">
        <STag size="sm" variant="soft" :color="statusColor(String(value))" :content="staffStatus(String(value))" />
      </template>
      <template #code="{ row }">
        <ActionDialog
          v-if="can('plan:retire') && row.status === 'active'"
          label="下架"
          variant="ghost"
          color="destructive"
          field="下架说明"
          description="下架后不再售卖，已购客户的额度保留到期。"
          :action="(n: string) => retire(row, n)"
        />
      </template>
    </STable>
    <PointOffers v-if="can('payment:read')" :publish="can('plan:request') && can('price_book:read')" :retire="can('plan:retire')" />
  </section>
</template>

<style scoped>
.plan-form {font-size:13px;display:grid;gap:10px;min-width:0}
.fields {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(136px,100%),1fr));gap:10px}
.fields input,select {display:block;width:100%;border:1px solid hsl(var(--input));background:hsl(var(--background));padding:7px;border-radius:6px;margin-top:4px}
fieldset {padding:10px;border:1px solid hsl(var(--border));border-radius:8px;min-width:0}
legend {font-weight:600;padding:0 6px}
p {color:hsl(var(--muted-foreground))}
.models {display:flex;flex-wrap:wrap;gap:6px 12px;overflow-wrap:anywhere}
.models label {display:flex;align-items:center;gap:5px}
</style>
