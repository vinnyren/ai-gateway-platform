import { describe, expect, it } from 'vitest'

import { brandChannels, parseBrand } from './brand'
import { estimate } from './estimate'
import { parseReport } from './views/ops/probe'

describe('工作台', () => {
  it('将白牌短色码与常规色码转换为 Vean 可用的通道，并拒绝跨域路径', () => {
    expect(brandChannels('#00f')).toEqual({ hsl: '240 100% 50%', light: false })
    expect(brandChannels('#ffffff')).toEqual({ hsl: '0 0% 100%', light: true })
    expect(brandChannels('#000')).toEqual({ hsl: '0 0% 0%', light: false })
    expect(parseBrand({ logo: '/\\example.com/logo' }).logo).toBe('')
    expect(() => brandChannels('green')).toThrow()
  })
  it('试算的阶梯严格大于阈值，先合计再向上取整并加按次费', () => {
    const base = { input: 1, output: 2, cache_read: null, cache_write: null, reasoning: null }
    const price = {
      ...base,
      per_request: 3,
      tiers: [
        { ...base, when_input_tokens_gt: 50, input: 1000000 },
        { ...base, when_input_tokens_gt: 100, input: 2000000 }
      ]
    }
    expect(estimate(price, 50, 2)).toBe(4)
    expect(estimate(price, 51, 1)).toBe(55)
    expect(estimate(price, 101, 0)).toBe(205)
    for (const input of [null, -1, 0.5, NaN, Infinity, Number.MAX_SAFE_INTEGER]) {
      expect(estimate(price, input, 1)).toBeNull()
    }
  })
  it('版本差异、限流、缺少上游和演练结果不能标为通过，丢弃原始字段', () => {
    const base = {
      schema_version: 1,
      mode: 'live',
      provider: 'ARK',
      requested: 'glm-5.3',
      upstream: 'glm-5.3',
      case: 'json',
      reason: 'ok',
      http: 200,
      upstream_http: 200,
      pass: true,
      extra: 'sensitive'
    }
    const result = parseReport(
      [{}, { mode: 'dry_run' }, { upstream: 'glm-5.4' }, { upstream: null }, { http: 429 }]
        .map((row) => JSON.stringify({ ...base, ...row }))
        .join('\n')
    )
    expect(result.map((r) => r.status)).toEqual(['通过', '未运行', '版本不符', '版本未知', '额度或限流'])
    expect(JSON.stringify(result)).not.toContain('sensitive')
    const custom = { ...base, provider: 'VENDOR', requested: 'new-v2', upstream: 'new-v2' }
    expect(parseReport(JSON.stringify(custom))[0].title).toBe('VENDOR · new-v2')
    expect(() => parseReport('{}')).toThrow()
    expect(() => parseReport(JSON.stringify({ ...base, upstream: 'invalid value' }))).toThrow()
    expect(() => parseReport('x\n'.repeat(101))).toThrow()
  })
})
