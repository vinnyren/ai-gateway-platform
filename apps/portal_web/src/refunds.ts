/** 原路退款：一笔线上支付还能退多少 = 实收 − 已退 − 待审核的退款申请（与服务端 request_refund 同口径）。 */
export interface RefundableOrder {
  id: string
  amount_micros: number
  paid_amount_micros?: number | null
  refunded_micros: number
}

export interface PendingRefund {
  payment_order_id?: string | null
  status: string
  amount_micros: number
}

export function refundableMicros(order: RefundableOrder, refunds: readonly PendingRefund[]): number {
  const paid = order.paid_amount_micros || order.amount_micros
  const pending = refunds
    .filter(r => r.payment_order_id === order.id && r.status === 'requested')
    .reduce((sum, r) => sum + r.amount_micros, 0)
  return Math.max(0, paid - order.refunded_micros - pending)
}
