<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, download, errorText, send, unwrap, type Schemas } from '../../api/client'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'

type Periods = Schemas['Periods']
type Decision = Schemas['PeriodChange']['decision']
const { can, me } = useStaff()
const query = useQuery({
  queryKey: ['retention-matrix'],
  queryFn: () => unwrap(api.GET('/api/v1/governance/retention/matrix')),
  refetchOnWindowFocus: false
})
const matrix = query.data
const draft = ref<Periods>()
const revision = ref('')
const template = ref('regulator')
const error = ref('')
const writable = computed(() => can('governance:manage'))
const rows = computed(() => matrix.value?.rows.map(r => ({ ...r, key: r.key as keyof Periods })) ?? [])
watch(matrix, value => { if (value) draft.value = { ...value.active } }, { immediate: true })
const ready = computed(() => rows.value.some(r => draft.value?.[r.key] !== matrix.value?.active[r.key]) &&
  rows.value.every(r => {
    const n = draft.value?.[r.key] ?? 0
    return Number.isInteger(n) && n >= r.minimum && n <= (r.unit === '月' ? 1200 : 36500)
  }))
async function decide(decision: Decision, note: string) {
  await send(api.POST('/api/v1/governance/retention/matrix', {
    body: { decision, revision: revision.value, note, periods: decision === 'propose' ? draft.value : null }
  }))
  await query.refetch()
}
async function evidence() {
  error.value = ''
  try {
    await download(`/api/v1/governance/retention/evidence.csv?template=${template.value}`, `controls-${template.value}.csv`)
  } catch (e) { error.value = errorText(e) }
}
</script>
<template>
  <section class="space-y-3 rounded-lg border bg-card p-4 text-sm" aria-label="六类留存计划">
    <header class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="font-semibold">六类留存计划</h2>
      <SButton variant="ghost" size="sm" :loading="query.isFetching.value" @click="query.refetch()">重读计划</SButton>
    </header>
    <p class="text-muted-foreground">提交后由另一人复核。调用结算和审核记录的清理任务遵循获批期限与部署下限，其余四类只提醒复核。到期数量包含保全中的数据，此处无法删除。</p>
    <SAlert v-if="query.isError.value || error" color="destructive" :description="error || errorText(query.error.value)" />
    <template v-if="matrix && draft">
      <div class="overflow-auto">
        <table class="w-full text-left" aria-label="留存期限及复核队列">
          <thead><tr><th>数据类型</th><th>现行</th><th>拟定</th><th>到期条数</th><th>处置方式</th></tr></thead>
          <tbody><tr v-for="r in rows" :key="r.key" class="border-t">
            <th class="whitespace-nowrap py-2 font-medium">{{ r.name }}</th>
            <td>{{ matrix.active[r.key] }} {{ r.unit }}</td>
            <td class="whitespace-nowrap">
              <template v-if="matrix.pending">{{ matrix.pending[r.key] }}</template>
              <input v-else-if="writable" v-model.number="draft[r.key]" :aria-label="r.name+'期限'" type="number" :min="r.minimum" :max="r.unit==='月'?1200:36500" class="w-24 rounded border bg-background px-2 py-1" />
              <span v-else>—</span> {{ r.unit }}
            </td>
            <td class="tabular-nums">{{ r.due }}</td><td class="text-muted-foreground">{{ r.action }}</td>
          </tr></tbody>
        </table>
      </div>
      <p v-if="matrix.pending" class="break-all">待复核 · {{ matrix.author }} · {{ matrix.reason }}</p>
      <div class="flex flex-wrap items-center gap-2">
        <template v-if="writable">
          <ActionDialog v-if="!matrix.pending" label="申请调整期限" :ready="ready" description="核对数据类别、天数和月数。调整不追溯已清理的数据。" :action="note => decide('propose', note)" @open="revision = matrix.revision" />
          <template v-else-if="matrix.author !== me.data.value?.subject">
            <ActionDialog label="批准期限" description="下一轮清理任务将读取新期限。" :action="note => decide('approve', note)" @open="revision = matrix.revision" />
            <ActionDialog label="退回期限" description="维持当前配置，记录退回原因。" :action="note => decide('reject', note)" @open="revision = matrix.revision" />
          </template>
        </template>
        <select v-model="template" aria-label="取证模板" class="rounded border bg-card p-2">
          <option value="regulator">监管报送底表</option><option value="mlps">等保核查清单</option><option value="iso">ISO 27001 取证</option>
        </select>
        <SButton variant="outline" @click="evidence">下载取证底表</SButton>
      </div>
      <p class="text-xs text-muted-foreground">仅导出门户范围内的汇总、复核版本和存储抽检状态。供内部核查，需另行确认报送口径。</p>
    </template>
  </section>
</template>
