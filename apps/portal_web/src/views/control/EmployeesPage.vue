<script setup lang="ts">
/** 员工：跨部门检索；调岗与停用（停用同时吊销全部令牌）。可见范围取决于你管理的部门。 */
import { computed, ref, watch } from 'vue'
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { statusLabel } from '../../format'
import DirectorySync from './DirectorySync.vue'
import ActionDialog from '../../staff/ActionDialog.vue'
import { flattenTree } from '../../staff/departments'
import { useStaff } from '../../staff/perms'

type Row = Schemas['EmployeeRowOut']

const queryClient = useQueryClient()
const { me, can } = useStaff()
const departments = useQuery({ queryKey: ['departments'], queryFn: () => unwrap(api.GET('/api/v1/departments')) })
const deptItems = computed(() => flattenTree(departments.data.value ?? []).map(n => ({ label: `${'　'.repeat(n.depth)}${n.dept.name}`, value: n.dept.id })))

const q = ref('')
const departmentId = ref('all')
const includeSub = ref(true)
const status = ref<'all' | 'active' | 'disabled'>('active')
const page = ref(1)
const pageSize = 20
watch([q, departmentId, includeSub, status], () => (page.value = 1))

const employees = useQuery({
  queryKey: ['employees', q, departmentId, includeSub, status, page],
  queryFn: () =>
    unwrap(
      api.GET('/api/v1/employees', {
        params: {
          query: {
            q: q.value.trim() || undefined,
            department_id: departmentId.value === 'all' ? undefined : departmentId.value,
            include_sub: includeSub.value,
            status: status.value === 'all' ? undefined : status.value,
            page: page.value,
            page_size: pageSize
          }
        }
      })
    ),
  placeholderData: keepPreviousData
})

const refresh = () =>
  Promise.all([queryClient.invalidateQueries({ queryKey: ['employees'] }), queryClient.invalidateQueries({ queryKey: ['dept-employees'] })])

const name = ref('')
const target = ref('')
async function edit(e: Row) {
  const body: Schemas['EmployeePatch'] = {}
  if (name.value.trim() !== e.display_name) body.display_name = name.value.trim()
  if (target.value !== e.department_id) body.department_id = target.value
  await unwrap(api.PATCH('/api/v1/employees/{employee_id}', { params: { path: { employee_id: e.id } }, body }))
  await refresh()
}
async function setDisabled(e: Row, disabled: boolean, reason: string) {
  const opts = { params: { path: { employee_id: e.id } }, body: { reason } }
  await unwrap(disabled ? api.POST('/api/v1/employees/{employee_id}/disable', opts) : api.POST('/api/v1/employees/{employee_id}/enable', opts))
  await refresh()
}
const isSelf = (e: Row) => e.id === me.data.value?.employee?.id

const columns = [
  { accessorKey: 'display_name', header: '姓名' },
  { accessorKey: 'department_name', header: '部门' },
  { accessorKey: 'active_tokens', header: '有效令牌' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'id', header: '操作' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div>
      <h1 class="text-xl font-semibold">员工</h1>
      <p class="text-sm text-muted-foreground">调岗前须先吊销其有效令牌（令牌按部门计费）。离职员工由身份系统同步自动停用。</p>
    </div>
    <DirectorySync v-if="can('staff_account:manage')" :departments="deptItems" @applied="refresh" />
    <div class="flex flex-wrap items-center gap-2">
      <SInput v-model="q" placeholder="姓名或账号 ID" class="w-56" aria-label="搜索" clearable />
      <SSelect v-model="departmentId" :items="[{ label: '全部部门', value: 'all' }, ...deptItems]" class="w-52" aria-label="部门" />
      <label class="flex items-center gap-2 text-sm"><SSwitch v-model="includeSub" :disabled="departmentId === 'all'" />含下级部门</label>
      <SSelect
        v-model="status"
        :items="[{ label: '在职', value: 'active' }, { label: '已停用', value: 'disabled' }, { label: '全部', value: 'all' }]"
        class="w-28"
        aria-label="状态"
      />
    </div>
    <SAlert v-if="employees.isError.value" color="destructive" :description="errorText(employees.error.value)" />
    <STable :columns="columns" :data="employees.data.value?.items ?? []" :row-key="(row: Row) => row.id" :multiple="false">
      <template #display_name="{ row }">
        <div class="flex flex-col">
          <span>{{ row.display_name }}<STag v-if="isSelf(row)" class="ml-1" size="xs" variant="soft" content="我" /></span>
          <span class="font-mono text-xs text-muted-foreground">{{ row.idp_subject }}</span><span v-if="row.directory_source" class="text-xs text-muted-foreground">{{ row.directory_source }} · 第 {{ row.directory_version }} 次变更</span>
        </div>
      </template>
      <template #status="{ value }">
        <STag size="sm" variant="soft" :color="value === 'active' ? 'success' : 'secondary'" :content="statusLabel(String(value))" />
      </template>
      <template #id="{ row }">
        <div v-if="!isSelf(row)" class="flex gap-1">
          <ActionDialog
            label="编辑 / 调岗"
            variant="ghost"
            :field="null"
            confirm-text="保存"
            :description="row.active_tokens > 0 ? `该员工有 ${row.active_tokens} 个有效令牌，调岗前须先吊销。` : '姓名用于展示。调岗会更改员工的部门权限和新令牌的费用归属。'"
            :ready="name.trim() !== '' && (name.trim() !== row.display_name || target !== row.department_id)"
            :action="() => edit(row)"
            @open="name = row.display_name; target = row.department_id"
          >
            <label class="flex flex-col gap-1 text-sm">姓名<SInput v-model="name" :maxlength="100" /></label>
            <label class="flex flex-col gap-1 text-sm">部门<SSelect v-model="target" :items="deptItems" /></label>
          </ActionDialog>
          <ActionDialog
            v-if="row.status === 'active'"
            label="停用"
            variant="ghost"
            color="destructive"
            description="停用会同时吊销该员工的全部令牌。"
            :action="(r: string) => setDisabled(row, true, r)"
          />
          <ActionDialog v-else label="启用" description="恢复员工的部门成员身份，已吊销令牌不会恢复。若后台账号也被停用，还需单独复核并启用账号。" variant="ghost" :action="(r: string) => setDisabled(row, false, r)" />
        </div>
      </template>
    </STable>
    <SPagination
      v-if="(employees.data.value?.total ?? 0) > pageSize"
      v-model:page="page"
      :page-size="pageSize"
      :total="employees.data.value?.total ?? 0"
      class="self-end"
    />
  </section>
</template>
