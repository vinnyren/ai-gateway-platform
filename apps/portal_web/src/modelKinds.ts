import type { Schemas } from './api/client'

type Kind = Schemas['ModelKind']
type Provider = Schemas['Provider']

export const kindLabels: Record<Kind, string> = {
  large_chat: '大模型对话',
  small_chat: '小模型对话',
  embedding: '向量模型',
  image_generation: '图片生成',
  transcription: '音频转写',
  rerank: '重排模型'
}

export function modelPath(kind: Kind) {
  if (kind === 'image_generation') return '/v1/images/generations'
  if (kind === 'transcription') return '/v1/audio/transcriptions'
  if (kind === 'embedding') return '/v1/embeddings'
  if (kind === 'rerank') return '/v1/rerank'
  return '/v1/chat/completions'
}

export function providers(kind: Kind): Provider[] {
  if (kind === 'image_generation' || kind === 'transcription') return ['openai','openai_compatible']
  if (kind === 'embedding') return ['openai', 'openai_compatible', 'gemini', 'vertex_ai', 'bedrock', 'dashscope', 'cohere']
  if (kind === 'rerank') return ['cohere', 'hosted_vllm', 'dashscope', 'vertex_ai']
  return ['openai', 'anthropic', 'gemini', 'vertex_ai', 'bedrock', 'deepseek', 'dashscope', 'volcengine', 'zai', 'moonshot', 'openai_compatible']
}

export function customBase(provider: string) {
  return provider === 'openai_compatible' || provider === 'hosted_vllm'
}

export type Limits = Pick<Schemas['ChannelOut'], 'rpm' | 'tpm' | 'timeout_seconds' | 'max_retries' | 'context_tokens' | 'dimensions' | 'max_documents'>

export function limits(source?: Limits): Limits {
  return {
    rpm: source?.rpm ?? null,
    tpm: source?.tpm ?? null,
    timeout_seconds: source?.timeout_seconds ?? null,
    max_retries: source?.max_retries ?? null,
    context_tokens: source?.context_tokens ?? null,
    dimensions: source?.dimensions ?? null,
    max_documents: source?.max_documents ?? null
  }
}

export function exampleRequest({ model_kind, model, max_documents }: Schemas['ChannelOut']) {
  if (model_kind === 'transcription') return `curl "$GATEWAY_URL/v1/audio/transcriptions" -H "Authorization: Bearer $GATEWAY_TOKEN" -F "model=${model}" -F "file=@sample.wav"`
  const body = model_kind === 'image_generation'
    ? { model, prompt: '白色背景，一个蓝色方块', n: 1 }
    : model_kind === 'embedding'
    ? { model, input: ['网关如何计费？'] }
    : model_kind === 'rerank'
      ? { model, query: '网关如何计费？', documents: ['按调用量计费。', '如何申请令牌？'].slice(0, max_documents ?? 2), top_n: 1 }
      : { model, messages: [{ role: 'user', content: '你好' }], max_tokens: 32 }
  return [
    `curl "$GATEWAY_URL${modelPath(model_kind)}"`,
    '  -H "Authorization: Bearer $GATEWAY_TOKEN"',
    '  -H "Content-Type: application/json"',
    `  -d '${JSON.stringify(body)}'`
  ].join(' \\\n')
}
