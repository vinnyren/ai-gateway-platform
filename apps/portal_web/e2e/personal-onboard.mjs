// Local browser acceptance. Only explicit --real actions spend personal allowance.
import { chromium, expect } from '@playwright/test'
import { join } from 'node:path'
import { recordClick } from './record-click.mjs'
const action = process.argv[2]
const port = Number(process.env.E2E_PORT || 8890)
if (!Number.isInteger(port) || port < 1024 || port > 65535) throw Error('invalid local port')
const baseURL = `http://localhost:${port}`
const browser = await chromium.launch({
  channel: 'chrome',
  env: Object.fromEntries(Object.entries(process.env).filter(([k]) => !k.endsWith('_TEST_KEY')))
})
const shotDir = process.env.PERS_SHOTS
const role = '个人套餐管理'
const department = '个人编程实验室'
const project = '编程助手评估'
// Exercise a second, unregistered catalog on an isolated loopback instance.
const synthetic = process.argv.includes('--synthetic')
if (synthetic && (port === 8890 || process.argv.includes('--real'))) throw Error('isolated UI only')
const profiles = synthetic
  ? [
      { name: '研发甲', endpoint: 'https://models-a.example.org/plan/v1' },
      { name: '研发乙', endpoint: 'https://models-b.example.org/compat/v2' }
    ]
  : [
      { name: '火山编程套餐', env: 'ARK', endpoint: 'https://ark.cn-beijing.volces.com/api/coding/v3' },
      { name: '千帆个人套餐', env: 'QF', endpoint: 'https://qianfan.baidubce.com/v2/tokenplan/personal' }
    ]
const cases = synthetic
  ? ['z', 'other-model', 'new-preview', 'v'.repeat(53)].map((alias, i) => [
      alias,
      'unlisted/Chat-v' + (i + 1),
      i % 2,
      'custom-channel-' + i
    ])
  : [
      ['ark-1214', 'deepseek-v4-1-flash-1214', 0, 'volcano-ds'],
      ['ark-glm', 'glm-5.3', 0, 'volcano-glm'],
      ['ernie-preview', 'ernie-5.5-flash-preview', 1, 'baidu-preview'],
      ['ernie-light', 'ernie-light-dt-1.0', 1, 'baidu-light']
    ]
let page,
  stage = '',
  sensitive = false
