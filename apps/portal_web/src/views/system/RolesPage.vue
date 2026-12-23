<script setup lang="ts">
/**
 * 角色管理（ADR-0022）：自定义角色 = 功能点集合 + 数据范围。
 * 只能把自己持有的功能点放进角色；「角色管理」「账号管理」两个功能点不能授予。
 */
import { computed, reactive, ref } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, send, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import { flattenCatalog } from '../../staff/catalog'
import { SCOPE_ITEMS, roleLabel, scopeLabel } from '../../staff/labels'
import { useStaff } from '../../staff/perms'

type Role = Schemas['StaffRoleOut']
type DataScope = Schemas['DataScope']

const queryClient = useQueryClient()
const { can, me } = useStaff()
const granted = computed(() => {
  const rights = new Set(me.data.value?.global_permissions ?? [])
  if (rights.has('channel:manage_experiment') && rights.has('staff_role:manage') && me.data.value?.global_permissions?.includes('personal_plan:delegate')) {
    for (const key of ['read','manage','invoke']) rights.add('personal_plan:' + key)
  }
  return rights
})
const scopes: Record<DataScope, string> = {
  all: '全部范围包含所有部门。只有这个范围可以选择标有「仅全局」的功能。',
  department: '仅本部门。成员调岗后，部门功能随新的员工归属调整。未关联在职员工时，这些功能不生效。',
  department_tree: '包含成员所在部门及所有下级部门。调整部门树可能扩大或缩小可访问范围。'
}
const manage = computed(() => can('staff_role:manage'))

const roles = useQuery({ queryKey: ['staff-roles'], queryFn: () => unwrap(api.GET('/api/v1/staff/roles')) })
const builtin = useQuery({ queryKey: ['builtin-roles'], queryFn: () => unwrap(api.GET('/api/v1/staff/builtin-roles')) })
const catalog = useQuery({ queryKey: ['console-catalog'], queryFn: () => unwrap(api.GET('/api/v1/console/catalog')) })
const groups = computed(() => flattenCatalog(catalog.data.value ?? []))
const pointLabels = computed(() => new Map(groups.value.flatMap(g => g.points.map(p => [p.permission, `${g.label} · ${p.label}`]))))

// —— 编辑 ——
const editing = ref<Role | 'new' | null>(null)
const form = reactive({ code: '', name: '', remark: '', data_scope: 'all' as DataScope, permissions: new Set<string>() })

function openEditor(role: Role | 'new') {
  editing.value = role
  if (role === 'new') {
    Object.assign(form, { code: '', name: '', remark: '', data_scope: 'all', permissions: new Set<string>() })
  } else {
    Object.assign(form, {
      code: role.code,
      name: role.name,
      remark: role.remark ?? '',
      data_scope: role.data_scope,
      permissions: new Set(role.permissions)
    })
  }
}

function toggle(permission: string, on: boolean | 'indeterminate') {
  const next = new Set(form.permissions)
  if (on === true) next.add(permission)
  else next.delete(permission)
  form.permissions = next
}
function toggleGroup(points: Schemas['PointOut'][], on: boolean | 'indeterminate') {
  const next = new Set(form.permissions)
  for (const p of points.filter(selectable)) {
    if (on === true) next.add(p.permission)
    else next.delete(p.permission)
  }
  form.permissions = next
}
const selectable = (p: Schemas['PointOut']) => p.grantable && granted.value.has(p.permission) && (p.domain !== 'global' || form.data_scope === 'all' || form.permissions.has(p.permission))
function groupState(points: Schemas['PointOut'][]): boolean | 'indeterminate' {
  const n = points.filter(p => form.permissions.has(p.permission)).length
  return n === 0 ? false : n === points.length ? true : 'indeterminate'
}

const scopeConflict = computed(() => form.data_scope !== 'all' && groups.value.some(g =>
  g.points.some(p => p.domain === 'global' && form.permissions.has(p.permission))))
