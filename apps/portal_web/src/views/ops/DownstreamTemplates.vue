<script setup lang="ts">
import { computed, ref } from 'vue'
import { api, send, type Schemas } from '../../api/client'
import ActionDialog from '../../staff/ActionDialog.vue'
import DownstreamBudget from './DownstreamBudget.vue'

type Template = Schemas['CustomerTemplate']
type Budget = Schemas['CustomerBudget']
const props = defineProps<{ directory: Schemas['CustomerDirectory']; writable: boolean }>()
const emit = defineEmits<{ saved: [] }>()
const orgId = ref('')
const groups = computed(() =>
  orgId.value
    ? props.directory.organizations.find((o) => o.id === orgId.value)?.templates
    : props.directory.templates
)
const name = ref('')
const budget = ref<Budget>({})
const isDefault = ref(false)
const snapshot = ref<Schemas['CustomerTemplates']>()
function init(row?: Template) {
  snapshot.value = groups.value ?? undefined
  name.value = row?.name ?? ''
  const { budget_id, name: _name, ...fields } = row ?? { name: '' }
  budget.value = fields
  isDefault.value = !!budget_id && budget_id === snapshot.value?.default_budget_template_id
}
async function save(note: string, current?: Template, remove = false) {
  const previous = snapshot.value!
  const templates = previous.default_budgets.filter((t) => t.budget_id !== current?.budget_id)
  const retained = templates.find((t) => t.budget_id === previous.default_budget_template_id)
  const label = name.value.trim()
  if (!remove) templates.push({ ...budget.value, budget_id: current?.budget_id, name: label })
  await send(
    api.PUT('/api/v1/downstream/templates', {
      body: {
        default_budgets: templates,
        expected_revision: previous.budget_groups_revision,
        default_budget_template: isDefault.value && !remove ? label : (retained?.name ?? null),
        org_id: orgId.value || null,
        note
      }
    })
  )
  emit('saved')
}
</script>

<template>
  <div class="ds-toolbar">
    <label
      >作用范围<select v-model="orgId">
        <option value="">所有新组织</option>
        <option v-for="org in directory.organizations" :key="org.id" :value="org.id">
          {{ org.alias || org.id }} · 成员
        </option>
      </select></label
    >
    <ActionDialog
      v-if="writable && groups"
      label="新建模板"
      variant="solid"
      :ready="!!name.trim()"
      @open="init()"
      :action="(note) => save(note)"
    >
      <div class="ds-form">
        <label>模板名称<input v-model="name" required /></label>
        <DownstreamBudget v-model="budget" />
        <label class="ds-check"><input type="checkbox" v-model="isDefault" />设为默认模板</label>
      </div>
    </ActionDialog>
  </div>
  <p class="ds-tip">默认模板只分配给新{{ orgId ? '成员' : '组织' }}。修改已引用模板的限额会同步到使用者。</p>
  <div class="ds-scroll">
    <table>
      <thead>
        <tr>
          <th>模板名称</th>
          <th>硬预算 / 周期</th>
          <th>预警金额</th>
          <th>RPM / TPM</th>
          <th>达到上限</th>
          <th v-if="writable">操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="t in groups?.default_budgets" :key="t.budget_id!">
          <td>
            <strong>{{ t.name }}</strong>
            <span v-if="groups?.default_budget_template_id === t.budget_id" class="ds-tag">默认</span>
          </td>
          <td>{{ t.max_budget ?? '不限' }} / {{ t.budget_duration || '累计' }}</td>
          <td>{{ t.soft_budget ?? '—' }}</td>
          <td>{{ t.rpm_limit ?? '不限' }} / {{ t.tpm_limit ?? '不限' }}</td>
          <td>{{ t.cap_policy === 'pause_allow_increase' ? '可申请提额' : '暂停调用' }}</td>
          <td v-if="writable">
            <ActionDialog
              label="编辑"
              title="编辑模板"
              variant="ghost"
              :ready="!!name.trim()"
              @open="init(t)"
              :action="(note) => save(note, t)"
            >
              <div class="ds-form">
                <label>模板名称<input v-model="name" required /></label>
                <DownstreamBudget v-model="budget" />
                <label class="ds-check"><input type="checkbox" v-model="isDefault" />设为默认模板</label>
              </div>
            </ActionDialog>
            <ActionDialog
              label="删除"
              title="删除模板"
              variant="ghost"
              color="destructive"
              :description="'删除「' + t.name + '」。如有引用，请先更换预算来源。'"
              @open="init(t)"
              :action="(note) => save(note, t, true)"
            />
          </td>
        </tr>
      </tbody>
    </table>
  </div>
  <p v-if="!groups?.default_budgets.length" class="ds-empty">
    当前范围没有预算模板。{{ writable ? '新建模板后可在组织或成员中分配。' : '' }}
  </p>
</template>
