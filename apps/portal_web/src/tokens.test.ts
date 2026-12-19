import { describe, expect, it } from 'vitest'

import { EXPIRY_OPTIONS, expiresAt, formatExpiry } from './tokens'

describe('token expiry', () => {
  it('turns a preset into an absolute time', () => {
    const now = new Date('2026-12-19T00:00:00Z')
    expect(expiresAt('30', now)).toBe('2027-01-18T00:00:00.000Z')
    expect(expiresAt('0', now)).toBeNull()
    expect(EXPIRY_OPTIONS[0].value).toBe('0')
  })

  it('shows tokens without expiry as long-lived', () => {
    expect(formatExpiry(null)).toBe('长期')
    expect(formatExpiry('2027-01-18T00:00:00Z')).not.toBe('长期')
  })
})