const missingRead = computed(() => form.permissions.has('governance:manage') && !form.permissions.has('governance:read'))
const badCode = computed(() => !!form.code && !/^[a-z][a-z0-9_]{1,49}$/.test(form.code.trim()))
const save = useMutation({
  mutationFn: async () => {
    const permissions = [...form.permissions].sort()
    const remark = form.remark.trim() || null
    if (editing.value === 'new') {
      return unwrap(
        api.POST('/api/v1/staff/roles', {
          body: { code: form.code.trim(), name: form.name.trim(), remark, data_scope: form.data_scope, permissions }
        })
      )
    }
    return unwrap(
      api.PATCH('/api/v1/staff/roles/{role_id}', {
        params: { path: { role_id: (editing.value as Role).id } },
        body: { name: form.name.trim(), remark, data_scope: form.data_scope, permissions }
      })
    )
  },
  onSuccess: () => {
    editing.value = null
    void queryClient.invalidateQueries({ queryKey: ['staff-roles'] })
  }
})

const remove = useMutation({
  mutationFn: (role: Role) => send(api.DELETE('/api/v1/staff/roles/{role_id}', { params: { path: { role_id: role.id } } })),
  onSettled: () => queryClient.invalidateQueries({ queryKey: ['staff-roles'] })
})

// —— 成员 ——
const membersOf = ref<Role | null>(null)
const memberQuery = ref('')
const members = useQuery({
  queryKey: ['staff-accounts', 'role', computed(() => membersOf.value?.id)],
  queryFn: () =>
    unwrap(api.GET('/api/v1/staff/accounts', { params: { query: { role_id: membersOf.value?.id, page_size: 500 } } })),
  enabled: computed(() => membersOf.value !== null)
})
const candidates = useQuery({
  queryKey: ['staff-accounts', 'search', memberQuery],
  queryFn: () =>
    unwrap(api.GET('/api/v1/staff/accounts', { params: { query: { q: memberQuery.value.trim(), disabled: false, page_size: 10 } } })),
  enabled: computed(() => membersOf.value !== null && memberQuery.value.trim().length > 0)
})
const memberIds = computed(() => new Set((members.data.value?.items ?? []).map(a => a.id)))
const changeMembers = useMutation({
  mutationFn: ({ id, add }: { id: string; add: boolean }) => {
    const opts = { params: { path: { role_id: (membersOf.value as Role).id } }, body: { account_ids: [id] } }
    return unwrap(
      add ? api.POST('/api/v1/staff/roles/{role_id}/members', opts) : api.POST('/api/v1/staff/roles/{role_id}/members/remove', opts)
    )
  },
  onSuccess: () => {
    void queryClient.invalidateQueries({ queryKey: ['staff-accounts'] })
    void queryClient.invalidateQueries({ queryKey: ['staff-roles'] })
  }
})

