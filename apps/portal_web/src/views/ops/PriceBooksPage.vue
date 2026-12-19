<script setup lang="ts">
/** 价目表：版本只增不改；新版本经审批后发布，并下发快照到网关（方案 P2-1）。 */
import PriceBookFields from './PriceBookFields.vue'
import PointWalletPanel from './PointWalletPanel.vue'
import PointReplay from './PointReplay.vue'
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import CalibrationCard from './CalibrationCard.vue'
import FieldReview from '../../staff/FieldReview.vue'
import { fromBook, toBook, problem } from './priceForm'
import { useLatestPriceBook, useStaff } from '../../staff/perms'

type Version = Schemas['PriceBookVersionOut']

const { can } = useStaff()
const { versions, content, tiers, latest } = useLatestPriceBook()

const viewing = ref<string | null>(null)
const book = useQuery({
  queryKey: ['price-book', viewing],
  queryFn: () => unwrap(api.GET('/api/v1/price-books/{version}', { params: { path: { version: viewing.value as string } } })),
  enabled: computed(() => viewing.value !== null)
})

const draft = ref(fromBook(null))
const draftProblem = computed(() => problem(draft.value))
async function requestPublish(reason: string) {
  await unwrap(api.POST('/api/v1/price-books/publish-requests', { body: { content: toBook(draft.value), reason } }))
}

// 试算
const quote = ref({ model: '', channel: 'none', tier: 'standard', org: '', input: 1000, output: 1000, success: true, at: '' })
const quoteResult = ref<Schemas['QuoteOut'] | null>(null)
const quoteError = ref<string | null>(null)
const channels = computed(() => [
  { label: '仅算售价', value: 'none' },
  ...Object.entries(content.value?.channels ?? {})
    .filter(([, c]) => c.model === quote.value.model)
    .map(([name]) => ({ label: name, value: 'channel:' + name }))
])
watch(() => quote.value.model, () => { quote.value.channel = 'none' })
watch([quote, latest], () => { quoteResult.value = null; quoteError.value = null }, { deep: true })

async function runQuote() {
  quoteError.value = null
  try {
    quoteResult.value = await unwrap(
      api.POST('/api/v1/price-books/{version}/quote', {
        params: { path: { version: String(latest.value) }, query: { include_points: true } },
        body: {
          model: quote.value.model || null,
          channel: quote.value.channel === 'none' ? null : quote.value.channel.slice(8),
          tier: quote.value.tier, succeeded: quote.value.success,
          started_at: quote.value.at ? new Date(quote.value.at + ':00+08:00').toISOString() : null,
          customer_org_id: quote.value.org.trim() || null,
          usage: { input_tokens: quote.value.input, output_tokens: quote.value.output, cache_read_tokens: 0, cache_write_tokens: 0, reasoning_tokens: 0 }
        }
      })
    )
  } catch (e) {
    quoteError.value = errorText(e)
  }
}
const models = computed(() => Object.keys(content.value?.models ?? {}))

const columns = [
  { accessorKey: 'version', header: '版本' },
  { accessorKey: 'published_at', header: '发布时间' },
  { accessorKey: 'maker', header: '申请人' },
  { accessorKey: 'checker', header: '审批人' },
  { accessorKey: 'approval_id', header: '操作' }
]
</script>

