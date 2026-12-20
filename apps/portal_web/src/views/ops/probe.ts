export const plans = [
  {
    name: 'ernie-preview',
    title: '千帆 · ERNIE 5.5 Flash Preview',
    model: 'ernie-5.5-flash-preview',
    platform: 'QF'
  },
  {
    name: 'ark-1214',
    title: '火山 · DeepSeek V4.1 Flash 1214',
    model: 'deepseek-v4-1-flash-1214',
    platform: 'ARK'
  },
  { name: 'ernie-light', title: '千帆 · ERNIE Light DT 1.0', model: 'ernie-light-dt-1.0', platform: 'QF' },
  { name: 'ark-glm', title: '火山 · GLM 5.3', model: 'glm-5.3', platform: 'ARK' }
]
const messages: Record<string, string> = {
  ok: '通过',
  client_error: '客户端未确认',
  rate_limited: '额度或限流',
  upstream_http_error: '上游异常',
  gateway_http_error: '网关异常',
  version_mismatch: '版本不符',
  upstream_unknown: '版本未知',
  incomplete_stream: '流中断',
  answer_mismatch: '答案不符',
  invalid_usage: '用量异常',
  invalid_response: '格式异常',
  transport_error: '连接失败',
  not_run: '未运行'
}

const integer = (n: unknown) => (typeof n === 'number' && Number.isSafeInteger(n) && n >= 0 ? n : null)
// 历史报告保留原始请求和判定。旧型号不进入可选渠道。
const retired = ['deepseek-v4-1-flash-261017', 'deepseek-v4.1-flash-1017', 'DeepSeek-V4.1-Flash-1017']

export function parseReport(text: string) {
  const lines = text.trim().split(/\r?\n/)
  if (lines.length > 100) throw new Error()
  return lines.map((line, index) => {
    const r = JSON.parse(line)
    const plan = plans.find(p => p.platform === r.provider && p.model === r.requested)
    const historic = r.provider === 'ARK' && retired.includes(r.requested)
    if (
      r.schema_version !== 1 ||
      (!plan && !historic) ||
      !['live', 'dry_run'].includes(r.mode) ||
      !['json', 'stream', 'logic'].includes(r.case) ||
      !Object.hasOwn(messages, r.reason) ||
      (r.upstream != null &&
        (typeof r.upstream !== 'string' || !/^(deepseek|ernie|glm)[a-z0-9.-]{1,70}$/i.test(r.upstream)))
    )
      throw new Error()
    // 只展示固定列。即使报告标了通过，也不接受演练、上游缺失或版本不符。
    const reason =
      r.mode === 'dry_run'
        ? 'not_run'
        : r.http === 429 || r.upstream_http === 429
          ? 'rate_limited'
          : r.upstream && r.upstream !== r.requested
            ? 'version_mismatch'
            : r.reason === 'ok' && !r.upstream
              ? 'upstream_unknown'
              : r.reason === 'ok' && (r.pass !== true || r.http !== 200 || r.upstream_http !== 200)
                ? 'invalid_response'
                : r.reason
    return {
      index,
      title: plan?.title ?? '火山 · DeepSeek V4.1 Flash 1017（历史）',
      requested: String(r.requested),
      scenario: String(r.case),
      observed: String(r.upstream ?? '—'),
      status: messages[reason],
      http: integer(r.http),
      ms: integer(r.ms),
      first: integer(r.first_ms),
      tokens: integer(r.usage?.total_tokens)
    }
  })
}
