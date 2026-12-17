import { describe, expect, it } from 'vitest'

import { parseAmount, toYuanInput } from './money'

describe('parseAmount', () => {
  it('parses yuan to micros', () => {
    expect(parseAmount('12.5')).toBe(12_500_000)
    expect(parseAmount('  ')).toBeUndefined()
    expect(parseAmount('1.234')).toBeNull()
  })
  it('rejects zero and negatives unless allowed', () => {
    expect(parseAmount('0')).toBeNull()
    expect(parseAmount('0', { allowZero: true })).toBe(0)
    expect(parseAmount('-3')).toBeNull()
    expect(parseAmount('-3.01', { allowNegative: true })).toBe(-3_010_000)
  })
  it('formats back', () => {
    expect(toYuanInput(12_500_000)).toBe('12.50')
    expect(toYuanInput(3_000_000)).toBe('3')
    expect(toYuanInput(null)).toBe('')
  })
})
