// Read-only local demo audit. Keep screenshots private until reviewed for sensitive data.
import { chromium, expect as playwrightExpect } from '@playwright/test'
import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'

const expect = playwrightExpect.configure({timeout:16000})
const out = process.env.ROLE_AUDIT_DIR
if (!out) throw Error('Set ROLE_AUDIT_DIR to a private scratch directory')
await mkdir(out, { recursive: true, mode: 0o700 })
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome' })
const admins = ['admin', 'admin2', 'ops', 'finance', 'compliance', 'reviewer', 'auditor']
const customers = ['demo', 'monthly', 'member']
const roles = [...admins, ...customers]
const baseURL = 'http://localhost:8890'
const result = {}
const errors = []
const mobile = { width: 390, height: 844 }
const desktop = { width: 1440, height: 900 }
const nav = '.workspace-side nav'
const heading = '.workspace-body h1'
const frames = (p) =>
  p.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
const checked = new Set()
const guides = new Set()
const followed = new Set()
const bookmarks = new Set()
const screen = async (p, id) =>
  p.screenshot({
    path: join(out, id + '.png'),
    animations: 'disabled',
    maskColor: '#dfe7ef',
    mask: [p.locator('input[type=password]:visible,.account,.org-name,.wordmark img,code:visible')]
  })
