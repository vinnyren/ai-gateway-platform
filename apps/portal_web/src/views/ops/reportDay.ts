import type { Receipt } from './personal/api'

export function reportDay(timeZone: string, ms: number) {
  return new Intl.DateTimeFormat('sv-SE', { timeZone }).format(ms)
}

// ClickHouse occurrence time is fixed before the worker acknowledges the write.
export function receiptDay(timeZone: string, row: Pick<Receipt, 'start' | 'end' | 'meteredAt'>) {
  return reportDay(timeZone, (row.meteredAt ?? row.end ?? row.start) / 1e6)
}
