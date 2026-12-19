import { describe, expect, it } from 'vitest'
import { blankPrice, fromBook, problem, toBook, validPrice, type Book } from './priceForm'

const usd = {
  currency: 'USD', input: 2010000, output: 7000000,
  cache_read: 0, cache_write: null, reasoning: 3200000, per_request: 7,
  tiers: [{ when_input_tokens_gt: 20000, input: 3000000, output: 10000000 }]
}
const book: Book = {
  fx_rates: { USD: 7100000 },
  tiers: { standard: 1000000, vip: 850000 },
  models: { chat: { base_cost: usd, ratio_ppm: 1234567 } },
  channels: { primary: { model: 'chat', cost: usd } },
  exclusive: { customer: { chat: { ...usd, currency: 'CNY' } } },
  billing: { failure: 'with_output', rounding: 'down' },
  points: { points_per_yuan: 120, rounding: 'up' }
}

describe('价目编辑器', () => {
  it('保留计费设置、缺省价格、零价、阶梯及专属价，编辑副本不污染已发布版本', () => {
    const draft = fromBook(book)
    expect(problem(draft)).toBe('')
    expect(toBook(draft)).toEqual(book)
    draft.models[0].base_cost.input = 1
    expect(book.models!.chat.base_cost.input).toBe(2010000)
    expect(draft.channels[0].cost.input).toBe(2010000)
  })
  it('拒绝重复名称和未配置汇率的币种，避免覆盖其他模型', () => {
    const draft = fromBook(book)
    draft.models.push({ ...draft.models[0], added: true })
    expect(problem(draft)).toContain('重复')
    draft.models[1].name = 'new'
    expect(toBook(draft).models!.new).not.toHaveProperty('added')
    draft.fx = []
    expect(problem(draft)).toContain('汇率')
  })
  it('拒绝负价或重复阶梯，允许显式免费', () => {
    expect(validPrice(blankPrice())).toBe(true)
    expect(validPrice({ ...usd, cache_read: -1 })).toBe(false)
    expect(validPrice({ ...usd, tiers: [...usd.tiers, ...usd.tiers] })).toBe(false)
  })
  it('必须保留标准价格等级和客户专属模型', () => {
    const draft = fromBook(book)
    draft.levels = []
    expect(problem(draft)).toContain('standard')
    const other = fromBook(book)
    other.models = []
    expect(problem(other)).toContain('专属价')
  })
})
