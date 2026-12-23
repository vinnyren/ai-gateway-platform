<script setup lang="ts">
/** 内容安全：违规事件、冻结阈值、自定义敏感词。 */
import { computed, ref } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, send, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import BehaviorPanel from './BehaviorPanel.vue'
import ScreeningPanel from './ScreeningPanel.vue'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'

const queryClient = useQueryClient()
const { can } = useStaff()

const tab = ref('events')
const orgId = ref('')
const events = useQuery({
  queryKey: ['moderation-events', orgId],
  queryFn: () => unwrap(api.GET('/api/v1/moderation/events', { params: { query: { customer_org_id: orgId.value.trim() || undefined } } })),
  enabled: computed(() => tab.value === 'events')
})
const settings = useQuery({ queryKey: ['moderation-settings'], queryFn: () => unwrap(api.GET('/api/v1/moderation/settings')) })
const terms = useQuery({
  queryKey: ['moderation-terms'],
  queryFn: () => unwrap(api.GET('/api/v1/moderation/terms')),
  enabled: computed(() => tab.value === 'terms')
})

const threshold = ref<number | null>(null)
async function saveSettings(note: string) {
  await unwrap(api.PUT('/api/v1/moderation/settings', { body: { freeze_threshold: threshold.value as number, note } }))
  await queryClient.invalidateQueries({ queryKey: ['moderation-settings'] })
}
const term = ref('')
const label = ref('')
async function addTerm(note: string) {
  await unwrap(api.POST('/api/v1/moderation/terms', { body: { term: term.value.trim(), label: label.value.trim(), note } }))
  await queryClient.invalidateQueries({ queryKey: ['moderation-terms'] })
}
const removeTerm = useMutation({
  mutationFn: (t: Schemas['ModerationTermOut']) => send(api.DELETE('/api/v1/moderation/terms/{term_id}', { params: { path: { term_id: t.id } } })),
  onSettled: () => queryClient.invalidateQueries({ queryKey: ['moderation-terms'] })
})
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">内容安全</h1>
        <p class="text-sm text-muted-foreground">
          同一组织 24 小时内违规达到 {{ settings.data.value?.freeze_threshold ?? '—' }} 次自动冻结，解冻须审批。
        </p>
      </div>
      <ActionDialog
        v-if="can('moderation:configure')"
        label="设置冻结阈值"
        field="备注"
        :ready="(threshold ?? 0) > 0"
        :action="saveSettings"
        @open="threshold = settings.data.value?.freeze_threshold ?? 3"
      >
        <label class="flex flex-col gap-1 text-sm">违规次数阈值<SInputNumber v-model="threshold" :min="1" /></label>
      </ActionDialog>
    </div>
    <BehaviorPanel />
    <ScreeningPanel />
    <STabs v-model="tab" :items="[{ value: 'events', label: '违规事件' }, { value: 'terms', label: '自定义敏感词' }]" />

    <template v-if="tab === 'events'">
      <SInput v-model="orgId" placeholder="按客户组织 ID 筛选" class="w-80" aria-label="客户组织 ID" clearable />
      <SAlert v-if="events.isError.value" color="destructive" :description="errorText(events.error.value)" />
      <STable
        :columns="[
          { accessorKey: 'occurred_at', header: '时间' },
          { accessorKey: 'customer_org_id', header: '客户组织' },
          { accessorKey: 'stage', header: '阶段' },
          { accessorKey: 'labels', header: '命中' },
          { accessorKey: 'model', header: '模型' },
          { accessorKey: 'provider', header: '处置' },
          { accessorKey: 'call_id', header: '调用 ID' },
          { accessorKey: 'appeal', header: '申诉' }
        ]"
        :data="events.data.value ?? []"
        :row-key="(r: Schemas['ModerationEventOut']) => r.event_id"
        :multiple="false"
      >
        <template #occurred_at="{ value }">{{ formatTime(value as string) }}</template>
        <template #customer_org_id="{ value }"><code class="text-xs">{{ value }}</code></template>
        <template #stage="{ value }">{{ value === 'input' ? '输入' : '输出' }}</template>
        <template #appeal="{ value }">{{ ({pending:'待复核',approved:'通过',applied:'通过',rejected:'驳回',cancelled:'撤回'} as Record<string,string>)[String(value)] || '—' }}</template>
        <template #provider="{ value }">{{ ({'guard:whole':'整体替换','guard:mask':'命中替换','guard:log':'观察放行','guard:block':'规则拦截'} as Record<string,string>)[String(value)] || value }}</template>
        <template #labels="{ value }">{{ (value as string[]).join('、') }}</template>
      </STable>
    </template>

    <template v-else>
      <div class="flex justify-end">
        <ActionDialog
          v-if="can('moderation:manage_terms')"
          label="添加敏感词"
          field="备注"
          :ready="term.trim() !== '' && label.trim() !== ''"
          :action="addTerm"
          @open="term = ''; label = ''"
        >
          <label class="flex flex-col gap-1 text-sm">词条<SInput v-model="term" :maxlength="200" /></label>
          <label class="flex flex-col gap-1 text-sm">类别标签<SInput v-model="label" :maxlength="64" placeholder="如 politics、ad" /></label>
        </ActionDialog>
      </div>
      <SAlert v-if="terms.isError.value" color="destructive" :description="errorText(terms.error.value)" />
      <SAlert v-if="removeTerm.isError.value" color="destructive" :description="errorText(removeTerm.error.value)" />
      <STable
        :columns="[
          { accessorKey: 'term', header: '词条' },
          { accessorKey: 'label', header: '类别' },
          { accessorKey: 'created_at', header: '添加时间' },
          { accessorKey: 'id', header: '' }
        ]"
        :data="terms.data.value ?? []"
        :row-key="(r: Schemas['ModerationTermOut']) => r.id"
        :multiple="false"
      >
        <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
        <template #id="{ row }">
          <SPopconfirm v-if="can('moderation:manage_terms')" title="删除该敏感词？" confirm-text="删除" type="warning" @confirm="removeTerm.mutate(row)">
            <template #trigger><SButton size="sm" variant="ghost" color="destructive">删除</SButton></template>
          </SPopconfirm>
        </template>
      </STable>
    </template>
  </section>
</template>