const button = (name, container = page) => container.getByRole('button', { name, exact: true })
const dialog = () => page.getByRole('dialog')
const row = (text) => page.getByRole('row').filter({ hasText: text }).first()
const input = (label) => dialog().getByLabel(label)
const click = async (name, container = page) => button(name, container).click()
async function visit(path) {
  await page.goto('/admin/' + path)
  await page.locator('.workspace-body h1').first().waitFor()
  await page.waitForLoadState('networkidle')
}
async function login(user) {
  page = await browser.newPage({ baseURL, viewport: { width: 1480, height: 980 } })
  page.setDefaultTimeout(30000)
  page.on('console', recordClick)
  page.on('pageerror', (e) => console.log('pageerror', e.name))
  page.on('response', (r) => {
    if (r.status() >= 400) console.log('HTTP', r.status(), new URL(r.url()).pathname)
  })
  const landing = user === 'finance' ? '/admin/approvals' : '/admin/channels'
  await page.goto(landing)
  await click('员工登录')
  const shortcut = page.locator('button[value="' + user + '"]')
  await page.getByLabel('用户名').or(shortcut).first().waitFor()
  if (synthetic && !(await shortcut.count())) {
    await page.getByLabel('用户名').fill(user)
    await click('登录')
  } else await shortcut.click()
  await page.waitForURL(landing)
  await page.locator('.workspace-body h1').first().waitFor()
}
async function snap(name) {
  if (!shotDir || sensitive) return
  await page.waitForLoadState('networkidle')
  await page.screenshot({ animations: 'disabled', path: join(shotDir, name + '.png') })
}
async function submit(label = '提交') {
  await click(label, dialog())
  await expect(dialog()).toHaveCount(0, { timeout: 12000 })
}
async function setup() {
  await login('admin')
  await visit('channels')
  if (!(await button('新增个人渠道').count())) {
    await login('admin2')
    await visit('system/roles')
    stage = 'role'
    if (!(await row(role).count())) {
      await click('新建角色')
      await dialog().getByRole('textbox').nth(0).fill(role)
      await dialog().getByRole('textbox').nth(1).fill('personal_plans')
      for (const label of [
        '查看内部个人套餐配置与明细',
        '配置个人渠道、模型与路由',
        '使用个人套餐试调与 Playground'
      ]) {
        await dialog().getByText(label, { exact: true }).click()
      }
      await snap('01-role')
      await submit('保存')
    }
    stage = 'grant'
    await click('成员', row(role))
    await input('搜索账号').fill('admin')
    const candidate = dialog().getByText('admin', { exact: true }).first().locator('..')
    await candidate.waitFor()
    if (await button('添加', candidate).count()) await click('添加', candidate)
    await expect(candidate).toContainText('已是成员')
    await page.keyboard.press('Escape')
    await visit('channels')
    await expect(button('新增个人渠道')).toHaveCount(0)
    console.log('PASS grant by second administrator, manager cannot invoke')
    await login('admin')
    await visit('channels')
  }
  await expect(button('新增个人渠道')).toBeVisible()
  if (!(await page.getByText(profiles[0].name, { exact: true }).count())) await snap('02-empty')
  stage = 'department'
  await visit('departments')
  const dept = page.getByRole('navigation', { name: '部门树' }).getByText(department, { exact: true })
  if (!(await dept.count())) {
    await click('新建部门')
    await input('部门名称').fill(department)
    await submit('创建')
  }
  await dept.click()
  await page.waitForLoadState('networkidle')
  if (await button('开通实验渠道').count()) {
    await click('开通实验渠道')
    await dialog().getByRole('textbox').fill('仅本机编程使用')
    await submit()
  }
  await expect(button('关闭实验渠道')).toBeVisible()
  stage = 'employee'
  await page.waitForLoadState('networkidle')
  if (
    !(await row('套餐持有人').isVisible()) &&
    !(await row('套餐持有人')
      .waitFor({ timeout: 2200 })
      .then(() => true)
      .catch(() => false))
  ) {
    await click('添加员工')
    await click('填入本人账号 ID', dialog())
    await input('姓名').fill('套餐持有人')
    await submit('添加')
  }
  await expect(row('套餐持有人')).toBeVisible()
  stage = 'project'
  await page.getByText('项目', { exact: true }).first().click()
  await page.waitForLoadState('networkidle')
  if (!(await row(project).count())) {
    await click('新建项目')
    await input('项目名称').fill(project)
    await submit('创建')
  }
  await expect(row(project)).toBeVisible()
  await snap('03-scope')
  console.log('PASS department, owner and project')
}
async function run() {
  if (action === 'setup') return setup()
  if (action === 'pricing') return pricing()
  if (action === 'approval') return approval()
  await login('admin')
  if (action === 'channels') return connect()
  if (action === 'scope') return scope()
  if (action === 'probe') return probe()
  if (action === 'publish') return publish()
  if (action === 'play') return play()
  throw Error('unknown action')
}
try {
  await run()
} catch (e) {
  console.log('FAIL', stage, e.name)
  if (!sensitive) {
    console.log(e.message?.split('\n').slice(0, 5).join(' ').slice(0, 310))
    await snap('failed-' + action).catch(() => {})
    console.log(
      (
        await dialog()
          .innerText({ timeout: 500 })
          .catch(() => '')
      ).slice(-175)
    )
  }
  process.exitCode = 1
} finally {
  await browser.close()
}

async function connect() {
  await visit('channels')
  for (const profile of profiles) {
    const group = page.getByRole('region', { name: '内部渠道连接' })
    if (!(await group.getByText(profile.name, { exact: true }).count())) {
      stage = 'new ' + profile.name
      await click('新增个人渠道')
      await input('连接名称').fill(profile.name)
      await input('套餐端点').fill(profile.endpoint)
      await snap('04-endpoint-' + (profile.env ?? profile.name))
      const credential = synthetic ? 'test-credential' : process.env[profile.env + '_TEST_KEY']
      if (!credential) throw Error('missing test credential')
      sensitive = true
      await input('API 密钥').fill(credential)
      await submit('创建连接')
      sensitive = false
    }
    await expect(group.getByText(profile.name, { exact: true })).toBeVisible()
    console.log('PASS connection', profile.name)
  }
  await page.getByLabel('仅个人套餐').check()
  for (const [alias, model, idx, name] of cases) {
    if (await row(name).count()) continue
    stage = 'model ' + model
    const line = page.getByText(profiles[idx].name, { exact: true }).first().locator('../..')
    await click('添加模型', line)
    await input('上游模型 ID').fill(model)
    await input('模型别名').fill(alias)
    await input('渠道标识').fill(name)
    if (alias === cases.at(-1)[0]) await input('模型类型').selectOption('small_chat')
    await input('超时秒数').fill(idx === 0 ? '60' : '120')
    await snap('05-add-model')
    await submit('保存模型')
    await expect(row(name)).toContainText(model)
    console.log('PASS add model', model)
  }
  await snap('04-connections')
  if (synthetic) {
    stage = 'rotate'
    await button('轮换密钥').first().click()
    await expect(input('套餐端点')).toBeDisabled()
    await expect(input('API 密钥')).toHaveValue('')
    await input('API 密钥').fill('another-placeholder')
    await submit('保存新密钥')
    await expect(page.getByText(/已加密 v2/)).toHaveCount(1)
    console.log('PASS immutable endpoint and credential rotation')
  }
}
async function scope() {
  stage = 'token'
  await visit('gateway')
  await click('配置使用范围')
  await input('令牌名称').fill('内部编程测试')
  await expect(dialog().getByRole('checkbox')).toHaveCount(4)
  for (const box of await dialog().getByRole('checkbox').all()) await box.check()
  await snap('06-token')
  await submit('签发并绑定')
  await expect(page.getByText(/已授权 4 个模型/)).toBeVisible()
  console.log('PASS scoped employee test token')
}
async function pricing() {
  stage = 'cost publication'
  await login('admin')
  await visit('price-books')
  await click('提交新版本')
  await dialog()
    .locator('summary')
    .filter({ hasText: /渠道采购成本/ })
    .click()
  await button(/导入未定价的内部渠道/).click()
  for (const [, , , name] of cases) {
    const entry = dialog().locator('summary').filter({ hasText: name }).locator('..')
    await entry.getByLabel('输入单价', { exact: true }).fill('1')
    await entry.getByLabel('输出单价', { exact: true }).fill('3')
  }
  await snap('07-cost')
  await dialog().getByRole('textbox', { name: '原因' }).fill('个人编程参考成本，不增加销售单价')
  await submit()
  console.log('PASS request channel costs')
}
async function approval() {
  stage = 'approval'
  await login('finance')
  await visit('approvals')
  const line = row('个人编程参考成本')
  await expect(line).toContainText('个人编程参考成本')
  await snap('08-approve')
  await click('批准', line)
  await dialog().getByRole('textbox').fill('核对四条采购价及内部使用范围')
  await submit()
  console.log('PASS independent approval')
}

