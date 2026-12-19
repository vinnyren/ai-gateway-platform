<script setup lang="ts">
/** 审计日志检索与哈希链校验（方案 5.11）。 */
import { computed, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useMutation, useQuery } from '@tanstack/vue-query'

import AccessReview from '../AccessReview.vue'
import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { useStaff } from '../../staff/perms'
import { formatTime } from '../../format'

const { can } = useStaff()

type Event = Schemas['AuditEventOut']

const initialAction = useRoute().query.action === 'governance.' ? 'governance.' : ''
const filters = reactive({ actor: '', action: initialAction, resource_type: '', resource_id: '', start: '', end: '' })
const applied = ref({ ...filters })
// 游标分页：栈里存每一页的 before_id，第一页为 undefined
const cursors = ref<(number | undefined)[]>([undefined])
const cursor = computed(() => cursors.value[cursors.value.length - 1])

const toIso = (local: string) => (local ? new Date(local).toISOString() : undefined)

const events = useQuery({
  queryKey: ['audit-events', applied, cursor],
  queryFn: () =>
    unwrap(
      api.GET('/api/v1/audit/events', {
        params: {
          query: {
            actor: applied.value.actor.trim() || undefined,
            action: applied.value.action.trim() || undefined,
            resource_type: applied.value.resource_type.trim() || undefined,
            resource_id: applied.value.resource_id.trim() || undefined,
            start: toIso(applied.value.start),
            end: toIso(applied.value.end),
            before_id: cursor.value,
            limit: 50
          }
        }
      })
    )
})

function search() {
  applied.value = { ...filters }
  cursors.value = [undefined]
}
function next() {
  const id = events.data.value?.next_before_id
  if (id) cursors.value = [...cursors.value, id]
}
function prev() {
  if (cursors.value.length > 1) cursors.value = cursors.value.slice(0, -1)
}

const verify = useMutation({ mutationFn: () => unwrap(api.GET('/api/v1/audit/verify')) })

const detail = ref<Event | null>(null)
const pretty = (v: unknown) => (v == null ? '—' : JSON.stringify(v, null, 2))

