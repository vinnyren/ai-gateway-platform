import { describe, expect, it } from 'vitest'

import { parseAmount, parseUsageAmount, toYuanInput } from './money'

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

it('渠道日预算支持微元精度，支付金额的精度不变',()=>{
  expect(parseUsageAmount('0.000001')).toBe(1)
  expect(parseUsageAmount('12.000778')).toBe(12000778)
  expect(parseUsageAmount('')).toBeUndefined()
  for(const s of ['0','0.0000001','-1','1e2','1000000000.000001'])expect(parseUsageAmount(s)).toBeNull()
  expect(parseAmount('0.000001')).toBeNull()
})
