import { describe, expect, it } from 'vitest'

import { DEFAULT_BRAND, parseBrand } from './brand'

describe('parseBrand', () => {
  it('空或非法输入回落到默认品牌', () => {
    expect(parseBrand(null)).toEqual(DEFAULT_BRAND)
    expect(parseBrand('x')).toEqual(DEFAULT_BRAND)
  })

  it('保留合法字段', () => {
    const brand = parseBrand({
      name: '星河智算',
      logo: '/brand/logo.svg',
      favicon: '/brand/favicon.png',
      primaryColor: '#0EA5E9',
      footerText: '© 2026 星河智算',
      icp: '京ICP备00000000号-1',
      links: [{ label: '服务条款', url: 'https://example.com/terms' }],
      supportEmail: 'support@example.com'
    })
    expect(brand.name).toBe('星河智算')
    expect(brand.logo).toBe('/brand/logo.svg')
    expect(brand.primaryColor).toBe('#0EA5E9')
    expect(brand.links).toEqual([{ label: '服务条款', url: 'https://example.com/terms' }])
  })

  it('拒绝外部图片、脚本链接与非法颜色', () => {
    const brand = parseBrand({
      logo: 'https://evil.example/logo.png',
      favicon: '//evil.example/x.ico',
      primaryColor: 'red; background: url(x)',
      links: [{ label: 'x', url: 'javascript:alert(1)' }, { label: '', url: 'https://a.example' }]
    })
    expect(brand.logo).toBe('')
    expect(brand.favicon).toBe('')
    expect(brand.primaryColor).toBe('')
    expect(brand.links).toEqual([])
  })
})
