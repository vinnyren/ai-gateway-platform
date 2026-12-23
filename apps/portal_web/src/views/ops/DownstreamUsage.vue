<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { formatTime } from '../../format'
import DownstreamCall from './DownstreamCall.vue'
const props = defineProps<{ kind: Schemas['CustomerChange']['kind']; row: Schemas['CustomerNode'] }>()
const open = ref(false)
const day = (offset: number) => new Date(Date.now() - offset * 86400000).toISOString().slice(0, 10)
const start = ref(day(6))
const end = ref(day(0))
const model = ref('')
const filter = ref({ start: start.value, end: end.value, model: '' })
const usage = useQuery({
  queryKey: ['downstream-usage', () => props.kind, () => props.row.id, filter],
  queryFn: () =>
    unwrap(
      api.GET('/api/v1/downstream/usage', {
        params: {
          query: { kind: props.kind, entity_id: props.row.id, ...filter.value }
        }
      })
    ),
  enabled: open,
  retry: false
})
const budget = computed(() => props.row.effective_budget ?? props.row.budget)
function query() {
  filter.value = { start: start.value, end: end.value, model: model.value.trim() }
}
</script>
<template>
  <SButton size="sm" variant="ghost" @click="open = true">用量</SButton>
  <SDialog v-model:open="open" title="用量与预算" :description="row.id">
    <div class="ds-form ds-usage">
      <p>
        本期已用 {{ row.spend }} 元 · 硬预算 {{ budget?.max_budget ?? '不限' }} · 重置
        {{ formatTime(row.budget_reset_at) }}
      </p>
      <p v-if="kind !== 'legacy'">
        允许模型 {{ budget?.allowed_models?.join('、') || '沿用令牌授权' }} · RPM
        {{ budget?.rpm_limit ?? '不限' }} · TPM {{ budget?.tpm_limit ?? '不限' }}
      </p>
      <p v-for="w in row.budget_usage" :key="w.budget_duration!">
        {{ w.budget_duration || '累计' }} 已用 {{ w.spend ?? '未上报' }} / {{ w.max_budget }} 元 · 重置
        {{ formatTime(w.reset_at) }}
      </p>
      <form class="ds-fields" @submit.prevent="query">
        <label>起始日（UTC）<input type="date" v-model="start" required /></label>
        <label>结束日（UTC）<input type="date" v-model="end" required /></label>
        <label>模型 ID<input v-model="model" placeholder="全部模型" /></label>
        <SButton type="submit" class="self-end" :loading="usage.isFetching.value">查询用量</SButton>
      </form>
      <SAlert v-if="usage.error.value" color="destructive" :description="errorText(usage.error.value)" />
      <div v-else-if="usage.data.value?.length" class="ds-scroll">
        <table>
          <thead>
            <tr>
              <th>日期</th>
              <th>费用（元）</th>
              <th>请求 / 失败</th>
              <th>输入 / 输出</th>
              <th>缓存读 / 写</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="d in usage.data.value" :key="d.date">
              <td>{{ d.date }}</td>
              <td>{{ d.metrics.spend }}</td>
              <td>{{ d.metrics.api_requests }} / {{ d.metrics.failed_requests }}</td>
              <td>{{ d.metrics.prompt_tokens }} / {{ d.metrics.completion_tokens }}</td>
              <td>{{ d.metrics.cache_read_input_tokens }} / {{ d.metrics.cache_creation_input_tokens }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else-if="!usage.isPending.value">所选范围暂无用量。代理异步汇总可能存在延迟。</p>
      <SButton variant="outline" @click="open = false">关闭</SButton>
      <DownstreamCall v-if="open" :kind="kind" :identity="row.id"/>
    </div>
  </SDialog>
</template>
