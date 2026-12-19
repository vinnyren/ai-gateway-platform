import type { Schemas } from './api/client'

// 对照 gw_domain.pricing.compute_amount，只估算普通输入和输出，末尾统一向上取整到微元。
export function estimate(price: Schemas['SellPriceOut'], input: number | null, output: number | null) {
  const valid = (v: number | null): v is number => v !== null && Number.isSafeInteger(v) && v >= 0
  if (!valid(input) || !valid(output)) return null
  const tier = price.tiers.filter((t) => input > t.when_input_tokens_gt).at(-1) ?? price
  if (![tier.input, tier.output, price.per_request].every(valid)) return null
  const scaled = BigInt(input) * BigInt(tier.input) + BigInt(output) * BigInt(tier.output)
  const total = (scaled + 999999n) / 1000000n + BigInt(price.per_request)
  return total > BigInt(Number.MAX_SAFE_INTEGER) ? null : Number(total)
}
