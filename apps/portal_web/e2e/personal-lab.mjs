// Run on the owner's demo only. No snapshots of cookies, headers, session state or prompt bodies.
import { chromium, expect } from '@playwright/test'
import { homedir } from 'node:os'
import { pathToFileURL } from 'node:url'
import { join } from 'node:path'

const baseURL = 'http://localhost:8890'
const shortcut = pathToFileURL(
  join(homedir(), '.local/share/ai-gateway-platform/unified/打开内部 Playground.html')
)
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome' })
const page = await browser.newPage({ baseURL, viewport: { width: 1440, height: 1000 } })
const btn = (name, parent = page) => parent.getByRole('button', { name, exact: true })
const tab = (name) => btn(name, page.locator('.live nav')).click()
const wait = (path) =>
  page.waitForResponse((r) => r.url() === baseURL + '/demo/internal' + path, { timeout: 150000 })
const snap = async (name) => {
  if (!process.env.LAB_SHOTS) return
  if (!name.startsWith('mobile')) await page.evaluate(() => scrollTo(0, 0))
  await page.screenshot({
    path: join(process.env.LAB_SHOTS, name + '.png'),
    fullPage: !name.startsWith('mobile')
  })
}
async function login(p, username) {
  await p.goto(shortcut.href)
  await p.waitForURL((url) => url.origin === baseURL)
  await btn(username === 'demo' ? '登录 / 注册' : '员工登录', p).click()
  await p.locator('button[value="' + username + '"]').click()
}
async function save(button) {
  const res = wait('/configure')
  await btn(button).click()
  const r = await res
  expect(r.status()).toBe(200)
  await page.getByText('保存成功', { exact: false }).waitFor()
  return r.json()
}
async function navigateBack() {
  const response = wait('')
  await page.goBack()
  expect((await response).status()).toBe(200)
  await page.locator('.live form').waitFor()
}

