<script setup lang="ts">
import ModelScope from "../ModelScope.vue"
import { computed, ref, watch } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, send, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime, statusLabel } from '../../format'
import { formatCidrs, parseCidrs } from '../../cidrs'
import ActionDialog from '../../staff/ActionDialog.vue'
import { parseAmount, toYuanInput } from '../../staff/money'
import { useStaff } from '../../staff/perms'
import { EXPIRY_OPTIONS, expiresAt, formatExpiry } from '../../tokens'
import IssuePolicy from './IssuePolicy.vue'
import KeyImpact from '../KeyImpact.vue'
import TokenCidrsAction from '../TokenCidrsAction.vue'

type Department = Schemas['DepartmentOut']

const props = defineProps<{ department: Department; workspace: Schemas['DepartmentWorkspace']; departments: Department[]; parentItems: { label: string; value: string }[] }>()

const queryClient = useQueryClient()
const { me } = useStaff()
const can = (...points: string[]) => points.some(p => props.workspace.permissions.includes(p))
const id = computed(() => props.department.id)
const path = computed(() => ({ params: { path: { department_id: id.value } } }))

const tab = ref(can('employee:manage') ? 'employees' : can('token:issue_own') ? 'tokens' : 'projects')
const on = (t: string) => computed(() => tab.value === t)
const employees = useQuery({
  queryKey: ['dept-employees', id],
  queryFn: () => unwrap(api.GET('/api/v1/departments/{department_id}/employees', path.value)),
  enabled: computed(() => can('employee:manage'))
})
const projects = useQuery({
  queryKey: ['dept-projects', id],
  queryFn: () => unwrap(api.GET('/api/v1/departments/{department_id}/projects', path.value))
})
const bindings = useQuery({
  queryKey: ['dept-bindings', id],
  queryFn: () => unwrap(api.GET('/api/v1/departments/{department_id}/role-bindings', path.value)),
  enabled: on('admins')
})
const tokens = useQuery({
  queryKey: ['dept-tokens', id],
  queryFn: () => unwrap(api.GET('/api/v1/departments/{department_id}/tokens', path.value)),
  enabled: on('tokens')
})
const employeeName = computed(() => new Map((employees.data.value ?? []).map(e => [e.id, e.display_name])))
const projectName = computed(() => new Map((projects.data.value ?? []).map(p => [p.id, p.name])))
const parentName = computed(() => props.departments.find(d => d.id === props.department.parent_id)?.name ?? null)

const refresh = (...keys: string[]) => Promise.all(keys.map(k => queryClient.invalidateQueries({ queryKey: [k] })))

// —— 部门本身 ——
const newName = ref('')
const NONE = 'none' // 下拉选项的值不能是空串
const newParent = ref(NONE)
async function update() {
  const body: Schemas['DepartmentPatch'] = { clear_parent: false }
  if (newName.value.trim() !== props.department.name) body.name = newName.value.trim()
  if (newParent.value !== (props.department.parent_id ?? NONE)) {
    if (newParent.value !== NONE) body.parent_id = newParent.value
    else body.clear_parent = true
  }
  await unwrap(api.PATCH('/api/v1/departments/{department_id}', { ...path.value, body }))
  await refresh('departments')
}

const budget = ref('')
const period = ref<'1d' | '1w' | '1mo'>('1mo')
const cancelBudget = ref(false)
const budgetMicros = computed(() => parseAmount(budget.value))
async function requestBudget(reason: string) {
  await unwrap(
    api.POST('/api/v1/departments/{department_id}/budget-requests', {
      ...path.value,
      body: cancelBudget.value ? { amount_micros: null, period: null, reason } : { amount_micros: budgetMicros.value as number, period: period.value, reason }
    })
  )
}
const capturePercent = ref(100)
async function changeCapture(reason:string) {
  await unwrap(api.POST('/api/v1/departments/{department_id}/content-retention-requests', {
    ...path.value, body:{retain:true,sample_percent:capturePercent.value,reason}
  }))
}
async function requestRetention(reason: string) {
  await unwrap(api.POST('/api/v1/departments/{department_id}/content-retention-requests', { ...path.value, body: { retain: !props.department.retain_content, reason } }))
}
async function setExperiment(note: string) {
  await unwrap(api.PUT('/api/v1/departments/{department_id}/experiment-access', { ...path.value, body: { enabled: !props.department.experiment_access, note } }))
  await refresh('departments')
}

