<script setup lang="ts">
import ModelScope from "../ModelScope.vue"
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
    description="签发和修改来源时，须同时满足本部门与全部上级策略。列表留空继承上级限制，模拟结果会标明限制层级。">
    <SAlert v-if="fault" color="destructive" :description="fault" />
    <div v-if="previous" class="grid max-h-[52vh] gap-2 overflow-auto text-sm sm:grid-cols-2">
      <label class="flex flex-col">起始小时（北京）
        <select v-model="draft.from" class="rounded border bg-card p-2"><option v-for="n in 24" :key="n" :value="n-1">{{ n-1 }} 时</option></select>
      </label>
      <label class="flex flex-col">截止小时（不含）
        <select v-model="draft.until" class="rounded border bg-card p-2"><option v-for="n in 24" :key="n" :value="n" :disabled="n <= draft.from">{{ n }} 时</option></select>
      </label>
      <p class="text-xs text-muted-foreground sm:col-span-2">每天按北京时间检查签发和修改来源的操作。0 至 24 时表示全天。已有令牌的调用时段不受此项影响。</p>
      <label>身份标签（IdP groups）<SInput v-model="draft.groups" placeholder="例如 /engineering" />
        <small>操作者须具备任一指定的身份组。身份源须在签名凭证中提供组名。</small>
      </label>
      <label>操作地址网段<SInput v-model="draft.operators" placeholder="例如 192.0.2.0/24" />
        <small>校验门户看到的操作人地址。经过代理时请核对代理配置，避免误拦截。</small>
      </label>
      <ModelScope label="允许模型" v-model="draft.models" hint="填写后须显式选择模型。令牌的模型范围不能超出此列表。" />
      <label>令牌来源网段<SInput v-model="draft.sources" placeholder="例如 198.51.100.0/24" />
        <small>控制应用调用网关的出口地址，令牌白名单只能使用此处允许的地址或更小的子网。</small>
      </label>
      <SCheckbox v-model="draft.mfa" label="须多因素认证" />
      <small>启用后须有身份源签发的多因素认证记录，未提供时禁止操作。</small>
      <p class="sm:col-span-2">输入待签发的模型名和应用出口地址，用当前身份、地址和时间模拟附加条件。模拟不会签发令牌或修改现有权限。</p>
      <label>模拟模型<SInput v-model="sample.models" /></label>
      <label>模拟来源网段<SInput v-model="sample.sources" /></label>
      <SButton type="button" variant="outline" @click="simulate">模拟判定</SButton>
      <p v-if="result">{{ result.join('、') || '附加条件通过' }}</p>
    </div>
  </ActionDialog>
</template>
