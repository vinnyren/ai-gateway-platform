// 仅由 tools/e2e/iam/run.sh 驱动，凭据来自临时目录。
import { chromium, expect } from '@playwright/test'
import { createHmac } from 'node:crypto'
import { readFileSync } from 'node:fs'
import assert from 'node:assert/strict'

const read = (name) => readFileSync(process.env.IAM_LAB + '/' + name, 'utf8').trim()
const profiles = JSON.parse(read('profiles'))
const base = 'http://127.0.0.1:38132'
const main = 'https://127.0.0.1:38143'
const browser = await chromium.launch({ channel: 'chrome' })
const button = (page, name) => page.getByRole('button', { name, exact: true })
const totp = (key, offset = 0) => {
  const counter = Buffer.alloc(8)
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000) + offset))
  const hash = createHmac('sha1', key).update(counter).digest()
  return ((hash.readUInt32BE(hash[19] & 15) & 0x7fffffff) % 1000000).toString().padStart(6, '0')
}
const request = (token, path, data) =>
  fetch(base + '/api/v1' + path, {
    headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
    method: data ? 'POST' : 'GET',
    body: JSON.stringify(data)
  })
const call = async (...params) => {
  const resp = await request(...params)
  assert(resp.ok, params[1] + ' ' + resp.status)
  return resp.status !== 204 ? resp.json() : null
}

async function login(realm, username, offset = 0) {
  const person = profiles[realm][username]
  const page = await browser.newPage({ ignoreHTTPSErrors: true, locale: 'zh-CN' })
  page.setDefaultTimeout(12000)
  await page.goto(base + '/admin/system/accounts')
  await button(page, { staff: '员工登录', customer: '登录 / 注册', recovery: '双人应急登录' }[realm]).click()
  await page.locator('#username').fill(realm === 'customer' ? username + '@example.invalid' : username)
  await page.locator('#password').fill(person.password)
  const response = page.waitForResponse(
    (r) => r.url().endsWith('/openid-connect/token') && r.request().method() === 'POST'
  )
  await page.locator('#kc-login').click()
  if (realm !== 'customer') {
    const code = page.locator('[name=otp]')
    await code.waitFor()
    if (realm === 'staff' && username === 'alice' && offset === 0) {
      await code.fill('9999999')
      await page.locator('#kc-login').click()
      await expect(code).toBeVisible()
    }
    await code.fill(totp(person.otp, offset))
    await page.locator('#kc-login').click()
  }
  const token = (await (await response).json()).access_token
  const claims = JSON.parse(Buffer.from(token.split('.')[1], 'base64url'))
  console.log('已换取授权码令牌', realm, 'AMR', claims.amr, 'SID', !!claims.sid)
  if (realm !== 'recovery') {
    const me = await call(token, '/me')
    assert.equal(me.realm, realm)
    if (realm === 'customer') assert.deepEqual(me.platform_roles, [])
    else assert(me.platform_roles.includes('platform_admin'))
    await page.getByRole('button', { name: /^设备/ }).waitFor()
  } else {
    await button(page, '申请应急访问').waitFor()
  }
  return { page, token }
}

async function run() {
  const { page, token } = await login('staff', 'alice')
  await button(page, '设备').click()
  const panel = page.getByRole('dialog', { name: '会话与设备' })
  await expect(panel).toContainText('已验证多因素')
  await button(panel, '信任当前设备').click()
  await expect(panel).toContainText('当前设备 · 可信')
  await button(panel, '撤销信任').click()
  await expect(panel).toContainText('当前设备 · 未确认')
  await page.keyboard.press('Escape')
  const peer = await login('staff', 'alice', 1)
  await button(page, '设备').click()
  await button(panel, '远程下线').click()
  await button(page, '确认下线').click()
  await expect(button(panel, '远程下线')).toHaveCount(0)
  assert.equal((await request(peer.token, '/me')).status, 401)
  await page.keyboard.press('Escape')
  const other = await login('staff', 'bob')
  await login('customer', 'alice')
  console.log('会话信任、撤销、跨设备下线、客户独立身份通过')
  await directory(page, token)
  await logout(other, token)
  await recover()
}
try {
  await run()
} finally {
  await browser.close()
}