const columns = [
  { accessorKey: 'occurred_at', header: '时间' },
  { accessorKey: 'actor', header: '操作人' },
  { accessorKey: 'action', header: '动作' },
  { accessorKey: 'resource_type', header: '对象' },
  { accessorKey: 'note', header: '备注' },
  { accessorKey: 'id', header: '' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">审计日志</h1>
        <p class="text-sm text-muted-foreground">所有写操作都记入哈希链审计日志，任何一条被改动都能被校验发现。</p>
      </div>
      <AccessReview v-if="can('staff_account:read')" />
      <SButton variant="outline" :loading="verify.isPending.value" @click="verify.mutate()">校验哈希链</SButton>
    </div>
    <SAlert v-if="verify.isError.value" color="destructive" :description="errorText(verify.error.value)" />
    <SAlert
      v-if="verify.data.value"
      :color="verify.data.value.ok ? 'success' : 'destructive'"
      :title="verify.data.value.ok ? '哈希链完整' : '哈希链异常'"
      :description="
        verify.data.value.ok
          ? `已校验 ${verify.data.value.checked} 条，链尾 ${verify.data.value.tail_hash.slice(0, 16)}…` +
            (verify.data.value.anchors ? `；外部锚点 ${verify.data.value.anchors.checked} 个${verify.data.value.anchors.ok ? '一致' : '不一致：' + verify.data.value.anchors.problems.join('；')}` : '')
          : `第一条异常记录 #${verify.data.value.first_bad_id ?? '?'}` + (verify.data.value.anchors?.problems.length ? '；' + verify.data.value.anchors.problems.join('；') : '')
      "
    />

    <p class="text-xs text-muted-foreground">筛选条件同时生效。动作可填完整名称，或以点结尾匹配一类操作。对象类型及 ID 用于定位同一资源。时间包含起点，不包含终点。校验会检查审计记录是否连续且内容完整。</p>
    <form class="flex flex-wrap items-end gap-2" @submit.prevent="search">
      <SInput v-model="filters.actor" placeholder="操作人（账号 ID）" class="w-56" aria-label="操作人" />
      <SInput v-model="filters.action" placeholder="动作，如 staff_role.grant" class="w-56" aria-label="动作" />
      <SInput v-model="filters.resource_type" placeholder="对象类型" class="w-36" aria-label="对象类型" />
      <SInput v-model="filters.resource_id" placeholder="对象 ID" class="w-56" aria-label="对象 ID" />
      <label class="flex flex-col gap-1 text-xs">起<input v-model="filters.start" type="datetime-local" class="h-9 rounded border bg-card px-2 text-sm" /></label>
      <label class="flex flex-col gap-1 text-xs">止<input v-model="filters.end" type="datetime-local" class="h-9 rounded border bg-card px-2 text-sm" /></label>
      <SButton type="submit">查询</SButton>
    </form>

    <SAlert v-if="events.isError.value" color="destructive" :description="errorText(events.error.value)" />
    <STable :columns="columns" :data="events.data.value?.items ?? []" :row-key="(row: Event) => String(row.id)" :multiple="false">
      <template #occurred_at="{ value }">{{ formatTime(value as string) }}</template>
      <template #actor="{ row }">
        <span class="font-mono text-xs">{{ row.actor }}</span>
        <span class="text-xs text-muted-foreground"> · {{ row.realm }}</span>
      </template>
      <template #action="{ value }"><code class="text-xs">{{ value }}</code></template>
      <template #resource_type="{ row }">
        <span class="text-xs">{{ row.resource_type }}</span>
        <span class="block font-mono text-xs text-muted-foreground">{{ row.resource_id }}</span>
      </template>
      <template #note="{ value }"><span class="line-clamp-2 text-xs">{{ value ?? '' }}</span></template>
      <template #id="{ row }"><SButton size="sm" variant="ghost" @click="detail = row">详情</SButton></template>
    </STable>
    <div class="flex justify-end gap-2">
      <SButton size="sm" variant="outline" :disabled="cursors.length <= 1" @click="prev">上一页</SButton>
      <SButton size="sm" variant="outline" :disabled="!events.data.value?.next_before_id" @click="next">下一页</SButton>
    </div>

    <SDrawer
      :open="detail !== null"
      side="right"
      class="w-full sm:max-w-2xl"
      :title="`审计记录 #${detail?.id ?? ''}`"
      :show-fullscreen="false"
      :show-confirm="false"
      @update:open="(v: boolean) => { if (!v) detail = null }"
    >
      <div v-if="detail" class="flex flex-col gap-3 overflow-auto p-1 text-sm">
        <div><span class="text-muted-foreground">动作：</span><code>{{ detail.action }}</code></div>
        <div><span class="text-muted-foreground">操作人：</span>{{ detail.actor }}（{{ detail.realm }}）</div>
        <div><span class="text-muted-foreground">时间：</span>{{ formatTime(detail.occurred_at) }}</div>
        <div><span class="text-muted-foreground">请求 ID：</span>{{ detail.request_id ?? '—' }}</div>
        <div><span class="text-muted-foreground">备注：</span>{{ detail.note ?? '—' }}</div>
        <div><span class="text-muted-foreground">哈希：</span><code class="break-all text-xs">{{ detail.hash }}</code></div>
        <div class="grid grid-cols-1 gap-3 md:grid-cols-2">
          <div>
            <div class="mb-1 text-muted-foreground">变更前</div>
            <pre class="overflow-auto rounded bg-muted p-2 text-xs">{{ pretty(detail.before) }}</pre>
          </div>
          <div>
            <div class="mb-1 text-muted-foreground">变更后</div>
            <pre class="overflow-auto rounded bg-muted p-2 text-xs">{{ pretty(detail.after) }}</pre>
          </div>
        </div>
      </div>
    </SDrawer>
  </section>
</template>
