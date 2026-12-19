<script setup lang="ts">
import type { Schemas } from '../../api/client'
import type { Limits } from '../../modelKinds'

defineProps<{ kind: Schemas['ModelKind']; provider: string }>()
const limits = defineModel<Limits>({ required: true })
</script>

<template>
  <fieldset class="grid grid-cols-2 gap-3 text-sm">
    <legend class="mb-1 font-medium">调用限制</legend>
    <p class="col-span-full text-xs text-muted-foreground">留空使用默认设置。相同模型名按各渠道最小的上下文和文档数上限校验。</p>
    <label>每分钟请求数（RPM）<SInputNumber v-model="limits.rpm" :min="1" :max="10000000" /></label>
    <label>每分钟令牌数（TPM）<SInputNumber v-model="limits.tpm" :min="1" :max="2000000000" /></label>
    <label>超时（秒）<SInputNumber v-model="limits.timeout_seconds" :min="1" :max="600" /></label>
    <label>上游重试次数<SInputNumber v-model="limits.max_retries" :min="0" :max="5" /></label>
    <label>上下文上限（token）<SInputNumber v-model="limits.context_tokens" :min="1" :max="10000000" /></label>
    <label v-if="kind === 'rerank'">单次文档数上限<SInputNumber v-model="limits.max_documents" :min="1" :max="10000" /></label>
    <label v-if="kind === 'embedding' && ['openai', 'openai_compatible'].includes(provider)">
      固定向量维度<SInputNumber v-model="limits.dimensions" :min="1" :max="65536" />
      <span class="text-xs text-muted-foreground">上游须支持 dimensions</span>
    </label>
  </fieldset>
</template>
