// Run on the local demo. Requests that use the subscription need an explicit --send flag.
import { chromium, expect } from '@playwright/test'
import { existsSync } from 'node:fs'
import { join } from 'node:path'
import { recordClick } from './record-click.mjs'
const baseURL = 'http://localhost:8890'
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome' })
const btn = (name, parent) => parent.getByRole('button', { name, exact: true })
const path = '/api/v1/personal-plans'
const api = (p, auth, url, method = 'GET', data) =>
  p.request.fetch(baseURL + url, { method, headers: { authorization: auth, origin: baseURL }, data })
async function login(name) {
  const p = await browser.newPage({ baseURL, viewport: { width: 1490, height: 950 } })
  p.setDefaultTimeout(15000)
  p.on('console', recordClick)
  // 只在当前测试浏览器载入计次构建，不替换正在运行的本地演示站点。
  const assets = process.env.PORTAL_INSTRUMENTED_DIST
  if (assets) {
    if (!process.argv.includes('--no-spend') || !process.env.PORTAL_CONTROL_FILE) {
      throw Error('计次构建仅适用于本机、禁止消耗的验收')
    }
    await p.route(baseURL + '/**', async (route) => {
      const req = route.request()
      const name = new URL(req.url()).pathname
      if (req.method() === 'GET' && req.resourceType() === 'document' && (name === '/auth/callback' || /^\/admin(?:\/|$)/.test(name))) {
        return route.fulfill({ path: join(assets, 'index.html') })
      }
      if (req.method() === 'GET' && /^\/assets\/[A-Za-z0-9._-]+\.(js|css)$/.test(name) && existsSync(join(assets, name))) {
        return route.fulfill({ path: join(assets, name) })
      }
      await route.fallback()
    })
  }
  await p.goto('/admin')
  await btn(name === 'demo' ? '登录 / 注册' : '员工登录', p).click()
  const me = p.waitForRequest((r) => r.url() === baseURL + '/api/v1/me' && !!r.headers().authorization)
  await p.locator('button[value="' + name + '"]').click()
  const req = await me
  await req.response()
  return { p, auth: req.headers().authorization }
}
const main = async () => {
  const { p, auth } = await login('admin')
  const snapshot = async () => {
    const res = await api(p, auth, path)
    expect(res.status()).toBe(200)
    return res.json()
  }
  const start = await snapshot()
  const blocked = process.argv.includes('--no-spend')
  const deny = '本机验收已阻止上游调用'
  if (blocked) {
    if (['--probe', '--send', '--send-four'].some((flag) => process.argv.includes(flag))) {
      throw new Error('拒绝测试与实际调用不可混用')
    }
    await p.route(baseURL + path + '/run', (r) => r.fulfill({ status: 403, json: { detail: deny } }))
  }
  const denied = async (label, container) => {
    const response = p.waitForResponse((r) => r.url() === baseURL + path + '/run' && r.status() === 403)
    await btn(label, container).click()
    await response
    await expect(p.getByText(deny, { exact: false }).first()).toBeVisible()
  }
  expect(start.ready).toBe(true)
  expect(
    Object.values(start.config.models)
      .map((m) => m.model)
      .sort()
  ).toEqual(['deepseek-v4-1-flash-1214', 'ernie-5.5-flash-preview', 'ernie-light-dt-1.0', 'glm-5.3'])
  const visit = async (slug) => {
    await p.goto('/admin/' + slug)
    try {
      await p.locator('.workspace-body h1').first().waitFor({ timeout: 15000 })
    } catch (error) {
      console.error('Page failed to load', slug, new URL(p.url()).pathname, issues)
      if (process.env.LAB_SHOTS) await p.screenshot({ path: join(process.env.LAB_SHOTS, 'load-failure.png') })
      throw error
    }
  }
  const snap = async (name) => {
    if (!process.env.LAB_SHOTS) return
    await p.waitForLoadState('networkidle')
    await p.evaluate(() =>
      Promise.all(
        document
          .getAnimations()
          .filter((a) => a.effect?.getTiming().iterations !== Infinity)
          .map((a) => a.finished.catch(() => {}))
      )
    )
    await p.screenshot({ path: join(process.env.LAB_SHOTS, name + '.png') })
  }
  const row = (text) => p.getByRole('row').filter({ hasText: text }).first()
  const post = async (name, container = p, suffix = '') => {
    const resource =
      suffix === '/run'
        ? path + suffix
        : name === '保存渠道'
          ? '/api/v1/channels/' + start.config.channels['ark-1214'].id
          : name === '保存路由'
            ? '/api/v1/routing/internal'
            : '/api/v1/model-listings/exp/ark-1214'
    const response = p.waitForResponse(
      (r) => r.url() === baseURL + resource && r.request().method() !== 'GET',
      { timeout: suffix === '/run' ? 145000 : 9000 }
    )
    await btn(name, container).click()
    const result = await response
    expect(result.status()).toBe(200)
    const value = await result.json()
    if (!suffix) await expect(p.getByRole('dialog')).toHaveCount(0)
    if (suffix === '/run') return value
    const config = (await snapshot()).config
    if (name === '保存渠道') expect(value.id).toBe(config.channels['ark-1214'].id)
    if (name === '保存上架设置') expect(value.hidden).toBe(!config.models['ark-1214'].listed)
    return config
  }
  const issues = []
  p.on('pageerror', (e) => issues.push(e.name))
  p.on('response', (r) => {
    if (r.status() >= 400) console.error('Page request', r.status(), new URL(r.url()).pathname)
  })
  for (const name of ['demo', 'ops', 'admin2']) {
    const other = await login(name)
    expect((await api(other.p, other.auth, path)).status()).toBe(403)
    const day = new Date().toISOString().slice(0, 10)
    const tomorrow = new Date(Date.now() + 86400000).toISOString().slice(0, 10)
    for (const route of ['/api/v1/insights', '/api/v1/insights/traffic']) {
      expect(
        (
          await api(other.p, other.auth, route + '?personal_only=true&start=' + day + '&end=' + tomorrow)
        ).status()
      ).toBe(403)
    }
    const call = { action: 'play', id: '0'.repeat(32), target: 'exp/ark-1214', prompt: '1+1', revision: 0 }
    expect((await api(other.p, other.auth, path + '/run', 'POST', call)).status()).toBe(403)
    if (name === 'admin2' && process.argv.includes('--lifecycle')) {
      const users = await (await api(p, auth, '/api/v1/staff/accounts?q=admin2')).json()
      const id = users.items.find((a) => a.username === 'admin2').id
      const roles = '/api/v1/staff/roles'
      const add = await api(p, auth, roles, 'POST', {
        code: 'check_' + Date.now(),
        name: '临时只读验收',
        permissions: ['personal_plan:read'],
        data_scope: 'all'
      })
      expect(add.status()).toBe(201)
      const record = roles + '/' + (await add.json()).id
      try {
        const member = { account_ids: [id] }
        expect((await api(p, auth, record + '/members', 'POST', member)).ok()).toBe(true)
        expect((await api(other.p, other.auth, path)).status()).toBe(200)
        expect((await api(other.p, other.auth, path + '/run', 'POST', call)).status()).toBe(403)
        expect((await api(other.p, other.auth, path + '/sync', 'POST', {})).status()).toBe(403)
        await other.p.goto('/admin/channels')
        await other.p.getByText('仅个人套餐', { exact: true }).waitFor()
        await expect(btn('真实试调', other.p)).toHaveCount(0)
        expect((await api(p, auth, record + '/members/remove', 'POST', member)).ok()).toBe(true)
        expect((await api(other.p, other.auth, path)).status()).toBe(403)
      } finally {
        expect((await api(p, auth, record, 'DELETE')).ok()).toBe(true)
      }
    }
    await other.p.close()
  }
  await visit('system/roles')
  await btn('编辑', row('个人套餐管理')).click()
  const roleDialog = p.getByRole('dialog')
  for (const label of [
    '查看内部个人套餐配置与明细',
    '配置个人渠道、模型与路由',
    '使用个人套餐试调与 Playground'
  ]) {
    const control = roleDialog.getByText(label, { exact: true })
    await control.scrollIntoViewIfNeeded()
    await expect(control).toBeVisible()
  }
  await snap('roles')
  await p.keyboard.press('Escape')
  console.log('PASS role isolation')
  // Portal login sessions are not virtual keys. The proxy rejects them before selecting a model.
  // real-proxy.mjs separately asserts the model ACL with an authenticated customer key.
  for (const name of ['exp/ark-1214', 'probe/ernie-light', 'glm-5.3']) {
    expect(
      (
        await api(p, auth, '/v1/chat/completions', 'POST', {
          model: name,
          messages: [{ role: 'user', content: 'demo' }]
        })
      ).status()
    ).toBe(401)
  }
  await visit('gateway')
  await p.getByRole('link', { name: /使用范围/ }).click()
  await expect(btn('关闭实验渠道', p)).toBeVisible()
  expect(new URL(p.url()).searchParams.get('department')).toBe(start.scope.department)
  await snap('department')
  if (process.argv.includes('--lifecycle')) {
    const dept = '/api/v1/departments/' + start.scope.department + '/experiment-access'
    const change = async (enabled) => {
      await btn(enabled ? '开通实验渠道' : '关闭实验渠道', p).click()
      const dialog = p.getByRole('dialog')
      await dialog.getByRole('textbox').fill('验证使用范围与真实请求权限联动')
      const update = p.waitForResponse((r) => r.url() === baseURL + dept && r.request().method() === 'PUT')
      await btn('提交', dialog).click()
      expect((await update).status()).toBe(200)
      await expect(dialog).toHaveCount(0)
      await expect(btn(enabled ? '关闭实验渠道' : '开通实验渠道', p)).toBeVisible()
    }
    try {
      await change(false)
      expect((await snapshot()).ready).toBe(false)
      await change(true)
      expect((await snapshot()).ready).toBe(true)
    } finally {
      if (!(await snapshot()).ready) {
        const restore = await api(p, auth, dept, 'PUT', {
          enabled: true,
          note: '恢复验收前已开通的部门使用范围'
        })
        expect(restore.ok()).toBe(true)
      }
    }
    console.log('PASS department disable and restore')
  }
  await visit('runtime?evidence=plans')
  await expect(p.getByRole('link', { name: /查看个人套餐用量、计费与链路/ })).toBeVisible()
  await expect(p.getByRole('region', { name: '套餐实测与费用试算' })).toHaveCount(0)
  const book = await (await api(p, auth, '/api/v1/price-books/current')).json()
  expect(Object.keys(book.content.channels).filter((name) => name.startsWith('lab-'))).toHaveLength(0)
  await visit('price-books')
  await btn('提交新版本', p).click()
  await p
    .locator('summary')
    .filter({ hasText: /渠道采购成本/ })
    .click()
  for (const c of Object.values(start.config.channels)) {
    await expect(p.locator('summary').filter({ hasText: c.name })).toBeVisible()
  }
  const procurement = p.locator('summary').filter({ hasText: start.config.channels['ark-1214'].name })
  await procurement.click()
  await procurement.evaluate((el) => el.scrollIntoView({ block: 'center' }))
  await snap('price-book')
  console.log('PASS department scope and channel procurement')
  await visit('channels')
  if (blocked) {
    await btn('新建渠道', p).click()
    await btn('使用自托管地址', p).click()
    await expect(p.getByLabel('上游模型名')).not.toHaveValue('')
    await p.keyboard.press('Escape')
  }
  await p.getByLabel('仅个人套餐').check()
  const deep = 'deepseek-v4-1-flash-1214'
  await expect(btn('真实试调', p)).toHaveCount(4)
  await snap('channels')
  const health = p.waitForResponse(
    (r) => r.url() === baseURL + '/api/v1/channels/' + start.config.channels['ark-1214'].id + '/health'
  )
  await btn('健康', row(deep)).click()
  expect((await health).status()).toBe(200)
  await expect(row(deep)).toContainText(/上游尝试|仅计量样本/)
  await snap('channel-health')
  if (process.argv.includes('--lifecycle')) {
    for (const enabled of [false, true]) {
      await btn('编辑', row(deep)).click()
      await p.getByLabel('启用渠道').setChecked(enabled)
      const saved = await post('保存渠道')
      expect(saved.channels['ark-1214'].enabled).toBe(enabled)
      if (!enabled) await expect(btn('真实试调', row(deep))).toBeDisabled()
    }
  }
  if (process.argv.includes('--roundtrip')) {
    await btn('编辑', row(deep)).click()
    const saved = await post('保存渠道')
    expect(saved.channels['ark-1214'].enabled).toBe(true)
  }
  if (blocked) await denied('真实试调', row(deep))
  if (process.argv.includes('--probe') && !process.env.CI) {
    const result = await post('真实试调', row(deep), '/run')
    expect(result.row.error).toBe('')
    expect(result.row.model).toBe(deep)
    expect(result.row.verified).toBe(true)
  }
  await row(deep).getByRole('link', { name: '模型上架' }).click()
  await p.getByLabel('内部上架').waitFor()
  await snap('editor')
  if (process.argv.includes('--lifecycle')) {
    await p.getByLabel('内部上架').uncheck()
    expect((await post('保存上架设置')).models['ark-1214'].listed).toBe(false)
    await btn('配置上架', row(deep)).click()
    await p.getByLabel('内部上架').check()
    expect((await post('保存上架设置')).models['ark-1214'].listed).toBe(true)
  } else if (process.argv.includes('--roundtrip')) {
    expect((await post('保存上架设置')).models['ark-1214'].listed).toBe(true)
  } else await p.keyboard.press('Escape')
  await p.getByRole('button', { name: /内部个人套餐/ }).click()
  await btn('配置上架', row(deep)).click()
  await expect(p.getByLabel('内部上架')).toBeChecked()
  await p.keyboard.press('Escape')
  await snap('catalog')
  await row(deep).getByRole('link', { name: '路由设置' }).click()
  const dest = 'exp/ark-1214'
  await btn('编辑路由', row(dest)).waitFor()
  if (process.argv.includes('--lifecycle')) {
    for (const [alias, on] of [
      ['ark-glm', true],
      ['ark-1214', false],
      ['ark-1214', true]
    ]) {
      await btn('编辑路由', row(dest)).click()
      await p.getByRole('dialog').getByRole('combobox').selectOption(alias)
      await p.getByLabel('启用路由').setChecked(on)
      const saved = await post('保存路由')
      expect(saved.routes[dest]).toEqual({ enabled: on, alias })
    }
    const current = await snapshot()
    expect(current.config.routes).toEqual(start.config.routes)
    for (const [key, c] of Object.entries(start.config.channels)) {
      const { updated, ...stable } = c
      expect(current.config.channels[key]).toMatchObject(stable)
    }
    for (const [alias, m] of Object.entries(current.config.models))
      expect(m.listed).toBe(start.config.models[alias].listed)
  }
  if (process.argv.includes('--roundtrip')) {
    await btn('编辑路由',row(dest)).click()
    const saved = await post('保存路由')
    expect(saved.routes).toEqual(start.config.routes)
    console.log('PASS PUT /api/v1/routing/internal, read-back matched original settings')
  }
  await snap('routing')
  await row(dest).getByRole('link', { name: 'Playground' }).click()
  const play = p.getByRole('region', { name: 'Playground' })
  const selector = play.getByLabel('调用路由')
  await expect(selector).toHaveValue(dest)
  for (const [id, binding] of Object.entries(start.config.routes)) {
    await selector.selectOption(id)
    const m = start.config.models[binding.alias].model
    await expect(play).toContainText(m)
    if (blocked && id === dest) {
      await play.getByLabel('提问').fill('本地拒绝测试')
      await denied('发送真实请求', play)
    }
    if (
      !process.env.CI &&
      (process.argv.includes('--send-four') ||
        (process.argv.includes('--send') && ['ark-1214', 'ernie-preview'].includes(binding.alias)))
    ) {
      await play
        .getByLabel('提问')
        .fill('只输出一行 Python 代码，定义函数 double(n) 返回两倍的 n。不要执行。')
      const { row: r, reply } = await post('发送真实请求', play, '/run')
      expect(r.model).toBe(m)
      expect(r.error).toBe('')
      expect(r.verified).toBe(true)
      expect(reply.includes('double')).toBe(true)
      await expect(play.locator('pre')).toContainText('double')
      await snap(binding.alias)
      console.log('PASS', r.model, r.prompt, r.completion, r.amount)
    }
  }
  await selector.selectOption(dest)
  await play.getByRole('link', { name: '用量与计费明细' }).click()
  const detail = p.getByTestId('live-detail')
  await expect(detail).toContainText(deep)
  await snap('billing')
  await detail.getByRole('link', { name: /完整链路/ }).click()
  await expect(p.locator('button.step')).toHaveCount(6)
  await snap('lens')
  await p.getByRole('link', { name: '网关请求', exact: true }).click()
  await expect(p.locator('button.step')).toHaveCount(2)
  await p.getByRole('link', { name: '用量与计费明细', exact: true }).click()
  await expect(detail).toContainText(deep)
  await p.keyboard.press('Escape')
  await p.getByLabel('统计范围').selectOption('personal')
  const result = await snapshot()
  if (blocked) expect(result.history).toHaveLength(start.history.length)
  // Use the selected reporting calendar, including its final local day.
  const startDay = await p.getByLabel('开始日期', {exact:true}).inputValue()
  const lastDay = await p.getByLabel('结束日期', {exact:true}).inputValue()
  const endDay = new Date(Date.parse(lastDay) + 86400000).toISOString().slice(0, 10)
  const range = '?start=' + startDay + '&end=' + endDay
  const all = await (await api(p, auth, '/api/v1/insights' + range)).json()
  const scoped = await (await api(p, auth, '/api/v1/insights' + range + '&personal_only=true')).json()
  const localDay = new Intl.DateTimeFormat('sv-SE', { timeZone: scoped.timezone })
  const calls = result.history.filter((r) => {
    const day = localDay.format((r.meteredAt ?? r.end ?? r.start) / 1e6)
    return !!r.tokens && day >= startDay && day < endDay
  })
  const live = all.rows.filter((row) =>
    Object.values(result.config.channels).some((c) => c.name === row.channel_id)
  )
  expect(live).toHaveLength(scoped.rows.length)
  for (const row of live) expect(scoped.rows).toContainEqual(row)
  expect(all.rows.some((row) => row.channel_id.startsWith('lab-'))).toBe(false)
  expect(scoped.total.calls).toBe(calls.length)
  console.log('PASS metered calls in platform and scoped reports', calls.length)
  const total = calls.reduce((sum, r) => sum + r.amount, 0)
  expect(scoped.total.cost_micros).toBe(total)
  const amount = new Intl.NumberFormat('zh-CN', {
    style: 'currency', currency: 'CNY', minimumFractionDigits: 2, maximumFractionDigits: 6
  }).format(total / 1e6)
  await expect(p.locator('dt').filter({ hasText: '已知渠道成本' }).locator('..').locator('dd')).toHaveText(
    amount + ' 已计成本 ' + scoped.total.cost_samples + ' / ' + calls.length + ' 次'
  )
  const traffic = p.getByRole('region', { name: '请求与尝试' })
  await expect(btn('查看请求链', traffic)).toBeEnabled()
  await snap('insights')
  for (const r of result.history) {
    await p.getByLabel('逐笔核算').selectOption(r.id)
    await expect(detail).toContainText(r.id)
    await expect(detail).toContainText(r.model)
    if (r.tokens) {
      const { cache_read_tokens: read, cache_write_tokens: write, reasoning_tokens: reasoning } = r.tokens
      const scaled =
        (r.prompt - read - write) * r.inputRate +
        (r.completion - reasoning) * r.outputRate +
        read * (r.rates?.cache_read ?? r.inputRate) +
        write * (r.rates?.cache_write ?? r.inputRate) +
        reasoning * (r.rates?.reasoning ?? r.outputRate)
      expect(r.amount).toBe(Math.ceil(scaled / 1e6) + (r.fixed ?? 0))
      if (r.imported) await expect(detail).toContainText('迁移前回执')
      else if (r.action === 'test') await expect(detail).toContainText('渠道直连试调')
      else await expect(detail).toContainText('路由版本 ' + r.routeVersion)
      await expect(detail).toContainText('¥' + (r.amount / 1e6).toFixed(6))
    }
    for (const [id, n] of [
      [r.id, r.steps.length + 1],
      [r.link, 2]
    ]) {
      const trace = await (await api(p, auth, '/api/v1/lens/traces/' + id)).json()
      expect(trace.length).toBe(n)
    }
    await p.keyboard.press('Escape')
  }
  await visit('insights?metric=tokens')
  await expect(p.getByLabel('统计范围')).toHaveValue('all')
  await visit('insights?metric=tokens&scope=personal')
  await expect(p.getByLabel('统计范围')).toHaveValue('personal')
  const bills = p.getByRole('region',{ name: '最近调用明细' })
  await btn('计费明细',bills).first().click()
  await expect(detail).toBeVisible()
  await p.keyboard.press('Escape')
  await expect(detail).toHaveCount(0)
  await btn('查看请求链', traffic).click()
  const newest = result.history[0]
  await traffic.getByLabel('请求号', { exact: true }).fill(newest.id)
  await btn('筛选请求', traffic).click()
  const receiptLink = traffic.getByRole('link', { name: '计费明细', exact: true })
  await expect(receiptLink).toHaveCount(1)
  await snap('traffic')
  await receiptLink.click()
  await expect(detail).toContainText(newest.id)
  await p.keyboard.press('Escape')
  await expect(detail).toHaveCount(0)
  if (process.argv.includes('--missing-index')) {
    // Suppress a link in one browser response only. Server data stays intact.
    await p.route('**/api/v1/personal-plans',async route=>{
      const response=await route.fetch()
      const snapshot=await response.json()
      for (const record of snapshot.history) record.link=''
      await route.fulfill({response,json:snapshot})
    },{times:1})
    await visit('insights?call='+newest.id+'&scope=personal')
    const retry = p.waitForResponse(r=>r.url()===baseURL+path+'/sync')
    await btn('重新同步索引',detail).click()
    expect((await retry).status()).toBe(200)
    await expect(detail.getByRole('link',{name:/完整链路/})).toBeVisible()
    console.log('PASS missing index response → sync and refetch')
    await p.keyboard.press('Escape')
  }
  // Exercise rapid selection before Lens has finished its initial list request.
  let release
  const pending = new Promise((resolve) => {
    release = resolve
  })
  await p.route(
    '**/api/v1/lens/traces?*',
    async (route) => {
      await pending
      await route.continue()
    },
    { times: 1 }
  )
  const choose = p.getByLabel('个人套餐调用')
  try {
    await visit('lens')
    for (const entry of result.history.slice(0, 4).reverse()) await choose.selectOption(entry.id)
  } finally {
    release()
  }
  await expect(p.getByRole('region', { name: '步骤时间线' })).toContainText(newest.id)
  await expect(p.locator('button.step')).toHaveCount(newest.steps.length + 1)
  await choose.selectOption('')
  await expect(p.locator('button.step')).toHaveCount(0)
  await p.setViewportSize({ width: 390, height: 844 })
  for (const name of ['channels', 'catalog', 'routing', 'gateway', 'insights', 'lens']) {
    await visit(name)
    await p.waitForLoadState('networkidle')
    await snap('mobile-' + name)
    expect(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth), name).toBe(true)
  }
  expect(issues).toEqual([])
  console.log(
    'PASS',
    result.history.length,
    'receipts,',
    result.history.length * 2,
    'trace views,',
    calls.length,
    'metered, amount micros',
    total
  )
}
try {
  await main()
} finally {
  await browser.close()
}
