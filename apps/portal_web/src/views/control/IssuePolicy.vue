<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import ActionDialog from '../../staff/ActionDialog.vue'

const props = defineProps<{ id: string }>()
const previous = ref<Schemas['IssuePolicy'] | null>(null)
const draft = reactive({ from: 0, until: 24, groups: '', operators: '', sources: '', models: '', mfa: false })
const sample = reactive({ models: '', sources: '' })
const split = (s: string) => s.split(/[,，\s]+/).filter(Boolean)
const fault = ref('')
const result = ref<string[] | null>(null)
const params = computed(() => ({ path: { uid: props.id } }))
const policy = computed(() => ({
  hours_from: draft.from, hours_until: draft.until, mfa: draft.mfa,
  operators: split(draft.operators), groups: split(draft.groups), models: split(draft.models), sources: split(draft.sources)
}))
watch([draft, sample], () => { result.value = null })
async function load() {
  fault.value = ''
  result.value = previous.value = null
  try {
    const r = await unwrap(api.GET('/api/v1/departments/{uid}/issue-policy', { params: params.value }))
    previous.value = r
    Object.assign(draft, {
      from: r.hours_from, until: r.hours_until, mfa: r.mfa, groups: r.groups?.join(', ') ?? '',
      operators: r.operators?.join(', ') ?? '', models: r.models?.join(', ') ?? '', sources: r.sources?.join(', ') ?? ''
    })
  } catch (e) { fault.value = errorText(e) }
}
async function simulate() {
  fault.value = ''
  result.value = null
  try {
    result.value = await unwrap(api.POST('/api/v1/departments/{uid}/issue-policy/simulate', {
      params: params.value, body: { policy: policy.value, models: split(sample.models), sources: split(sample.sources) }
    }))
  } catch (e) { fault.value = errorText(e) }
}
async function save(reason: string) {
  if (!previous.value) return
  await unwrap(api.PUT('/api/v1/departments/{uid}/issue-policy', {
    params: params.value, body: { previous: previous.value, policy: policy.value, reason }
  }))
}
</script>

<template>
  <ActionDialog label="签发策略" :action="save" :ready="!!previous && !!result" confirm-text="保存策略" @open="load"
    description="仅收紧本部门新令牌签发和来源修改。各项须同时满足，列表留空表示不限。">
    <SAlert v-if="fault" color="destructive" :description="fault" />
    <div v-if="previous" class="grid gap-2 text-sm sm:grid-cols-2">
      <label>起始小时（北京）<SInput v-model.number="draft.from" type="number" min="0" max="23" /></label>
      <label>截止小时（不含）<SInput v-model.number="draft.until" type="number" min="1" max="24" /></label>
      <label>身份标签（IdP groups）<SInput v-model="draft.groups" /></label>
      <label>操作地址网段<SInput v-model="draft.operators" /></label>
      <label>允许模型<SInput v-model="draft.models" /></label>
      <label>令牌来源网段<SInput v-model="draft.sources" /></label>
      <SCheckbox v-model="draft.mfa" label="须多因素认证" />
      <p class="sm:col-span-2">用当前身份、地址和时间仿真附加条件</p>
      <label>模拟模型<SInput v-model="sample.models" /></label>
      <label>模拟来源网段<SInput v-model="sample.sources" /></label>
      <SButton type="button" variant="outline" @click="simulate">模拟判定</SButton>
      <p v-if="result">{{ result.join('、') || '附加条件通过' }}</p>
    </div>
  </ActionDialog>
</template>
