<script setup lang="ts">
/** 部门：部门树 + 详情（员工、项目、部门管理员、令牌、预算与留存申请）。 */
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import { formatMicros } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { flattenTree, subtreeIds } from '../../staff/departments'
import { useStaff } from '../../staff/perms'
import BudgetChecks from './BudgetChecks.vue'
import DepartmentDetail from './DepartmentDetail.vue'

// 下拉选项的值不能是空串
const NO_PARENT = 'none'

const queryClient = useQueryClient()
const { can, me } = useStaff()
const departments = useQuery({ queryKey: ['departments'], queryFn: () => unwrap(api.GET('/api/v1/departments')) })
const tree = computed(() => flattenTree(departments.data.value ?? []))
const route = useRoute()
const selected = ref<string | null>(null)
watch([tree, () => route.query.department], ([items, target], [, previous]) => {
  if (!departments.data.value) return
  const requested = (!selected.value || target !== previous) && typeof target === 'string' ? target : selected.value
  selected.value = items.find(n => n.dept.id === requested)?.dept.id ?? items[0]?.dept.id ?? null
}, { immediate: true })
const current = computed(() => departments.data.value?.find(d => d.id === selected.value) ?? null)

const developer = computed(() => can('token:issue_own') && !can('employee:manage','department:create','project:manage','token:manage'))
const workspace = useQuery({
  queryKey: ['department-workspace', selected],
  refetchInterval: can('token:manage','budget:approve') ? 8000 : false,
  enabled: computed(() => !!current.value),
  queryFn: () => unwrap(api.GET('/api/v1/departments/{department_id}/workspace', { params: { path: { department_id: selected.value! } } }))
})
const name = ref('')
const parent = ref(NO_PARENT)
async function createDepartment() {
  const created = await unwrap(api.POST('/api/v1/departments', { body: { name: name.value.trim() } }))
  if (parent.value !== NO_PARENT) {
    await unwrap(
      api.PATCH('/api/v1/departments/{department_id}', {
        params: { path: { department_id: created.id } },
        body: { parent_id: parent.value, clear_parent: false }
      })
    )
  }
  await queryClient.invalidateQueries({ queryKey: ['departments'] })
  selected.value = created.id
}
const parentItems = computed(() => [{ label: '（无上级）', value: NO_PARENT }, ...tree.value.map(n => ({ label: `${'　'.repeat(n.depth)}${n.dept.name}`, value: n.dept.id }))])
const movable = computed(() => (current.value ? subtreeIds(departments.data.value ?? [], current.value.id) : new Set<string>()))
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">{{ developer ? '开发者工作台' : '部门' }}</h1>
        <ol v-if="developer" class="mt-2 flex flex-wrap gap-4 text-sm text-muted-foreground" aria-label="首次调用清单">
          <li>1. 确认团队与预算</li>
          <li>2. 签发本人令牌并选择所属应用</li>
          <li>3. 保存一次性密钥，使用获准的模型发起调用</li>
        </ol>
        <p v-else class="text-sm text-muted-foreground">部门管理员可管理本部门员工、项目与令牌。</p>
      </div>
      <ActionDialog
        v-if="can('department:create')"
        label="新建部门"
        description="部门是预算和员工令牌的归属单位。名称须唯一。选择上级后，该部门将纳入上级的下属部门权限范围。"
        variant="solid"
        :field="null"
        confirm-text="创建"
        :ready="name.trim() !== ''"
        :action="createDepartment"
        @open="name = ''; parent = current?.id ?? NO_PARENT"
      >
        <label class="flex flex-col gap-1 text-sm">部门名称<SInput v-model="name" :maxlength="100" /></label>
        <label v-if="can('department:update')" class="flex flex-col gap-1 text-sm">上级部门<SSelect v-model="parent" :items="parentItems" /></label>
      </ActionDialog>
    </div>
    <BudgetChecks v-if="me.data.value?.global_permissions?.includes('cost_report:read')" />
    <SAlert v-if="departments.isError.value" color="destructive" :description="errorText(departments.error.value)" />
    <SEmpty v-if="departments.data.value && tree.length === 0" title="没有可见的部门" />
    <div v-else class="department-layout flex gap-4">
      <nav class="flex w-60 shrink-0 flex-col gap-0.5 rounded border p-2" aria-label="部门树">
        <SButton
          v-for="n in tree"
          :key="n.dept.id"
          variant="ghost"
          size="sm"
          class="justify-start"
          :class="n.dept.id === selected ? 'bg-primary/10' : ''"
          :style="{ paddingLeft: `${0.75 + n.depth}rem` }"
          @click="selected = n.dept.id"
        >
          <span class="truncate">{{ n.dept.name }}</span>
          <span v-if="n.dept.budget_micros" class="ml-auto text-xs text-muted-foreground">{{ formatMicros(n.dept.budget_micros) }}</span>
        </SButton>
      </nav>
      <div class="min-w-0 flex-1">
        <SAlert v-if="workspace.isError.value" color="destructive" :description="errorText(workspace.error.value)" />
        <DepartmentDetail
          v-if="current && workspace.data.value"
          :workspace="workspace.data.value"
          :key="current.id"
          :department="current"
          :parent-items="parentItems.filter(i => !movable.has(i.value))"
          :departments="departments.data.value ?? []"
        />
      </div>
    </div>
  </section>
</template>
