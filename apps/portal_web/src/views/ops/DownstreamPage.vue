<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Icon } from '@iconify/vue'
import { useQuery } from '@tanstack/vue-query'

import { api, errorText, send, unwrap, type Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'
import DownstreamBudget from './DownstreamBudget.vue'
import DownstreamConnection from './DownstreamConnection.vue'
import DownstreamEditor from './DownstreamEditor.vue'
import DownstreamTemplates from './DownstreamTemplates.vue'
import DownstreamUsage from './DownstreamUsage.vue'
import './downstream.css'

type Kind = Schemas['CustomerChange']['kind']
type Tab = Kind | 'templates' | 'increases' | 'connection'
type Customer = Schemas['CustomerNode']
const names = {
  organization: '组织',
  team: '团队',
  member: '成员',
  templates: '预算模板',
  increases: '提额审核',
  legacy: '旧版终端用户',
  connection: '应用接入'
}
const { can } = useStaff()
const readable = computed(() => can('integration:read'))
const writable = computed(() => can('integration:manage'))
const tab = ref<Tab>('organization')
const kind = computed(() =>
  ['templates', 'increases', 'connection'].includes(tab.value) ? null : (tab.value as Kind)
)
const org = ref('')
const team = ref('')
const search = ref('')
const page = ref(1)
const connection = ref<InstanceType<typeof DownstreamConnection>>()
const message = ref('')
const directory = useQuery({
  queryKey: ['downstream-directory'],
  queryFn: () => unwrap(api.GET('/api/v1/downstream')),
  enabled: readable,
  retry: false
})
const catalog = directory.data
const limits = computed(() => catalog.value?.limits)
const legacy = useQuery({
  queryKey: ['downstream-legacy', page, search],
  queryFn: () =>
    unwrap(
      api.GET('/api/v1/downstream/legacy', { params: { query: { page: page.value, search: search.value } } })
    ),
  enabled: () => readable.value && tab.value === 'legacy',
  retry: false
})
const queue = useQuery({
  queryKey: ['downstream-increases', page],
  queryFn: () => unwrap(api.GET('/api/v1/downstream/increases', { params: { query: { page: page.value } } })),
  enabled: () => readable.value && tab.value === 'increases',
  retry: false
})
const error = computed(() =>
  tab.value === 'legacy' ? legacy.error.value : tab.value === 'increases' ? queue.error.value : null
)
const nextPage = computed(() =>
  tab.value === 'legacy' ? legacy.data.value?.length === 50 : (queue.data.value?.total ?? 0) > 50 * page.value
)
const teams = computed(
  () => catalog.value?.teams.filter((t) => !org.value || t.parent_org_id === org.value) ?? []
)
const rows = computed(() => {
  if (kind.value === 'legacy') return legacy.data.value ?? []
  const values =
    kind.value === 'organization'
      ? catalog.value?.organizations
      : kind.value === 'team'
        ? teams.value
        : catalog.value?.members.filter(
            (m) =>
              (!org.value || org.value === m.parent_org_id) &&
              (!team.value || m.parent_team_ids.includes(team.value))
          )
  const q = search.value.trim().toLowerCase()
  return (values ?? []).filter((v) => [v.id, v.alias].some((field) => field?.toLowerCase().includes(q)))
})
watch(
  tab,
  () => {
    search.value = ''
    page.value = 1
    message.value = ''
    org.value = ''
    team.value = ''
  },
  { flush: 'sync' }
)
watch(search, () => {
  page.value = 1
})
function drill(id: string) {
  const target = tab.value
  tab.value = target === 'organization' ? 'team' : 'member'
  if (target === 'organization') org.value = id
  else {
    team.value = id
    org.value = catalog.value?.teams.find((t) => t.id === id)?.parent_org_id ?? ''
  }
}
async function refresh() {
  await Promise.all([
    directory.refetch(),
    tab.value === 'legacy' && legacy.refetch(),
    tab.value === 'increases' && queue.refetch(),
    connection.value?.refresh()
  ])
}
async function saved() {
  message.value = '变更已提交，操作记录可在审计日志查看。'
  await refresh()
}
const override = ref<Schemas['CustomerBudget']>({})
const expiry = ref('')
const requested = ref(0)
const amount = (n?: number | null) =>
  n == null ? '不限' : n.toLocaleString('zh-CN', { maximumFractionDigits: 6 })
const budget = (item: Customer) => item.effective_budget ?? item.budget
const nTeams = (id: string) => catalog.value?.teams.filter((t) => t.parent_org_id === id).length ?? 0
const nMembers = (id: string) =>
  catalog.value?.members.filter((t) => t.parent_team_ids.includes(id)).length ?? 0
const parentName = (id?: string | null) => catalog.value?.organizations.find((o) => o.id === id)?.alias || id
const teamName = (id: string) => catalog.value?.teams.find((t) => t.id === id)?.alias || id
function prepare(row: Customer) {
  override.value = { ...row.budget_override }
  expiry.value = ''
  requested.value = budget(row)?.max_budget ?? 0
}
async function mutation(row: Customer, note: string, operation: 'delete' | 'override' | 'clear') {
  const body: Schemas['CustomerChange'] = {
    id: row.id,
    kind: kind.value!,
    note,
    action: operation === 'delete' ? 'delete' : 'update'
  }
  if (operation !== 'delete') {
    body.budget_override = operation === 'clear' ? null : override.value
    body.budget_override_expires_at = operation === 'clear' ? null : new Date(expiry.value).toISOString()
  }
  await send(api.POST('/api/v1/downstream/entities', { body }))
  await saved()
}
async function increase(id: string, action: Schemas['IncreaseChange']['action'], note: string) {
  const body: Schemas['IncreaseChange'] = { id, action, note }
  if (action === 'request') {
    body.requested_max_budget = requested.value
    body.expires_at = new Date(expiry.value).toISOString()
  }
  await send(api.POST('/api/v1/downstream/increases', { body }))
  await saved()
}
</script>

<template>
  <section v-if="readable" class="ds-page">
    <header class="ds-toolbar">
      <div>
        <h1>下游客户</h1>
        <p>这里管理引擎原生客户实验。正式客户的团队、成员、预算和报表由「客户管理」维护。</p>
      </div>
      <SButton variant="outline" :loading="directory.isFetching.value" @click="refresh"
        ><Icon icon="lucide:refresh-cw" />刷新</SButton
      >
    </header>
    <SAlert
      v-if="directory.error.value"
      color="destructive"
      :description="errorText(directory.error.value)"
    />
    <SSpinner v-else-if="directory.isPending.value" />
    <template v-if="catalog && limits">
      <div class="ds-stats">
        <div>
          <Icon icon="lucide:building-2" /><span>客户组织</span
          ><strong>{{ limits.organization_count }}</strong
          ><small v-if="limits.limits_apply">上限 {{ limits.organization_limit }}</small>
        </div>
        <div>
          <Icon icon="lucide:network" /><span>团队</span><strong>{{ catalog.teams.length }}</strong
          ><small v-if="limits.limits_apply">每组织 {{ limits.teams_per_organization_limit }} 个</small>
        </div>
        <div>
          <Icon icon="lucide:users" /><span>成员</span><strong>{{ catalog.members.length }}</strong
          ><small v-if="limits.limits_apply">每团队 {{ limits.members_per_team_limit }} 人</small>
        </div>
      </div>
      <SAlert
        v-if="limits.limits_apply && limits.any_limit_reached"
        color="warning"
        description="部分层级容量已满，默认团队也计入上限。请核对接入设置，避免未登记请求漏记用量。"
      />
      <div class="ds-panel">
        <div class="ds-tabs" role="group" aria-label="下游客户视图">
          <button v-for="(label, id) in names" :key="id" :aria-pressed="tab === id" @click="tab = id">
            {{ label }}
          </button>
        </div>
        <p role="status" v-if="message" class="ds-tip ds-ok">{{ message }}</p>
        <SAlert v-if="error" color="destructive" :description="errorText(error)" />
        <DownstreamTemplates
          v-if="tab === 'templates'"
          :directory="catalog"
          :writable="writable"
          @saved="saved"
        />
        <DownstreamConnection v-else-if="tab === 'connection'" ref="connection" :writable="writable" />
        <template v-else-if="tab === 'increases'">
          <div class="ds-scroll">
            <table>
              <thead>
                <tr>
                  <th>成员 ID</th>
                  <th>申请预算（元）</th>
                  <th>有效期至</th>
                  <th>申请原因</th>
                  <th>状态</th>
                  <th>处理</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="request in queue.data.value?.requests" :key="request.request_id">
                  <td>{{ request.customer_member_id }}</td>
                  <td>{{ amount(request.requested_max_budget) }}</td>
                  <td>{{ formatTime(request.expires_at) }}</td>
                  <td>{{ request.reason }}</td>
                  <td>
                    {{ { pending_review: '待审核', approved: '已通过', rejected: '已驳回' }[request.status] }}
                  </td>
                  <td>
                    <template v-if="writable && request.status === 'pending_review'">
                      <ActionDialog
                        label="通过"
                        title="通过提额"
                        :description="
                          request.customer_member_id +
                          ' 将获得临时预算 ' +
                          request.requested_max_budget +
                          ' 元。'
                        "
                        :action="(note) => increase(request.request_id, 'approve', note)"
                      />
                      <ActionDialog
                        label="驳回"
                        title="驳回提额"
                        color="destructive"
                        variant="ghost"
                        :description="request.customer_member_id + ' 将继续执行原预算。'"
                        :action="(note) => increase(request.request_id, 'reject', note)"
                      />
                    </template>
                    <span v-else>{{ request.review_notes || '—' }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-if="!queue.isPending.value && !queue.data.value?.requests.length && !error" class="ds-empty">
            暂无提额申请。可从允许提额的成员发起申请。
          </p>
        </template>
        <template v-else-if="kind">
          <p v-if="kind === 'legacy'" class="ds-tip ds-warn">
            旧版 user 字段和 /customer/*
            继续可用。两套记录独立，期中切换可能重置预算。请核对已用金额并优先在新周期迁移。
          </p>
          <div class="ds-toolbar">
            <div class="ds-filters">
              <input type="search" v-model="search" aria-label="搜索下游客户" placeholder="搜索 ID 或别名" />
              <select
                v-if="kind === 'team' || kind === 'member'"
                aria-label="筛选组织"
                v-model="org"
                @change="team = ''"
              >
                <option value="">所有组织</option>
                <option v-for="o in catalog.organizations" :key="o.id" :value="o.id">
                  {{ o.alias || o.id }}
                </option>
              </select>
              <select v-if="kind === 'member'" aria-label="筛选团队" v-model="team">
                <option value="">所有团队</option>
                <option v-for="t in teams" :key="t.id" :value="t.id">{{ t.alias || t.id }}</option>
              </select>
            </div>
            <DownstreamEditor
              v-if="writable"
              :key="kind"
              :org="org"
              :team="team"
              :directory="catalog"
              :kind="kind"
              @saved="saved"
            />
          </div>
          <div class="ds-scroll">
            <table>
              <thead>
                <tr>
                  <th>{{ names[kind] }}名称 / ID</th>
                  <th>{{ kind === 'legacy' ? '调用状态' : '组织关系' }}</th>
                  <th>已用 / 硬预算（元）</th>
                  <th>预警 / 周期</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in rows" :key="kind + row.id">
                  <td>
                    <strong>{{ row.alias || row.id }}</strong
                    ><code>{{ row.id }}</code>
                  </td>
                  <td>
                    <button v-if="kind === 'organization'" class="ds-link" @click="drill(row.id)">
                      查看团队 · {{ nTeams(row.id) }}
                    </button>
                    <template v-else-if="kind === 'team'"
                      >{{ parentName(row.parent_org_id) }}<br /><button
                        class="ds-link"
                        @click="drill(row.id)"
                      >
                        查看成员 · {{ nMembers(row.id) }}
                      </button></template
                    >
                    <template v-else-if="kind === 'member'"
                      >{{ parentName(row.parent_org_id)
                      }}<small>{{ row.parent_team_ids.map(teamName).join('、') }}</small></template
                    >
                    <span v-else :class="row.blocked ? 'ds-warn' : 'ds-ok'">{{
                      row.blocked ? '已阻止' : '正常'
                    }}</span>
                  </td>
                  <td>
                    <strong :class="{ 'ds-warn': row.spend >= (budget(row)?.max_budget ?? Infinity) }">{{
                      amount(row.spend)
                    }}</strong>
                    / {{ amount(budget(row)?.max_budget) }}
                    <small v-if="row.budget_override"
                      >覆盖至 {{ formatTime(row.budget_override_expires_at) }}</small
                    >
                    <progress
                      v-if="budget(row)?.max_budget"
                      :value="row.spend"
                      :max="budget(row)?.max_budget!"
                    />
                  </td>
                  <td>
                    {{ budget(row)?.soft_budget ?? '—' }} / {{ budget(row)?.budget_duration || '累计' }}
                  </td>
                  <td>
                    <div class="ds-actions">
                      <DownstreamUsage :kind="kind" :row="row" />
                      <template v-if="writable">
                        <DownstreamEditor
                          :current="row"
                          :org="org"
                          :team="team"
                          :directory="catalog"
                          :kind="kind"
                          @saved="saved"
                        />
                        <template v-if="kind === 'team' || kind === 'member'">
                          <ActionDialog
                            label="覆盖预算"
                            variant="ghost"
                            :description="row.id + ' · 只覆盖填写的字段，到期后自动恢复。'"
                            :ready="!!expiry && Object.values(override).some((v) => v != null)"
                            @open="prepare(row)"
                            :action="(note) => mutation(row, note, 'override')"
                          >
                            <div class="ds-form">
                              <DownstreamBudget v-model="override" /><label
                                >覆盖截止时间<input type="datetime-local" v-model="expiry" required
                              /></label>
                            </div>
                          </ActionDialog>
                          <ActionDialog
                            v-if="row.budget_override"
                            label="撤销覆盖"
                            variant="ghost"
                            :description="row.id + ' 将恢复原预算。'"
                            :action="(note) => mutation(row, note, 'clear')"
                          />
                          <ActionDialog
                            v-if="kind === 'member' && budget(row)?.cap_policy === 'pause_allow_increase'"
                            label="申请提额"
                            variant="ghost"
                            :description="row.id"
                            :ready="!!expiry && requested > (budget(row)?.max_budget ?? 0)"
                            @open="prepare(row)"
                            :action="(note) => increase(row.id, 'request', note)"
                          >
                            <div class="ds-form">
                              <label
                                >提额后预算（元）<input
                                  type="number"
                                  step="any"
                                  min="0"
                                  v-model="requested"
                                  required
                              /></label>
                              <label
                                >提额截止时间<input type="datetime-local" v-model="expiry" required
                              /></label>
                            </div>
                          </ActionDialog>
                        </template>
                        <ActionDialog
                          label="删除"
                          :title="'删除' + names[kind]"
                          variant="ghost"
                          color="destructive"
                          :description="
                            '删除「' +
                            row.id +
                            '」会移除对应管控。请先移除下级记录，并停止应用传入该标识，避免重新开户。'
                          "
                          :action="(note) => mutation(row, note, 'delete')"
                        />
                      </template>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-if="!rows.length && !error" class="ds-empty">
            {{
              search || org || team
                ? '没有匹配的记录，请调整筛选条件。'
                : '暂无' +
                  names[kind] +
                  '。' +
                  (kind === 'legacy'
                    ? '仅展示旧版终端用户。'
                    : '请在应用接入中绑定令牌，或由管理员手动创建。')
            }}
          </p>
        </template>
        <div class="ds-pager" v-if="['legacy', 'increases'].includes(tab) && (page > 1 || nextPage)">
          <SButton size="sm" variant="outline" :disabled="page === 1" @click="page--">上一页</SButton>第
          {{ page }} 页
          <SButton size="sm" variant="outline" :disabled="!nextPage" @click="page++">下一页</SButton>
        </div>
      </div>
    </template>
  </section>
</template>
