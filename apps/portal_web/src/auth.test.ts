import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { User } from 'oidc-client-ts'
import { rejectSession, restore, session } from './auth'

const removed = vi.hoisted(() => vi.fn())
vi.mock('oidc-client-ts', () => ({
  WebStorageStateStore: class {},
  UserManager: class {
    events = { addUserLoaded: vi.fn(), addUserSignedOut: vi.fn(), addSilentRenewError: vi.fn() }
    async getUser() {
      return { access_token: 'old', expired: false }
    }
    removeUser = removed
  }
}))

beforeEach(async () => {
  vi.stubGlobal('window', {
    sessionStorage: { getItem: () => 'staff', removeItem: vi.fn() },
    location: { origin: 'http://localhost' }
  })
  vi.stubGlobal('fetch', async () => Response.json({ staff_issuer: 'http://localhost/staff' }))
  await restore()
})
afterEach(() => {
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

it('拒绝当前身份时只清理该登录，显示重新登录入口', async () => {
  await rejectSession('Bearer old')
  expect(session.user).toBeNull()
  expect(session.realm).toBeNull()
  expect(window.sessionStorage.removeItem).toHaveBeenCalledWith('gw.realm')
  expect(removed).toHaveBeenCalledTimes(1)
})

it('请求未携带凭据或凭据已变更时保留新会话', async () => {
  await rejectSession(null)
  await rejectSession('Bearer previous')
  expect(session.user?.access_token).toBe('old')
  const rejection = rejectSession('Bearer old')
  session.user = { access_token: 'renewed' } as User
  await rejection
  expect(session.user?.access_token).toBe('renewed')
  expect(session.realm).toBe('staff')
  expect(removed).not.toHaveBeenCalled()
  expect(window.sessionStorage.removeItem).not.toHaveBeenCalled()
})
