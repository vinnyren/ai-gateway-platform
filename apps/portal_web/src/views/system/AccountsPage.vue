<script setup lang="ts">
/** 后台账号：员工首次登录自动建档；停用即收回全部后台权限（ADR-0022）。 */
import { computed, ref, watch } from 'vue'
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { roleLabel, scopeLabel } from '../../staff/labels'
import { useStaff } from '../../staff/perms'

type Account = Schemas['StaffAccountOut']

const queryClient = useQueryClient()
const { me, can } = useStaff()

const q = ref('')
const status = ref<'all' | 'active' | 'disabled'>('all')
const roleId = ref('all')
const page = ref(1)
const pageSize = 20
watch([q, status, roleId], () => (page.value = 1))

const accounts = useQuery({
  queryKey: ['staff-accounts', q, status, roleId, page],
  queryFn: () =>
    unwrap(
      api.GET('/api/v1/staff/accounts', {
        params: {
          query: {
            q: q.value.trim() || undefined,
            disabled: status.value === 'all' ? undefined : status.value === 'disabled',
            role_id: roleId.value === 'all' ? undefined : roleId.value,
            page: page.value,
            page_size: pageSize
          }
        }
      })
    ),
  placeholderData: keepPreviousData
})

const roles = useQuery({
  queryKey: ['staff-roles'],
  queryFn: () => unwrap(api.GET('/api/v1/staff/roles')),
  enabled: computed(() => can('staff_role:read'))
})
const roleItems = computed(() => [
  { label: '全部角色', value: 'all' },
  ...(roles.data.value ?? []).map(r => ({ label: r.name, value: r.id }))
])

const refresh = () => queryClient.invalidateQueries({ queryKey: ['staff-accounts'] })

async function setDisabled(account: Account, disabled: boolean, reason: string) {
  const path = { params: { path: { account_id: account.id } }, body: { reason } }
  await unwrap(
    disabled
      ? api.POST('/api/v1/staff/accounts/{account_id}/disable', path)
      : api.POST('/api/v1/staff/accounts/{account_id}/enable', path)
  )
  await refresh()
}

// 分配角色：对比勾选前后，逐个角色增删成员
const picked = ref<string[]>([])
function pickRoles(account: Account) {
  picked.value = account.roles.map(r => r.id)
}
async function saveRoles(account: Account) {
  const before = new Set(account.roles.map(r => r.id))
  const after = new Set(picked.value)
  const body = { account_ids: [account.id] }
  for (const id of after) {
    if (!before.has(id)) await unwrap(api.POST('/api/v1/staff/roles/{role_id}/members', { params: { path: { role_id: id } }, body }))
  }
  for (const id of before) {
    if (!after.has(id)) {
      await unwrap(api.POST('/api/v1/staff/roles/{role_id}/members/remove', { params: { path: { role_id: id } }, body }))
    }
  }
  await Promise.all([refresh(), queryClient.invalidateQueries({ queryKey: ['staff-roles'] })])
}
function toggle(id: string, on: boolean | 'indeterminate') {
  picked.value = on === true ? [...picked.value, id] : picked.value.filter(x => x !== id)
}

const isSelf = (a: Account) => a.idp_subject === me.data.value?.subject

