/** 金额一律以整数微元传输（1 元 = 1_000_000 微元），只在展示时换算。 */
export const MICROS_PER_YUAN = 1_000_000

const yuan = new Intl.NumberFormat('zh-CN', {
  style: 'currency',
  currency: 'CNY',
  minimumFractionDigits: 2,
  maximumFractionDigits: 6
})

/** 微元 → ¥1,234.50；不足一分的部分照实显示，不四舍五入成整分。 */
export function formatMicros(micros: number): string {
  return yuan.format(micros / MICROS_PER_YUAN)
}

/** 每百万 token 单价（微元）→「¥3 / 百万 token」 */
export function formatUnitPrice(microsPerMillion: number): string {
  return `${formatMicros(microsPerMillion)} / 百万 token`
}

/** 用户输入的元（字符串）→ 整数微元；最多两位小数，非法或非正数返回 null。 */
export function parseYuan(input: string): number | null {
  const text = input.trim()
  if (!/^\d+(\.\d{1,2})?$/.test(text)) return null
  const [whole, fraction = ''] = text.split('.')
  const micros = Number(whole) * MICROS_PER_YUAN + Number(fraction.padEnd(2, '0')) * 10_000
  return Number.isSafeInteger(micros) && micros > 0 ? micros : null
}

export function formatTokens(count: number | null | undefined): string {
  if (count == null) return '—'
  if (count >= 1_000_000 && count % 1_000_000 === 0) return `${count / 1_000_000}M`
  if (count >= 1000 && count % 1000 === 0) return `${count / 1000}K`
  return count.toLocaleString('zh-CN')
}

const dateTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false
})

/** 一律按北京时间显示（与账单、额度窗口同一时区）。 */
export function formatTime(iso: string | null | undefined): string {
  return iso ? dateTime.format(new Date(iso)) : '—'
}

const LABELS: Record<string, string> = {
  pending: '待开户',
  active: '正常',
  frozen: '冻结',
  overdue_suspended: '逾期停用',
  closed: '已关闭',
  revoked: '已吊销',
  expired: '已过期',
  disabled: '已停用',
  issued: '待付款',
  settled: '已结清',
  created: '待支付',
  paid: '已支付',
  credited: '已入账',
  suspended: '挂起待核',
  submitted: '待核实',
  rejected: '已驳回',
  prepaid: '预付费',
  postpaid: '后付费',
  org_admin: '管理员',
  org_member: '成员'
}

export function statusLabel(status: string): string {
  return LABELS[status] ?? status
}

export function collectionLabel(stage?:string) {
  const names:Record<string,string>={notice:'即将到期', limited:'限制新签令牌和提额', suspend:'逾期，进入停授信阶段', waived:'已获批宽限'}
  return names[stage ?? ''] ?? ''
}