async function denied(username) {
  const user = await browser.newPage({ baseURL })
  user.setDefaultTimeout(8000)
  const menus = user.waitForRequest(
    (r) => r.url() === baseURL + '/api/v1/console/menus' && !!r.headers().authorization
  )
  await login(user, username)
  const request = await menus
  await expect(user.locator('.live')).toHaveCount(0)
  // Even a holder of this browser tab must have the internal admin role.
  const status = await user.evaluate(async (auth) => {
    const token = sessionStorage.getItem('lab-owner')
    if (!token) return 0
    const resp = await fetch('/demo/internal', { headers: { 'X-Lab-Owner': token, Authorization: auth } })
    return resp.status
  }, request.headers().authorization)
  expect(status).toBe(403)
  await user.close()
}
try {
  page.setDefaultTimeout(10000)
  await denied('demo')
  await denied('ops')
  const first = wait('')
  await login(page, 'admin')
  const r = await first
  expect(r.status()).toBe(200)
  const initial = await r.json()
  expect(initial.busy).toBe(false)
  expect(initial.ready).toBe(true)
  const headers = { Authorization: r.request().headers().authorization }
  expect((await page.request.get(baseURL + '/demo/internal', { headers })).status()).toBe(403)
  const publicCall = (data) =>
    page.request.post(baseURL + '/v1/chat/completions', {
      headers: { Authorization: 'Bearer demo-invalid' },
      data
    })
  expect((await publicCall({ model: 'exp/ark-1214' })).status()).toBe(400)
  for (const model of ['exp/ark-1214', 'glm-5.3', 'probe/ernie-light']) {
    expect((await publicCall({ model, messages: [{ role: 'user', content: 'demo' }] })).status()).toBe(403)
  }
  expect(
    Object.values(initial.config.models)
      .map((m) => m.model)
      .sort()
  ).toEqual(['deepseek-v4-1-flash-1214', 'ernie-5.5-flash-preview', 'ernie-light-dt-1.0', 'glm-5.3'])
  await expect(page.getByLabel('调用路由').locator('option:enabled')).toHaveCount(4)
  expect(await page.evaluate(() => location.hash === '' && !!sessionStorage.getItem('lab-owner'))).toBe(true)
  // Explicit opt-in for real programming requests. Never submit them in CI.
  if (process.argv.includes('--send-four') && !process.env.CI) {
    for (const [route, mapping] of Object.entries(initial.config.routes)) {
      await page.getByLabel('调用路由').selectOption(route)
      await page
        .locator('.live textarea')
        .fill('请只输出一行能返回整数平方的 Python 函数代码，函数名 square。不要运行命令。')
      const response = wait('/run')
      await btn('发送真实请求').click()
      const { row, reply } = await (await response).json()
      expect(row.error).toBe('')
      expect(row.model).toBe(initial.config.models[mapping.alias].model)
      expect(reply.includes('square')).toBe(true)
      await expect(page.locator('.live pre')).toContainText('square')
    }
  }
  const refreshed = wait('')
  await btn('刷新记录').click()
  const { history } = await (await refreshed).json()
  await page.locator('.live tbody tr').first().waitFor()
  await snap('playground')
  for (const [alias, model] of Object.entries(initial.config.models)) {
    const plays = history.filter((row) => row.alias === alias && !row.error && row.action === 'play')
    expect(plays.length).toBeGreaterThan(0)
    expect(history.some((row) => row.alias === alias && row.action === 'test' && !row.error)).toBe(true)
    expect(plays[0].model).toBe(model.model)
  }
  for (const [i, row] of history.entries()) {
    expect(row.link).toMatch(/^[a-f0-9]{32}$/)
    while (i >= (await page.locator('.live tbody tr').count())) await btn('加载更多').click()
    await btn('查看明细', page.locator('.live tbody tr').nth(i)).click()
    const detail = page.getByTestId('live-detail')
    await expect(detail).toContainText(row.id)
    if (!row.error) {
      expect(row.verified).toBe(true)
      expect(row.http).toBe(200)
      expect(row.amount).toBe(Math.ceil((row.prompt * row.inputRate + row.completion * row.outputRate) / 1e6))
      await expect(detail).toContainText('¥' + (row.amount / 1e6).toFixed(6))
    }
    for (const [text, id, count] of [
      ['完整链路', row.id, row.steps.length + 1],
      ['网关请求', row.link, row.steps.some((s) => s.name === 'supplier') ? 2 : 1]
    ]) {
      await detail.getByRole('link', { name: new RegExp(text) }).click()
      const timeline = page.getByRole('region', { name: '步骤时间线' })
      await expect(timeline).toContainText(id)
      await expect(timeline.locator('button.step')).toHaveCount(count)
      for (const step of await timeline.locator('button.step').all()) {
        await step.click()
        await expect(step).toHaveAttribute('aria-pressed', 'true')
      }
      if (i === 0) await snap(count > 2 ? 'trace' : 'gateway')
      await navigateBack()
      if (id === row.id) {
        while (i >= (await page.locator('.live tbody tr').count())) await btn('加载更多').click()
        await btn('查看明细', page.locator('.live tbody tr').nth(i)).click()
      }
    }
  }
  await page.getByLabel('按实测模型筛选').selectOption('ark-1214')
  expect(await page.locator('.live tbody tr').count()).toBe(
    Math.min(10, history.filter((r) => r.alias === 'ark-1214').length)
  )
  await page.getByLabel('按实测模型筛选').selectOption('')
  await tab('渠道配置')
  await snap('channels')
  // Run only before handing out the dedicated demo. Save the original values after each check.
  if (process.argv.includes('--lifecycle')) {
    await page.getByLabel('启用渠道').uncheck()
    expect((await save('保存渠道')).channels.ARK.enabled).toBe(false)
    await expect(btn('真实试调').first()).toBeDisabled()
    await page.getByLabel('启用渠道').check()
    await save('保存渠道')
    await btn('上架设置').first().click()
    await page.getByLabel('内部上架').uncheck()
    expect((await save('保存上架设置')).models['ark-1214'].listed).toBe(false)
    await page.getByLabel('内部上架').check()
    await save('保存上架设置')
    await snap('listing')
    await tab('路由设置')
    const firstRoute = Object.keys(initial.config.routes)[0]
    const orig = initial.config.routes[firstRoute]
    const second = Object.keys(initial.config.models).find((a) => a !== orig.alias)
    await page.getByLabel('目标模型').selectOption(second)
    expect((await save('保存路由')).routes[firstRoute].alias).toBe(second)
    await page.getByLabel('目标模型').selectOption(orig.alias)
    await page.getByLabel('启用路由').uncheck()
    expect((await save('保存路由')).routes[firstRoute].enabled).toBe(false)
    await page.getByLabel('启用路由').check()
    const saved = await save('保存路由')
    expect(saved.routes).toEqual(initial.config.routes)
    expect(saved.models).toEqual(initial.config.models)
    expect(saved.channels).toEqual(initial.config.channels)
    await snap('route')
    await btn('在 Playground 打开').click()
  } else await tab('Playground')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.locator('.live textarea').waitFor()
  await page.evaluate(() => window.scrollTo(0, 0))
  await snap('mobile')
  await page.getByTestId('live-detail').scrollIntoViewIfNeeded()
  await snap('mobile-detail')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  console.log('PASS', history.length, 'records,', history.length * 2, 'traces')
} finally {
  await browser.close()
}
