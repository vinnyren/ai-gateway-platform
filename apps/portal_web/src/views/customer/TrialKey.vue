<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useQueryClient } from '@tanstack/vue-query'
import { api, errorText, unwrap } from '../../api/client'
import { useOrg } from '../../composables/org'
import { formatTime } from '../../format'
import { parseCidrs } from '../../cidrs'

defineProps<{ models: string[] }>()
const selected = defineModel<string>({ required: true })
const emit = defineEmits<{ locked: [value: boolean]; complete: [] }>()
const { orgId, org } = useOrg()
const queryClient = useQueryClient()
const alias = ref('')
const cidrs = ref('')
const minutes = ref(15)
const policy = ref(false)
const key = ref('')
const expiry = ref('')
const saved = ref(false)
const note = ref('')
const pending = ref(false)
const valid = computed(() => alias.value.trim() && selected.value &&
  Number.isInteger(minutes.value) && minutes.value >= 1 && minutes.value <= 60 &&
  org.data.value?.status === 'active')

function hide() {
  if (!key.value) return
  key.value = expiry.value = ''
  saved.value = policy.value = false
  note.value = '已隐藏之前签发的凭据，若未保存请在令牌页吊销。'
  emit('locked', false)
}
onMounted(() => window.addEventListener('pagehide', hide))
onBeforeUnmount(() => {
  window.removeEventListener('pagehide', hide)
  key.value = ''
})
async function issue() {
  if (pending.value || key.value || !policy.value || !valid.value || !orgId.value) return
  note.value = ''
  pending.value = true
  emit('locked', true)
  try {
    const issued = await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/tokens', {
      params: { path: { org_id: orgId.value } },
      body: { alias: alias.value.trim(), models: [selected.value], environment: 'test',
        ttl_minutes: minutes.value, allowed_cidrs: parseCidrs(cidrs.value) }
    }))
    key.value = issued.key
    expiry.value = formatTime(issued.expires_at)
    void queryClient.invalidateQueries({ queryKey: ['tokens'] })
  } catch (e) {
    note.value = errorText(e)
    emit('locked', false)
  } finally {
    pending.value = false
  }
}
async function copy() {
  try {
    await navigator.clipboard.writeText(key.value)
    note.value = '令牌已复制，请在使用后清除剪贴板。'
  } catch {
    note.value = '请选中令牌手动复制。'
  }
}
function download() {
  const url = URL.createObjectURL(new Blob([key.value], { type: 'text/plain' }))
  const a = document.createElement('a')
  a.href = url
  a.download = 'trial-api-key.txt'
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 5000)
}
function finish() {
  if (!saved.value) return
  alias.value = key.value = note.value = cidrs.value = expiry.value = ''
  minutes.value = 15
  saved.value = policy.value = false
  emit('locked', false)
  emit('complete')
}
</script>

<template>
  <div class="grid max-w-2xl gap-3 text-sm">
    <template v-if="key">
      <strong>3 / 3 · 保存临时令牌</strong>
      <p>仅此一次显示，刷新或离开页面后将无法找回。请存入密码管理器。下载文件为明文，请妥善保管并及时删除。北京时间 {{ expiry }} 失效。</p>
      <code class="select-all break-all rounded bg-muted p-3">{{ key }}</code>
      <div class="flex gap-2">
        <SButton variant="outline" @click="copy">复制临时令牌</SButton>
        <SButton variant="outline" @click="download">下载令牌</SButton>
      </div>
      <SCheckbox v-model="saved" label="我已安全保存" />
      <SButton :disabled="!saved" @click="finish">完成并查看示例</SButton>
    </template>
    <template v-else-if="!policy">
      <strong>1 / 3 · 选择用途</strong>
      <p>向导仅创建测试用临时令牌，适合验证首调。生产环境请在令牌页单独签发和管理。切换接入工具时保留本页草稿，刷新或离开后清空。</p>
      <label>测试用途名称
        <SInput v-model="alias" :maxlength="100" placeholder="例如 search-demo" />
      </label>
      <p class="text-xs text-muted-foreground">名称用于检索和审计，请勿填写凭据或个人信息。</p>
      <SButton :disabled="!alias.trim()" @click="policy = true">下一步 · 策略</SButton>
    </template>
    <template v-else>
      <strong>2 / 3 · 仅授权一个模型</strong>
      <p>令牌归本人持有，使用组织资金并受平台默认限额约束。测试调用也可能扣费，签发后可在令牌页提前吊销。</p>
      <label>授权模型
        <select v-model="selected" :disabled="pending" class="block w-full rounded border bg-card p-2">
          <option v-for="id in models" :key="id" :value="id">{{ id }}</option>
        </select>
      </label>
      <label>有效分钟数（1 至 60，从签发时起算）
        <input v-model.number="minutes" :disabled="pending" class="block w-full rounded border bg-card p-2" type="number" min="1" max="60" />
      </label>
      <details>
        <summary class="cursor-pointer">高级设置 · 来源限制</summary>
        <label>允许访问网关的出口 IP 或网段<SInput v-model="cidrs" :disabled="pending" placeholder="例如 203.0.113.8" /></label>
        <p class="text-xs text-muted-foreground">多个地址以逗号分隔，留空不限来源。浏览器测试请包含当前网络的公网出口。</p>
      </details>
      <p v-if="org.data.value?.status !== 'active'">仅已开通且状态正常的组织可签发。</p>
      <div class="flex gap-2">
        <SButton variant="outline" :disabled="pending" @click="policy = false">上一步</SButton>
        <SButton :loading="pending" :disabled="!valid || pending" @click="issue">签发临时令牌</SButton>
      </div>
    </template>
    <p role="status">{{ note }}</p>
  </div>
</template>
