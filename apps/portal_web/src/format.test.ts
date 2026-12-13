import { describe, expect, it } from 'vitest'

import { formatMicros, formatTokens, formatUnitPrice, parseYuan } from './format'

describe('format', () => {
  it('formats micros as yuan without rounding away sub-fen amounts', () => {
    expect(formatMicros(1_234_500_000)).toBe('¥1,234.50')
    expect(formatMicros(1)).toBe('¥0.000001')
    expect(formatMicros(-2_500_000)).toBe('-¥2.50')
    expect(formatUnitPrice(3_000_000)).toBe('¥3.00 / 百万 token')
  })

  it('parses yuan input into whole micros', () => {
    expect(parseYuan('50')).toBe(50_000_000)
    expect(parseYuan(' 0.01 ')).toBe(10_000)
    expect(parseYuan('12.5')).toBe(12_500_000)
    for (const bad of ['', '0', '0.00', '1.234', '-1', '1e3', 'abc']) {
      expect(parseYuan(bad)).toBeNull()
    }
  })

  it('abbreviates round token counts', () => {
    expect(formatTokens(128_000)).toBe('128K')
    expect(formatTokens(1_000_000)).toBe('1M')
    expect(formatTokens(1500)).toBe('1,500')
    expect(formatTokens(null)).toBe('—')
  })
})
