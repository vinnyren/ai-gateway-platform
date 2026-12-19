<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, unwrap, errorText, download } from '../../api/client'
import { formatTime } from '../../format'

const props = defineProps<{
  filters: { start: string; end: string; model?: string; channel_id?: string }
  revision: number
  dirty: boolean
}>()
const scope = ref<'' | 'department' | 'customer_org'>('')
const query = computed(() => ({ ...props.filters, scope: scope.value || undefined }))
const traces = useQuery({
  queryKey: ['request-traffic', query],
  queryFn: () => unwrap(api.GET('/api/v1/insights/traffic', { params: { query: query.value } })),
  retry: false, gcTime: 0
})
const data = computed(() => traces.data.value)
const open = ref(false)
const active = ref('')
const saving = ref(false)
const failure = ref('')
const percent = (a: number, b: number) => b ? (a * 100 / b).toFixed(2) + '%' : '—'
const stage: Record<string, string> = {
  complete: '完成', source_ip: '来源限制', experiment: '实验授权', routing: '路由',
  input: '输入审核', billing: '预扣', upstream: '上游', output: '输出审核',
  stream: '流式响应', retry: '重试', fallback: '回退'
}
watch(query, () => { active.value = ''; failure.value = '' })
watch(() => props.revision, (now, prev) => { if (now && prev) void traces.refetch() })
async function exportCsv() {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query.value)) if (value) params.set(key, value)
  saving.value = true
  failure.value = ''
  try { await download(`/api/v1/insights/traffic.csv?${params}`, 'traffic.csv') }
  catch (e) { failure.value = errorText(e) }
  finally { saving.value = false }
}
</script>

<template>
  <section aria-label="请求与尝试" class="work-panel p-4 traffic">
    <header class="flex flex-wrap items-center gap-3">
      <h2 class="font-semibold">请求与尝试</h2>
      <select v-model="scope" aria-label="追踪范围">
        <option value="">全部来源</option><option value="department">内部部门</option><option value="customer_org">客户组织</option>
      </select>
      <span class="text-xs text-muted-foreground grow">{{ data?.updated_ms ? '最近入库 ' + formatTime(new Date(data.updated_ms).toISOString()) : '等待追踪事件' }}</span>
      <SButton size="sm" variant="outline" :disabled="!data?.recent.length || dirty" :loading="saving" @click="exportCsv">导出请求链</SButton>
      <SButton size="sm" :disabled="!data?.recent.length" :aria-expanded="open" @click="open = !open">{{ open ? '收起请求' : '查看请求链' }}</SButton>
    </header>
    <p v-if="failure" role="alert" class="text-destructive">{{ failure }}</p>
    <p v-if="traces.error.value" role="alert" class="text-destructive">{{ errorText(traces.error.value) }}</p>
    <p v-else-if="!data" role="status">正在读取入口和上游记录…</p>
    <p v-else-if="!data.recent.length" class="text-muted-foreground text-xs mt-2">暂无追踪记录。历史用量仅在计量概览显示。</p>
    <template v-else>
      <dl>
        <div><dt>业务成功率</dt><dd>{{ percent(data.request_ok, data.requests) }} <small>{{ data.request_ok }} / {{ data.requests }}</small></dd></div>
        <div><dt>上游成功率</dt><dd>{{ percent(data.attempt_ok, data.attempts) }} <small>{{ data.attempt_ok }} / {{ data.attempts }}</small></dd></div>
        <div><dt>上游调用前拒绝</dt><dd>{{ data.rejected }} <small>次</small></dd></div>
        <div><dt>重试或回退后成功</dt><dd>{{ data.recovered }} <small>次</small></dd></div>
      </dl>
      <template v-if="open">
        <p class="text-xs text-muted-foreground">最近 20 条请求，按窗口内匹配的请求展示关联尝试。范围仅作用于追踪和请求链导出。</p>
        <div class="overflow-x-auto mt-2">
          <table>
            <thead><tr><th>请求摘要</th><th>时间</th><th>模型</th><th>来源</th><th>结果</th><th>尝试</th></tr></thead>
            <tbody>
              <template v-for="r in data.recent" :key="r.ref">
                <tr>
                  <td><code>{{ r.ref.slice(0, 12) }}</code></td><td>{{ formatTime(new Date(r.at_ms).toISOString()) }}</td>
                  <td>{{ r.model || '未匹配' }}</td><td>{{ r.scope === 'department' ? '部门' : r.scope === 'customer_org' ? '客户' : '未归属' }}</td>
                  <td :class="{ 'text-destructive': r.ok === false }">{{ r.ok == null ? '未收到最终结果' : r.ok ? '成功' : '失败' }} {{ stage[r.stage] || r.stage }} {{ r.error }}</td>
                  <td><SButton variant="ghost" size="sm" :aria-expanded="active === r.ref" @click="active = active === r.ref ? '' : r.ref">{{ active === r.ref ? '收起' : '展开' }} {{ r.steps.length }} 次</SButton></td>
                </tr>
                <tr v-if="active === r.ref">
                  <td colspan="6" class="bg-muted/40">
                    <p v-if="!r.steps.length">未收到上游尝试，先检查入口拒绝阶段及采集状态。</p>
                    <ol><li v-for="s in r.steps" :key="s.sequence" class="py-1">
                      {{ s.sequence }} · {{ stage[s.stage] || s.stage }} · {{ s.channel || '未知渠道' }} → {{ s.target || r.model }} · {{ s.version || '未报版本' }} · {{ s.duration == null ? '无耗时' : s.duration + ' ms' }}
                      <strong :class="s.ok ? 'text-success' : 'text-destructive'">{{ s.ok ? '成功' : s.error || '失败' }}</strong>
                    </li></ol>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </template>
    </template>
  </section>
</template>

<style scoped>
.traffic { min-width: 0 }
select { border: 1px solid var(--border); padding: .3rem .5rem; border-radius: 6px; background: var(--background) }
dl { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin: 14px 0 4px }
dt,small { color: var(--muted-foreground); font-size: 12px; font-weight: 400 }
dd { font-size: 20px; font-weight: 600; font-variant-numeric: tabular-nums; margin: 3px 0 }
table { width: 100%; text-align: left; font-size: 13px; white-space: nowrap }
td,th { border-bottom: 1px solid var(--border); padding: 7px 10px }
@media(max-width: 920px) { dl { grid-template-columns: repeat(2,minmax(0,1fr)) } small { display:block } }
</style>