async function directory(page, token) {
  const dan = profiles.staff.dan.id
  const tag = 'verify' + Date.now()
  const dept = await call(token, '/departments', { name: tag })
  const scim = async (url, method, body) => {
    const r = await fetch('https://127.0.0.1:38135/Users' + url, {
      headers: { Authorization: 'Bearer ' + read('scim-token'), 'Content-Type': 'application/scim+json' },
      method,
      body: JSON.stringify(body)
    })
    assert(r.ok, 'scim ' + r.status)
    return r.status === 204 ? null : r.json()
  }
  const record = await scim('', 'POST', {
    schemas: ['urn:ietf:params:scim:schemas:core:2.0:User'],
    externalId: dan,
    active: true,
    userName: tag,
    displayName: '联调员工'
  })
  const patch = async (value) =>
    scim('/' + record.id, 'PATCH', {
      schemas: ['urn:ietf:params:scim:api:messages:2.0:PatchOp'],
      Operations: [{ op: 'replace', value }]
    })
  await page.goto(base + '/admin/employees')
  await page.getByText('目录增量同步', { exact: true }).click()
  const form = page.locator('details').filter({ hasText: '目录增量同步' })
  await form.getByLabel('目录来源').selectOption('LDAP')
  await form.getByLabel('目录用户标识').fill(read('frank'))
  await button(form, '读取目录资料').click()
  await expect(form.getByLabel('员工姓名')).toHaveValue('frank')
  await form.getByLabel('归属部门').selectOption({ label: tag })
  await button(form, '预览变更').click()
  await button(form, '确认同步').click()
  await expect(form).toContainText('已新建')
  await ldapLogin()
  await form.getByLabel('目录来源').selectOption('SCIM')
  await form.getByLabel('目录用户标识').fill(record.id)
  await button(form, '读取目录资料').click()
  await expect(form.getByLabel('账号 ID')).toHaveValue(dan)
  await form.getByLabel('归属部门').selectOption({ label: tag })
  await button(form, '预览变更').click()
  await button(form, '确认同步').waitFor()
  await patch({ displayName: '联调员工二' })
  await button(form, '确认同步').click()
  await expect(form).toContainText('目录已变化')
  await button(form, '读取目录资料').click()
  await expect(form.getByLabel('员工姓名')).toHaveValue('联调员工二')
  await button(form, '预览变更').click()
  await button(form, '确认同步').click()
  await expect(form).toContainText('已新建')
  const employee = (await call(token, '/departments/' + dept.id + '/employees')).find(e => e.idp_subject === dan)
  await call(token, '/departments/' + dept.id + '/tokens', { alias: tag, employee_id: employee.id })
  const active = await login('staff', 'dan')
  await patch({ active: false })
  await button(form, '读取目录资料').click()
  await expect(form.getByLabel('用工关系')).toHaveValue('false')
  await button(form, '预览变更').click()
  await expect(form).toContainText('将吊销 1 个令牌')
  await button(form, '确认同步').click()
  await expect(form).toContainText('已离职停用')
  assert.equal((await request(active.token, '/me')).status, 401)
  await form.getByLabel('目录用户标识').fill('not-found')
  await button(form, '读取目录资料').click()
  await expect(form).toContainText('读取失败')
  await expect(button(form, '预览变更')).toBeDisabled()
  console.log('Keycloak 目录读取、SCIM HTTPS 预览冲突、建档、离职撤销令牌和会话、失败提示通过')
}