// —— 员工 / 项目 / 管理员 ——
const subject = ref('')
const displayName = ref('')
async function addEmployee() {
  await unwrap(api.POST('/api/v1/departments/{department_id}/employees', { ...path.value, body: { idp_subject: subject.value.trim(), display_name: displayName.value.trim() } }))
  await refresh('dept-employees', 'employees')
}
const projectNameInput = ref('')
async function addProject() {
  await unwrap(api.POST('/api/v1/departments/{department_id}/projects', { ...path.value, body: { name: projectNameInput.value.trim() } }))
  await refresh('dept-projects')
}
const adminEmployee = ref('')
async function addAdmin() {
  await unwrap(api.POST('/api/v1/departments/{department_id}/role-bindings', { ...path.value, body: { employee_id: adminEmployee.value, role: 'dept_admin' } }))
  await refresh('dept-bindings')
}
const bindingError = ref<string | null>(null)
async function removeAdmin(b: Schemas['RoleBindingOut']) {
  bindingError.value = null
  try {
    await send(api.DELETE('/api/v1/departments/{department_id}/role-bindings/{binding_id}', { params: { path: { department_id: id.value, binding_id: b.id } } }))
    await refresh('dept-bindings')
  } catch (e) {
    bindingError.value = errorText(e)
  }
}

// —— 令牌 ——
const alias = ref('')
const tokenEmployee = ref(NONE)
const tokenProject = ref(NONE)
const appName = ref('')
const appProject = ref('')
const tokenApp = ref(NONE)
const projectItems = computed(() => (projects.data.value ?? []).map(p => ({ label: p.name, value: p.id })))
const appItems = computed(() => props.workspace.applications.filter(a => a.project_id === tokenProject.value).map(a => ({ label: a.name, value: a.id })))
watch(tokenProject, () => { tokenApp.value = NONE })
async function addApplication() {
  await unwrap(api.POST('/api/v1/departments/{department_id}/applications', { ...path.value, body: { name: appName.value.trim(), project_id: appProject.value } }))
  await refresh('department-workspace')
}
const tokenModels = ref('')
const tokenCidrs = ref('')
const tokenExpiry = ref('0')
const environment = ref<'test' | 'prod'>('test')
const groupName = ref('')
const short = ref(false)
const minutes = ref(15)
function resetToken() {
  alias.value = tokenModels.value = tokenCidrs.value = groupName.value = ''
  tokenEmployee.value = tokenProject.value = tokenApp.value = NONE
  tokenExpiry.value = '0'
  environment.value = 'test'
  short.value = false
  minutes.value = 15
}
const issuedKey = ref<string | null>(null)
async function issueToken() {
  const issued = await unwrap(
    api.POST('/api/v1/departments/{department_id}/tokens', {
      ...path.value,
      body: {
        alias: alias.value.trim(),
        employee_id: tokenEmployee.value === NONE ? null : tokenEmployee.value,
        application_id: tokenApp.value === NONE ? null : tokenApp.value,
        project_id: tokenProject.value === NONE ? null : tokenProject.value,
        models: tokenModels.value.split(/[\s,，]+/).filter(Boolean),
        allowed_cidrs: parseCidrs(tokenCidrs.value),
        expires_at: short.value ? null : expiresAt(tokenExpiry.value),
        environment: environment.value,
        group_name: groupName.value.trim() || null,
        ttl_minutes: short.value ? minutes.value : null
      }
    })
  )
  issuedKey.value = issued.key
  await refresh('dept-tokens')
}
const tokenError = ref<string | null>(null)
async function revoke(t: Schemas['TokenOut']) {
  tokenError.value = null
  try {
    await unwrap(api.POST('/api/v1/tokens/{token_id}/revoke', { params: { path: { token_id: t.id } } }))
    await refresh('dept-tokens')
  } catch (e) {
    tokenError.value = errorText(e)
  }
}
const ownToken = (t: Schemas['TokenOut']) => t.employee_id !== null && t.employee_id === me.data.value?.employee?.id

const PERIODS: Record<string, string> = { '1d': '每天', '1w': '每周', '1mo': '每月' }
const activeEmployees = computed(() => (employees.data.value ?? []).filter(e => e.status === 'active'))
</script>

