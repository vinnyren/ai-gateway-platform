import type { Schemas } from '../../api/client'
import { formatMicros } from '../../format'

export const signalNames = {
  cost: '成本异常', quality: '质量漂移', latency: '时延退化', failure: '失败模式'
}

export function ruleText(rules: Schemas['LensRules']) {
  return [
    rules.paused && '暂停接入',
    rules.output_tokens && `输出 ≤ ${rules.output_tokens} Token`,
    rules.input_chars && `文本输入 ≤ ${rules.input_chars} 字符`
  ].filter(Boolean).join('，') || '无附加限制'
}

export function metricValue(row: Schemas['LensMetric'], n: number | null) {
  if (n === null) return '无样本'
  if (row.kind === 'cost') return formatMicros(n)
  return row.kind === 'latency' ? n + ' ms' : n + '%'
}

export function impact(model: string, before: Schemas['LensRules'], after: Schemas['LensRules']) {
  return `影响所有通过门户令牌调用 ${model} 的客户和内部用户。护栏从「${ruleText(before)}」变为「${ruleText(after)}」。`
}
