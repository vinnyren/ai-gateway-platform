<script setup lang="ts">
import { computed } from 'vue'
import { useInfiniteQuery } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import { formatMicros, formatTime } from '../../format'

type Row = Schemas['UsageRecordOut']
const PAGE = 50

const { orgId } = useOrg()

const records = useInfiniteQuery({
  queryKey: ['usage', orgId],
  initialPageParam: undefined as number | undefined,
  queryFn: ({ pageParam }) =>
    unwrap(
      api.GET('/api/v1/customer-orgs/{org_id}/usage-records', {
        params: {
          path: { org_id: orgId.value as string },
          query: { limit: PAGE, ...(pageParam ? { before_id: pageParam } : {}) }
        }
      })
    ),
  getNextPageParam: last => (last.length === PAGE ? last[last.length - 1].id : undefined),
  enabled: computed(() => orgId.value !== null)
})

const rows = computed(() => records.data.value?.pages.flat() ?? [])

const columns = [
  { accessorKey: 'occurred_at', header: '时间' },
  { accessorKey: 'model', header: '模型' },
  { accessorKey: 'usage', header: '用量（输入 / 输出 token）' },
  { accessorKey: 'bill_micros', header: '费用' },
  { accessorKey: 'succeeded', header: '结果' }
]

function tokens(row: Row): string {
  const u = row.usage
  const input = (u.input_tokens ?? 0) + (u.cache_read_tokens ?? 0) + (u.cache_write_tokens ?? 0)
  const output = (u.output_tokens ?? 0) + (u.reasoning_tokens ?? 0)
  return `${input.toLocaleString('zh-CN')} / ${output.toLocaleString('zh-CN')}`
}

function cost(row: Row): string {
  if (row.plan_field) return '套餐抵扣'
  return formatMicros(row.bill_micros)
}

function outcome(row: Row): string {
  if (row.usage_source === 'estimated') return '内容安全截断（按已输出计费）'
  return row.succeeded ? '成功' : '失败'
}
</script>

<template>
  <section class="flex flex-col gap-4">
    <div>
      <h1 class="text-xl font-semibold">调用明细</h1>
      <p class="text-sm text-muted-foreground">近 90 天，按时间倒序。时间为北京时间。</p>
    </div>
    <SAlert v-if="records.isError.value" color="destructive" :description="errorText(records.error.value)" />
    <STable v-else :columns="columns" :data="rows" :row-key="(row: Row) => row.id" :multiple="false">
      <template #occurred_at="{ value }">{{ formatTime(String(value)) }}</template>
      <template #usage="{ row }"><span class="tabular-nums">{{ tokens(row) }}</span></template>
      <template #bill_micros="{ row }"><span class="tabular-nums">{{ cost(row) }}</span></template>
      <template #succeeded="{ row }">{{ outcome(row) }}</template>
      <template #empty><SEmpty title="暂无调用记录" /></template>
    </STable>
    <SButton
      v-if="records.hasNextPage.value"
      variant="outline"
      class="self-center"
      :loading="records.isFetchingNextPage.value"
      @click="records.fetchNextPage()"
    >
      加载更多
    </SButton>
  </section>
</template>
