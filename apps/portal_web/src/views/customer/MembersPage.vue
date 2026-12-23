<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import AccessReview from '../AccessReview.vue'
import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import ActionDialog from '../../staff/ActionDialog.vue'
import { formatMicros, statusLabel } from '../../format'

type Member = Schemas['MemberOut']

const queryClient = useQueryClient()
const { me, orgId } = useOrg()
const path = computed(() => ({ path: { org_id: orgId.value as string } }))

const members = useQuery({
  queryKey: ['members', orgId],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/members', { params: path.value })),
  enabled: computed(() => orgId.value !== null)
})

const subject = ref('')
const name = ref('')
const role = ref<'org_member' | 'org_admin'>('org_member')
const add = useMutation({
  mutationFn: () =>
    unwrap(
      api.POST('/api/v1/customer-orgs/{org_id}/members', {
        params: path.value,
        body: { idp_subject: subject.value.trim(), display_name: name.value.trim(), role: role.value }
      })
    ),
  onSuccess: () => {
    subject.value = ''
    name.value = ''
    void queryClient.invalidateQueries({ queryKey: ['members'] })
  }
})
const disable = useMutation({
  mutationFn: (m: Member) =>
    unwrap(
      api.POST('/api/v1/customer-orgs/{org_id}/members/{member_id}/disable', {
        params: { path: { org_id: orgId.value as string, member_id: m.id } },
        body: { note: '组织管理员停用' }
      })
    ),
  onSettled: () => Promise.all([queryClient.invalidateQueries({ queryKey: ['members'] }), metrics.refetch()])
})

const metrics = useQuery({
  queryKey: ['member-metrics', orgId],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/member-metrics', { params: path.value })),
  enabled: computed(() => !!orgId.value && me.data.value?.member?.role === 'org_admin')
})
const filter = ref('')
const picked = ref<string[]>([])
const report = ref('')
const visible = computed(() => (members.data.value ?? []).filter(m =>
  [m.display_name, m.email, statusLabel(m.role), statusLabel(m.status)].join(' ').includes(filter.value.trim())
))
const selected = computed(() => visible.value.filter(m => picked.value.includes(m.id) && m.status === 'active' && m.id !== me.data.value?.member?.id))
const failed = ref<string[]>([])
const retryable = computed(() => selected.value.filter(m => failed.value.includes(m.id)))
watch(orgId, () => {
  picked.value = []
  failed.value = []
  report.value = ''
})
async function batch(note: string, retry = false) {
  const org = orgId.value
  if (!org) return
  const targets = (retry ? retryable : selected).value.slice()
  if (!targets.length) throw new Error('可操作的成员已变化，请重新选择')
  const failedIds: string[] = []
  const failures: string[] = []
  for (const m of targets) {
    if (orgId.value !== org) return
    try {
      await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/members/{member_id}/disable', {
        params: { path: { org_id: org, member_id: m.id } }, body: { note }
      }))
      picked.value = picked.value.filter(id => id !== m.id)
    } catch (e) {
      failedIds.push(m.id)
      failures.push(m.display_name + ' · ' + errorText(e))
    }
  }
  if (orgId.value !== org) return
  failed.value = retry ? failed.value.filter(id => !targets.some(m => m.id === id)).concat(failedIds) : failedIds
  report.value = `已停用 ${targets.length - failures.length} 人，失败 ${failures.length} 人。` + failures.join('，')
  await Promise.all([members.refetch(), metrics.refetch()])
}

