import { describe, expect, it } from 'vitest'

import { formatCidrs, parseCidrs } from './cidrs'

describe('cidrs', () => {
  it('splits on commas, spaces and newlines', () => {
    expect(parseCidrs(' 10.0.0.0/8,  192.168.1.10\n2001:db8::/32，1.2.3.4、5.6.7.8 ')).toEqual([
      '10.0.0.0/8',
      '192.168.1.10',
      '2001:db8::/32',
      '1.2.3.4',
      '5.6.7.8'
    ])
    expect(parseCidrs('   ')).toEqual([])
  })

  it('shows an empty whitelist as unrestricted', () => {
    expect(formatCidrs([])).toBe('不限')
    expect(formatCidrs(undefined)).toBe('不限')
    expect(formatCidrs(['10.0.0.0/8', '::1/128'])).toBe('10.0.0.0/8、::1/128')
  })
})
