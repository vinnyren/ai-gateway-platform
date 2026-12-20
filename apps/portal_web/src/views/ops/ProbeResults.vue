<script setup lang="ts">
import { ref } from 'vue'
import PlanReceipts from "./PlanReceipts.vue"
import ProbeVerification from './ProbeVerification.vue'
import { useStaff } from '../../staff/perms'
import { parseReport } from './probe'

const { me } = useStaff()
const records = ref<ReturnType<typeof parseReport>>([])
const error = ref(false)
async function read(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  input.value = ''
  records.value = []
  error.value = false
  try {
    if (file.size > 128 * 1024) throw new Error()
    records.value = parseReport(await file.text())
  } catch {
    error.value = true
  }
}
const columns = [
  { accessorKey: 'title', header: '实验渠道' },
  { accessorKey: 'scenario', header: '用例' },
  { accessorKey: 'observed', header: '实际版本' },
  { accessorKey: 'status', header: '检查结果' },
  { accessorKey: 'http', header: 'HTTP' },
  { accessorKey: 'ms', header: '耗时 ms' },
  { accessorKey: 'first', header: '首字 ms' },
  { accessorKey: 'tokens', header: '总 token' }
]
</script>

<template>
  <RouterLink v-if="me.data.value?.global_permissions?.includes('personal_plan:read') && me.data.value?.global_permissions?.includes('observability:read')"
    class="text-primary" to="/admin/insights?scope=personal&metric=tokens">查看个人套餐用量、计费与链路 ↗</RouterLink>
  <PlanReceipts v-else-if="me.data.value?.global_permissions?.includes('channel:read') && me.data.value?.global_permissions?.includes('channel:manage_experiment')" />
  <ProbeVerification v-if="me.data.value?.global_permissions?.includes('channel:read') && me.data.value?.global_permissions?.includes('channel:manage_experiment')" />
  <SCard title="内部实验 · 模型对比" description="选择 model_probe 生成的 JSONL 报告。仅在本机读取，不上传文件。">
    <div class="flex flex-wrap gap-3 items-center text-sm">
      <label class="inline-flex flex-wrap items-center gap-2"
        >选择报告
        <input type="file" accept=".jsonl" class="max-w-full text-xs" @change="read" />
      </label>
      <SButton v-if="records.length" size="sm" variant="outline" @click="records = []">清除报告</SButton>
    </div>
    <SAlert v-if="error" color="destructive" description="报告无效。请检查 JSONL 格式，最多 100 条、128 KB。" />
    <STable
      v-if="records.length"
      class="mt-3"
      :columns="columns"
      :data="records"
      :row-key="(r: ReturnType<typeof parseReport>[number]) => r.index"
      :multiple="false"
    >
      <template #title="{ row }"
        >{{ row.title }}<code class="block text-xs">{{ row.requested }}</code></template
      >
    </STable>
  </SCard>
</template>
