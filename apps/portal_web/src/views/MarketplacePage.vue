<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../api/client'
import type { Schemas } from '../api/client'
import { formatMicros, formatTokens, formatUnitPrice } from '../format'

/** 不传 orgId 是公开广场（标准价格等级）；传了则是该组织实际适用的价格。 */
const props = defineProps<{ orgId?: string | null }>()

const CAPABILITIES: Record<string, string> = {
  chat: '对话',
  vision: '图像理解',
  tools: '工具调用',
  reasoning: '深度思考',
  json: '结构化输出',
  embedding: '向量',
  audio: '语音'
}

const market = useQuery({
  queryKey: ['marketplace', computed(() => props.orgId ?? 'public')],
  queryFn: () =>
    props.orgId
      ? unwrap(
          api.GET('/api/v1/customer-orgs/{org_id}/marketplace', {
            params: { path: { org_id: props.orgId } }
          })
        )
      : unwrap(api.GET('/api/v1/marketplace'))
})

const keyword = ref('')
const vendor = ref<string>('全部')

const vendors = computed(() => {
  const names = new Set((market.data.value?.models ?? []).map(m => m.vendor ?? '其他'))
  return ['全部', ...[...names].sort()]
})

const models = computed(() => {
  const k = keyword.value.trim().toLowerCase()
  return (market.data.value?.models ?? []).filter(
    m =>
      (vendor.value === '全部' || (m.vendor ?? '其他') === vendor.value) &&
      (!k ||
        m.model.toLowerCase().includes(k) ||
        m.display_name.toLowerCase().includes(k) ||
        m.description.toLowerCase().includes(k))
  )
})

function priceRows(price: Schemas['SellPriceOut']): [string, string][] {
  const rows: [string, string][] = [
    ['输入', formatUnitPrice(price.input)],
    ['输出', formatUnitPrice(price.output)]
  ]
  if (price.cache_read != null) rows.push(['缓存命中', formatUnitPrice(price.cache_read)])
  if (price.cache_write != null) rows.push(['缓存写入', formatUnitPrice(price.cache_write)])
  if (price.reasoning != null) rows.push(['思考', formatUnitPrice(price.reasoning)])
  if (price.per_request > 0) rows.push(['按次', `${formatMicros(price.per_request)} / 次`])
  return rows
}

async function copy(text: string) {
  await navigator.clipboard.writeText(text)
}
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold">模型广场</h1>
        <p class="text-sm text-muted-foreground">
          价格单位为人民币每百万 token，按实际用量计费。
          <template v-if="market.data.value?.price_version">
            价目表第 {{ market.data.value.price_version }} 版<template v-if="orgId">，
            价格等级 {{ market.data.value.price_tier }}</template>。
          </template>
        </p>
      </div>
      <div class="flex gap-2">
        <SSelect
          v-model="vendor"
          :items="vendors.map(v => ({ label: v, value: v }))"
          class="w-36"
          aria-label="厂商"
        />
        <SInput v-model="keyword" placeholder="搜索模型" clearable class="w-56" aria-label="搜索模型" />
      </div>
    </div>

    <SAlert v-if="market.isError.value" color="destructive" :description="errorText(market.error.value)" />
    <div v-else-if="market.isPending.value" class="flex justify-center py-12"><SSpinner /></div>
    <SEmpty v-else-if="models.length === 0" title="暂无模型" description="没有符合条件的模型。" />

    <div v-else class="grid gap-4 grid-cols-[repeat(auto-fill,minmax(300px,1fr))]">
      <SCard v-for="m in models" :key="m.model" :title="m.display_name" :description="m.vendor ?? undefined">
        <div class="flex flex-col gap-3 text-sm">
          <button
            type="button"
            class="self-start font-mono text-xs text-muted-foreground hover:text-foreground"
            :title="`复制模型名 ${m.model}`"
            @click="copy(m.model)"
          >
            {{ m.model }}
          </button>
          <p v-if="m.description" class="text-muted-foreground">{{ m.description }}</p>
          <div class="flex flex-wrap gap-1">
            <STag v-if="m.exclusive" color="primary" size="sm" content="专属价" />
            <STag v-for="c in m.capabilities" :key="c" size="sm" variant="soft" :content="CAPABILITIES[c] ?? c" />
            <STag v-if="m.context_tokens" size="sm" variant="outline" :content="`上下文 ${formatTokens(m.context_tokens)}`" />
          </div>
          <dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
            <template v-for="[label, value] in priceRows(m.price)" :key="label">
              <dt class="text-muted-foreground">{{ label }}</dt>
              <dd class="text-right tabular-nums">{{ value }}</dd>
            </template>
          </dl>
          <p v-for="t in m.price.tiers" :key="t.when_input_tokens_gt" class="text-xs text-muted-foreground">
            输入超过 {{ formatTokens(t.when_input_tokens_gt) }} token 时：输入 {{ formatUnitPrice(t.input) }}，输出
            {{ formatUnitPrice(t.output) }}
          </p>
        </div>
      </SCard>
    </div>
  </section>
</template>