async function invoke(container, label, model) {
  if (!process.argv.includes('--real') || process.env.CI) throw Error('explicit --real required')
  const response = page.waitForResponse(
    (r) => r.url() === baseURL + '/api/v1/personal-plans/run' && r.request().method() === 'POST',
    { timeout: 165000 }
  )
  await click(label, container)
  const result = await response
  expect(result.status()).toBe(200)
  const { row: r, reply } = await result.json()
  console.log(
    'RESULT',
    r.model,
    r.http,
    r.error || 'ok',
    r.prompt,
    r.completion,
    r.amount,
    r.priceVersion,
    !!r.link
  )
  expect(r.model).toBe(model)
  expect(r.verified).toBe(true)
  expect(r.error).toBe('')
  expect(r.amount).toBeGreaterThan(0)
  expect(r.link).toBeTruthy()
  expect(!!reply).toBe(true)
  return r
}
async function probe() {
  await visit('channels')
  await page.getByLabel('仅个人套餐').check()
  for (const [, model, , name] of cases) {
    stage = 'test ' + model
    const record = row(name)
    if ((await record.innerText()).includes('已验证')) continue
    await invoke(record, '真实试调', model)
    await expect(record).toContainText('已验证')
  }
  await snap('09-verified')
}
async function publish() {
  await visit('catalog')
  await button(/内部个人套餐/).click()
  for (const [key, model] of cases) {
    stage = 'publish ' + model
    const entry = row('exp/' + key)
    await click('配置上架', entry)
    const listed = input('内部上架')
    if (synthetic) {
      await expect(listed).not.toBeChecked()
      await expect(listed).toBeDisabled()
      await page.keyboard.press('Escape')
      await expect(dialog()).toHaveCount(0)
      console.log('PASS unverified model blocked', model)
      continue
    }
    if (await listed.isChecked()) {
      await page.keyboard.press('Escape')
      continue
    }
    await listed.check()
    await input('最大输出 Token').fill('1024')
    await snap('10-listing')
    await submit('保存上架设置')
    console.log('PASS release', model)
  }
  await snap('11-catalog')
  if (synthetic) return
  await visit('routing')
  for (const [key, model] of cases) {
    stage = 'route ' + model
    const entry = row('exp/' + key)
    if (await button('编辑路由', entry).count()) continue
    await click('创建路由', entry)
    await dialog().getByRole('combobox').selectOption(key)
    await input('启用路由').check()
    await submit('保存路由')
    await expect(entry).toContainText('已启用')
    console.log('PASS route', model)
  }
  await snap('12-routes')
}
async function play() {
  await visit('gateway')
  const ui = page.getByRole('region', { name: 'Playground' })
  for (const [key, model] of cases) {
    if (process.env.ONLY && process.env.ONLY !== key) continue
    stage = 'play ' + model
    await ui.getByLabel('调用路由').selectOption('exp/' + key)
    await expect(ui).toContainText(model)
    await ui
      .getByLabel('提问')
      .fill('写一行 Python 代码，定义 triple(x) 返回 x 的三倍。只返回代码，不要执行。')
    await invoke(ui, '发送真实请求', model)
    await expect(ui.locator('pre')).toContainText('triple')
    await snap('13-' + key)
  }
}
