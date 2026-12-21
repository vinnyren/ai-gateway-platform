/** 只接受部署时指定的公开网关地址。HTTP 仅限与本地控制台同源的开发环境。 */
export function gatewayBase(config: string | null | undefined, origin: string): string | null {
  if (!config || !/^https?:\/\/[a-zA-Z0-9.:[\]-]+(?:\/[a-zA-Z0-9._/-]*)?$/.test(config)) return null
  try {
    const u = new URL(config)
    const local = ['127.0.0.1', 'localhost', '[::1]'].includes(u.hostname) && u.origin === origin
    if (u.protocol !== 'https:' && !local) return null
    return u.href.replace(/\/+$/, '')
  } catch {
    return null
  }
}

export type Params = { model: string; temperature: number; max_tokens: number; stream?: boolean }
export type Language = 'curl' | 'Python' | 'Node.js'

export function chatBody({ model, temperature, max_tokens, stream = true }: Params, content: string) {
  return {
    model, temperature, max_tokens,
    messages: [{ role: 'user', content }],
    stream, ...(stream ? { stream_options: { include_usage: true } } : {})
  }
}

/** 示例只带公开参数，避免复制本次提问、回答或真实密钥。 */
export function exampleCode(base: string, params: Params, language: Language) {
  const body = JSON.stringify(chatBody(params, '你好'), null, 2)
  const quote = (v: string) => "'" + v.replaceAll("'", "'\"'\"'") + "'"
  if (language === 'Python') return `import os
from openai import OpenAI

client = OpenAI(base_url=${JSON.stringify(base)}, api_key=os.environ["API_KEY"])
${params.stream === false ? 'reply' : 'stream'} = client.chat.completions.create(
    model=${JSON.stringify(params.model)},
    messages=[{"role": "user", "content": "你好"}],
    temperature=${params.temperature},
    max_tokens=${params.max_tokens},
    ${params.stream === false ? 'stream=False,\n)\nprint(reply.choices[0].message.content)' : `stream=True,
    stream_options={"include_usage": True},
)
for chunk in stream:
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="", flush=True)`}`
  if (language === 'Node.js') return `import OpenAI from "openai"

const client = new OpenAI({ baseURL: ${JSON.stringify(base)}, apiKey: process.env.API_KEY })
const ${params.stream === false ? 'reply' : 'stream'} = await client.chat.completions.create(${body})
${params.stream === false ? 'console.log(reply.choices[0].message.content)' : `for await (const part of stream) {
  process.stdout.write(part.choices[0]?.delta?.content ?? "")
}`}`
  return `curl -N ${quote(base + '/chat/completions')} \\
  -H "Authorization: Bearer $API_KEY" \\
  -H "Content-Type: application/json" \\
  -d ${quote(body)}`
}

export const errors = [
  { code: 400, title: '参数不受支持', reason: '参数超出范围或上下文过长', action: '缩短输入、调低输出上限，核对模型能力。' },
  { code: 401, title: '令牌无效', reason: '凭据有误、已到期或已吊销', action: '在令牌页确认状态，再输入有效令牌。' },
  { code: 402, title: '可用额度不足', reason: '资金或可用预算不足', action: '请组织管理员核对可用额度和充值记录。' },
  { code: 403, title: '请求被拒绝', reason: '模型权限、出口地址或安全策略不允许本次调用', action: '核对令牌授权范围，必要时携请求编号联系管理员。' },
  { code: 404, title: '未找到模型或接口', reason: '模型已下线或接口地址错误', action: '在模型广场确认模型 ID，并核对公开网关地址。' },
  { code: 429, title: '请求已限流', reason: '调用频率、并发或用量超限', action: '降低频率，等待限流窗口恢复。持续超限请联系管理员评估提额。' },
  { code: 503, title: '服务暂不可用', reason: '网关或上游模型异常', action: '先查调用明细，确认未重复扣费后稍后再试。' }
]

export function issueFor(status: number) {
  const message = errors.find(e => e.code === status || (status >= 500 && e.code === 503))
  if (message) return { ...message, code: status }
  if (status === 0) return { code: '连接中断', title: '未收到完整结果', reason: '网络中断、超时、浏览器跨域限制或返回格式异常', action: '核对网关地址和调用明细，避免重复发送。' }
  return { code: status, title: '调用未完成', reason: '网关没有接受本次请求', action: '核对请求参数，携请求编号联系管理员。' }
}

/** Bundle endpoints return one JSON document. Do not display a provider error body. */
export async function readCompletion(stream: ReadableStream<Uint8Array>): Promise<StreamDelta> {
  const reader = stream.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let bytes = 0
  let body = ''
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      bytes += value.byteLength
      if (bytes > 4_000_000) throw Error('response too large')
      body += decoder.decode(value, { stream: true })
    }
    const result = JSON.parse(body + decoder.decode())
    const content = result?.choices?.[0]?.message?.content
    if (result?.error || typeof content !== 'string' || !content.trim()) throw Error('incomplete response')
    const input = result.usage?.prompt_tokens
    const output = result.usage?.completion_tokens
    if (![input, output].every(n => Number.isSafeInteger(n) && n >= 0)) return { content }
    return { content, input, output }
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}

export type StreamDelta = { content?: string; input?: number; output?: number }
export function retryDelay(header: string | null, now: number) {
  if (!header) return 0
  const wait = /^\d+$/.test(header) ? Number(header) * 1000 : Date.parse(header) - now
  return Number.isSafeInteger(wait) && wait > 0 ? wait : 0
}

/** 跨网络分块保留 UTF-8、换行及事件边界。上游错误体不得进入页面或日志。 */
export async function readChat(stream: ReadableStream<Uint8Array>, update: (delta: StreamDelta) => void) {
  const reader = stream.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let buffer = ''
  let bytes = 0
  let text = false
  const invalid = () => new Error('incomplete response')
  const count = (n: unknown): n is number => typeof n === 'number' && Number.isSafeInteger(n) && n >= 0
  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) throw invalid()
      bytes += value.length
      if (bytes > 4_000_000) throw invalid()
      buffer += decoder.decode(value, { stream: true })
      const events = buffer.split(/\r?\n\r?\n/)
      buffer = events.pop()!
      for (const event of events) {
        const data = event.split(/\r?\n/).filter(line => line.startsWith('data:'))
          .map(line => line.slice(5).trimStart()).join('\n').trim()
        if (!data) continue
        if (data === '[DONE]') {
          if (!text) throw invalid()
          return
        }
        let frame
        try { frame = JSON.parse(data) } catch { throw invalid() }
        if (!frame || frame.error || !Array.isArray(frame.choices)) throw invalid()
        const choice = frame.choices[0]
        if (['error', 'content_filter'].includes(choice?.finish_reason)) throw invalid()
        const content = choice?.delta?.content
        if (typeof content === 'string' && content) {
          text = true
          update({ content })
        }
        const usage = frame.usage
        if (count(usage?.prompt_tokens) && count(usage?.completion_tokens))
          update({ input: usage.prompt_tokens, output: usage.completion_tokens })
      }
    }
  } finally {
    void reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}

// 请求编号供排障，计费查询使用上游调用编号。拒绝把凭据或不合规的响应头拼入页面地址。
export function callReceipt(headers: Headers, secret: string) {
  function safe(name: string) {
    const value = headers.get(name)
    return value && /^[a-zA-Z0-9_:.\/-]{1,128}$/.test(value) && !value.includes(secret) && !/^sk-/i.test(value)
      ? value : undefined
  }
  const callId = safe('x-litellm-call-id')
  return { id: safe('x-request-id') ?? callId, callId }
}
