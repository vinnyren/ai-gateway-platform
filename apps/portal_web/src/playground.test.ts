import { describe, expect, it } from 'vitest'
import { callReceipt, chatBody, exampleCode, gatewayBase, issueFor, readChat, readCompletion, retryDelay, type StreamDelta } from './playground'

const base = 'https://gateway.example/v1'
const params = { model: 'chat-1', max_tokens: 80, temperature: 0.5 }

describe('公开网关和 SDK 示例', () => {
  it('仅允许安全发布地址或同源本地测试台', () => {
    expect(gatewayBase(base + '/', '')).toBe(base)
    expect(gatewayBase('http://localhost:4000/v1', 'http://localhost:4000')).toBe('http://localhost:4000/v1')
    for (const value of [null, '', '/local/path', 'http://localhost:8000/v1', 'http://gateway.example/v1',
      'https://a:secret@host/v1', base + '?api-key=secret', base + '#s', base + '$(run)', base + ';echo',
      'javascript:alert(1)', 'https://example:100000/v1', 'https://safe.test\\@evil.test/v1']) {
      expect(gatewayBase(value, 'http://localhost:4000')).toBeNull()
    }
  })
  it('复用运行参数，排除用户提问和凭据', () => {
    const config = { ...params, prompt: 'private-prompt', key: 'sk-private' }
    expect(chatBody(config, 'ask').messages[0]).toEqual({ role: 'user', content: 'ask' })
    for (const language of ['curl', 'Python', 'Node.js'] as const) {
      const code = exampleCode(base, config, language)
      expect(code).toContain('chat-1')
      expect(code).toContain('API_KEY')
      expect(code).toContain('max_tokens')
      expect(code).not.toContain('private')
    }
  })
  it('倒计时支持 HTTP 日期和秒数，拒绝不可识别值', () => {
    const now = Date.UTC(2026, 11, 30)
    expect(retryDelay('5', now)).toBe(5000)
    expect(retryDelay(new Date(now + 6000).toUTCString(), now)).toBe(6000)
    expect(retryDelay(null, now)).toBe(0)
    expect(retryDelay('invalid', now)).toBe(0)
    expect(issueFor(502).code).toBe(502)
    expect(issueFor(429).title).toBe('请求已限流')
  })
})

function bytes(source: string) {
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const byte of new TextEncoder().encode(source)) controller.enqueue(Uint8Array.of(byte))
      controller.close()
    }
  })
}
const chat = ': keepalive\r\n\r\ndata: {"choices":[{"delta":{"content":"你好🌏"}}]}\r\n\r\n'
const end = 'data: [DONE]\n\n'

describe('流式网关分片', () => {
  it('跨字节和帧边界组合 UTF-8，最后记录网关实测用量', async () => {
    const usage = 'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":3}}\n\n'
    const updates: StreamDelta[] = []
    await readChat(bytes(chat + usage + end), part => updates.push(part))
    expect(updates).toEqual([{ content: '你好🌏' }, { input: 10, output: 3 }])
  })
  it.each([chat, end, chat + 'data: {"error":"secret"}\n\n' + end, 'data: secret\n\n', chat +
    'data: {"choices":[{"finish_reason":"content_filter"}]}\n\n' + end])
  ('拒绝残缺、空输出、拦截或异常响应 %#，不回显上游内容', async source => {
    await expect(readChat(bytes(source), () => {})).rejects.toThrow(/^incomplete response$/)
  })
})

describe('组合模型的非流式响应与接入示例', () => {
  it('仅发送单次文本请求，三个客户端都读取完整回答', () => {
    const config = {...params, stream:false}
    const body = chatBody(config, '问题')
    expect(body.stream).toBe(false)
    expect(body).not.toHaveProperty('stream_options')
    for (const language of ['curl', 'Python', 'Node.js'] as const) {
      const example = exampleCode(base, config, language)
      expect(example).not.toMatch(/stream_options|delta|for await/)
      expect(example).toContain(language === 'Python' ? 'stream=False' : '"stream": false')
      if (language !== 'curl') expect(example).toContain('message.content')
    }
  })
  it('有用量才标为返回值，缺失用量时保留估算', async () => {
    const choices = [{message:{content:'完整结果'}}]
    const usage = {prompt_tokens:12,completion_tokens:8}
    const read = (data: unknown) => readCompletion(new Response(JSON.stringify(data)).body!)
    expect(await read({choices,usage})).toEqual({content:'完整结果',input:12,output:8})
    expect(await read({choices})).toEqual({content:'完整结果'})
    await expect(read({error:{message:'保密内容'},choices})).rejects.toThrow('incomplete response')
    await expect(read({choices:[]})).rejects.toThrow('incomplete response')
    await expect(readCompletion(new Response('x'.repeat(4_000_001)).body!)).rejects.toThrow('too large')
  })
})

it('排障和结算编号分开使用，响应头不能回显凭据', () => {
  const headers = new Headers({ 'x-request-id': 'request-1', 'x-litellm-call-id': 'bill-2' })
  expect(callReceipt(headers,'secret')).toEqual({id:'request-1', callId:'bill-2'})
  headers.set('x-request-id','secret')
  headers.set('x-litellm-call-id','sk-not-a-call')
  expect(callReceipt(headers,'secret')).toEqual({id:undefined,callId:undefined})
})
