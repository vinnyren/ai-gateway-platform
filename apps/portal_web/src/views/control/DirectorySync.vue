<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { api, errorText, unwrap, type Schemas } from '../../api/client'

defineProps<{ departments: { value: string; label: string }[] }>()
const emit = defineEmits<{ applied: [] }>()
const event = reactive<Schemas['DirectoryChange']>({ source: 'SCIM', externalId: '', displayName: '', active: true, version: 1, department_id: '' })
const external=ref('')
const reading=ref('')
const locked = ref(false)
function resetLookup() {
  impact.value = undefined
  success.value = reading.value = error.value = ''
  if (locked.value) {
    event.externalId = event.displayName = ''
    event.active = true
    event.version = 1
  }
  locked.value = false
  event.directory_id = undefined
}
watch(external, resetLookup)
watch(() => event.source, () => {
  external.value = ''
  resetLookup()
})
async function lookup(){
  if(busy.value || !external.value) return
  busy.value=true
  resetLookup()
  try {
    const item=await unwrap(api.GET('/api/v1/employees/directory/record',{params:{query:{source:event.source,subject:external.value}}}))
    impact.value=undefined
    event.externalId=item.subject
    event.displayName=item.display_name
    event.active=item.active
    event.version=item.version ?? 1
    event.directory_id = external.value
    locked.value = true
    reading.value=(item.simulated?'本地演示样本':'已读取目录')+' · 请核对账号、姓名、部门和变更序号后再预览。'
  }catch(e){ error.value=errorText(e) }
  finally{ busy.value=false }
}
const impact = ref<Schemas['DirectoryImpact']>()
const error = ref('')
const success = ref('')
const busy = ref(false)
watch(event, () => { impact.value = undefined; success.value = error.value = '' })

async function sync() {
  if (busy.value) return
  busy.value = true
  success.value = error.value = ''
  try {
    const expected = impact.value?.stamp
    const data = await unwrap(api.POST('/api/v1/employees/directory/sync', { body: { ...event, expected } }))
    if (expected) {
      impact.value = undefined
      success.value = `已${data.action} · 吊销 ${data.revoked} 个令牌，移除 ${data.removed_roles} 项部门授权`
      emit('applied')
    } else impact.value = data
  } catch (e) {
    impact.value = undefined
    error.value = errorText(e)
  } finally { busy.value = false }
}
</script>

<template>
  <details class="rounded-lg border bg-background p-4">
    <summary class="cursor-pointer text-sm font-medium">目录增量同步</summary>
    <p class="my-3 text-sm text-muted-foreground">用于逐条补录目录事件。账号 ID 填企业登录身份的唯一标识，变更序号须递增。调岗和离职将撤回原部门授权并吊销令牌，离职还会冻结登录。复职须另行审核。</p>
    <form @submit.prevent="sync">
      <fieldset class="grid gap-3 sm:grid-cols-3" :disabled="busy">
        <label>目录来源<select v-model="event.source"><option>SCIM</option><option>LDAP</option></select></label>
        <label>目录用户标识<input v-model.trim="external" maxlength="255" placeholder="用于读取目录资料" /></label>
        <div class="flex items-end"><SButton type="button" variant="outline" :disabled="!external || busy" @click="lookup">读取目录资料</SButton></div>
        <p class="text-xs text-muted-foreground sm:col-span-3">SCIM 使用外部标识与上次修改时间。LDAP 通过员工身份源读取，请填写目录变更序号。预览和确认都会重新核对目录资料。{{ reading }}</p>
        <div v-if="locked" class="sm:col-span-3">
          <SButton type="button" variant="outline" size="sm" @click="external = ''">清空并转为手工补录</SButton>
        </div>
        <label>账号 ID<input :readonly="locked" v-model.trim="event.externalId" maxlength="255" required pattern="\S+" /></label>
        <label>员工姓名<input :readonly="locked" v-model.trim="event.displayName" maxlength="100" required /></label>
        <label>归属部门<select v-model="event.department_id" required><option value="" disabled>选择部门</option><option v-for="d in departments" :key="d.value" :value="d.value">{{ d.label }}</option></select></label>
        <label>变更序号<input :readonly="locked && event.source === 'SCIM'" v-model.number="event.version" type="number" min="1" required /></label>
        <label>用工关系<select :disabled="locked" v-model="event.active"><option :value="true">在职</option><option :value="false">离职</option></select></label>
      </fieldset>
      <div aria-live="polite" class="mt-3 flex flex-wrap items-center gap-3 text-sm">
        <SButton type="submit" :disabled="Boolean(external) && !locked" :loading="busy" :color="impact && !event.active ? 'destructive' : 'primary'">{{ impact ? '确认同步' : '预览变更' }}</SButton>
        <span v-if="impact">{{ impact.action }} · 将吊销 {{ impact.revoked }} 个令牌，移除 {{ impact.removed_roles }} 项部门授权</span>
        <span v-if="error" class="text-destructive">{{ error }}</span><span v-else>{{ success }}</span>
      </div>
    </form>
  </details>
</template>

<style scoped>
label { display:grid; min-width:0; gap:5px; font-size:14px }
input,select { background:var(--background); color:inherit; padding:6px 10px; border:1px solid var(--border); border-radius:6px; width:100%; min-width:0 }
</style>
