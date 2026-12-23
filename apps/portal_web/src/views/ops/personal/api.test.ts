import { describe, expect, it, vi } from 'vitest'
import { available, money, reason, type Receipt, type Config } from './api'

vi.mock('../../../auth', () => ({ accessToken: () => undefined }))

describe('内部渠道与模型可用性', () => {
  it('只有试调通过、已上架、渠道启用三者都满足才可选', () => {
    for (const checked of [null, 1])
      for (const listed of [false, true])
        for (const enabled of [false, true]) {
          const cfg: Config = {
            revision: 1,
            connections: [],
            routes: {},
            priceVersion: 3,
            routeVersion: 2,
            channels: {
              a: {
                connectionId: 'c',
                credentialVersion: 1,
                mine: true,
                id: 'id',
                name: 'live-a',
                ready: enabled,
                enabled,
                timeout: 90,
                rpm: 3,
                endpoint: 'fixed'
              }
            },
            models: {
              a: {
                provider: 'ARK',
                priced: true,
                release: 1,
                available: true,
                title: 'A',
                model: 'glm-5.3',
                limit: 1024,
                inputRate: 1,
                outputRate: 1,
                checked,
                listed
              }
            }
          }
          expect(available(cfg, 'a')).toBe(!!checked && listed && enabled)
          expect(available(cfg, 'unlisted')).toBe(false)
        }
  })
  it('无回执的金额与零价分开显示', () => {
    expect(money(null)).toBe('待核对')
    expect(money(0)).toBe('¥0.000000')
    expect(money(333)).toBe('¥0.000333')
  })
  it('识别超时、截断与版本不匹配', () => {
    const status = (error: string, finish = '') => reason({ error, finish, end: 100 } as Receipt)
    expect(status('timeout')).toContain('超时')
    expect(status('version')).toContain('已阻止')
    expect(status('', 'length')).toContain('上限')
    expect(status('', 'stop')).toBe('成功')
  })
})
