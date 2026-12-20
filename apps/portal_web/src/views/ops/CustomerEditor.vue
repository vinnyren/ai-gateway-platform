<script setup lang="ts">
import { ref } from 'vue'
import { api, send, unwrap, type Schemas } from '../../api/client'
import ActionDialog from '../../staff/ActionDialog.vue'

const props = defineProps<{
  kind: '组织' | '成员' | '团队'
  detail?: Schemas['ManagementDetail']
  member?: Schemas['ManagedMember']
  team?: Schemas['ManagedGroup']
}>()
const emit = defineEmits<{ saved: [id: string] }>()
const action = () => (props.member || props.team || (props.kind === '组织' && props.detail) ? '编辑' : '新建')
const name = ref('')
const alias = ref('')
const strict = ref(false)
const localOnly = ref(false)
const subject = ref('')
const owner = ref('')
const ownerAlias = ref('')
const role = ref<Schemas['MemberRole']>('org_member')
const quality=ref(false)
const incidents=ref(false)
const group = ref('')
function prepare() {
  const org = props.kind === '组织' ? props.detail?.org : undefined
  name.value = props.member?.display_name ?? props.team?.name ?? org?.name ?? ''
  alias.value = props.member?.attribution_alias ?? props.team?.code ?? org?.attribution_alias ?? ''
  strict.value = org?.require_attribution ?? false
  localOnly.value = org?.local_traces_only ?? false
  role.value = props.member?.role ?? 'org_member'
  quality.value=props.team?.quality_feed??false
  incidents.value=props.team?.incident_feed??false
  group.value = props.member?.customer_team_id ?? ''
  owner.value = ownerAlias.value = subject.value = ''
}
async function save(note: string) {
  const org_id = props.detail?.org.id ?? ''
  const path = { org_id }
  if (props.kind === '组织') {
    const body = { note, name: name.value, attribution_alias: alias.value, require_attribution: strict.value, local_traces_only: localOnly.value }
    const result = org_id
      ? await unwrap(api.PUT('/api/v1/customer-management/{org_id}', { body, params: { path } }))
      : await unwrap(api.POST('/api/v1/customer-management', { body: {
          ...body, admin_subject: subject.value, admin_name: owner.value, admin_alias: ownerAlias.value
        } }))
    return result.id
  }
  if (props.kind === '团队') {
    await send(api.POST('/api/v1/customer-management/{org_id}/teams', {
      params: { path, query: { team_id: props.team?.id } }, body: { note, name: name.value, code: alias.value, quality_feed:quality.value, incident_feed:incidents.value }
    }))
  } else {
    const body = {
      note, display_name: name.value, attribution_alias: alias.value, role: role.value,
      customer_team_id: group.value || null
    }
    if (props.member) {
      await send(api.PUT('/api/v1/customer-management/{org_id}/members/{member_id}', {
        params: { path: { org_id, member_id: props.member.id } }, body
      }))
    } else {
      await send(api.POST('/api/v1/customer-management/{org_id}/members', {
        params: { path }, body: { ...body, idp_subject: subject.value }
      }))
    }
  }
  return org_id
}
</script>

<template>
  <ActionDialog :label="action() + kind" :action="save" :variant="action() === '新建' ? 'solid' : 'ghost'"
    :description="detail?.org.name ?? '登记后为待开户状态，完成实名与合规审核后方可签发令牌。'"
    @open="prepare" @done="id => emit('saved', String(id))">
    <div class="ds-form">
      <label>{{ kind }}名称<input v-model.trim="name" required maxlength="100" /></label>
      <label>{{ kind === '组织' ? '组织别名' : kind === '团队' ? '团队编号' : '成员标识' }}
        <input v-model.trim="alias" required maxlength="100" placeholder="英文、数字或短横线"/>
      </label>
      <template v-if="kind==='团队'">
        <label class="ds-check"><input type="checkbox" v-model="quality" />质量分析队列</label>
        <label class="ds-check"><input type="checkbox" v-model="incidents" />故障排查队列</label>
        <small>只在站内分发本组新请求的耗时、阶段和结果，故障队列只收失败。全不选即停止额外分发。已分发记录可查最近 30 天，原始审计独立保留。</small>
      </template>
      <small>用于请求头归因。更改后请同步更新调用方。</small>
      <template v-if="kind === '组织'">
        <label class="ds-check"><input v-model="localOnly" type="checkbox"/>仅站内观测</label>
        <small>开启后，组织 Team 策略同步生效的新请求停止向 Langfuse 发送追踪。站内用量、费用和审计保留。</small>
        <label class="ds-check"><input v-model="strict" type="checkbox"/>强制校验归因头</label>
        <small>开启后，缺少组织别名或成员标识的请求将被拦截。关闭时可直接按令牌持有人归因。</small>
        <template v-if="!detail">
          <label>管理员姓名<input v-model.trim="owner" maxlength="100" required/></label>
          <label>管理员标识<input v-model.trim="ownerAlias" maxlength="100" required/></label>
          <label>管理员登录账号 ID<input v-model.trim="subject" maxlength="255" required placeholder="客户身份系统中的 sub"/></label>
        </template>
      </template>
      <template v-else-if="kind === '成员'">
        <label v-if="!member">登录账号 ID<input v-model.trim="subject" maxlength="255" required placeholder="客户身份系统中的 sub"/></label>
        <label>成员角色<select v-model="role"><option value="org_member">成员</option><option value="org_admin">管理员</option></select></label>
        <label>所属团队<select v-model="group"><option value="">不分团队</option>
          <option v-for="t of detail?.teams" :key="t.id" :value="t.id">{{ t.name }}</option>
        </select></label>
      </template>
    </div>
  </ActionDialog>
</template>