<template>
  <section class="flex flex-col gap-4 min-w-0 price-page">
    <div class="flex flex-wrap items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">价目表</h1>
        <p class="text-sm text-muted-foreground">
          当前版本 {{ latest ?? '—' }} · {{ tiers.join('、') || '暂无价格等级' }}。新价目经财务复核后生效。
        </p>
      </div>
      <ActionDialog
        v-if="can('price_book:request')"
        label="提交新版本"
        variant="solid"
        title="提交价目表新版本"
        description="以当前版本为底稿修改；提交后需另一位有审批权限的同事批准。"
        :ready="!draftProblem"
        :disabled="versions.isPending.value || (latest !== null && !content)"
        :action="requestPublish"
        @open="draft = fromBook(content)"
      >
        <p class="text-sm">底稿版本 {{ latest ? 'v'+latest : '首版' }}。将发布 {{ draft.models.length }} 个模型、{{ draft.channels.length }} 条渠道成本、{{ draft.exclusive.length }} 条专属价。</p>
        <PriceBookFields v-model="draft" />
        <span v-if="draftProblem" class="text-xs text-destructive">{{ draftProblem }}</span>
      </ActionDialog>
    </div>
    <SAlert v-if="versions.isError.value" color="destructive" :description="errorText(versions.error.value)" />
    <STable :columns="columns" :data="versions.data.value ?? []" :row-key="(row: Version) => String(row.version)" :multiple="false">
      <template #version="{ value }">v{{ value }}<STag v-if="value === latest" class="ml-1" size="xs" color="success" variant="soft" content="当前" /></template>
      <template #published_at="{ value }">{{ formatTime(value as string) }}</template>
      <template #maker="{ value }"><code class="text-xs">{{ String(value).slice(0, 8) }}</code></template>
      <template #checker="{ value }"><code class="text-xs">{{ String(value).slice(0, 8) }}</code></template>
      <template #approval_id="{ row }"><SButton size="sm" variant="ghost" @click="viewing = String(row.version)">查看</SButton></template>
    </STable>

    <SCard v-if="latest !== null" title="试算" description="按当前版本计算一次调用的售价与成本。">
      <form class="flex flex-wrap items-end gap-2" @submit.prevent="runQuote">
        <SSelect v-model="quote.model" :items="models.map(m => ({ label: m, value: m }))" placeholder="模型" class="w-56" aria-label="模型" />
        <SSelect v-model="quote.tier" :items="tiers.map(t => ({ label: t, value: t }))" class="w-32" aria-label="价格等级" />
        <SSelect v-model="quote.channel" :items="channels" class="w-44" aria-label="成本渠道" />
        <SInput v-model="quote.org" placeholder="客户组织 ID（专属价，选填）" class="w-72" aria-label="客户组织 ID" />
        <label class="flex flex-col gap-1 text-xs">输入 token<SInputNumber v-model="quote.input" :min="0" class="w-32" /></label>
        <label class="flex flex-col gap-1 text-xs">输出 token<SInputNumber v-model="quote.output" :min="0" class="w-32" /></label>
        <label class="flex flex-col gap-1 text-xs">请求时间（北京）
          <input v-model="quote.at" type="datetime-local" class="p-2 rounded bg-muted" />
        </label>
        <label class="flex gap-1 p-2 text-xs"><input v-model="quote.success" type="checkbox" />请求成功</label>
        <SButton type="submit" :disabled="!quote.model">试算</SButton>
      </form>
      <SAlert v-if="quoteError" class="mt-3" color="destructive" :description="quoteError" />
      <div v-if="quoteResult" class="mt-3 text-sm">
        售价 {{ quoteResult.sell_micros == null ? '—' : formatMicros(quoteResult.sell_micros) }}，成本
        {{ quoteResult.cost_micros == null ? '—' : formatMicros(quoteResult.cost_micros) }}（v{{ quoteResult.version }}）
        <p v-if="quoteResult.points" class="text-muted-foreground mt-2">影子计价 {{ quoteResult.points.exact }} 点，舍入后 {{ quoteResult.points.charged }} 点，尾差 {{ quoteResult.points.residue }} 点。</p>
        <p v-if="quoteResult.points">每元 {{ quoteResult.points.points_per_yuan }} 点 · 叠加倍率 {{ quoteResult.points.factors_ppm.map(n => n / 1e6).join(' × ') }}
          <span v-if="quoteResult.points.matched_rules.length"> · 命中第 {{ quoteResult.points.matched_rules.join('、') }} 条规则</span>
          <strong v-if="quoteResult.points.bounded">（合计倍率已限制在 0.1 至 10）</strong>
        </p>
      </div>
    </SCard>

    <PointReplay v-if="latest !== null && can('ledger:read')" :versions="(versions.data.value ?? []).map(row => row.version)" :latest="latest" />
    <PointWalletPanel v-if="latest !== null && can('ledger:read') && can('customer_org:read')" :models="models" :writable="can('ledger:adjust_request')" />
    <CalibrationCard v-if="latest !== null" :key="latest" :version="latest" />
    <SDrawer
      :open="viewing !== null"
      side="right"
      class="w-full sm:max-w-3xl"
      :title="`价目表 v${viewing ?? ''}`"
      :show-fullscreen="false"
      :show-confirm="false"
      @update:open="(v: boolean) => { if (!v) viewing = null }"
    >
      <FieldReview v-if="book.data.value" :value="book.data.value.content" />
    </SDrawer>
  </section>
</template>
<style scoped>
.price-page > * { min-width:0; max-width:100% }
.price-page :deep(select) {max-width:100%;text-overflow:ellipsis}
</style>
