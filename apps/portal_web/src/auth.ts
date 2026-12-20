/**
 * OIDC 登录（授权码＋PKCE，ADR-0011）。员工走 staff realm，客户走 customer realm，
 * 两个 realm 共用公开客户端 portal-web；issuer 与客户端 id 在启动时从 /api/v1/web-config 读取。
 * 令牌只放在 sessionStorage：关闭标签页即需重新登录。
 */
import { reactive } from 'vue'
import { UserManager, WebStorageStateStore } from 'oidc-client-ts'
import type { User } from 'oidc-client-ts'

import type { components } from './api/schema'

export type Realm = 'staff' | 'customer' | 'recovery'

export type WebConfig = components['schemas']['WebConfigOut']

const REALM_KEY = 'gw.realm'

export const session = reactive<{ realm: Realm | null; user: User | null; ready: boolean }>({
  realm: null,
  user: null,
  ready: false
})

let config: Promise<WebConfig> | null = null

export function webConfig(): Promise<WebConfig> {
  config ??= fetch('/api/v1/web-config').then(r => {
    if (!r.ok) throw new Error(`web-config ${r.status}`)
    return r.json() as Promise<WebConfig>
  })
  return config
}

const managers = new Map<Realm, UserManager>()

async function manager(realm: Realm): Promise<UserManager> {
  const existing = managers.get(realm)
  if (existing) return existing
  const cfg = await webConfig()
  const authority = realm === 'recovery' ? cfg.recovery_issuer : realm === 'staff' ? cfg.staff_issuer : cfg.customer_issuer
  if (!authority) throw new Error('客户登录未开放')
  const origin = window.location.origin
  const created = new UserManager({
    authority,
    client_id: cfg.client_id,
    redirect_uri: `${origin}/auth/callback`,
    post_logout_redirect_uri: `${origin}/`,
    response_type: 'code',
    scope: 'openid profile email',
    userStore: new WebStorageStateStore({ store: window.sessionStorage }),
    stateStore: new WebStorageStateStore({ store: window.sessionStorage }),
    automaticSilentRenew: true
  })
  created.events.addUserLoaded(user => {
    session.user = user
  })
  created.events.addUserSignedOut(() => {
    session.user = null
  })
  created.events.addSilentRenewError(() => {
    session.user = null
  })
  managers.set(realm, created)
  return created
}

/** 启动时恢复上次的登录（同一标签页内刷新不需要重新登录）。 */
export async function restore(): Promise<void> {
  const realm = window.sessionStorage.getItem(REALM_KEY) as Realm | null
  try {
    if (realm === 'staff' || realm === 'customer' || realm === 'recovery') {
      const user = await (await manager(realm)).getUser()
      if (user && !user.expired) {
        session.realm = realm
        session.user = user
      }
    }
  } finally {
    session.ready = true
  }
}

export async function login(realm: Realm, returnTo: string, reauthenticate = false): Promise<void> {
  window.sessionStorage.setItem(REALM_KEY, realm)
  await (await manager(realm)).signinRedirect({ state: { returnTo }, prompt: reauthenticate ? 'login' : undefined })
}

/** /auth/callback：用授权码换令牌，返回登录前所在的页面。 */
export async function completeLogin(): Promise<string> {
  const realm = window.sessionStorage.getItem(REALM_KEY) as Realm | null
  if (realm !== 'staff' && realm !== 'customer' && realm !== 'recovery') throw new Error('登录状态已失效，请重新登录')
  const user = await (await manager(realm)).signinRedirectCallback()
  session.realm = realm
  session.user = user
  const state = user.state as { returnTo?: string } | undefined
  // 只接受站内路径，防止开放重定向
  const target = state?.returnTo
  return target && target.startsWith('/') && !target.startsWith('//') ? target : '/'
}

// In-flight requests from an older login must never invalidate a newer session.
export async function rejectSession(authorization: string | null): Promise<void> {
  const { realm, user } = session
  if (!realm || !user || authorization !== 'Bearer ' + user.access_token) return
  const oidc = await manager(realm)
  if (session.user !== user || session.realm !== realm) return
  session.user = null
  session.realm = null
  window.sessionStorage.removeItem(REALM_KEY)
  await oidc.removeUser()
}

export async function logout(): Promise<void> {
  const realm = session.realm
  session.user = null
  session.realm = null
  window.sessionStorage.removeItem(REALM_KEY)
  if (realm) await (await manager(realm)).signoutRedirect()
}

export function accessToken(): string | undefined {
  const user = session.user
  return user && !user.expired ? user.access_token : undefined
}
