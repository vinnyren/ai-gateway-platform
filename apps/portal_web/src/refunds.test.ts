import { describe, expect, it } from 'vitest'

import { refundableMicros } from './refunds'

const order = { id: 'o1', amount_micros: 100_000_000, paid_amount_micros: 100_000_000, refunded_micros: 0 }

describe('refundableMicros', () => {
  it('subtracts refunds still awaiting review on the same payment', () => {
    const refunds = [
      { payment_order_id: 'o1', status: 'requested', amount_micros: 60_000_000 },
      { payment_order_id: 'o1', status: 'rejected', amount_micros: 30_000_000 },
      { payment_order_id: 'o2', status: 'requested', amount_micros: 10_000_000 }
    ]
    expect(refundableMicros(order, refunds)).toBe(40_000_000)
  })

  it('counts approved refunds through refunded_micros and never goes negative', () => {
    expect(refundableMicros({ ...order, refunded_micros: 100_000_000 }, [])).toBe(0)
    expect(refundableMicros({ ...order, paid_amount_micros: null }, [])).toBe(100_000_000)
  })
})
