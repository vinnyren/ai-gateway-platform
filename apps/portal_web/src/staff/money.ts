import { MICROS_PER_YUAN } from '../format'

/**
 * 后台录入金额：元（最多两位小数）→ 整数微元。
 * 空串返回 undefined；非法返回 null。可选允许 0 与负数（调账、授信清零）。
 */
export function parseAmount(
  input: string,
  opts: { allowZero?: boolean; allowNegative?: boolean } = {}
): number | null | undefined {
  const text = input.trim()
  if (!text) return undefined
  const m = /^(-)?(\d+)(?:\.(\d{1,2}))?$/.exec(text)
  if (!m) return null
  if (m[1] && !opts.allowNegative) return null
  const micros = Number(m[2]) * MICROS_PER_YUAN + Number((m[3] ?? '').padEnd(2, '0')) * 10_000
  if (!Number.isSafeInteger(micros)) return null
  if (micros === 0 && !opts.allowZero) return null
  return m[1] ? -micros : micros
}

/** 推理成本及日预算可精确至微元。支付、授信等表单仍使用两位小数。 */
export function parseUsageAmount(input:string): number | null | undefined {
  const value=input.trim()
  if(!value) return undefined
  const parts = /^(\d+)(?:\.(\d{1,6}))?$/.exec(value)
  if(!parts) return null
  const micros=Number(parts[1])*MICROS_PER_YUAN+Number((parts[2]??'').padEnd(6,'0'))
  return Number.isSafeInteger(micros) && micros>0 && micros<=1e15?micros:null
}

/** 微元 → 输入框里的元字符串 */
export function toYuanInput(micros: number | null | undefined): string {
  if (micros == null) return ''
  return (micros / MICROS_PER_YUAN).toFixed(2).replace(/\.00$/, '')
}