async function checkWorkflows(p, page, items, role) {
  const help = p.locator('details.help')
  const pick = help.getByLabel('选择业务流程')
  await expect(help.locator('[data-guide-ready]')).toHaveCount(1)
  const ids = await pick
    .locator('option')
    .evaluateAll((options) => options.map((o) => o.value).filter(Boolean))
  page.flows = []
  if (!ids.length) return
  for (const id of ids) {
    await pick.selectOption(id)
    const list = help.locator('ol')
    await expect(list.locator('li')).toHaveCount(4)
    const links = await list
      .getByRole('link')
      .evaluateAll((nodes) => nodes.map((n) => n.getAttribute('href')))
    for (const link of links) {
      const url = new URL(link, baseURL)
      if (!items.includes(url.pathname) || url.searchParams.get('flow') !== id)
        throw Error('Unauthorized flow link')
    }
    if (customers.includes(role) && /^F2[123]$/.test(id)) throw Error('Experiment visible to customer')
    page.flows.push({ id, links, handOffs: await list.locator('.handoff').count() })
    if (!guides.has(id)) {
      guides.add(id)
      for (const size of [desktop, mobile, { width: 320, height: 700 }]) {
        await p.setViewportSize(size)
        await frames(p)
        const overflow = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth)
        if (overflow > 1) errors.push([role, page.href, size.width, id, 'workflow layout'])
        if (size.width !== 320 && ['F02', 'F03', 'F07', 'F14'].includes(id)) {
          await p.evaluate(() => window.scrollTo(0, 0))
          await screen(p, 'guide-' + id + '-' + size.width)
        }
      }
      await p.setViewportSize(desktop)
    }
  }
}
async function measure(p) {
  await frames(p)
  return p.evaluate(() => {
    const visible = (el) => el.checkVisibility() && el.getBoundingClientRect().height > 0
    const targets = [
      ...document.querySelectorAll('button, a[href], summary, input, select, textarea')
    ].filter(visible)
    const small = (n) =>
      targets.filter((el) => {
        const box = el.getBoundingClientRect()
        return Math.min(box.height, box.width) < n - 0.5
      }).length
    const tables = [...document.querySelectorAll('table')].filter(visible)
    return {
      overflow: Math.max(0, document.documentElement.scrollWidth - innerWidth),
      targets: targets.length,
      below24: small(24),
      below44: small(44),
      h1: document.querySelectorAll('.workspace-body h1').length,
      tables: tables.length,
      unnamedTables: tables.filter(
        (el) => !el.caption && !el.hasAttribute('aria-label') && !el.hasAttribute('aria-labelledby')
      ).length
    }
  })
}
async function axe(p) {
  if (!process.env.AXE_SCRIPT) return []
  if (!(await p.evaluate(() => !!window.axe))) await p.addScriptTag({ path: process.env.AXE_SCRIPT })
  return p.evaluate(async () => {
    const data = await window.axe.run(document, {
      runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'] },
      resultTypes: ['violations']
    })
    return data.violations.map((v) => ({
      id: v.id,
      impact: v.impact,
      count: v.nodes.length,
      selectors: v.nodes.slice(0, 4).map((n) => n.target.join(' ').replace(/[0-9a-f-]{16,}/gi, '…'))
    }))
  })
}
async function walk(role) {
  const p = await browser.newPage({
    baseURL,
    viewport: desktop,
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai'
  })
  p.setDefaultTimeout(16000)
  const customer = customers.includes(role)
  const report = (result[role] = { pages: [], blocked: [], uncaught: [], apiFailures: [] })
  const pending = new Set()
  p.on('pageerror', (e) => report.uncaught.push(e.name))
  p.on('request', (r) => {
    const path = new URL(r.url()).pathname
    if (path.startsWith('/api/v1/')) pending.add(r)
    if (path.startsWith('/e2e/')) errors.push([role, 'fixture'])
  })
  p.on('requestfinished', (r) => pending.delete(r))
  p.on('requestfailed', (r) => pending.delete(r))
  p.on('response', (r) => {
    const path = new URL(r.url()).pathname
    if (path.startsWith('/api/v1/') && r.status() >= 400)
      report.apiFailures.push([path.split('/')[3], r.status()])
  })
  try {
    await p.goto('/admin')
    await p.getByRole('button', { name: customer ? '登录 / 注册' : '员工登录', exact: true }).click()
    await p.locator('button[value="' + role + '"]').click()
    const links = p.locator(nav + ' a[href^="/admin/"]')
    await links.first().waitFor()
    await expect(p.locator(heading).first()).toBeVisible()
    report.home = new URL(p.url()).pathname
    const items = await links.evaluateAll((nodes) => nodes.map((a) => a.getAttribute('href')))
    for (const href of [...new Set(items)]) {
      if (!/^\/admin\/[a-z0-9/-]+$/.test(href)) throw Error('unexpected link')
      const page = { href }
      report.pages.push(page)
      try {
        await p
          .locator(nav + ' a[href="' + href + '"]')
          .first()
          .click()
        await expect(p).toHaveURL(baseURL + href)
        await expect(p.locator(heading).first()).toBeVisible()
        await expect(p.locator(nav + ' [aria-current=page]').first()).toHaveAttribute('href', href)
        await frames(p)
        const initial = [...pending]
        await expect.poll(() => initial.filter((r) => pending.has(r)).length, { timeout: 25000 }).toBe(0)
        const help = p.locator('details.help')
        await help.locator('summary').click()
        await expect(help.getByText('如何操作', { exact: true })).toBeVisible()
        await expect(help.locator('p').nth(1)).not.toBeEmpty()
        await checkWorkflows(p, page, items, role)
        await help.locator('summary').click()
        page.guide = true
        const first = !checked.has(href)
        if (first) checked.add(href)
        const capture =
          first &&
          [
            '/admin/channels',
            '/admin/my/overview',
            '/admin/my/tokens',
            '/admin/overview',
            '/admin/my/usage',
            '/admin/gateway',
            '/admin/approvals',
            '/admin/insights',
            '/admin/runtime'
          ].includes(href)
        for (const size of [desktop, mobile, { width: 320, height: 700 }]) {
          await p.setViewportSize(size)
          const data = await measure(p)
          page[size.width] = data
          if (data.overflow > 1 || !data.h1) errors.push([role, href, size.width, 'layout'])
          if (first && size.width !== 320) data.violations = await axe(p)
          if (capture && size.width !== 320)
            await screen(p, href.slice(7).replaceAll('/', '-') + '-' + size.width)
        }
        if (first) {
          await p.setViewportSize(mobile)
          const trigger = p.locator('.nav-trigger')
          await trigger.click()
          await expect(p.locator(nav)).toBeVisible()
          await p.keyboard.press('Escape')
          page.escape = !(await p.locator(nav).isVisible())
          await expect(trigger).toBeFocused()
          await expect(trigger).toHaveAttribute('aria-expanded', 'false')
          await p.keyboard.press('Control+k')
          const search = p.getByRole('searchbox', { name: '搜索菜单' })
          await expect(search).toBeFocused()
          await search.fill('菜单测试')
          await p.keyboard.press('Escape')
          await expect(trigger).toBeFocused()
          await expect(trigger).toHaveAttribute('aria-expanded', 'false')
          page.shortcut = true
        }
      } catch (e) {
        errors.push([role, href, e.message.split('\n')[0].slice(0, 100)])
      } finally {
        await p.setViewportSize(desktop)
      }
    }
    report.walked = []
    report.opened = []
    for (const source of report.pages) {
      for (const flow of source.flows ?? []) {
        const from = source.href + '?flow=' + flow.id
        if (!bookmarks.has(from)) {
          await p.goto(from)
          await expect(
            p.locator('details.help').getByLabel('选择业务流程'),
            source.href + ' ' + flow.id
          ).toHaveValue(flow.id, { timeout: 15000 })
          await expect(p.locator('details.help ol .here').first()).toBeVisible()
          await expect(p.locator(heading).first()).toBeVisible()
          report.opened.push(from)
          bookmarks.add(from)
        }
        for (const link of new Set(flow.links)) {
          if (followed.has(link)) continue
          if (p.url() !== baseURL + from) await p.goto(from)
          await p
            .locator('details.help ol a[href="' + link + '"]')
            .first()
            .click()
          await expect(p).toHaveURL(baseURL + link)
          await expect(
            p.locator('details.help').getByLabel('选择业务流程'),
            source.href + ' ' + flow.id
          ).toHaveValue(flow.id, { timeout: 15000 })
          await expect(p.locator(heading).first()).toBeVisible()
          report.walked.push({ from, to: link })
          followed.add(link)
        }
      }
    }
    for (const path of [
      '/admin/system/accounts',
      '/admin/my/billing',
      '/admin/channels',
      '/admin/my/members'
    ]) {
      if (items.includes(path)) continue
      await p.goto(path + '?flow=F21')
      await expect(p.getByText('没有访问此页面的权限', { exact: true })).toBeVisible()
      await expect(p.locator('.workspace-body details.help')).toHaveCount(0)
      report.blocked.push(path)
    }
  } catch (e) {
    errors.push([role, 'session', e.message.split('\n')[0].slice(0, 100)])
  } finally {
    await p.close()
    console.log(
      role,
      report.home,
      report.pages.length,
      report.blocked.length,
      report.apiFailures.length,
      errors.length
    )
  }
}
try {
  for (const role of roles) await walk(role)
} finally {
  await browser.close()
  if (guides.size !== 23) errors.push(['flows', guides.size])
  await writeFile(join(out, 'audit.json'), JSON.stringify({ result, errors }, null, 2) + '\n', {
    mode: 0o600
  })
}
if (
  errors.length ||
  checked.size !== 42 ||
  Object.values(result).some(
    (r) =>
      !r.pages.length ||
      r.uncaught.length ||
      r.apiFailures.length ||
      r.pages.some(
        (p) =>
          p.escape === false ||
          p.shortcut === false ||
          p[1440]?.violations?.length ||
          p[390]?.violations?.length
      )
  )
)
  process.exitCode = 1
