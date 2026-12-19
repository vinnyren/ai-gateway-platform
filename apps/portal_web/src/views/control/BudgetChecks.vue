<script setup lang="ts">
import { ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'

type Check = Schemas['BudgetCheckOut']
const { me } = useStaff()
const result = ref('')
const checks = useQuery({
  queryKey: ['budget-checks'],
  queryFn: () => unwrap(api.GET('/api/v1/reports/budget-checks'))
})

async function verify(item: Check, note: string) {
  const updated = await unwrap(api.POST('/api/v1/reports/budget-checks/{check_id}/verify', {
    params: { path: { check_id: item.id } }, body: { note }
  }))
  result.value = updated.resolved
    ? `${item.name} 的成本已补齐，核查任务已关闭。停用状态由下次预算检查更新。`
    : `${item.name} 仍有缺口，已保存核查记录。`
  await checks.refetch()
}
</script>

<template>
  <section aria-label="预算核查" class="min-w-0 rounded border bg-card p-3 text-sm">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="font-semibold">预算核查<span v-if="checks.data.value"> · {{ checks.data.value.length }} 项待处理</span></h2>
      <SButton size="sm" variant="outline" :disabled="checks.isFetching.value" @click="checks.refetch()">刷新核查列表</SButton>
    </div>
    <SAlert v-if="checks.isError.value" color="destructive" :description="errorText(checks.error.value)" />
    <p v-if="result" role="status" class="mt-2">{{ result }}</p>
    <div class="max-h-72 overflow-y-auto">
      <article v-for="item in checks.data.value" :key="item.id" class="mt-3 flex flex-wrap items-start justify-between gap-2 border-t pt-3">
        <div class="min-w-0 flex-1 break-words">
          <strong>{{ item.name }}</strong>
          <span v-if="item.suspended" class="ml-2 text-destructive">预算停用中</span>
          <p>{{ item.start }} 至 {{ item.through }} · 已知成本 {{ item.usage.cost_micros ? formatMicros(item.usage.cost_micros) : '待核实' }}</p>
          <p>缺报 {{ item.usage.cost_missing_calls }} 次 · 未知 {{ item.usage.cost_unknown_calls }} 次 · {{ item.usage.synchronized ? '已同步' : '同步未完成' }}</p>
          <p class="text-xs text-muted-foreground">汇总截止 {{ item.usage.computed_at ? formatTime(item.usage.computed_at) : '暂无记录' }}</p>
          <p v-if="item.note" class="mt-1">核查记录 · {{ item.note }}</p>
        </div>
        <ActionDialog
          v-if="me.data.value?.global_permissions?.includes('budget:approve')"
          label="重新核查"
          :title="`重新核查 · ${item.name}`"
          description="补报并重算日汇总后再核查。系统只关闭数据完整的任务，不会解封部门。"
          field="核查说明"
          :action="note => verify(item, note)"
        />
      </article>
    </div>
  </section>
</template>
