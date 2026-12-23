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
    <p v-if="kind === 'image_generation' || kind === 'transcription'" class="col-span-full text-xs">
      {{ kind === 'image_generation' ? '仅支持非流式图片生成，每次最多 10 张，按成功返回的张数结算。' : '上传 16 位 PCM WAV，8–48 kHz，最长 300 秒、20 MiB，不足 1 秒向上取整。' }}
      每{{ kind === 'image_generation' ? '张' : '秒' }}按 1 个输入单位结算。价目表可直接填写每张或每秒单价，输出价与按次费填 0。
    </p>
    <label>{{ kind === 'image_generation' ? '单次图片上限（张）' : kind === 'transcription' ? '单次音频上限（秒）' : '上下文上限（token）' }}<SInputNumber v-model="limits.context_tokens" :min="1" :max="10000000" /></label>
    <label v-if="kind === 'rerank'">单次文档数上限<SInputNumber v-model="limits.max_documents" :min="1" :max="10000" /></label>
    <label v-if="kind === 'embedding' && ['openai', 'openai_compatible'].includes(provider)">
      固定向量维度<SInputNumber v-model="limits.dimensions" :min="1" :max="65536" />
      <span class="text-xs text-muted-foreground">上游须支持 dimensions</span>
    </label>
  </fieldset>
</template>
