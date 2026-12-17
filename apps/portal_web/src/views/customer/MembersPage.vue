<script setup lang="ts">
import { computed, ref } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import { statusLabel } from '../../format'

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
  onSettled: () => queryClient.invalidateQueries({ queryKey: ['members'] })
})

const columns = [
  { accessorKey: 'display_name', header: '称呼' },
  { accessorKey: 'role', header: '角色' },
  { accessorKey: 'email', header: '已验证邮箱' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'id', header: '操作' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <h1 class="text-xl font-semibold">成员</h1>
    <p class="text-sm text-muted-foreground">账单、授信暂停、冻结等通知会发到管理员已验证的登录邮箱（成员登录后自动同步）。</p>
    <SCard title="添加成员" description="对方先在本站注册并登录，在「概览」页复制账号 ID 发给你。">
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
    <STable :columns="columns" :data="members.data.value ?? []" :row-key="(row: Member) => row.id" :multiple="false">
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