const columns = [
  { accessorKey: 'username', header: '账号' },
  { accessorKey: 'employee', header: '员工' },
  { accessorKey: 'idp_roles', header: '内置角色' },
  { accessorKey: 'roles', header: '自定义角色' },
  { accessorKey: 'last_login_at', header: '最近登录' },
  { accessorKey: 'disabled', header: '状态' },
  { accessorKey: 'id', header: '操作' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div>
      <h1 class="text-xl font-semibold">后台账号</h1>
      <p class="text-sm text-muted-foreground">员工首次登录后台时自动建档。内置角色显示上次登录时的身份系统记录，实际授权以当前登录凭证为准。角色筛选只匹配自定义角色。</p>
    </div>
    <div class="flex flex-wrap items-center gap-2">
      <SInput v-model="q" placeholder="搜索账号、姓名或账号 ID" class="w-72" aria-label="搜索" clearable />
      <SSelect
        v-model="status"
        :items="[{ label: '全部状态', value: 'all' }, { label: '正常', value: 'active' }, { label: '已停用', value: 'disabled' }]"
        class="w-32"
        aria-label="状态"
      />
      <SSelect v-if="can('staff_role:read')" v-model="roleId" :items="roleItems" class="w-40" aria-label="角色" />
    </div>
    <SAlert v-if="accounts.isError.value" color="destructive" :description="errorText(accounts.error.value)" />
    <STable :columns="columns" :data="accounts.data.value?.items ?? []" :row-key="(row: Account) => row.id" :multiple="false">
      <template #username="{ row }">
        <div class="flex flex-col">
          <span>{{ row.username ?? '—' }}<STag v-if="isSelf(row)" class="ml-1" size="sm" variant="soft" content="我" /></span>
          <span class="font-mono text-xs text-muted-foreground">{{ row.idp_subject }}</span>
        </div>
      </template>
      <template #employee="{ row }">
        <span v-if="row.employee">{{ row.employee.display_name }} · {{ row.employee.department_name }}</span>
        <span v-else class="text-muted-foreground">未关联</span>
      </template>
      <template #idp_roles="{ row }">
        <div class="flex flex-wrap gap-1">
          <STag v-for="r in row.idp_roles" :key="r" size="sm" variant="outline" :content="roleLabel(r)" />
          <span v-if="row.idp_roles.length === 0" class="text-muted-foreground">—</span>
        </div>
      </template>
      <template #roles="{ row }">
        <div class="flex flex-wrap gap-1">
          <STag v-for="r in row.roles" :key="r.id" size="sm" color="primary" variant="soft" :content="r.name" />
          <span v-if="row.roles.length === 0" class="text-muted-foreground">—</span>
        </div>
      </template>
      <template #last_login_at="{ value }">{{ formatTime(value as string | null) }}</template>
      <template #disabled="{ value }">
        <STag size="sm" :color="value ? 'destructive' : 'success'" variant="soft" :content="value ? '已停用' : '正常'" />
      </template>
      <template #id="{ row }">
        <div v-if="!isSelf(row)" class="flex gap-1">
          <ActionDialog
            v-if="can('staff_role:manage')"
            label="分配角色"
            variant="ghost"
            :field="null"
            confirm-text="保存"
            :description="`为 ${row.username ?? row.idp_subject} 选择自定义角色。取消勾选会撤销该角色，其他角色仍生效。只能分配自己在全局持有全部权限的角色。`"
            :action="() => saveRoles(row)"
            @open="pickRoles(row)"
          >
            <div class="flex max-h-80 flex-col gap-2 overflow-auto">
              <div v-for="r in roles.data.value ?? []" :key="r.id">
              <SCheckbox
                :model-value="picked.includes(r.id)"
                :label="`${r.name}（${r.code}）`"
                @update:model-value="(v: boolean | 'indeterminate') => toggle(r.id, v)"
              />
                <p class="ml-6 text-xs text-muted-foreground">{{ scopeLabel(r.data_scope) }} · {{ r.permissions.length }} 项功能 · {{ r.remark || '未填写备注' }}</p>
              </div>
              <span v-if="(roles.data.value ?? []).length === 0" class="text-sm text-muted-foreground">还没有自定义角色。</span>
            </div>
          </ActionDialog>
          <template v-if="can('staff_account:manage')">
            <ActionDialog
              v-if="!row.disabled"
              label="停用"
              variant="ghost"
              color="destructive"
              description="立即收回全部后台权限。已签发的网关令牌仍可使用，离职时还须在员工页停用员工并吊销令牌。"
              :action="(reason: string) => setDisabled(row, true, reason)"
            />
            <ActionDialog
              v-else
              label="启用"
              description="恢复后台访问前请核对身份系统账号和已分配角色。启用后将重新计算该账号的权限。"
              variant="ghost"
              :action="(reason: string) => setDisabled(row, false, reason)"
            />
          </template>
        </div>
        <span v-else class="text-xs text-muted-foreground">不能操作自己</span>
      </template>
    </STable>
    <SPagination
      v-if="(accounts.data.value?.total ?? 0) > pageSize"
      v-model:page="page"
      :page-size="pageSize"
      :total="accounts.data.value?.total ?? 0"
      class="self-end"
    />
  </section>
</template>