<template>
  <div class="flex flex-col gap-4">
    <SCard>
      <div class="flex flex-col gap-3">
        <div class="flex flex-wrap items-center gap-2">
          <h2 class="text-lg font-semibold">{{ department.name }}</h2>
          <STag size="sm" variant="soft" :color="department.status === 'active' ? 'success' : 'secondary'" :content="statusLabel(department.status)" />
          <STag v-if="department.budget_suspended" size="sm" color="destructive" variant="soft" content="超预算停用中" />
          <STag v-if="department.retain_content" size="sm" color="warning" variant="soft" :content="'留存调用内容 · ' + (department.content_sample_percent ?? 100) + '%'" />
          <STag v-if="department.experiment_access" size="sm" color="info" variant="soft" content="可用实验渠道" />
        </div>
        <dl class="grid grid-cols-1 gap-1 text-sm md:grid-cols-2">
          <div><dt class="inline text-muted-foreground">上级部门：</dt><dd class="inline">{{ parentName ?? '—' }}</dd></div>
          <div>
            <dt class="inline text-muted-foreground">预算：</dt>
            <dd class="inline">{{ department.budget_micros ? `${PERIODS[department.budget_period ?? ''] ?? department.budget_period} ${formatMicros(department.budget_micros)}` : '不限' }}</dd>
          </div>
        </dl>
        <div class="flex flex-wrap gap-2">
          <ActionDialog
            v-if="can('department:update')"
            label="改名 / 调整上级"
            description="名称用于报表和账单归属。更换上级会改变部门树及按下级部门授权的可见范围，请同步复核管理员权限。"
            :field="null"
            confirm-text="保存"
            :ready="newName.trim() !== '' && (newName.trim() !== department.name || newParent !== (department.parent_id ?? NONE))"
            :action="update"
            @open="newName = department.name; newParent = department.parent_id ?? NONE"
          >
            <label class="flex flex-col gap-1 text-sm">部门名称<SInput v-model="newName" :maxlength="100" /></label>
            <label class="flex flex-col gap-1 text-sm">上级部门<SSelect v-model="newParent" :items="parentItems" /></label>
          </ActionDialog>
          <ActionDialog
            v-if="can('budget:request')"
            label="申请调整预算"
            description="部门令牌共用本周期预算，超过上限会暂停调用，新周期恢复。取消预算会解除该部门的成本上限。提交后须审批。"
            :ready="cancelBudget || budgetMicros != null"
            :action="requestBudget"
            @open="budget = toYuanInput(department.budget_micros); period = (department.budget_period as '1d' | '1w' | '1mo' | null) ?? '1mo'; cancelBudget = false"
          >
            <label class="flex items-center gap-2 text-sm"><SSwitch v-model="cancelBudget" />取消预算（不限额）</label>
            <template v-if="!cancelBudget">
              <label class="flex flex-col gap-1 text-sm">预算（元）<SInput v-model="budget" /></label>
              <label class="flex flex-col gap-1 text-sm">
                周期
                <SSelect v-model="period" :items="Object.entries(PERIODS).map(([value, label]) => ({ value, label }))" />
              </label>
            </template>
          </ActionDialog>
          <ActionDialog
            v-if="can('content_retention:request')"
            :label="department.retain_content ? '申请关闭内容留存' : '申请开启内容留存'"
            description="开启后该部门的调用内容加密留存，可在审批后调阅；关闭后到期销毁。需审批。"
            :action="requestRetention"
          />
          <ActionDialog v-if="department.retain_content && can('content_retention:request')" label="申请采样率"
            description="仅对新调用的请求与响应正文抽样。计量、审计及已保全内容保持原样。经合规审批后生效。"
            :ready="Number.isInteger(capturePercent) && capturePercent >= 1 && capturePercent <= 100 && capturePercent !== department.content_sample_percent"
            @open="capturePercent = department.content_sample_percent ?? 100" :action="changeCapture">
            <label>正文采样百分比 <input type="number" min="1" max="100" v-model.number="capturePercent"/></label>
          </ActionDialog>
          <ActionDialog
            v-if="can('department:set_experiment_access')"
            :label="department.experiment_access ? '关闭实验渠道' : '开通实验渠道'"
            field="备注"
            description="实验渠道（内部实验等级）只对开通的部门可用。"
            :action="setExperiment"
          />
        </div>
      </div>
    </SCard>

    <section v-if="workspace.notices.length" class="rounded-lg border p-4" aria-label="团队预算通知">
      <h2 class="font-semibold">团队预算通知</h2>
      <p class="text-sm text-muted-foreground">按结算额提醒，选路记录以实际请求为准。审计员可按记录编号核查。</p>
      <ol class="mt-2 max-h-56 overflow-auto divide-y text-sm">
        <li v-for="n in workspace.notices" :key="n.id" class="py-2">
          <time>{{formatTime(n.at)}}</time> ·
          <strong v-if="n.kind==='threshold'">已达 {{n.percent}}% · {{formatMicros(n.spent!)}} / {{formatMicros(n.limit!)}}</strong>
          <span v-else>{{n.kind==='restored'?'恢复常规选路':'预算降档'}} · 剩余 {{n.percent}}% · {{n.model}} → {{n.channel}} · 规则 {{n.priority}} · 请求 {{n.request}}</span>
          <span class="text-muted-foreground"> · 审计 #{{n.id}}</span>
        </li>
      </ol>
    </section>
    <STabs
      v-model="tab"
      :items="[
        ...(can('employee:manage') ? [{ value: 'employees', label: `员工（${employees.data.value?.length ?? 0}）` }] : []),
        { value: 'projects', label: '项目' },
        ...(can('employee:manage','role_binding:manage') ? [{ value: 'admins', label: '部门管理员' }] : []),
        { value: 'tokens', label: '令牌' }
      ]"
    />

    <template v-if="tab === 'employees'">
      <div v-if="can('employee:manage')" class="flex justify-end">
        <ActionDialog
          label="添加员工"
          :field="null"
          confirm-text="添加"
          description="员工先用工作账号登录本站，再提供账号 ID。姓名用于检索和报表，账号 ID 决定身份绑定。添加后该员工获得本部门成员权限。"
          :ready="subject.trim() !== '' && displayName.trim() !== ''"
          :action="addEmployee"
          @open="subject = ''; displayName = ''"
        >
          <SButton type="button" variant="outline" size="sm" @click="subject=me.data.value?.subject??''">填入本人账号 ID</SButton>
          <label class="flex flex-col gap-1 text-sm">账号 ID<SInput v-model="subject" :maxlength="255" /></label>
          <label class="flex flex-col gap-1 text-sm">姓名<SInput v-model="displayName" :maxlength="100" /></label>
        </ActionDialog>
      </div>
      <SAlert v-if="employees.isError.value" color="destructive" :description="errorText(employees.error.value)" />
      <STable
        :columns="[
          { accessorKey: 'display_name', header: '姓名' },
          { accessorKey: 'idp_subject', header: '账号 ID' },
          { accessorKey: 'status', header: '状态' }
        ]"
        :data="employees.data.value ?? []"
        :row-key="(r: Schemas['EmployeeOut']) => r.id"
        :multiple="false"
      >
        <template #idp_subject="{ value }"><code class="text-xs">{{ value }}</code></template>
        <template #status="{ value }">{{ statusLabel(String(value)) }}</template>
      </STable>
      <p class="text-xs text-muted-foreground">调岗、停用请到「员工」页。</p>
    </template>

    <template v-else-if="tab === 'projects'">
      <div v-if="can('project:manage')" class="flex justify-end gap-2">
        <ActionDialog v-if="projectItems.length" label="登记应用" description="将应用归入一个项目。在令牌页选择该项目即可绑定应用，轮换时保留归属。" :field="null" confirm-text="登记" :ready="!!appName.trim() && !!appProject" :action="addApplication" @open="appName = ''; appProject = projectItems[0]!.value">
          <label>所属项目<SSelect v-model="appProject" :items="projectItems" /></label>
          <label>应用名称<SInput v-model="appName" :maxlength="100" /></label>
        </ActionDialog>
        <ActionDialog label="新建项目" description="项目用于区分应用的用量归属。项目令牌仍使用所在部门的预算。" :field="null" confirm-text="创建" :ready="projectNameInput.trim() !== ''" :action="addProject" @open="projectNameInput = ''">
          <label class="flex flex-col gap-1 text-sm">项目名称<SInput v-model="projectNameInput" :maxlength="100" /></label>
        </ActionDialog>
      </div>
      <STable :columns="[{ accessorKey: 'name', header: '项目' }, { accessorKey: 'applications', header: '所属应用' }, { accessorKey: 'id', header: 'ID' }]" :data="projects.data.value ?? []" :row-key="(r: Schemas['ProjectOut']) => r.id" :multiple="false">
        <template #applications="{ row }">{{ workspace.applications.filter(a => a.project_id === row.id).map(a => a.name).join('、') || '未登记' }}</template>
        <template #id="{ value }"><code class="text-xs">{{ value }}</code></template>
      </STable>
    </template>

    <template v-else-if="tab === 'admins'">
      <div v-if="can('role_binding:manage')" class="flex justify-end">
        <ActionDialog label="设为部门管理员" description="授予所选员工管理本部门员工、项目和令牌的权限，并允许提出预算和内容留存申请。" :field="null" confirm-text="添加" :ready="adminEmployee !== ''" :action="addAdmin" @open="adminEmployee = ''">
          <SSelect v-model="adminEmployee" :items="activeEmployees.map(e => ({ label: e.display_name, value: e.id }))" placeholder="选择员工" aria-label="员工" />
        </ActionDialog>
      </div>
      <SAlert v-if="bindingError" color="destructive" :description="bindingError" />
      <STable
        :columns="[{ accessorKey: 'employee_id', header: '员工' }, { accessorKey: 'role', header: '角色' }, { accessorKey: 'id', header: '' }]"
        :data="bindings.data.value ?? []"
        :row-key="(r: Schemas['RoleBindingOut']) => r.id"
        :multiple="false"
      >
        <template #employee_id="{ value }">{{ employeeName.get(String(value)) ?? value }}</template>
        <template #role>部门管理员</template>
        <template #id="{ row }">
          <SPopconfirm
            v-if="can('role_binding:manage') && row.employee_id !== me.data.value?.employee?.id"
            title="撤销该员工的部门管理员身份？"
            confirm-text="撤销"
            type="warning"
            @confirm="removeAdmin(row)"
          >
            <template #trigger><SButton size="sm" variant="ghost" color="destructive">撤销</SButton></template>
          </SPopconfirm>
        </template>
      </STable>
    </template>

    <template v-else-if="tab === 'tokens'">
      <div v-if="can('token:manage', 'token:issue_own')" class="flex justify-end gap-2">
        <IssuePolicy v-if="can('staff_role:manage')" :key="id" :id="id" />
        <ActionDialog
          label="签发令牌"
          description="费用计入当前部门。令牌绑定持有人，停用员工时一并吊销。指定项目便于核算应用成本。凭据只显示一次。"
          :field="null"
          confirm-text="签发"
          :ready="!!alias.trim() && (!short || (!!tokenModels.trim() && Number.isInteger(minutes) && minutes >= 1 && minutes <= 60))"
          :action="issueToken"
          @open="resetToken"
        >
          <label class="flex flex-col gap-1 text-sm">名称<SInput v-model="alias" :maxlength="100" /></label>
          <label v-if="can('token:manage')" class="flex flex-col gap-1 text-sm">
            持有人
            <SSelect v-model="tokenEmployee" :items="[{ label: '我自己', value: NONE }, ...activeEmployees.map(e => ({ label: e.display_name, value: e.id }))]" />
          </label>
          <label class="flex flex-col gap-1 text-sm">
            项目（选填）
            <SSelect v-model="tokenProject" :items="[{ label: '不归属项目', value: NONE }, ...(projects.data.value ?? []).map(p => ({ label: p.name, value: p.id }))]" />
          </label>
          <label v-if="appItems.length" class="flex flex-col gap-1 text-sm">
            所属应用
            <SSelect v-model="tokenApp" :items="[{ label: '不指定应用', value: NONE }, ...appItems]" />
          </label>
          <p class="text-xs text-muted-foreground">名称用于检索和审计，请勿填写密钥。只填写应用需要的模型及实际出口地址。有效期自签发时起算，到期后网关拒绝调用。</p>
          <ModelScope label="限定模型" hint="留空继承部门授权，可填写已授权的内部别名。" v-model="tokenModels" />
          <label class="flex flex-col gap-1 text-sm">IP 白名单（IP 或网段，逗号分隔，留空不限）<SInput v-model="tokenCidrs" /></label>
          <div class="grid grid-cols-2 gap-2 text-sm">
            <label>环境<SSelect v-model="environment" :items="[{ label: '测试', value: 'test' }, { label: '生产', value: 'prod' }]" class="w-full" /></label>
            <label>应用分组（选填）<SInput v-model="groupName" :maxlength="40" /></label>
          </div>
          <p class="text-xs text-muted-foreground">环境和分组标识应用，共用所属部门预算。分组可用英文字母、数字、点、下划线和短横线。勾选临时凭证后必须限定具体模型。</p>
          <SCheckbox v-model="short" label="临时凭证" />
          <label v-if="short" class="flex flex-col gap-1 text-sm">有效分钟数（1 至 60）
            <input v-model.number="minutes" type="number" min="1" max="60" class="rounded border bg-card p-2" />
          </label>
          <label v-else class="flex flex-col gap-1 text-sm">有效期<SSelect v-model="tokenExpiry" :items="EXPIRY_OPTIONS" /></label>
        </ActionDialog>
      </div>
      <SAlert v-if="tokenError" color="destructive" :description="tokenError" />
      <STable
        :columns="[
          { accessorKey: 'alias', header: '令牌' },
          { accessorKey: 'employee_id', header: '持有人' },
          { accessorKey: 'project_id', header: '项目' },
          { accessorKey: 'status', header: '状态' },
          { accessorKey: 'allowed_cidrs', header: 'IP 白名单' },
          { accessorKey: 'created_at', header: '签发时间' },
          { accessorKey: 'expires_at', header: '有效期至' },
          { accessorKey: 'id', header: '' }
        ]"
        :data="tokens.data.value ?? []"
        :row-key="(r: Schemas['TokenOut']) => r.id"
        :multiple="false"
      >
        <template #alias="{ row }">
          {{ row.alias }}
          <p class="text-xs text-muted-foreground">{{ row.environment === 'test' ? '测试' : row.environment === 'prod' ? '生产' : '未分类' }} {{ row.group_name }} {{ row.temporary ? '· 临时' : '' }}</p>
        </template>
        <template #employee_id="{ value }">{{ value ? employeeName.get(String(value)) ?? value : '项目服务账号' }}</template>
        <template #project_id="{ value, row }">{{ value ? projectName.get(String(value)) ?? value : '—' }}
          <p v-if="row.application_id" class="text-xs text-muted-foreground">{{ workspace.applications.find(a => a.id === row.application_id)?.name }}</p>
        </template>
        <template #status="{ value }">{{ statusLabel(String(value)) }}</template>
        <template #allowed_cidrs="{ row }">{{ formatCidrs(row.allowed_cidrs) }}</template>
        <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
        <template #expires_at="{ row }">{{ formatExpiry(row.expires_at) }}</template>
        <template #id="{ row }">
          <KeyImpact :token="row" @done="refresh('dept-tokens')" />
          <TokenCidrsAction
            v-if="row.status === 'active' && (can('token:manage') || (can('token:issue_own') && ownToken(row)))"
            :token-id="row.id"
            :alias="row.alias"
            :cidrs="row.allowed_cidrs"
            @done="refresh('dept-tokens')"
          />
          <SPopconfirm
            v-if="['active', 'expired'].includes(row.status) && (can('token:manage') || (can('token:revoke_own') && ownToken(row)))"
            title="吊销后该令牌立即失效，不可恢复。"
            confirm-text="吊销"
            type="warning"
            @confirm="revoke(row)"
          >
            <template #trigger><SButton size="sm" variant="ghost" color="destructive">吊销</SButton></template>
          </SPopconfirm>
        </template>
      </STable>
    </template>

    <SDialog
      :open="issuedKey !== null"
      title="令牌已签发"
      description="这是唯一一次显示完整令牌。关闭后无法再次查看。"
      @update:open="(v: boolean) => { if (!v) issuedKey = null }"
    >
      <code class="block break-all rounded bg-muted p-3 text-sm">{{ issuedKey }}</code>
    </SDialog>
  </div>
</template>