const columns = [
  { accessorKey: 'selected', header: '选择' },
  { accessorKey: 'display_name', header: '称呼' },
  { accessorKey: 'role', header: '角色' },
  { accessorKey: 'email', header: '已验证邮箱' },
  { accessorKey: 'usage', header: '本月调用与实扣' },
  { accessorKey: 'quota', header: '有限额 / 生效令牌' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'id', header: '操作' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex justify-between">
      <h1 class="text-xl font-semibold">成员</h1>
      <AccessReview v-if="orgId && me.data.value?.member?.role === 'org_admin'" :org-id="orgId" />
    </div>
    <p class="text-sm text-muted-foreground">账单、授信暂停、冻结等通知会发到管理员已验证的登录邮箱（成员登录后自动同步）。</p>
    <SCard title="添加成员" description="对方先在本站登录并复制账号 ID。称呼用于组织内识别。成员可管理自己的令牌，管理员还可管理组织成员、账单和其他成员的令牌。">
      <form class="flex flex-wrap items-end gap-2" @submit.prevent="add.mutate()">
        <SInput v-model="subject" placeholder="账号 ID" class="w-80" aria-label="账号 ID" />
        <SInput v-model="name" placeholder="称呼" :maxlength="100" class="w-40" aria-label="称呼" />
        <SSelect
          v-model="role"
          :items="[{ label: '成员', value: 'org_member' }, { label: '管理员', value: 'org_admin' }]"
          class="w-28"
          aria-label="角色"
        />
        <SButton type="submit" :loading="add.isPending.value" :disabled="!subject.trim() || !name.trim()">添加</SButton>
      </form>
      <SAlert v-if="add.isError.value" class="mt-3" color="destructive" :description="errorText(add.error.value)" />
    </SCard>
    <SAlert v-if="disable.isError.value" color="destructive" :description="errorText(disable.error.value)" />
    <p class="text-sm text-muted-foreground">本月用量按北京时间统计已结算调用。有限额指至少配置一项日、月或累计消费上限。具体额度和费用归属可在权限复核中查看。</p>
    <div class="flex flex-wrap gap-2">
      <SInput v-model="filter" placeholder="搜索成员、角色或状态" class="w-72" />
      <ActionDialog label="批量停用" color="destructive" :action="batch" :disabled="!selected.length"
        description="将逐一停用当前筛选范围内选中的成员并吊销其令牌，请核对名单。">
        <p>{{ selected.map(m => m.display_name).join('、') }}</p>
      </ActionDialog>
      <ActionDialog v-if="retryable.length" label="重试失败成员" color="destructive" :action="note => batch(note, true)"
        description="仅重试上次失败且仍在筛选结果中勾选的生效成员。已成功的成员不会再次提交。">
        <p>{{ retryable.map(m => m.display_name).join('、') }}</p>
      </ActionDialog>
    </div>
    <SAlert v-if="report" :description="report" />
    <SAlert v-if="metrics.isError.value" color="destructive" :description="errorText(metrics.error.value)" />
    <STable :columns="columns" :data="visible" :row-key="(row: Member) => row.id" :multiple="false">
      <template #selected="{ row }">
        <input v-if="row.status === 'active' && row.id !== me.data.value?.member?.id"
          v-model="picked" :value="row.id" type="checkbox" :aria-label="'选择 ' + row.display_name" />
      </template>
      <template #usage="{ row }">
        <span v-if="metrics.data.value">{{ metrics.data.value[row.id]?.calls ?? 0 }} 次 · {{ formatMicros(metrics.data.value[row.id]?.billed_micros ?? 0) }}</span>
        <span v-else>—</span>
      </template>
      <template #quota="{ row }">
        <span v-if="metrics.data.value">{{ metrics.data.value[row.id]?.limited ?? 0 }} / {{ metrics.data.value[row.id]?.active ?? 0 }}</span>
        <span v-else>—</span>
      </template>
      <template #role="{ value }">{{ statusLabel(String(value)) }}</template>
      <template #status="{ value }">{{ statusLabel(String(value)) }}</template>
      <template #email="{ value }">{{ value ?? '—' }}</template>
      <template #id="{ row }">
        <SPopconfirm
          v-if="row.status === 'active' && row.id !== me.data.value?.member?.id"
          title="停用后该成员的全部令牌会被吊销。"
          confirm-text="停用"
          type="warning"
          @confirm="disable.mutate(row)"
        >
          <template #trigger><SButton size="sm" variant="ghost" color="destructive">停用</SButton></template>
        </SPopconfirm>
        <span v-else aria-hidden="true">—</span>
      </template>
    </STable>
  </section>
</template>