async function admin(issuer = main) {
  const r = await fetch(issuer + '/realms/master/protocol/openid-connect/token', {
    method: 'POST',
    body: new URLSearchParams({
      grant_type: 'password',
      client_id: 'admin-cli',
      username: 'lab',
      password: read('password')
    })
  })
  assert(r.ok)
  const { access_token } = await r.json()
  return async (method, path, data) => {
    const response = await fetch(issuer + '/admin/realms/staff' + path, {
      method,
      headers: { Authorization: 'Bearer ' + access_token, 'Content-Type': 'application/json' },
      body: JSON.stringify(data)
    })
    assert(response.ok, 'Keycloak admin ' + response.status)
  }
}
async function logout(other, token) {
  const update = await admin()
  await update('POST', '/users/' + profiles.staff.bob.id + '/logout')
  await expect.poll(async () => (await request(other.token, '/me')).status).toBe(401)
  assert.equal((await request(token, '/me')).status, 200)
  console.log('Keycloak 强制注销后门户拒绝原令牌，其他员工仍可访问')
}
async function dialog(page, label, reason) {
  await button(page, label).click()
  const modal = page.getByRole('dialog', { name: label })
  if (reason) await modal.getByLabel('故障或演练原因').fill(reason)
  await button(modal, '提交').click()
  await expect(modal).not.toBeVisible()
}
async function recover() {
  const update = await admin()
  await update('PUT', '', { enabled: false })
  try {
    const authURL =
      main +
      '/realms/staff/protocol/openid-connect/auth?' +
      new URLSearchParams({
        client_id: 'portal-web',
        redirect_uri: base + '/auth/callback',
        response_type: 'code',
        scope: 'openid',
        code_challenge_method: 'S256',
        code_challenge: 'A'.repeat(43)
      })
    const down = await fetch(authURL)
    assert(!down.ok, '主身份域仍接受新登录')
    console.log('主身份域登录受阻', down.status)
    const a = await login('recovery', 'alice')
    const b = await login('recovery', 'bob')
    const check = async (user, expected) =>
      assert.equal((await request(user.token, '/staff/accounts')).status, expected)
    await check(a, 403)
    await dialog(a.page, '申请应急访问', '隔离身份域故障演练')
    const item = (await call(a.token, '/recovery')).grants[0]
    assert.equal((await request(a.token, '/recovery/' + item.id + '/approve', {})).status, 403)
    await dialog(b.page, '批准应急访问')
    await check(a, 200)
    await check(b, 403)
    await expect(a.page.getByRole('button', { name: '申请应急访问' })).toHaveCount(0)
    assert((await call(a.token, '/recovery')).active)
    await dialog(b.page, '终止申请')
    await check(a, 403)
    await call(a.token, '/recovery', { reason: '复核人退出后自动撤权' })
    const grant = (await call(a.token, '/recovery')).grants[0]
    assert(Date.parse(grant.expires_at) <= Date.now() + 600000)
    await call(b.token, '/recovery/' + grant.id + '/approve', {})
    await check(a, 200)
    const backup = await admin('https://127.0.0.1:38144')
    await backup('POST', '/users/' + profiles.recovery.bob.id + '/logout')
    await expect.poll(async () => (await request(a.token, '/staff/accounts')).status).toBe(403)
    console.log('独立备用身份源双人 MFA、拒绝自批、仅限申请会话、主动终止与复核人退出撤权通过')
  } finally {
    await (
      await admin()
    )('PUT', '', { enabled: true })
  }
}
async function ldapLogin() {
  const page = await browser.newPage({ ignoreHTTPSErrors: true })
  page.setDefaultTimeout(12000)
  await page.goto(base + '/admin')
  await button(page, '员工登录').click()
  await page.locator('#username').fill('frank')
  await page.locator('#password').fill(read('ldap-user'))
  await page.locator('#kc-login').click()
  const secret = await page.locator('[name="totpSecret"]').inputValue()
  const token = page.waitForResponse(
    (r) => r.url().endsWith('/openid-connect/token') && r.request().method() === 'POST'
  )
  await page.locator('[name=totp]').fill(totp(secret))
  await page.locator('[name=userLabel]').fill('iam')
  await page.locator('[type=submit]').first().click()
  const access = (await (await token).json()).access_token
  const claims = JSON.parse(Buffer.from(access.split('.')[1], 'base64url'))
  console.log('LDAP 首次注册', claims.amr)
  assert.equal((await request(access, '/me')).status, 403)
  await button(page, '重新验证登录').click()
  await page.locator('#password').waitFor()
  if (
    await page
      .locator('#username')
      .isEditable({ timeout: 500 })
      .catch(() => false)
  )
    await page.locator('#username').fill('frank')
  await page.locator('#password').fill(read('ldap-user'))
  await page.locator('#kc-login').click()
  const verified = page.waitForResponse(
    (r) => r.url().endsWith('/openid-connect/token') && r.request().method() === 'POST'
  )
  await page.locator('[name=otp]').fill(totp(secret, 1))
  await page.locator('#kc-login').click()
  const me = await call((await (await verified).json()).access_token, '/me')
  assert.equal(me.subject, read('frank'))
  assert.equal(me.platform_roles.length, 0)
  assert(me.permissions.includes('token:issue_own'))
  await expect(page.getByRole('heading', { name: '开发者工作台' })).toBeVisible()
  await expect(page.getByLabel('首次调用清单')).toBeVisible()
  await expect(button(page, '签发令牌')).toBeVisible()
  await expect(button(page, '设为部门管理员')).toHaveCount(0)
  await expect(page.locator('a[href*="/admin/system/"]')).toHaveCount(0)
  await expect(page.getByText('部门管理员', { exact: true })).toHaveCount(0)
  console.log('LDAP 用户口令和二次认证、绑定主体及无平台角色通过')
}
