<script setup lang="ts">
import { ref } from 'vue'
import ActionDialog from '../../staff/ActionDialog.vue'

const props = defineProps<{
  label: string
  title: string
  profile?: boolean
  submit: (data: unknown, note: string) => Promise<unknown>
}>()
const file = ref<File>()
function pick(event: Event) {
  file.value = (event.target as HTMLInputElement).files?.[0]
}

const traceKeys = ['trace_id', 'channel_id', 'model', 'version', 'dataset', 'captured_at', 'samples']
const sampleKeys = ['key', 'http', 'upstream', 'feature', 'first_ms', 'elapsed_ms', 'tokens', 'cost_micros']
function exactKeys(value: unknown, keys: string[]): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && Object.keys(value).length === keys.length && keys.every(k => Object.hasOwn(value, k))
}
function trace(value: unknown) {
  return exactKeys(value, traceKeys) && Array.isArray(value.samples) && value.samples.length > 0 &&
    value.samples.every(s => exactKeys(s, sampleKeys))
}

async function upload(note: string) {
  if (!file.value || file.value.size > 1024 * 1024) throw new Error('请选择不超过 1 MB 的 JSON 文件')
  let data: unknown
  try {
    data = JSON.parse(await file.value.text())
  } catch {
    throw new Error('无法读取 JSON 文件')
  }
  const valid = props.profile
    ? exactKeys(data, ['baseline', 'positive', 'negative']) && Object.values(data).every(trace)
    : trace(data)
  if (!valid) throw new Error('证据字段不匹配。仅接受五库采样特征，请勿附加密钥或原文。')
  await props.submit(data, note)
}
</script>

<template>
  <ActionDialog
    :label="label" :title="title" :action="upload" :ready="!!file"
    description="仅上传已授权的脱敏采样特征。证据进入服务端审计记录，不接受密钥或对话原文。"
    @open="file = undefined"
  >
    <p v-if="profile" class="text-sm">需包含官方直连基准、正样本和不同版本的负样本。基准来源必须独立于被测渠道。</p>
    <label class="grid min-w-0 gap-1 text-sm">采样证据 JSON
      <input type="file" accept=".json" class="w-full min-w-0" @change="pick" />
    </label>
  </ActionDialog>
</template>