const columns = [
  { accessorKey: 'name', header: '角色' },
  { accessorKey: 'data_scope', header: '数据范围' },
  { accessorKey: 'permissions', header: '功能点' },
  { accessorKey: 'member_count', header: '成员' },
  { accessorKey: 'updated_at', header: '更新时间' },
  { accessorKey: 'id', header: '操作' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">角色管理</h1>
        <p class="text-sm text-muted-foreground">
          自定义角色由功能点与数据范围组成。数据范围只约束部门类功能点（如部门、员工、成本报表），平台类功能点始终全局生效。
        </p>
      </div>
      <SButton v-if="manage" @click="openEditor('new')">新建角色</SButton>
    </div>

    <SAlert v-if="roles.isError.value" color="destructive" :description="errorText(roles.error.value)" />
    <SAlert v-if="remove.isError.value" color="destructive" :description="errorText(remove.error.value)" />
    <STable :columns="columns" :data="roles.data.value ?? []" :row-key="(row: Role) => row.id" :multiple="false">
      <template #name="{ row }">
        <div class="flex flex-col">
          <span>{{ row.name }}</span>
          <span class="font-mono text-xs text-muted-foreground">{{ row.code }}</span>
        </div>
      </template>
      <template #data_scope="{ value }">{{ scopeLabel(String(value)) }}</template>
      <template #permissions="{ row }">
        <span :title="row.permissions.map((p: string) => pointLabels.get(p) ?? p).join('\n')">{{ row.permissions.length }} 项</span>
      </template>
      <template #updated_at="{ value }">{{ formatTime(value as string) }}</template>
      <template #id="{ row }">
        <div class="flex gap-1">
          <SButton size="sm" variant="ghost" @click="openEditor(row)">{{ manage ? '编辑' : '查看' }}</SButton>
          <SButton size="sm" variant="ghost" @click="membersOf = row; memberQuery = ''">成员</SButton>
          <SPopconfirm
            v-if="manage"
            :title="`删除角色「${row.name}」？其成员会立即失去该角色的权限。`"
            confirm-text="删除"
            type="warning"
            @confirm="remove.mutate(row)"
          >
            <template #trigger><SButton size="sm" variant="ghost" color="destructive">删除</SButton></template>
          </SPopconfirm>
        </div>
      </template>
    </STable>
    <SEmpty v-if="roles.data.value && roles.data.value.length === 0" title="还没有自定义角色" />

    <SCard title="内置角色" description="平台角色由统一身份认证分配。部门和组织角色仅在对应范围内生效，开发者权限随成员身份获得。">
      <div class="flex flex-col gap-2">
        <details v-for="b in builtin.data.value ?? []" :key="b.code" class="rounded border px-3 py-2">
          <summary class="cursor-pointer text-sm">
            {{ roleLabel(b.code) }} <span class="font-mono text-xs text-muted-foreground">{{ b.code }}</span>
            <span class="text-xs text-muted-foreground"> · {{ b.permissions.length }} 项</span>
          </summary>
          <ul class="mt-2 grid grid-cols-1 gap-1 text-xs text-muted-foreground md:grid-cols-2">
            <li v-for="p in b.permissions" :key="p">{{ pointLabels.get(p) ?? p }}</li>
          </ul>
        </details>
      </div>
    </SCard>

    <!-- 编辑角色 -->
    <SDrawer
      :open="editing !== null"
      side="right"
      class="w-full sm:max-w-2xl"
      :title="editing === 'new' ? '新建角色' : manage ? '编辑角色' : '角色详情'"
      :show-fullscreen="false"
      :show-confirm="false"
      @update:open="(v: boolean) => { if (!v) editing = null }"
    >
      <form class="flex flex-col gap-4 overflow-auto p-1" @submit.prevent="save.mutate()">
        <p class="text-xs text-muted-foreground">名称用于成员分配，须全局唯一。编码用于审计和识别角色，创建后不可修改。备注可记录授权目的及复核责任人，其他管理员可见。</p>
        <div class="grid grid-cols-2 gap-3">
          <label class="flex flex-col gap-1 text-sm">
            名称
            <SInput v-model="form.name" required :maxlength="100" :disabled="!manage" />
          </label>
          <label class="flex flex-col gap-1 text-sm">
            编码（小写字母开头，共 2 至 50 位）
            <SInput v-model="form.code" required :maxlength="50" :disabled="editing !== 'new'" />
          </label>
          <label class="flex flex-col gap-1 text-sm">
            数据范围
            <SSelect v-model="form.data_scope" :items="SCOPE_ITEMS" :disabled="!manage" />
          </label>
          <label class="flex flex-col gap-1 text-sm">
            备注
            <SInput v-model="form.remark" :maxlength="500" :disabled="!manage" />
          </label>
        </div>
        <div class="flex flex-col gap-3">
          <p class="text-sm">{{ scopes[form.data_scope] }}</p>
          <SAlert v-if="badCode" color="warning" description="编码以小写英文字母开头，只允许小写英文字母、数字和下划线。" />
          <SAlert v-if="scopeConflict" color="warning" description="请取消所有标有「仅全局」的勾选项，或将数据范围切换为全部。" />
          <SAlert v-if="missingRead" color="warning" description="提交及复核治理凭证须同时勾选查看跨部门对账与留存。" />
          <div class="text-sm font-medium">功能点（已选 {{ form.permissions.size }} 项）</div>
          <p class="text-xs text-muted-foreground">勾选分组只会选中有权授予的功能。内部实验与角色管理员可向他人分配个人套餐权限。不能给本人授权。保存会立即影响已分配该角色的账号。标「部门」的功能点受数据范围约束。标「仅全局」的功能点必须选择全部范围。其余平台权限始终全局生效。</p>
          <div v-for="g in groups" :key="g.key" class="rounded border p-3">
            <SCheckbox
              :model-value="groupState(g.points)"
              :label="g.label"
              :disabled="!manage || !g.points.some(selectable)"
              class="font-medium"
              @update:model-value="(v: boolean | 'indeterminate') => toggleGroup(g.points, v)"
            />
            <div class="mt-2 grid grid-cols-1 gap-2 pl-6 md:grid-cols-2">
              <div v-for="p in g.points" :key="p.permission" class="flex items-center gap-1">
                <SCheckbox
                  :model-value="form.permissions.has(p.permission)"
                  :label="p.label"
                  :disabled="!manage || !selectable(p)"
                  @update:model-value="(v: boolean | 'indeterminate') => toggle(p.permission, v)"
                />
                <STag v-if="p.domain === 'department'" size="xs" variant="outline" content="部门" />
                <STag v-else-if="p.domain === 'global'" size="xs" variant="outline" content="仅全局" />
              </div>
            </div>
          </div>
        </div>
        <SAlert v-if="save.isError.value" color="destructive" :description="errorText(save.error.value)" />
        <div v-if="manage" class="flex justify-end gap-2">
          <SButton type="button" variant="ghost" @click="editing = null">取消</SButton>
          <SButton type="submit" :loading="save.isPending.value" :disabled="!form.name.trim() || !form.code.trim() || badCode || missingRead || scopeConflict">保存</SButton>
        </div>
      </form>
    </SDrawer>

    <!-- 成员 -->
    <SDrawer
      :open="membersOf !== null"
      side="right"
      class="w-full sm:max-w-xl"
      :title="`角色成员 · ${membersOf?.name ?? ''}`"
      description="不能给自己增删角色；只能授予你持有其全部功能点的角色。"
      :show-fullscreen="false"
      :show-confirm="false"
      @update:open="(v: boolean) => { if (!v) membersOf = null }"
    >
      <div class="flex flex-col gap-4 p-1">
        <p class="text-sm text-muted-foreground">从成员列表移除账号仅撤销此角色。账号仍保留内置角色及其他角色授予的权限。</p>
        <div v-if="manage" class="flex flex-col gap-2">
          <SInput v-model="memberQuery" placeholder="搜索账号或姓名添加成员" aria-label="搜索账号" />
          <div v-for="a in candidates.data.value?.items ?? []" :key="a.id" class="flex items-center justify-between rounded border px-3 py-2 text-sm">
            <span>{{ a.username ?? a.idp_subject }}<span v-if="a.employee" class="text-muted-foreground"> · {{ a.employee.display_name }}</span></span>
            <SButton v-if="!memberIds.has(a.id)" size="sm" variant="outline" :loading="changeMembers.isPending.value" @click="changeMembers.mutate({ id: a.id, add: true })">
              添加
            </SButton>
            <span v-else class="text-xs text-muted-foreground">已是成员</span>
          </div>
        </div>
        <SAlert v-if="changeMembers.isError.value" color="destructive" :description="errorText(changeMembers.error.value)" />
        <div class="text-sm font-medium">当前成员（{{ members.data.value?.total ?? 0 }}）</div>
        <div v-for="a in members.data.value?.items ?? []" :key="a.id" class="flex items-center justify-between rounded border px-3 py-2 text-sm">
          <span>
            {{ a.username ?? a.idp_subject }}<span v-if="a.employee" class="text-muted-foreground"> · {{ a.employee.display_name }}</span>
            <STag v-if="a.disabled" class="ml-1" size="xs" color="destructive" variant="soft" content="已停用" />
          </span>
          <SButton v-if="manage" size="sm" variant="ghost" color="destructive" @click="changeMembers.mutate({ id: a.id, add: false })">移除</SButton>
        </div>
      </div>
    </SDrawer>
  </section>
</template>
