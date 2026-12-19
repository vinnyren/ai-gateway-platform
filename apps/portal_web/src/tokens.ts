import { formatTime } from './format'

/** 签发令牌时可选的有效期（天）；0 表示长期有效。服务端要求 1 小时到 10 年之间。 */
export const EXPIRY_OPTIONS = [
  { label: '长期有效', value: '0' },
  { label: '30 天', value: '30' },
  { label: '90 天', value: '90' },
  { label: '180 天', value: '180' },
  { label: '1 年', value: '365' }
]

/** 有效期选项 → 请求里的 expires_at（ISO 时间）；长期有效返回 null。 */
export function expiresAt(days: string, now: Date = new Date()): string | null {
  const n = Number(days)
  if (!n) return null
  return new Date(now.getTime() + n * 86_400_000).toISOString()
}

export function formatExpiry(expiresAt: string | null | undefined): string {
  return expiresAt ? formatTime(expiresAt) : '长期'
}
