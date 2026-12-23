<script setup lang="ts">
import { computed, ref } from 'vue'
import { api, send, type Schemas } from '../../api/client'
import ActionDialog from '../../staff/ActionDialog.vue'
import DownstreamBudget from './DownstreamBudget.vue'

type Change = Schemas['CustomerChange']
const props = defineProps<{
  directory: Schemas['CustomerDirectory']
  kind: Change['kind']
  current?: Schemas['CustomerNode']
  org: string
  team: string
}>()
const emit = defineEmits<{ saved: [] }>()
const id = ref('')
const alias = ref('')
const orgId = ref('')
const teamIds = ref<string[]>([])
const blocked = ref(false)
const budget = ref<Schemas['CustomerBudget']>({})
const budgetId = ref('')
const names = { organization: '组织', team: '团队', member: '成员', legacy: '终端用户' }
const teams = computed(() => props.directory.teams.filter((t) => t.parent_org_id === orgId.value))
const templates = computed(() =>
  props.kind === 'organization'
    ? props.directory.templates
    : props.kind !== 'member'
      ? null
      : props.directory.organizations.find((o) => o.id === orgId.value)?.templates
)
const orgRequired = computed(() => ['team', 'member'].includes(props.kind))

function changeOrg() {
  teamIds.value = []
  budgetId.value = templates.value?.default_budget_template_id ? 'inherit' : 'custom'
}
function init() {
  const row = props.current
  id.value = row?.id ?? ''
  alias.value = row?.alias ?? ''
  blocked.value = row?.blocked ?? false
  orgId.value = row?.parent_org_id ?? (props.org || props.directory.organizations[0]?.id || '')
  teamIds.value = row ? [...row.parent_team_ids] : props.team ? [props.team] : []
  budget.value = { ...row?.budget }
  const shared = templates.value?.default_budgets.find((b) => b.budget_id === row?.budget_id)
  budgetId.value =
    shared?.budget_id ?? (!row && templates.value?.default_budget_template_id ? 'inherit' : 'custom')
}
async function save(note: string) {
  const body: Change = {
    id: id.value.trim(),
    alias: alias.value.trim() || null,
    kind: props.kind,
    note,
    action: props.current ? 'update' : 'create'
  }
  if (orgRequired.value && !props.current) body.parent_org_id = orgId.value
  if (props.kind === 'member') body.parent_team_ids = teamIds.value
  if (props.kind === 'legacy') {
    body.blocked = blocked.value
    if (props.current?.budget?.max_budget != null && budget.value.max_budget == null)
      throw new Error('旧版用户不支持直接取消预算，请填写新的上限。')
    if (budget.value.max_budget != null && budget.value.max_budget !== props.current?.budget?.max_budget)
      body.budget = { max_budget: budget.value.max_budget }
  } else if (budgetId.value === 'custom') {
    if (!props.current || props.current.budget || Object.keys(budget.value).length) body.budget = budget.value
  } else if (budgetId.value !== 'inherit') body.budget_id = budgetId.value
  await send(api.POST('/api/v1/downstream/entities', { body }))
  emit('saved')
}
</script>

<template>
  <ActionDialog
    :label="current ? '编辑' : '新建' + names[kind]"
    :title="(current ? '编辑' : '新建') + names[kind]"
    :description="current?.id"
    :variant="current ? 'ghost' : 'solid'"
    :action="save"
    @open="init"
    :ready="Boolean(id.trim() && (!orgRequired || orgId) && (kind !== 'member' || teamIds.length))"
  >
    <div class="ds-form">
      <div class="ds-fields">
        <label v-if="!current"
          >{{ names[kind] }} ID<input
            v-model="id"
            required
            maxlength="256"
            placeholder="全局唯一，如 acme-01"
        /></label>
        <label :class="{ 'ds-span': current }"
          >{{ names[kind] }}别名<input
            v-model="alias"
            :required="kind === 'organization'"
            :placeholder="kind === 'organization' ? '请求头中的英文标识' : '便于识别的名称'"
        /></label>
        <label v-if="orgRequired" class="ds-span"
          >所属组织
          <select
            v-model="orgId"
            :disabled="!!current"
            required
            @change="changeOrg"
          >
            <option v-for="o in directory.organizations" :key="o.id" :value="o.id">
              {{ o.alias || o.id }} · {{ o.id }}
            </option>
          </select>
        </label>
        <fieldset v-if="kind === 'member'" class="ds-span">
          <legend>所属团队 · 首选为默认团队</legend>
          <label v-for="t in teams" :key="t.id" class="ds-check"
            ><input v-model="teamIds" type="checkbox" :value="t.id" />{{ t.alias || t.id }}
            <small v-if="teamIds[0] === t.id">默认</small></label
          >
          <small v-if="!teams.length">请先为该组织创建团队。</small>
        </fieldset>
        <label v-if="kind === 'legacy'" class="ds-check"
          ><input type="checkbox" v-model="blocked" />阻止调用</label
        >
      </div>
      <label v-if="kind === 'member' || kind === 'organization'"
        >预算来源
        <select v-model="budgetId">
          <option v-if="!current && templates?.default_budget_template_id" value="inherit">
            继承默认模板
          </option>
          <option value="custom">独立预算</option>
          <option v-for="t in templates?.default_budgets" :key="t.budget_id!" :value="t.budget_id">
            {{ t.name }} · {{ t.max_budget ?? '不限' }}
          </option>
        </select>
      </label>
      <DownstreamBudget
        v-if="budgetId === 'custom' || kind === 'team' || kind === 'legacy'"
        v-model="budget"
        :legacy="kind === 'legacy'"
      />
      <small v-if="kind === 'organization'">更改别名后请同步应用请求头，旧别名可能再次自动开户。</small>
      <small v-if="kind === 'legacy' && current">修改旧版共用预算会影响所有引用该预算的用户。</small>
      <small v-if="kind === 'member'">模板调整会影响所有引用者。切换独立预算后，此成员单独维护。</small>
    </div>
  </ActionDialog>
</template>
