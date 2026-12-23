import { expect, it } from 'vitest'
import { receiptDay, reportDay } from './reportDay'

it('按报表当地日期归属凌晨调用', () => {
  const instant = Date.parse('2026-12-20T18:39:00Z')
  expect(reportDay('Asia/Shanghai', instant)).toBe('2026-12-21')
  expect(reportDay('UTC', instant)).toBe('2026-12-20')
})

it('跨日时按计量时间归集，旧回执使用完成时间', () => {
  const end = Date.parse('2026-03-09T04:01:00Z') * 1e6
  const meteredAt = end - 120e9
  const row = { start: meteredAt, end }
  expect(receiptDay('America/New_York', { ...row, meteredAt })).toBe('2026-03-08')
  expect(receiptDay('America/New_York', row)).toBe('2026-03-09')
})
